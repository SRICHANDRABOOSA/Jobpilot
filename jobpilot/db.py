"""SQLite is the durable queue, decision log and private local record."""

import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS state(
    key TEXT PRIMARY KEY, value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS profiles(
    id INTEGER PRIMARY KEY, filename TEXT NOT NULL, original TEXT NOT NULL,
    digest TEXT NOT NULL, data TEXT NOT NULL, created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs(
    id INTEGER PRIMARY KEY, source TEXT NOT NULL, url TEXT NOT NULL, external_id TEXT NOT NULL,
    title TEXT NOT NULL, company TEXT NOT NULL, location TEXT NOT NULL, description TEXT NOT NULL,
    required_skills TEXT NOT NULL, min_years REAL, max_years REAL, salary REAL,
    company_key TEXT NOT NULL, title_key TEXT NOT NULL, location_key TEXT NOT NULL,
    description_key TEXT NOT NULL, namespace TEXT NOT NULL,
    found TEXT NOT NULL, last_seen TEXT NOT NULL, possible_match INTEGER REFERENCES jobs
);
CREATE INDEX IF NOT EXISTS same_employer ON jobs(company_key);
CREATE INDEX IF NOT EXISTS same_content ON jobs(description_key);
CREATE INDEX IF NOT EXISTS job_time ON jobs(found);
CREATE TABLE IF NOT EXISTS identities(
    key TEXT PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES jobs
);
CREATE INDEX IF NOT EXISTS aliases_by_job ON identities(job_id);
CREATE TABLE IF NOT EXISTS sightings(
    id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES jobs,
    source TEXT NOT NULL, url TEXT NOT NULL, seen TEXT NOT NULL, reason TEXT NOT NULL,
    duplicate INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS sighting_time ON sightings(duplicate,seen);
CREATE TABLE IF NOT EXISTS applications(
    job_id INTEGER PRIMARY KEY REFERENCES jobs,
    status TEXT NOT NULL CHECK(status IN ('queued','processing','submitting','review',
        'skipped','applied','blocked','uncertain','possible_duplicate','duplicate','error')),
    reason TEXT NOT NULL DEFAULT '', score INTEGER, match_data TEXT, profile_id INTEGER REFERENCES profiles,
    resume TEXT, answers TEXT, updated TEXT NOT NULL, applied_at TEXT, claim TEXT, locked_until TEXT,
    submit_started TEXT, user_decided INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS work_queue ON applications(status,updated);
CREATE TABLE IF NOT EXISTS answers(
    question TEXT PRIMARY KEY, answer TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS accounts(
    site TEXT PRIMARY KEY, username TEXT NOT NULL, secret_ref TEXT UNIQUE NOT NULL
);
CREATE TABLE IF NOT EXISTS events(
    id INTEGER PRIMARY KEY, created TEXT NOT NULL, kind TEXT NOT NULL, message TEXT NOT NULL,
    job_id INTEGER REFERENCES jobs
);
CREATE VIEW IF NOT EXISTS records AS
    SELECT j.*, a.status, a.reason, a.score, a.match_data, a.profile_id, a.resume, a.answers,
           a.updated, a.applied_at, a.submit_started, a.user_decided
    FROM jobs j JOIN applications a ON j.id = a.job_id;
"""


def now():
    return datetime.now(UTC).isoformat(timespec="microseconds")


def connect(folder: Path):
    db = sqlite3.connect(folder / "jobpilot.sqlite3", timeout=15, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def init(folder):
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder.chmod(0o700)
    with opened(folder) as db:
        db.execute("PRAGMA journal_mode = WAL")
        db.executescript(SCHEMA)
    (folder / "jobpilot.sqlite3").chmod(0o600)


@contextmanager
def opened(folder):
    db = connect(folder)
    try:
        yield db
    finally:
        db.close()


@contextmanager
def transaction(db):
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def state(db, key, default=None):
    row = db.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def put(db, key, value):
    db.execute("INSERT OR REPLACE INTO state VALUES(?,?)", (key, str(value)))


def event(db, kind, message, job_id=None, when=None):
    db.execute(
        "INSERT INTO events(created,kind,message,job_id) VALUES(?,?,?,?)",
        (when or now(), kind, message, job_id),
    )


def profile(db, key="profile"):
    row = db.execute("SELECT * FROM profiles WHERE id=?", (state(db, key),)).fetchone()
    if row:
        return dict(row) | {"data": json.loads(row["data"])}


def record(db, job_id):
    row = db.execute("SELECT * FROM records WHERE id=?", (job_id,)).fetchone()
    if row:
        return dict(row) | {"required_skills": json.loads(row["required_skills"])}


def answers(db):
    return dict(db.execute("SELECT question,answer FROM answers"))
