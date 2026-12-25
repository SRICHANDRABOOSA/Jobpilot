"""Application details display the exact saved résumé, including its tailored emphasis."""

import pytest
from bs4 import BeautifulSoup
from docx import Document
from fixtures import TEXT, posting

from jobpilot import db
from jobpilot.dedupe import ingest
from jobpilot.engine import Engine, activate, human_action, save_profile
from jobpilot.web import create_app


@pytest.fixture
def workspace(tmp_path):
    engine = Engine(tmp_path)
    app = create_app(engine=engine)
    app.testing = True
    with engine.opened() as conn:
        draft = save_profile(conn, engine.folder, "master.txt", TEXT.encode())
        activate(conn, draft, {})
        key = ingest(conn, posting(source="linkedin"))["id"]
        skipped = ingest(conn, posting(missing_skill=True))["id"]
        engine.drain()
        job = db.record(conn, key)
        assert job["status"] == "review"
        assert db.record(conn, skipped)["status"] == "skipped"
    return app.test_client(), key, engine.folder / job["resume"], skipped


def details(client, key):
    response = client.get(f"/jobs/{key}")
    assert response.status_code == 200
    return BeautifulSoup(response.get_data(as_text=True), "html.parser")


def test_preview_matches_saved_docx_including_highlights_and_download(workspace):
    client, key, path, _ = workspace
    # This line distinguishes the saved artifact from a freshly generated copy or the master.
    doc = Document(path)
    doc.add_paragraph("Prepared for the services team.")
    doc.save(path)
    page = details(client, key)
    preview = page.select_one("[data-resume-preview]")
    assert preview is not None
    assert not page.select("[data-resume-preview]:is([hidden], details:not([open]))")
    assert not page.select(
        ":is([hidden], details:not([open]), dialog:not([open])) [data-resume-preview]"
    )
    content = " ".join(preview.get_text().split())
    for paragraph in doc.paragraphs:
        assert " ".join(paragraph.text.split()) in content
    assert "Python" in [tag.get_text(strip=True) for tag in preview.select("strong, b")]
    link = page.select_one(f'a[href="/resume/{key}"]')
    assert link
    with client.get(link["href"]) as download:
        assert download.headers["Content-Disposition"].startswith("attachment")
        assert download.data == path.read_bytes()


def test_resume_markup_remains_inert_text(workspace):
    client, key, path, _ = workspace
    text = '<script>alert("example")</script> & <img src=x onerror=alert(1)>'
    doc = Document(path)
    doc.add_paragraph(text)
    doc.save(path)
    preview = details(client, key).select_one("[data-resume-preview]")
    assert preview is not None
    assert text in preview.get_text()
    assert not preview.select("script, [onerror]")


def test_completed_application_keeps_its_original_resume_after_profile_change(workspace):
    client, key, _, _ = workspace
    engine = client.application.extensions["jobpilot"]
    with engine.opened() as conn:
        human_action(conn, key, "confirm")
        changed = TEXT.replace("Maple Systems", "Aspen Systems")
        draft = save_profile(conn, engine.folder, "new.txt", changed.encode())
        activate(conn, draft, {})
    preview = details(client, key).select_one("[data-resume-preview]")
    assert preview is not None
    assert "Maple Systems" in preview.get_text()
    assert "Aspen Systems" not in preview.get_text()


def test_no_preview_or_download_when_no_resume_was_prepared(workspace):
    client, _, _, skipped = workspace
    page = details(client, skipped)
    assert not page.select("[data-resume-preview]")
    assert not page.select(f'a[href="/resume/{skipped}"]')


@pytest.mark.parametrize("missing", [True, False], ids=["missing", "malformed"])
def test_unreadable_resume_keeps_review_actions_available(workspace, missing):
    client, key, path, _ = workspace
    if missing:
        path.unlink()
    else:
        path.write_bytes(b"truncated file")
    page = details(client, key)
    assert page.select_one(f'form[action="/jobs/{key}/skip"]')
    assert not page.select("[data-resume-preview]")
