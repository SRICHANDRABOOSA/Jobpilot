"""Job queue, profile versions and safe transitions for a single local workspace."""

import hashlib
import json
import re
import threading
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import requests

from . import db, field_guide, resume
from .config import get_secret, load_settings, private_write, set_secret
from .dedupe import SOCIAL, ingest
from .matching import boundary

TAPS = ("review", "blocked", "uncertain", "possible_duplicate", "error")
LABELS = {
    "queued": "Queued",
    "processing": "Matching",
    "submitting": "Submitting",
    "review": "Needs review",
    "blocked": "Verification",
    "uncertain": "Check result",
    "possible_duplicate": "Check duplicate",
    "duplicate": "Duplicate",
    "error": "Needs attention",
    "applied": "Applied",
    "skipped": "Skipped",
}


def save_profile(conn, folder, filename, data):
    parsed = resume.extract(filename, data)
    digest = hashlib.sha256(data).hexdigest()
    original = f"masters/{digest}{Path(filename).suffix.lower()}"
    private_write(folder / original, data)
    with db.transaction(conn):
        key = conn.execute(
            """INSERT INTO profiles(filename,original,digest,data,created)
                            VALUES(?,?,?,?,?)""",
            (Path(filename).name[:250], original, digest, json.dumps(parsed), db.now()),
        ).lastrowid
        db.put(conn, "draft", key)
        db.event(conn, "profile", "Résumé extracted for review")
    return key


def activate(conn, draft_id, changes):
    with db.transaction(conn):
        draft = db.profile(conn, "draft")
        if not draft or draft["id"] != draft_id:
            raise ValueError("This profile has changed. Review the latest upload.")
        data = draft["data"] | changes
        conn.execute("UPDATE profiles SET data=? WHERE id=?", (json.dumps(data), draft_id))
        db.put(conn, "profile", draft_id)
        db.put(conn, "draft", "")
        # Keep past results, challenge holds and manual decisions intact.
        conn.execute(
            """UPDATE applications SET status='queued', resume=NULL, answers=NULL,
                     reason='Profile changed', claim=NULL, updated=? WHERE
                     status IN ('review','skipped','error','processing') AND
                     submit_started IS NULL AND user_decided=0""",
            (db.now(),),
        )
        db.event(conn, "profile", "Reviewed profile activated")


def human_action(conn, job_id, action):
    with db.transaction(conn):
        job = db.record(conn, job_id)
        if not job or job["status"] not in TAPS:
            raise ValueError("This job is no longer waiting for a decision.")
        if job["status"] == "possible_duplicate":
            options = {
                "merge": ("duplicate", "Confirmed duplicate"),
                "distinct": ("queued", "Confirmed distinct • manual review only"),
            }
        else:
            options = {"skip": ("skipped", "Skipped by you")}
            if job["status"] != "error":
                options["confirm"] = (
                    "applied",
                    "Confirmed by you on site",
                )
            if job["status"] == "error" and not job["submit_started"]:
                options["retry"] = ("queued", "Manual retry requested")
        if action not in options:
            raise ValueError("This action is unavailable.")
        status, reason = options[action]
        stamp = db.now()
        if status == "duplicate":
            conn.execute(
                "UPDATE identities SET job_id=? WHERE job_id=?", (job["possible_match"], job_id)
            )
        conn.execute(
            """UPDATE applications SET status=?,reason=?,updated=?,user_decided=?,
            applied_at=? WHERE job_id=?""",
            (
                status,
                reason,
                stamp,
                int(status != "queued"),
                stamp if status == "applied" else None,
                job_id,
            ),
        )
        db.event(conn, status, reason, job_id)


