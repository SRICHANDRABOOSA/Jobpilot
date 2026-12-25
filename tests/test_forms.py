"""No real site calls. Optional browser tests intercept every HTTP request."""

import os

import pytest

from jobpilot import forms

JOB = {"company": "Forest", "source": "company", "url": "https://careers.example.org/jobs/7"}
PROFILE = {"name": "Eva", "email": "eva@example.org", "text": "sensitive", "years": 0}
ANSWERS = {"notice_period": "2", "other": "private"}


@pytest.fixture
def config():
    site = {
        "company": "Forest",
        "origin": "https://careers.example.org",
        "path_prefix": "/jobs/",
        "auto_submit": True,
        "form": "#apply",
        "fields": {"email": "#email", "notice_period": "#notice", "years": "#years"},
        "resume": "#resume",
        "submit_button": "#submit",
        "success": "#receipt",
    }
    return {"mode": "live", "forms": {"enabled": True, "auto_submit": True, "sites": [site]}}


@pytest.mark.parametrize(
    "update",
    [
        {"company": "Other"},
        {"source": "linkedin"},
        {"source": "naukri"},
        {"source": "unknown"},
        {"url": "http://careers.example.org/jobs/7"},
        {"url": "https://careers.example.org.evil.org/jobs/7"},
        {"url": "https://careers.example.org/jobs/../outside"},
        {"url": "https://careers.example.org/jobs/%2e%2E/outside"},
        {"url": "https://careers.example.org@other.example.org/jobs/7"},
        {"url": "https://careers.example.org/other"},
        {"possible_match": 42},
    ],
)
def test_unsupported_job(config, update):
    assert forms.resolve_site(JOB | update, config) is None
    assert forms.packet_fields(JOB | update, PROFILE, ANSWERS, config) is None


@pytest.mark.parametrize(
    "host",
    ["www.linkedin.com", "in.linkedin.com", "naukri.com", "www.naukri.com", "localhost", "127.0.0.1"],
)
def test_even_explicit_social_or_local_mapping_is_refused(config, host):
    origin = "https://" + host
    config["forms"]["sites"][0]["origin"] = origin
    assert forms.resolve_site(JOB | {"url": origin + "/jobs/7"}, config) is None


def test_allowlist_and_minimal_packet(config):
    assert forms.packet_fields(JOB | {"source": "manual"}, PROFILE, ANSWERS, config) == {
        "form_selector": "#apply",
        "resume_selector": "#resume",
        "fields": {"#email": PROFILE["email"], "#notice": "2", "#years": "0"},
    }
    assert forms.packet_fields(JOB, PROFILE, {}, config) is None
    assert forms.resolve_site(JOB, config | {"mode": "invalid"}) is None
    config["forms"]["sites"] *= 2
    assert forms.resolve_site(JOB, config) is None


def test_no_browser_without_all_switches(config, tmp_path):
    resume = tmp_path / "sample.docx"
    result = forms.prepare(JOB | {"source": "manual"}, PROFILE, ANSWERS, resume, config, submit=True)
    assert result["status"] == "review" and "eligible" in result["reason"]
    for flag in [config["forms"], config["forms"]["sites"][0]]:
        flag["auto_submit"] = "yes"
        result = forms.prepare(JOB, PROFILE, ANSWERS, resume, config, submit=True)
        assert result["status"] == "review" and "disabled" in result["reason"]
        flag["auto_submit"] = True


HTML = """
<form id="apply" method="post" enctype="multipart/form-data">
  <input name="email" type="email" id="email" required>
  <select name="notice" id="notice"><option value="2">Two weeks</option></select>
  <input name="years" id="years" type="number" required>
  <input name="resume" id="resume" type="file" required onchange="document.getElementById('size').value=this.files[0].size">
  <input type="hidden" id="size" name="size">
  <button id="submit">Submit</button>
</form>"""
LOGIN = """
<form id="login" method="post">
  <input type="email" name="user" id="user">
  <input type="password" name="pass" id="pass">
  <button id="join">Sign in</button>
</form>"""
CONFIRM = '<p id="receipt">Application received</p>'


