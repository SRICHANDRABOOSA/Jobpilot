"""Durable job identity and duplicate triage with real, isolated SQLite databases."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from jobpilot import db
from jobpilot.dedupe import canonical, ingest


def posting(**changes):
    return {
        "source": "greenhouse",
        "url": "https://jobs.example.org/roles/101",
        "external_id": "GH101",
        "title": "Senior Software Engineer II",
        "company": "North Star Inc.",
        "location": "Bengaluru",
    } | changes


@pytest.fixture
def conn(tmp_path):
    db.init(tmp_path)
    with db.opened(tmp_path) as opened:
        yield opened


def test_three_sources_one_application_and_full_audit(conn):
    records = [
        posting(),
        posting(
            source="linkedin",
            url="https://www.linkedin.com/jobs/view/22/?trk=alert",
            external_id="22",
            title="Sr. SWE 2",
            company="NORTH STAR Private Limited",
            location="Bangalore, Karnataka, India",
        ),
        posting(
            source="naukri",
            url="https://www.naukri.com/job-listings-swe-408",
            external_id="408",
            company="North Star",
            title="Senior Software Eng II",
            location="Bengaluru (Hybrid)",
        ),
    ]
    observations = [ingest(conn, item) for item in records]
    assert [r["duplicate"] for r in observations] == [False, True, True]
    assert len({r["id"] for r in observations}) == 1
    assert conn.execute("SELECT count(*) FROM applications WHERE status='queued'").fetchone()[0] == 1
    assert conn.execute("SELECT count(*) FROM identities").fetchone()[0] == 6
    assert dict(conn.execute("SELECT source, duplicate FROM sightings")) == {
        "greenhouse": 0,
        "linkedin": 1,
        "naukri": 1,
    }


def test_existing_application_and_aliases_survive_restart(tmp_path):
    db.init(tmp_path)
    with db.opened(tmp_path) as conn:
        key = ingest(conn, posting(), when="2025-01-01")["id"]
        conn.execute("UPDATE applications SET status='applied', applied_at='2025-01-02'")
    with db.opened(tmp_path) as conn:
        moved = posting(
            url="https://jobs.example.org/updated/102?utm_source=newsletter",
            external_id="gh101",
            location="Remote",
            title="Platform Developer",
        )
        assert ingest(conn, moved, when="2025-02-01") == {
            "duplicate": True,
            "id": key,
            "status": "applied",
        }
    with db.opened(tmp_path) as conn:
        # A later source only knows the new alias URL and has lost the requisition ID.
        alias = posting(
            url="https://www.jobs.example.org:443//updated/102/?ref=search#top",
            external_id="",
            source="manual",
            title="Backend Developer",
            company="Recruiting Agency",
        )
        assert ingest(conn, alias, when="2025-01-20")["id"] == key
        record = db.record(conn, key)
        assert record["found"] == "2025-01-01"
        assert record["last_seen"] == "2025-02-01"
        assert record["applied_at"] == "2025-01-02"
        assert record["status"] == "applied"
        assert conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 1


@pytest.mark.parametrize(
    "href",
    [
        "https://www.linkedin.com/jobs/view/123/",
        "https://in.linkedin.com/jobs/view/sr-engineer-at-example-123?refId=mail",
        "https://www.linkedin.com/jobs/search/?currentJobId=123&trackingId=mail",
        "https://www.linkedin.com/comm/jobs/view/123/?trk=alert",
    ],
)
def test_linkedin_job_id_canonicalization(href):
    assert canonical(href) == "https://linkedin.com/jobs/view/123"


def test_stable_query_identity_keeps_semantic_data():
    left = canonical("https://www.EXAMPLE.org:443/jobs/?z=b%20c&gh_jid=3&gh_src=a&utm_campaign=c#top")
    assert left == canonical("https://example.org/jobs?gh_jid=3&z=b+c")
    assert left != canonical("https://example.org/jobs?gh_jid=4&z=b+c")
    assert canonical("https://example.org/#/jobs/7") != canonical("https://example.org/#/jobs/8")


@pytest.mark.parametrize("source", ["linkedin", "naukri"])
def test_social_domain_overrides_source_and_id_is_global(conn, source):
    first = posting(url=f"https://www.{source}.com/first", external_id="123")
    key = ingest(conn, first)["id"]
    assert db.record(conn, key)["source"] == source
    later = posting(url=f"https://in.{source}.com/second", company="Another Company", external_id="123")
    assert ingest(conn, later) == {"duplicate": True, "id": key, "status": "queued"}


@pytest.mark.parametrize(
    "other",
    [
        posting(company="Distinct Company", url="https://jobs.example.org/elsewhere/101"),
        posting(location="Paris", url="https://jobs.example.org/roles/102", external_id="GH102"),
        posting(title="Finance Director", url="https://jobs.example.org/roles/103", external_id="GH103"),
    ],
)
def test_distinct_jobs_remain_separate(conn, other):
    key = ingest(conn, posting())["id"]
    candidate = ingest(conn, other)
    assert candidate["id"] != key
    assert candidate["status"] == "queued"
    assert db.record(conn, candidate["id"])["possible_match"] is None


def test_aliases_apply_to_normalized_employer_names(conn):
    aliases = {"NS Ltd": "North Star LLC"}
    original = ingest(conn, posting(), aliases)
    alternate = posting(
        company="NS Private Limited",
        source="lever",
        url="https://jobs.lever.co/ns/8",
        external_id="8",
    )
    assert ingest(conn, alternate, aliases)["id"] == original["id"]


@pytest.mark.parametrize(
    "changes",
    [
        {"title": "Senior Software Engineers II"},
        {"title": "Software Engineer Senior II"},
        {"location": ""},
        {},  # identical title + location but conflicting requisition IDs
    ],
)
def test_ambiguous_repost_is_held_and_remains_held_on_repeat(conn, changes):
    original = ingest(conn, posting())
    incoming = posting(url="https://jobs.example.org/roles/102", external_id="GH102", **changes)
    review = ingest(conn, incoming)
    assert review["id"] != original["id"]
    assert review["status"] == "possible_duplicate"
    assert db.record(conn, review["id"])["possible_match"] == original["id"]
    assert ingest(conn, incoming) == review | {"duplicate": True}
    assert conn.execute("SELECT count(*) FROM applications WHERE status='queued'").fetchone()[0] == 1


def test_long_description_and_employer_typo_trigger_review(conn):
    description = "Design new product services for customers using Python and SQL. " * 4
    first = ingest(conn, posting(description=description))
    second = ingest(
        conn,
        posting(
            description=description.upper(),
            company="North Starr",
            location="Mumbai",
            external_id="GH102",
            url="https://jobs.example.org/roles/102",
        ),
    )
    assert second["status"] == "possible_duplicate"
    assert db.record(conn, second["id"])["possible_match"] == first["id"]


def test_fuzzy_description_can_raise_an_ambiguous_title_to_review(conn):
    description = "Design new product services for customers using Python and SQL. " * 4
    original = ingest(conn, posting(description=description))
    changed = ingest(
        conn,
        posting(
            title="Staff Software Engineer II",
            description=description.replace("customers", "clients", 1),
            external_id="GH102",
            url="https://jobs.example.org/roles/102",
        ),
    )
    assert changed["status"] == "possible_duplicate"
    assert db.record(conn, changed["id"])["possible_match"] == original["id"]


def test_ambiguous_id_and_url_do_not_reassign_existing_identities(conn):
    one = posting()
    two = posting(title="Product Manager", url="https://jobs.example.org/roles/102", external_id="GH102")
    ingest(conn, one)
    ingest(conn, two)
    identities = dict(conn.execute("SELECT key, job_id FROM identities"))
    conflict = ingest(conn, one | {"external_id": two["external_id"]})
    assert conflict["duplicate"]
    assert dict(conn.execute("SELECT key, job_id FROM identities")) == identities
    assert conn.execute("SELECT count(*) FROM applications").fetchone()[0] == 2
    assert conn.execute("SELECT count(*) FROM events WHERE kind='conflict'").fetchone()[0] == 1


def test_concurrent_writers_cannot_create_a_second_queue_entry(tmp_path):
    db.init(tmp_path)
    workers = 8
    ready = Barrier(workers)

    def submit(index):
        with db.opened(tmp_path) as conn:
            ready.wait(timeout=10)
            candidate = posting(url=f"https://jobs.example.org/roles/101?utm_source={index}")
            return ingest(conn, candidate)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(submit, range(workers)))
    assert len({r["id"] for r in results}) == 1
    assert sum(r["duplicate"] for r in results) == workers - 1
    with db.opened(tmp_path) as conn:
        assert conn.execute("SELECT count(*) FROM applications").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM sightings").fetchone()[0] == workers
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_late_failure_rolls_back_identities_queue_and_events(conn):
    conn.execute("""
        CREATE TRIGGER fail_audit BEFORE INSERT ON sightings
        BEGIN SELECT RAISE(ABORT, 'simulated write failure'); END
    """)
    with pytest.raises(sqlite3.IntegrityError, match="simulated write failure"):
        ingest(conn, posting())
    assert conn.execute("SELECT count(*) FROM identities").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM applications").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM events").fetchone()[0] == 0
    conn.execute("DROP TRIGGER fail_audit")
    assert not ingest(conn, posting())["duplicate"]


@pytest.mark.parametrize(
    "url", ["http://example.org/jobs", "javascript:alert(1)", "https://x:y@example.org"]
)
def test_bad_input_leaves_no_partial_records(conn, url):
    with pytest.raises(ValueError):
        ingest(conn, posting(url=url))
    assert conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM identities").fetchone()[0] == 0


def test_cross_board_alias_preserves_distinct_requisition(conn):
    first = ingest(
        conn, posting(source="linkedin", external_id="5", url="https://linkedin.com/jobs/view/5")
    )
    assert ingest(conn, posting())["id"] == first["id"]
    held = ingest(conn, posting(external_id="gh222", url="https://jobs.example.org/new"))
    assert held["status"] == "possible_duplicate"
    assert held["id"] != first["id"]


def test_linked_alias_conflict_holds_other_record(conn):
    first = ingest(conn, posting())
    second = ingest(
        conn, posting(title="Account Manager", external_id="42", url="https://jobs.example.org/42")
    )
    result = ingest(conn, posting(external_id="42"))
    assert result["duplicate"]
    assert db.record(conn, second["id"])["possible_match"] == first["id"]
    assert db.record(conn, second["id"])["status"] == "possible_duplicate"


def test_fuzzy_then_exact_is_not_an_identity_conflict(conn):
    ingest(conn, posting(title="Senior Software Engineer III"))
    job = posting(external_id="GH123", url="https://jobs.example.org/b")
    key = ingest(conn, job)["id"]
    assert ingest(conn, job | {"url": "https://another.example.org/b", "source": "lever"})["id"] == key
    assert conn.execute("SELECT count(*) FROM events WHERE kind='conflict'").fetchone()[0] == 0


def test_terminal_dot_and_malformed_host(conn):
    with pytest.raises(ValueError):
        ingest(conn, posting(url="https://www./"))
    job = ingest(conn, posting(url="https://www.linkedin.com./jobs/view/123"))
    assert db.record(conn, job["id"])["source"] == "linkedin"