class Engine:
    def __init__(self, root, settings=None):
        self.root = Path(root)
        self.config = settings or load_settings(self.root)
        if self.config.get("mode") != "live":
            raise ValueError("Only a live workspace can be opened.")
        self.folder = self.root / ".jobpilot" / self.config["mode"]
        self.guard = threading.RLock()
        self.check_lock = threading.Lock()
        self.source_locks = {key: threading.Lock() for key in ("feeds", "mail", "notifications")}
        self.signal = threading.Event()
        db.init(self.folder)

    def opened(self):
        return db.opened(self.folder)

    def enabled(self, key):
        return self.config[key].get("enabled") is True

    def notify(self, conn, job_id, status):
        target = f"Job #{job_id}" if job_id else "Source check"
        message = f"{target} • {LABELS[status]}. Open Jobpilot on this Mac."
        db.event(conn, "alert", message, job_id)
        if self.enabled("ntfy"):
            try:
                topic = get_secret("ntfy_topic") or ""
                if not re.fullmatch(r"[a-zA-Z0-9_-]{8,64}", topic):
                    raise ValueError("Missing topic")
                token = get_secret("ntfy_token")
                headers = {"Authorization": f"Bearer {token}"} if token else {}
                result = requests.post(
                    "https://ntfy.sh/" + topic,
                    data=message.encode(),
                    headers=headers,
                    timeout=8,
                    allow_redirects=False,
                )
                if not 200 <= result.status_code < 300:
                    raise ValueError("Notification failed")
                db.event(conn, "ntfy", "Sent notification", job_id)
            except Exception:  # noqa: BLE001 - notification transport must not interrupt processing
                db.event(conn, "error", "Notification failed. Check ntfy configuration.", job_id)

    def discover(self, kind="feeds"):
        lock = self.source_locks[kind]
        if not lock.acquire(blocking=False):
            return
        try:
            self._discover(kind)
        finally:
            lock.release()

    def _discover(self, kind):
        from .sources import collect

        with self.opened() as conn:
            if db.state(conn, "paused") == "1":
                return
            count = 0
            if kind == "feeds" or self.enabled("gmail" if kind == "mail" else "notifications"):
                try:
                    for job in collect(self.config, kind, get_secret, set_secret):
                        if db.state(conn, "paused") == "1":
                            break
                        if job.get("error"):
                            db.event(conn, "error", f"{job['source']} • {job['error']}"[:280])
                            if "Verification required" in job["error"]:
                                self.notify(conn, None, "blocked")
                            continue
                        roles = self.config.get("roles", [])
                        if (
                            kind == "feeds"
                            and roles
                            and not any(boundary(role).search(job.get("title", "")) for role in roles)
                        ):
                            continue
                        try:
                            result = ingest(conn, job, self.config.get("company_aliases"))
                            count += int(not result["duplicate"])
                            if result["status"] == "possible_duplicate" and not result["duplicate"]:
                                self.notify(conn, result["id"], result["status"])
                        except (ValueError, TypeError):
                            db.event(conn, "error", f"Invalid posting ignored during {kind} check")
                except Exception as exc:  # noqa: BLE001 - isolate worker failures, avoid logging secrets
                    db.event(conn, "error", f"{kind} check failed ({type(exc).__name__})")
            db.put(conn, f"last_{kind}", db.now())
            db.event(conn, "check", f"{kind} checked • {count} new")

    def check(self):
        if not self.check_lock.acquire(blocking=False):
            return
        try:
            self.discover()
            if self.enabled("gmail"):
                self.discover("mail")
            if self.enabled("notifications"):
                self.discover("notifications")
            self.drain()
        finally:
            self.check_lock.release()

    def _claim(self, conn):
        now = datetime.now(UTC)
        stamp = now.isoformat(timespec="microseconds")
        lease = (now + timedelta(minutes=15)).isoformat(timespec="microseconds")
        with db.transaction(conn):
            expired = conn.execute(
                """SELECT job_id FROM applications
                WHERE status='submitting' AND locked_until < ?""",
                (stamp,),
            ).fetchall()
            for row in expired:
                conn.execute(
                    """UPDATE applications SET status='uncertain',claim=NULL,updated=?,
                    reason='Interrupted during submission. Check the site before taking action.'
                    WHERE job_id=?""",
                    (stamp, row[0]),
                )
                db.event(conn, "alert", "Interrupted submission • verify manually", row[0])
            if db.state(conn, "paused") == "1" or db.state(conn, "draft"):
                return
            profile = db.profile(conn)
            if not profile:
                return
            row = conn.execute(
                """SELECT job_id FROM applications WHERE submit_started IS NULL AND
                (status='queued' OR (status='processing' AND locked_until < ?))
                ORDER BY updated,job_id LIMIT 1""",
                (stamp,),
            ).fetchone()
            if row:
                claim = uuid.uuid4().hex
                conn.execute(
                    """UPDATE applications SET claim=?, locked_until=?, status='processing',
                    profile_id=?, updated=? WHERE job_id=?""",
                    (claim, lease, profile["id"], stamp, row[0]),
                )
                return (
                    db.record(conn, row[0]),
                    profile,
                    claim,
                    field_guide.prepared_answers(conn, profile),
                )

    def _reserve(self, conn, job_id, claim, profile_id, artifact=None, answers=None):
        """Commit an irreversible reservation *before* giving Playwright permission to submit."""
        with db.transaction(conn):
            if (
                db.state(conn, "paused") == "1"
                or db.state(conn, "draft")
                or db.state(conn, "profile") != str(profile_id)
            ):
                return False
            stamp = db.now()
            n = conn.execute(
                """UPDATE applications SET status='submitting',submit_started=?,updated=?,resume=?,answers=?
                WHERE job_id=? AND claim=? AND submit_started IS NULL AND status='processing'
                AND locked_until>?""",
                (stamp, stamp, artifact, json.dumps(answers or {}), job_id, claim, stamp),
            ).rowcount
            if n:
                db.event(conn, "submitting", "Reserved single submit attempt", job_id)
            return n == 1

    def step(self, when=None):
        with self.opened() as conn:
            task = self._claim(conn)
            if not task:
                return False
            job, profile, claim, answers = task
            key = job["id"]
            profile_data = profile["data"]
            artifact = None
            fit = {}
            try:
                ai = get_secret("openai_key") if self.enabled("openai") else None
                if self.enabled("openai") and not ai:
                    raise ValueError("Missing API key")
                fit = resume.match(profile_data, job, self.config, ai_key=ai)
                status, reason = fit["decision"], fit["reason"]
                if status == "skip":
                    status = "skipped"
                elif status == "fit":
                    body = resume.tailor(profile_data, job, ai_key=ai)
                    company = re.sub("[^a-zA-Z0-9-]", "_", job["company"])[:50]
                    artifact = (
                        f"tailored/{(when or db.now())[:10]}-{company}-{key}-v{profile['id']}.docx"
                    )
                    private_write(self.folder / artifact, body)
                    answers["why_company"] = resume.answer(
                        "Why this company?", profile_data, job, ai_key=ai
                    )
                    status, reason = self._prepare(conn, job, profile, answers, artifact, claim)
                elif status != "review":
                    raise ValueError("Invalid match decision")
            except Exception as exc:  # noqa: BLE001 - isolate worker failures, avoid logging secrets
                started = db.record(conn, key)["submit_started"]
                status = "uncertain" if started else "error"
                reason = f"Processing stopped ({type(exc).__name__}). " + (
                    "Verify the result on site." if started else "Check your settings and résumé."
                )
            stamp = when or db.now()
            with db.transaction(conn):
                result = conn.execute(
                    """UPDATE applications SET status=?,reason=?,score=?,match_data=?,
                    resume=?,answers=?,updated=?,applied_at=?,claim=NULL,locked_until=NULL
                    WHERE job_id=? AND claim=?""",
                    (
                        status,
                        reason,
                        fit.get("score"),
                        json.dumps(fit),
                        artifact,
                        json.dumps(answers if artifact else {}),
                        stamp,
                        stamp if status == "applied" else None,
                        key,
                        claim,
                    ),
                )
                if result.rowcount:
                    db.event(conn, status, reason, key, stamp)
            if result.rowcount and status in TAPS:
                self.notify(conn, key, status)
            return True

    def _prepare(self, conn, job, profile, answers, artifact, claim):
        if job["salary"] is None and any(
            self.config.get(k) is not None for k in ("min_salary", "max_salary")
        ):
            return "review", "No verified annual salary. Confirm compensation before submitting."
        if job["possible_match"]:
            return "review", "Previously flagged as a possible duplicate. Submit manually."
        if job["source"] in SOCIAL:
            return "review", "Your documents are ready. Only you can submit on this platform."
        if not self.enabled("forms") or job["source"] == "manual":
            return "review", "Ready for manual submission."
        from .forms import prepare, resolve_site

        site = resolve_site(job, self.config)
        if not site:
            return "review", "No approved form mapping. Complete the application manually."
        credentials = None
        if site.get("login"):
            account = conn.execute("SELECT * FROM accounts WHERE site=?", (site["origin"],)).fetchone()
            if account:
                password = get_secret(account["secret_ref"])
                if password:
                    credentials = account["username"], password
        submit = self.config["forms"].get("auto_submit") is True and site.get("auto_submit") is True
        active = conn.execute("SELECT claim FROM applications WHERE job_id=?", (job["id"],)).fetchone()
        if (
            db.state(conn, "paused") == "1"
            or db.state(conn, "draft")
            or db.state(conn, "profile") != str(profile["id"])
            or active[0] != claim
        ):
            return "review", "Processing paused before form fill."
        if submit and not self._reserve(conn, job["id"], claim, profile["id"], artifact, answers):
            return "review", "Automatic submission not reserved."
        result = prepare(
            job,
            profile["data"],
            answers,
            self.folder / artifact,
            self.config,
            submit=submit,
            credentials=credentials,
        )
        if result["status"] == "submitted" and submit:
            return "applied", result["reason"]
        if result["status"] in ("review", "blocked", "uncertain"):
            return result["status"], result["reason"]
        return "uncertain", "Check the application on the company site."

    def drain(self, limit=100):
        for _ in range(limit):
            if not self.step():
                break
