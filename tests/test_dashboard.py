import base64

import pytest
import yaml
from fixtures import TEXT, posting

from jobpilot import db
from jobpilot.config import load_settings
from jobpilot.dedupe import ingest
from jobpilot.engine import Engine, activate, save_profile
from jobpilot.web import create_app


@pytest.fixture
def client(tmp_path):
    engine = Engine(tmp_path)
    app = create_app(engine=engine)
    app.testing = True
    client = app.test_client()
    client.get("/")
    with client.session_transaction() as session:
        return engine, client, session["csrf"]


def test_first_open_has_no_user_or_application_history(client):
    engine, http, _ = client
    page = http.get("/").data
    assert b"<h1>Dashboard</h1>" in page and b"Live mode" in page
    assert b"Aria Patel" not in page and b"Trellis" not in page
    assert len(http.get("/applications.csv").data.splitlines()) == 1
    with engine.opened() as conn:
        assert db.profile(conn) is None and not db.answers(conn)
        assert conn.execute("SELECT count(*) FROM records").fetchone()[0] == 0


def test_controls_settings_and_export(client):
    engine, http, csrf = client
    for route in (
        "/",
        "/?days=14",
        "/applications",
        "/taps",
        "/duplicates",
        "/events",
        "/settings",
        "/profile",
    ):
        assert http.get(route).status_code == 200
    assert http.post("/toggle", data={"csrf": csrf}).status_code == 302
    assert http.get("/api/status").json["paused"]
    http.post("/toggle", data={"csrf": csrf})
    assert not http.get("/api/status").json["paused"]
    http.post("/check", data={"csrf": csrf})
    assert engine.signal.is_set()
    http.post(
        "/settings",
        data={
            "csrf": csrf,
            "roles": "Backend, Python",
            "min_years": "2",
            "current_salary": "25",
            "other": "availability = tomorrow",
        },
    )
    assert load_settings(engine.root)["roles"] == ["Backend", "Python"]
    with engine.opened() as conn:
        assert db.answers(conn) == {"current_salary": "25", "availability": "tomorrow"}
    entry = {
        "title": "=formula",
        "company": "Test",
        "location": "Remote",
        "url": "https://example.org/job",
        "csrf": csrf,
    }
    for _ in range(2):
        assert http.post("/jobs", data=entry, follow_redirects=True).status_code == 200
    assert b"Canonical URL" in http.get("/duplicates").data
    assert b"formula" not in http.get("/applications?status=skipped").data
    csv = http.get("/applications.csv")
    assert b"'=formula" in csv.data and len(csv.data.splitlines()) == 2


def test_local_and_csrf_guards(client):
    _, http, csrf = client
    assert http.get("/", headers={"Host": "unknown.example.org"}).status_code == 400
    assert http.get("/", environ_overrides={"REMOTE_ADDR": "192.0.2.1"}).status_code == 403
    assert http.post("/toggle").status_code == 403
    assert (
        http.post("/toggle", data={"csrf": csrf}, headers={"Origin": "https://example.org"}).status_code
        == 403
    )
    assert http.get("/").headers["X-Frame-Options"] == "DENY"
    assert http.post("/api/extension/jobs", json={}).status_code == 401


def test_alert_enrichment_is_one_record_and_stays_manual(client):
    engine, http, csrf = client
    with engine.opened() as conn:
        profile = save_profile(conn, engine.folder, "example.txt", TEXT.encode())
        activate(conn, profile, {})
        job = posting(source="linkedin") | {
            "description": "",
            "required_skills": [],
            "min_years": None,
        }
        key = ingest(conn, job)["id"]
        engine.drain()
        assert db.record(conn, key)["status"] == "review"
        http.post(
            f"/jobs/{key}/description",
            data={"csrf": csrf, "description": "Requires SQL. 3 years experience."},
        )
        assert db.record(conn, key)["status"] == "queued"
        engine.drain()
        assert db.record(conn, key)["resume"]
        assert http.get(f"/resume/{key}").data[:2] == b"PK"
        detail = http.get(f"/jobs/{key}").data
        assert b"I already submitted" in detail
        assert not db.record(conn, key)["applied_at"]
        http.post(f"/jobs/{key}/confirm", data={"csrf": csrf})
        http.post(f"/jobs/{key}/skip", data={"csrf": csrf})
        assert ingest(conn, job)["status"] == "applied"
        record = db.record(conn, key)
        assert record["applied_at"] and record["submit_started"] is None


def test_extension_cannot_request_submission_or_unmapped_answers(tmp_path, mocker):
    settings = load_settings(tmp_path)
    settings["forms"] = {
        "enabled": True,
        "auto_submit": True,
        "sites": [
            {
                "company": "Trellis",
                "origin": "https://jobs.example.com",
                "path_prefix": "/trellis/",
                "auto_submit": True,
                "fields": {"name": "#fullname"},
                "form": "#f",
                "resume": "#resume",
            }
        ],
    }
    (tmp_path / "settings.yml").write_text(yaml.safe_dump(settings))
    engine = Engine(tmp_path)
    with engine.opened() as conn:
        draft = save_profile(conn, engine.folder, "resume.txt", TEXT.encode())
        activate(conn, draft, {})
    http = create_app(engine=engine).test_client()
    token = "secret" * 7
    headers = {"Authorization": "Bearer " + token}
    mocker.patch("jobpilot.web.get_secret", return_value=token)
    browser = mocker.patch("jobpilot.forms.prepare")
    path = "/api/extension/jobs"
    assert (
        http.post(path, headers={"Authorization": "Bearer " + "x" * 41}, json=posting()).status_code
        == 401
    )
    job = http.post(path, headers=headers, json=posting()).json
    packet = path + f"/{job['id']}/packet"
    assert http.get(packet, headers=headers).status_code == 403
    engine.drain()
    browser.assert_not_called()
    payload = http.get(packet, headers=headers).json
    assert payload["fields"] == {"#fullname": "Aria Patel"}
    assert base64.b64decode(payload["resume_base64"]).startswith(b"PK")
    with engine.opened() as conn:
        save_profile(conn, engine.folder, "pending.txt", TEXT.encode())
    assert http.get(packet, headers=headers).status_code == 403


def test_manage_live_company_feeds_without_exposing_application_data(client, mocker):
    engine, http, csrf = client
    network = mocker.patch("jobpilot.sources.feeds._read")
    entry = {"csrf": csrf, "company": "Test employer", "source": "greenhouse", "board": "test-employer"}
    for _ in range(2):
        assert http.post("/settings/companies", data=entry).status_code == 302
    persisted = load_settings(engine.root)
    assert persisted["mode"] == "live"
    assert persisted["companies"] == [
        {"company": "Test employer", "source": "greenhouse", "board": "test-employer"}
    ]
    assert b"Test employer" in http.get("/settings").data
    assert not engine.enabled("forms")
    http.post(
        "/settings/companies", data=entry | {"source": "company", "board": "https://linkedin.com/jobs"}
    )
    assert len(engine.config["companies"]) == 1
    http.post("/settings/companies", data=entry | {"action": "remove", "index": "0"})
    assert not load_settings(engine.root)["companies"]
    network.assert_not_called()


def test_requisition_and_verb_are_not_software_requirements():
    from jobpilot.matching import scan_skills

    assert scan_skills("AI Engineer (R-19889). A place to develop, excel, and grow.") == []
    assert scan_skills("Required skills: R, Excel") == ["R", "Excel"]
