"""Real HTTP + browser smoke check with a disposable offline workspace."""

import os
from threading import Thread

import pytest
from fixtures import TEXT
from werkzeug.serving import make_server

from jobpilot.cli import scheduler
from jobpilot.engine import Engine
from jobpilot.web import create_app

pytestmark = pytest.mark.skipif(
    os.getenv("JOBPILOT_BROWSER_TESTS") != "1", reason="Opt-in local browser and loopback server"
)


@pytest.fixture
def dashboard(tmp_path):
    engine = Engine(tmp_path)
    server = make_server("127.0.0.1", 0, create_app(engine=engine), threaded=True)
    address = f"http://127.0.0.1:{server.server_port}"
    worker = scheduler(engine)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    worker.start()
    try:
        yield address
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
        worker.shutdown()


def test_browser_upload_and_duplicate_review(dashboard):
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as driver:
        browser = driver.chromium.launch(
            channel=os.getenv("JOBPILOT_CHROME_CHANNEL"), chromium_sandbox=True
        )
        page = browser.new_page(viewport={"width": 1360, "height": 880})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))

        def local_only(route):
            if route.request.url.startswith(dashboard + "/"):
                route.continue_()
            else:
                errors.append("unexpected network")
                route.abort()

        page.route("**/*", local_only)
        page.goto(dashboard)
        expect(page.get_by_role("heading", name="Dashboard", exact=True)).to_be_visible()
        expect(page.get_by_text("Live mode", exact=True)).to_be_visible()
        expect(page.locator(".person strong")).to_have_text("Your profile")
        expect(page.locator(".metric b")).to_have_text(["0", "0", "0", "0"])
        assert page.locator(".chart").bounding_box()["y"] == page.locator(".queue").bounding_box()["y"]
        page.get_by_role("button", name="Pause monitoring").click()
        expect(page.get_by_role("button", name="Run check")).to_be_disabled()
        page.get_by_role("button", name="Resume monitoring").click()
        page.get_by_role("button", name="Upload résumé").click()
        page.locator("input[type=file]").set_input_files(
            {
                "name": "jun.txt",
                "mimeType": "text/plain",
                "buffer": TEXT.replace("Aria Patel", "Jun Kim").encode(),
            }
        )
        page.get_by_role("button", name="Extract profile").click()
        expect(page.locator('input[name="name"]')).to_have_value("Jun Kim")
        page.get_by_role("button", name="Confirm profile").click()
        expect(page.locator(".person strong")).to_have_text("Jun Kim")
        page.goto(dashboard + "/applications")
        for i in range(2):
            page.get_by_role("button", name="Add job", exact=True).click()
            form = page.locator("dialog#add")
            form.locator("[name=url]").fill(f"https://example.org/jobs/123?utm_source={i}")
            for key, value in (
                ("company", "Titan Labs"),
                ("title", "Python Engineer"),
                ("location", "Hyderabad"),
                ("description", "Required skills: Python, SQL. Minimum 3 years of experience."),
            ):
                form.locator(f"[name={key}]").fill(value)
            form.get_by_role("button", name="Add and check for duplicates").click()
            if not i:
                first = page.url
                preview = page.locator("[data-resume-preview]")
                expect(preview).to_be_visible(timeout=15000)
                expect(preview).to_contain_text("Jun Kim")
                expect(page.get_by_role("button", name="I already submitted")).to_be_visible()
                page.get_by_role("link", name="View tailored résumé").click()
                expect(page.get_by_role("link", name="Download DOCX")).to_be_visible()
                assert page.url == first + "#resume"
                page.goto(dashboard + "/applications")
            else:
                expect(page).to_have_url(first)
                expect(page.get_by_text("Already recorded. Duplicate blocked.")).to_be_visible()
        page.set_viewport_size({"width": 390, "height": 844})
        page.goto(dashboard + "/taps")
        page.get_by_role("link", name="View tailored résumé").first.click()
        expect(page.locator("[data-resume-preview]")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth") <= 390
        page.locator("main").get_by_role("link", name="Application guide").click()
        expect(page.locator("[data-key=name] [data-guide-value]")).to_have_text("Jun Kim")
        page.get_by_role("link", name="Turgon AI").click()
        page.get_by_label("Current company", exact=True).fill("Maple Systems")
        page.get_by_role("button", name="Save changes").click()
        expect(page.get_by_text("Saved for future applications.", exact=False)).to_be_visible()
        page.get_by_role("link", name="Birlasoft").click()
        page.get_by_label("Search form fields").fill("employer name")
        expect(page.locator("[data-guide-row]:visible")).to_have_count(1)
        expect(page.locator("[data-key=employer_1] [data-guide-value]")).to_have_text("Maple Systems")
        page.get_by_label("Search form fields").clear()
        page.get_by_label("Show fields").select_option("review")
        expect(page.locator("[data-key=employer_1]")).to_be_hidden()
        expect(page.locator("[data-key=declarations]")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth") <= 390
        page.goto(dashboard)
        assert page.evaluate("document.documentElement.scrollWidth") <= 390
        page.get_by_label("Toggle navigation").click()
        page.locator("nav a[href='/duplicates']").click()
        expect(page.get_by_role("link", name="Python Engineer Titan Labs")).to_be_visible()
        assert not errors
        browser.close()
