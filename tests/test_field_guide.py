"""Local, fictional application answers shared across the field guide's views."""

import json

import pytest
from bs4 import BeautifulSoup
from fixtures import TEXT, posting

from jobpilot import db, field_guide
from jobpilot.config import load_settings
from jobpilot.dedupe import ingest
from jobpilot.engine import Engine, activate, save_profile
from jobpilot.web import create_app


@pytest.fixture
def client(tmp_path, mocker):
    network = mocker.patch("requests.sessions.Session.request")
    browser = mocker.patch("jobpilot.forms.prepare")
    engine = Engine(tmp_path)
    with engine.opened() as conn:
        key = save_profile(conn, engine.folder, "resume.txt", TEXT.encode())
        activate(conn, key, {})
        conn.execute("INSERT INTO answers VALUES (?,?)", ("notice_period", "30 days"))
        profile = db.profile(conn)
    settings = load_settings(tmp_path)
    app = create_app(engine=engine)
    app.testing = True
    http = app.test_client()
    http.get("/")
    with http.session_transaction() as session:
        csrf = session["csrf"]
    yield engine, http, csrf
    network.assert_not_called()
    browser.assert_not_called()
    assert load_settings(tmp_path) == settings
    with engine.opened() as conn:
        assert db.profile(conn) == profile
        assert db.answers(conn)["notice_period"] == "30 days"
        assert conn.execute("SELECT count(*) FROM records").fetchone()[0] == 0


def page(http, form="general"):
    path = "/field-guide" if form == "general" else f"/field-guide?form={form}"
    response = http.get(path)
    assert response.status_code == 200 and response.cache_control.no_store
    guide = BeautifulSoup(response.data, "html.parser")
    assert guide.select_one('input[name="form"]')["value"] == form
    assert guide.select_one('input[name="field_revision"]')["value"]
    return guide


def save(http, csrf, guide, **changes):
    return http.post(
        "/field-guide",
        data={
            "csrf": csrf,
            "form": guide.select_one('input[name="form"]')["value"],
            "field_revision": guide.select_one('input[name="field_revision"]')["value"],
            **changes,
        },
    )


def value(guide, key):
    return guide.select_one(f'[data-key="{key}"] [data-guide-value]').get_text(strip=True)


def test_answers_follow_matching_questions_across_forms(client):
    engine, http, csrf = client
    changes = {
        "current_company": "Maple & Co",
        "designation": "Software Engineer",
        "minimum_join_days": "15",
        "reason_for_change": "Seeking more responsibility in production engineering.",
        "linkedin_url": "https://www.linkedin.com/in/aria-example",
        "github_url": "https://github.com/aria-example",
        "bachelor_institute": "Example School of Engineering",
    }
    response = save(http, csrf, page(http), **changes)
    assert response.status_code in (302, 303)
    with engine.opened() as conn:
        assert db.answers(conn) == {"notice_period": "30 days"}
        answers = field_guide.prepared_answers(conn, db.profile(conn))
        assert answers["minimum_join_days"] == "15"
        assert answers["notice_days"] == "30"
        assert "reason_for_change" not in answers
    general = page(http)
    for key, expected in changes.items():
        assert value(general, key) == expected
    turgon = page(http, "turgon")
    for key in ("current_company", "linkedin_url", "github_url"):
        assert value(turgon, key) == changes[key]
    birlasoft = page(http, "birlasoft")
    for key in ("current_company", "designation", "reason_for_change", "bachelor_institute"):
        assert value(birlasoft, key) == changes[key]
    assert value(birlasoft, "employer_1") == changes["current_company"]
    assert value(birlasoft, "notice_days") == "30"
    assert value(birlasoft, "minimum_join_days") == "15"
    assert birlasoft.get_text().count(changes["bachelor_institute"]) == 1


def test_employer_edits_only_change_the_selected_fields(client):
    _, http, csrf = client
    save(http, csrf, page(http), current_company="Maple Systems", designation="Engineer")
    turgon = page(http, "turgon")
    assert save(http, csrf, turgon, designation="Hidden edit").status_code == 400
    assert save(http, csrf, turgon, current_company="Maple & Co").status_code in (302, 303)
    birlasoft = page(http, "birlasoft")
    assert value(birlasoft, "current_company") == "Maple & Co"
    assert value(birlasoft, "designation") == "Engineer"


def test_sensitive_identity_and_declarations_stay_manual(client):
    engine, http, csrf = client
    guide = page(http, "birlasoft")
    for key in ("birth_date", "identity", "declarations", "postgraduate"):
        row = guide.select_one(f'[data-key="{key}"]')
        assert row.has_attr("data-review")
        assert row.select_one("small").get_text(strip=True)
        assert not row.select("textarea, [data-guide-value], [data-guide-copy]")
    response = save(http, csrf, guide, identity="private test value", declarations="yes")
    assert response.status_code == 400
    with engine.opened() as conn:
        assert "private test value" not in db.state(conn, field_guide.STORE, "")


