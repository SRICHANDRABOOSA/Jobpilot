"""Exercise persisted safety boundaries with isolated integrations."""

import plistlib
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fixtures import TEXT, posting

from jobpilot import db
from jobpilot.cli import agent_plist, scheduler
from jobpilot.config import load_settings
from jobpilot.dedupe import ingest
from jobpilot.engine import Engine, activate, human_action, save_profile


@pytest.fixture
def live(tmp_path):
    settings = load_settings(tmp_path)
    settings.update(
        forms={
            "enabled": True,
            "auto_submit": True,
            "sites": [
                {
                    "company": "Trellis",
                    "origin": "https://jobs.example.com",
                    "path_prefix": "/trellis/",
                    "auto_submit": True,
                    "form": "form",
                    "resume": "#cv",
                    "fields": {"name": "#name"},
                    "submit_button": "#go",
                    "success": "#receipt",
                }
            ],
        },
    )
    engine = Engine(tmp_path, settings)
    with engine.opened() as conn:
        key = save_profile(conn, engine.folder, "resume.txt", TEXT.encode())
        activate(conn, key, {})
    return engine


def test_one_real_reservation_three_sources_two_workers_restart(live, mocker):
    job = posting()
    with live.opened() as conn:
        key = ingest(conn, job)["id"]
        for source in ("naukri", "linkedin"):
            assert (
                ingest(conn, job | {"url": f"https://{source}.com/123", "source": source})["id"] == key
            )

    def submit(job, profile, answers, resume_path, config, **kwargs):
        assert kwargs["submit"] and resume_path.is_file() and profile["name"] in TEXT
        with live.opened() as second:
            application = db.record(second, job["id"])
            assert application["submit_started"] and application["status"] == "submitting"
        return {"status": "submitted", "reason": "receipt"}

    form = mocker.patch("jobpilot.forms.prepare", side_effect=submit)
    ready = Barrier(2)

    def run(_):
        ready.wait(timeout=5)
        return live.step()

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(run, range(2))) == [False, True]
    restarted = Engine(live.root, live.config)
    with restarted.opened() as conn:
        assert ingest(conn, job)["status"] == "applied"
        assert db.record(conn, key)["applied_at"]
        with pytest.raises(ValueError):
            human_action(conn, key, "confirm")
    assert not restarted.step()
    form.assert_called_once()


def test_crash_after_reservation_is_never_retried(live, mocker):
    form = mocker.patch("jobpilot.forms.prepare")
    with live.opened() as conn:
        key = ingest(conn, posting())["id"]
        _, profile, claim, _ = live._claim(conn)
        assert live._reserve(conn, key, claim, profile["id"])
        assert not live._reserve(conn, key, claim, profile["id"])
        conn.execute("UPDATE applications SET locked_until='2000'")
    restarted = Engine(live.root, live.config)
    assert not restarted.step()
    with restarted.opened() as conn:
        assert db.record(conn, key)["status"] == "uncertain"
        with pytest.raises(ValueError):
            human_action(conn, key, "retry")
        human_action(conn, key, "confirm")
        assert db.record(conn, key)["status"] == "applied"
    form.assert_not_called()


def test_expired_worker_cannot_submit(live, mocker):
    form = mocker.patch("jobpilot.forms.prepare", return_value={"status": "review", "reason": "test"})
    with live.opened() as conn:
        key = ingest(conn, posting())["id"]
        _, profile, claim, _ = live._claim(conn)
        conn.execute("UPDATE applications SET locked_until='2000'")
        assert not live._reserve(conn, key, claim, profile["id"])
        assert live.step()
        assert not live._reserve(conn, key, claim, profile["id"])
        assert db.record(conn, key)["status"] == "review"
    form.assert_called_once()


def test_browser_exception_redacted_and_alerted(live, mocker):
    mocker.patch("jobpilot.forms.prepare", side_effect=RuntimeError("sensitive payload"))
    live.config["ntfy"]["enabled"] = True
    mocker.patch("jobpilot.engine.get_secret", side_effect=["private_alert_channel", None])
    alert = mocker.patch("jobpilot.engine.requests.post", return_value=mocker.Mock(status_code=200))
    with live.opened() as conn:
        key = ingest(conn, posting())["id"]
        live.drain()
        assert db.record(conn, key)["status"] == "uncertain"
        assert all("sensitive" not in row[0] for row in conn.execute("SELECT message FROM events"))
        alert.assert_called_once()
        assert "Aria" not in str(alert.call_args)


@pytest.mark.parametrize("status", ["blocked", "uncertain"])
def test_challenges_do_not_retry_after_profile_change(live, mocker, status):
    prepare = mocker.patch(
        "jobpilot.forms.prepare", return_value={"status": status, "reason": "check site"}
    )
    with live.opened() as conn:
        job = posting()
        key = ingest(conn, job)["id"]
        live.drain()
        draft = save_profile(conn, live.folder, "v2.txt", TEXT.encode())
        activate(conn, draft, {})
        assert ingest(conn, job)["duplicate"]
        assert not live.step()
        assert db.record(conn, key)["status"] == status
        assert conn.execute("SELECT count(*) FROM events WHERE kind='alert'").fetchone()[0] == 1
    prepare.assert_called_once()