@pytest.mark.skipif(
    os.environ.get("JOBPILOT_BROWSER_TESTS") != "1", reason="optional offline Playwright test"
)
@pytest.mark.parametrize(
    "html,confirmation,submit,status,post_count",
    [
        (LOGIN, CONFIRM, True, "submitted", 2),
        (HTML, CONFIRM, False, "review", 0),
        (HTML, CONFIRM, True, "submitted", 1),
        (HTML + "<div class='g-recaptcha'></div>", CONFIRM, True, "blocked", 0),
        (HTML + "<input autocomplete='one-time-code'>", CONFIRM, True, "blocked", 0),
        (
            HTML.replace('type="file"', """type="file" onchange="document.body.append('Enter OTP')" """),
            CONFIRM,
            True,
            "blocked",
            0,
        ),
        (HTML.replace("</form>", "<input name='unknown'></form>"), CONFIRM, True, "review", 0),
        (HTML.replace("<form", "<form action='https://other.example.org'"), CONFIRM, True, "review", 0),
        (HTML, "Enter verification code", True, "blocked", 1),
        (HTML, "Server error", True, "uncertain", 1),
    ],
    ids=[
        "login",
        "fill",
        "apply",
        "captcha",
        "otp",
        "mid-flow",
        "unknown",
        "external",
        "post-otp",
        "no-receipt",
    ],
)
def test_offline_browser(config, tmp_path, monkeypatch, html, confirmation, submit, status, post_count):
    api = pytest.importorskip("playwright.sync_api")
    config["forms"]["channel"] = os.environ.get("JOBPILOT_CHROME_CHANNEL") or None
    resume = tmp_path / "sample.docx"
    resume.write_bytes(b"fixture contents")
    posts = []
    credentials = None
    if html == LOGIN:
        credentials = ("user@example.org", "fixture")
        config["forms"]["sites"][0]["login"] = {
            "form": "#login",
            "username": "#user",
            "password": "#pass",
            "button": "#join",
            "success": "#logged-in",
            "reuse_session": True,
        }
        vault = {}
        monkeypatch.setattr(forms, "get_secret", vault.get)
        monkeypatch.setattr(forms, "set_secret", vault.__setitem__)

    def intercept(route):
        req = route.request
        assert req.url == JOB["url"]
        if req.method == "POST":
            posts.append(req.post_data_buffer)
        body = html if req.method == "GET" else confirmation
        if html == LOGIN and len(posts) == 1:
            body = "<h1 id='logged-in'>Signed in</h1>" + HTML
        route.fulfill(status=200, body=body, content_type="text/html")

    make_context = api.Browser.new_context

    def offline(browser, **kwargs):
        return make_context(browser, offline=True, **kwargs)

    monkeypatch.setattr(api.Browser, "new_context", offline)
    monkeypatch.setattr(api.Route, "continue_", intercept)
    result = forms.prepare(JOB, PROFILE, ANSWERS, resume, config, submit=submit, credentials=credentials)
    assert result["status"] == status, result
    assert len(posts) == post_count
    if html == LOGIN:
        assert b"pass=fixture" in posts[0]
        assert "session:https://careers.example.org:user@example.org" in vault
    if posts:
        # Chrome omits file bytes from intercepted POST data. Verify the actual selected size in the DOM.
        assert b'filename="sample.docx"' in posts[-1] and b"eva@example.org" in posts[-1]
        assert b'name="size"\r\n\r\n16' in posts[-1]
    if not submit:
        assert "Test fill completed" in result["reason"]


@pytest.mark.skipif(
    os.environ.get("JOBPILOT_BROWSER_TESTS") != "1", reason="optional offline Chrome companion test"
)
def test_extension_content_script(config):
    from pathlib import Path

    api = pytest.importorskip("playwright.sync_api")
    packet = forms.packet_fields(JOB, PROFILE, ANSWERS, config) | {
        "url": JOB["url"],
        "resume_filename": "local.docx",
        "resume_base64": "eA==",
    }
    script = Path(__file__).parents[1] / "extension" / "content.js"
    with api.sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            channel=os.environ.get("JOBPILOT_CHROME_CHANNEL") or None,
            headless=True,
            chromium_sandbox=True,
        )
        try:
            page = browser.new_page(offline=True)
            page.route(JOB["url"], lambda r: r.fulfill(body=HTML, content_type="text/html"))
            page.goto(JOB["url"])
            page.add_script_tag(content=script.read_text())
            assert "manually" in page.evaluate(
                "fillCompany", packet | {"url": "https://elsewhere.example"}
            )
            assert not page.input_value("#email")
            assert "Prepared" in page.evaluate("fillCompany", packet)
            assert page.input_value("#email") == PROFILE["email"]
            assert page.locator("#resume").evaluate("e=>e.files[0].text()") == "x"
            page.set_content(HTML + "<div id='captcha'>Verify you are human</div>")
            assert "Verification" in page.evaluate("fillCompany", packet)
            assert not page.input_value("#email")
        finally:
            browser.close()


@pytest.mark.skipif(os.environ.get("JOBPILOT_BROWSER_TESTS") != "1", reason="local browser fixture")
@pytest.mark.parametrize("code", [200, 307, 308])
def test_native_upload_never_replayed_on_redirect(code, tmp_path, monkeypatch, config):
    """A real local HTTP exchange including multipart file bytes and a redirect canary."""
    from threading import Thread

    from flask import Flask, redirect, request
    from werkzeug.serving import make_server

    app = Flask(__name__)
    posts = []

    @app.route("/jobs/<name>", methods=["GET", "POST"])
    def job_fixture(name):
        if request.method == "GET":
            return HTML
        posts.append((name, request.files["resume"].read()))
        if name == "apply" and code != 200:
            return redirect("/jobs/replay", code)
        return CONFIRM

    server = make_server("127.0.0.1", 0, app)
    root = f"http://127.0.0.1:{server.server_port}/jobs/"
    monkeypatch.setattr(forms, "_allowed_url", lambda url, site: url.startswith(root))
    config["forms"]["channel"] = os.environ.get("JOBPILOT_CHROME_CHANNEL") or None
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        resume = tmp_path / "fixture.docx"
        resume.write_bytes(b"fixture contents")
        result = forms.prepare(
            JOB | {"url": root + "apply"}, PROFILE, ANSWERS, resume, config, submit=True
        )
        assert posts == [("apply", b"fixture contents")], result
        assert result["status"] == ("submitted" if code == 200 else "uncertain")
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
