"""Exercise local multipart uploads, draft review, activation and artifacts via Flask."""

from io import BytesIO

import pytest
from bs4 import BeautifulSoup
from docx import Document
from fixtures import TEXT, posting
from reportlab.pdfgen.canvas import Canvas

from jobpilot import db
from jobpilot.dedupe import ingest
from jobpilot.engine import Engine
from jobpilot.web import create_app


@pytest.fixture
def workspace(tmp_path):
    engine = Engine(tmp_path)
    app = create_app(engine=engine)
    app.testing = True
    client = app.test_client()
    assert client.get("/profile").status_code == 200
    with client.session_transaction() as session:
        return engine, client, session["csrf"]


def file_bytes(ext):
    data = BytesIO()
    if ext == "docx":
        doc = Document()
        for line in TEXT.splitlines():
            doc.add_paragraph(line)
        doc.save(data)
    elif ext == "pdf":
        doc = Canvas(data)
        for number, line in enumerate(TEXT.splitlines()):
            doc.drawString(20, 760 - number * 18, line)
        doc.save()
    else:
        data.write(TEXT.encode())
    return data.getvalue()


def upload(client, csrf, raw, name="master.txt"):
    return client.post(
        "/profile/upload", data={"csrf": csrf, "resume": (BytesIO(raw), name)}, follow_redirects=True
    )


def review_fields(response):
    assert response.status_code == 200
    form = BeautifulSoup(response.data, "html.parser").select_one('form[action="/profile/review"]')
    assert form
    return {f["name"]: f.get("value", f.get_text()) for f in form.select("input,textarea")}


@pytest.mark.parametrize("ext", ["txt", "docx", "pdf"])
def test_upload_review_process_and_download(workspace, tmp_path, ext):
    engine, client, csrf = workspace
    raw = file_bytes(ext)
    with engine.opened() as conn:
        key = ingest(conn, posting())["id"]
    fields = review_fields(upload(client, csrf, raw, f"candidate.{ext}"))
    assert fields["name"] == "Aria Patel"
    assert fields["phone"] == "+1 202 555 0146"
    assert fields["email"] == "aria@example.com"
    assert fields["location"] == "Bengaluru, India"
    assert float(fields["years"]) == 5
    assert "Python" in fields["skills"]
    assert "Maple Systems" in fields["experience"]
    assert "Computer Science" in fields["education"]
    assert "example-aria" in fields["links"]
    assert not engine.step()  # Review is required before new work can start.
    with engine.opened() as conn:
        assert db.profile(conn) is None
        assert db.record(conn, key)["status"] == "queued"
        assert db.profile(conn, "draft")["data"]["name"] == "Aria Patel"

    fields["location"] = "Bengaluru"
    response = client.post("/profile/review", data=fields, follow_redirects=True)
    assert response.status_code == 200
    assert client.get("/master/" + fields["id"]).data == raw
    assert engine.step()
    with Engine(tmp_path).opened() as conn:
        saved = db.profile(conn)
        record = db.record(conn, key)
        assert saved["data"]["location"] == "Bengaluru"
        assert not db.profile(conn, "draft")
        assert record["status"] == "review"
        assert record["submit_started"] is None and record["applied_at"] is None
        assert record["profile_id"] == saved["id"] == int(fields["id"])
        assert (engine.folder / saved["original"]).stat().st_mode & 0o077 == 0
    tailored = client.get(f"/resume/{key}")
    assert tailored.status_code == 200
    doc = Document(BytesIO(tailored.data))
    assert any(line.text == "Aria Patel" for line in doc.paragraphs)


def test_future_upload_does_not_replace_confirmed_profile_until_approved(workspace):
    engine, client, csrf = workspace
    first = review_fields(upload(client, csrf, TEXT.encode()))
    client.post("/profile/review", data=first)
    replacement = TEXT.replace("Aria Patel", "Sam Rao").encode()
    pending = review_fields(upload(client, csrf, replacement))
    # Even a second browser tab with a valid CSRF cookie cannot activate a stale draft.
    client.post("/profile/review", data=first)
    invalid = upload(client, csrf, b"invalid", "bad.pdf")
    assert invalid.status_code == 200
    assert review_fields(invalid)["name"] == "Sam Rao"
    with engine.opened() as conn:
        assert db.profile(conn)["data"]["name"] == "Aria Patel"
        assert db.profile(conn, "draft")["id"] == int(pending["id"])
        assert conn.execute("SELECT count(*) FROM profiles").fetchone()[0] == 2
    client.post("/profile/review", data=pending | {"action": "discard"})
    with engine.opened() as conn:
        assert db.profile(conn)["data"]["name"] == "Aria Patel"
        assert db.profile(conn, "draft") is None


def test_bad_upload_cannot_escape_or_create_profile(workspace):
    engine, client, csrf = workspace
    assert upload(client, "invalid", TEXT.encode()).status_code == 403
    for name in ("cv.exe", "cv.docx", "cv.pdf", "cv.txt"):
        assert upload(client, csrf, b"\x00\x00", name).status_code == 200
    with engine.opened() as conn:
        assert conn.execute("SELECT count(*) FROM profiles").fetchone()[0] == 0
    raw = TEXT.encode() + b"\n<script>alert(1)</script>"
    result = upload(client, csrf, raw, "../../misplaced.txt")
    assert b"<script>alert(1)</script>" not in result.data
    with engine.opened() as conn:
        draft = db.profile(conn, "draft")
        assert draft["filename"] == "misplaced.txt"
        assert (engine.folder / draft["original"]).resolve().parent == engine.folder / "masters"