@pytest.mark.parametrize("source", ["linkedin", "naukri", "manual"])
def test_manual_only_sources_never_enter_browser(live, mocker, source):
    prepare = mocker.patch("jobpilot.forms.prepare")
    with live.opened() as conn:
        key = ingest(conn, posting(source=source))["id"]
        live.drain()
        assert db.record(conn, key)["status"] == "review"
        assert db.record(conn, key)["resume"]
    prepare.assert_not_called()


@pytest.mark.parametrize("decision", ["merge", "distinct"])
def test_ambiguous_duplicate_cannot_auto_apply(live, mocker, decision):
    prepare = mocker.patch("jobpilot.forms.prepare")
    with live.opened() as conn:
        job = posting()
        first = ingest(conn, job)["id"]
        conn.execute("UPDATE applications SET status='applied'")
        other = job | {"external_id": "repost", "url": job["url"] + "b"}
        held = ingest(conn, other)
        assert held["status"] == "possible_duplicate"
        assert not live.step()
        human_action(conn, held["id"], decision)
        live.drain()
        assert ingest(conn, other)["id"] == (first if decision == "merge" else held["id"])
        assert db.record(conn, held["id"])["status"] == (
            "duplicate" if decision == "merge" else "review"
        )
    prepare.assert_not_called()


def test_fresh_workspace_is_empty_and_check_needs_no_credentials_or_network(tmp_path, mocker):
    disabled = [
        mocker.patch(name)
        for name in (
            "jobpilot.engine.get_secret",
            "jobpilot.forms.prepare",
            "requests.sessions.Session.request",
            "jobpilot.matching._ai_rank",
        )
    ]
    engine = Engine(tmp_path)
    assert engine.config["mode"] == "live"
    assert engine.config["companies"] == []
    assert not engine.config["forms"]["auto_submit"]
    for service in ("forms", "gmail", "openai", "notifications", "ntfy"):
        assert not engine.enabled(service)
    engine.check()
    restarted = Engine(tmp_path)
    with restarted.opened() as conn:
        assert db.profile(conn) is None and db.profile(conn, "draft") is None
        assert not db.answers(conn)
        for table in ("profiles", "jobs", "sightings", "applications", "accounts"):
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    for integration in disabled:
        integration.assert_not_called()


def test_unconfigured_company_match_needs_manual_review(tmp_path, mocker):
    prepare = mocker.patch("jobpilot.forms.prepare")
    engine = Engine(tmp_path)
    with engine.opened() as conn:
        key = ingest(conn, posting())["id"]
        assert not engine.step()
        draft = save_profile(conn, engine.folder, "master.txt", TEXT.encode())
        assert not engine.step()
        activate(conn, draft, {})
        assert engine.step()
        record = db.record(conn, key)
        assert record["status"] == "review"
        assert record["resume"] and (engine.folder / record["resume"]).is_file()
        assert record["submit_started"] is None and record["applied_at"] is None
        assert not engine.step()
    prepare.assert_not_called()


def test_scheduled_intervals_and_restart_policy(live):
    live.config["gmail"]["enabled"] = True
    runner = scheduler(live)
    assert runner.get_job("feeds").trigger.interval.total_seconds() == 600
    assert runner.get_job("mail").trigger.interval.total_seconds() == 60
    assert runner.get_job("queue").trigger.interval.total_seconds() == 2
    plist = plistlib.loads(agent_plist(live.root))
    assert plist["KeepAlive"] and plist["RunAtLoad"]
    assert plist["ProgramArguments"] == [sys.executable, "-m", "jobpilot", "serve"]
    assert plist["WorkingDirectory"] == str(live.root)


def test_pause_persists_and_feed_failure_alerts(live, mocker):
    jobs = mocker.patch(
        "jobpilot.sources.collect",
        return_value=[
            {"source": "test board", "error": "Verification required. Open the site manually."},
            posting(missing_skill=True),
        ],
    )
    with live.opened() as conn:
        db.put(conn, "paused", "1")
        e = Engine(live.root, live.config)
        e.check()
        jobs.assert_not_called()
        db.put(conn, "paused", "0")
        e.check()
        assert db.record(conn, 1)["status"] == "skipped"
        assert conn.execute("SELECT message FROM events WHERE kind='alert'").fetchone()


def test_conflict_with_previous_skip_survives_rematch(live, mocker):
    prepare = mocker.patch("jobpilot.forms.prepare")
    with live.opened() as conn:
        first = posting() | {"external_id": "1"}
        original = ingest(conn, first)["id"]
        conn.execute("UPDATE applications SET status='applied',applied_at='2026-01-01'")
        second = first | {"url": first["url"] + "-2", "external_id": "2", "title": "Unrelated Career"}
        blocked = ingest(conn, second)["id"]
        conn.execute("UPDATE applications SET status='skipped' WHERE job_id=?", (blocked,))
        assert ingest(conn, first | {"external_id": "2"})["id"] == original
        draft = save_profile(conn, live.folder, "v2.txt", TEXT.encode())
        activate(conn, draft, {})
        assert not live.step()
        assert db.record(conn, blocked)["status"] == "possible_duplicate"
    prepare.assert_not_called()


def test_salary_preference_prevents_unpriced_submit(live, mocker):
    live.config["min_salary"] = 100000
    prepare = mocker.patch("jobpilot.forms.prepare")
    with live.opened() as conn:
        key = ingest(conn, posting())["id"]
        live.drain()
        result = db.record(conn, key)
        assert result["status"] == "review" and "salary" in result["reason"]
    prepare.assert_not_called()