def test_stale_and_invalid_updates_preserve_saved_fields(client):
    engine, http, csrf = client
    original = page(http)
    reason = "a" * 100
    assert save(http, csrf, original, reason_for_change=reason).status_code in (302, 303)
    current = page(http)
    assert value(current, "reason_for_change") == reason
    with engine.opened() as conn:
        saved = db.state(conn, field_guide.STORE)
        save(http, csrf, original, reason_for_change="A stale edit")
        assert db.state(conn, field_guide.STORE) == saved
        for invalid in (
            {"reason_for_change": reason + "b"},
            {"linkedin_url": "https://linkedin.com.example.org/in/test"},
            {"minimum_join_days": "-1"},
        ):
            save(http, csrf, current, current_company="Partial update", **invalid)
            assert db.state(conn, field_guide.STORE) == saved
        assert save(http, "", current, reason_for_change="Missing CSRF").status_code == 403
        assert db.state(conn, field_guide.STORE) == saved


def test_application_guide_profile_updates_and_national_phone(tmp_path):
    engine = Engine(tmp_path)
    with engine.opened() as conn:
        key = save_profile(conn, engine.folder, "one.txt", TEXT.encode())
        activate(conn, key, {})
        first = db.profile(conn)
        with db.transaction(conn):
            field_guide.save(
                conn,
                first,
                {"country": "India", "permanent_city": "Kolkata", "preferred_location": "Pune"},
                field_guide.revision(conn, first),
            )
        rev = field_guide.revision(conn, first)
        key = save_profile(conn, engine.folder, "two.txt", TEXT.encode())
        activate(
            conn,
            key,
            {
                "email": "Aria@Example.com",
                "phone": "+91 00000 00000",
                "location": "Chennai, Tamil Nadu, India",
                "years": 3.25,
            },
        )
        current = db.profile(conn)
        assert rev != field_guide.revision(conn, current)
        answers = field_guide.prepared_answers(conn, current)
        assert answers["permanent_city"] == "Kolkata"
        assert answers["preferred_location"] == "Pune"
        assert answers["current_city"] == "Chennai"
        assert answers["total_years"] == "3" and answers["additional_months"] == "3"
        assert answers["phone_local"] == "0000000000"
        turgon = field_guide.groups(conn, current, "turgon")
        rows = {row["key"]: row["value"] for group in turgon for row in group["rows"]}
        assert rows["phone"] == "+910000000000"
        assert rows["location"] == "Chennai, Tamil Nadu, India"
        key = save_profile(conn, engine.folder, "three.txt", TEXT.encode())
        activate(conn, key, {"email": "different@example.com"})
        assert "permanent_city" not in field_guide.prepared_answers(conn, db.profile(conn))


def test_worker_prepares_only_reusable_answers_and_preserves_prior_result(tmp_path):
    engine = Engine(tmp_path)
    with engine.opened() as conn:
        key = save_profile(conn, engine.folder, "test.txt", TEXT.encode())
        activate(conn, key, {})
        p = db.profile(conn)
        with db.transaction(conn):
            conn.executemany(
                "INSERT INTO answers VALUES (?, ?)",
                [("identity", "Not for export"), ("notice_period", "30 days"), ("notice_days", "99")],
            )
            field_guide.save(
                conn,
                p,
                {
                    "current_company": "Example Co",
                    "minimum_join_days": "15",
                    "reason_for_change": "A new challenge",
                    "relevant_years": "2",
                },
                field_guide.revision(conn, p),
            )
        job_id = ingest(conn, posting() | {"company": "Turgon AI"})["id"]
        assert engine.step()
        first = db.record(conn, job_id)
        assert first["status"] == "review" and first["resume"]
        prepared = json.loads(first["answers"])
        assert prepared["current_company"] == "Example Co"
        assert prepared["minimum_join_days"] == "15" and prepared["notice_days"] == "30"
        assert not prepared.keys() & (field_guide.CHECK_FIRST | field_guide.MANUAL_KEYS)
        with db.transaction(conn):
            field_guide.save(conn, p, {"current_company": "New Co"}, field_guide.revision(conn, p))
        assert db.record(conn, job_id) == first
        skipped_id = ingest(conn, posting(missing_skill=True))["id"]
        assert engine.step()
        skipped = db.record(conn, skipped_id)
        assert skipped["status"] == "skipped" and not json.loads(skipped["answers"])
    app = create_app(engine=engine).test_client()
    html = BeautifulSoup(app.get(f"/jobs/{job_id}").data, "html.parser")
    assert html.select_one('a[href="/field-guide?form=turgon"]')
    assert "Example Co" in html.select_one("#answers").get_text()
    assert value(page(app, "turgon"), "current_company") == "New Co"
