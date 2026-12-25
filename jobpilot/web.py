"""Loopback dashboard and the narrowly scoped extension interface."""

import base64
import csv
import io
import json
import math
import secrets
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from flask import (
    Flask,
    Response,
    abort,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from werkzeug.exceptions import RequestEntityTooLarge

from . import db, field_guide
from .config import ANSWER_LABELS, PREFERENCES, get_secret, private_write
from .dedupe import SOCIAL, ingest
from .engine import LABELS, TAPS, Engine, activate, human_action, save_profile
from .resume import experience_sections, preview
from .sources.feeds import validate_board

SOURCE_NAMES = {
    "linkedin": "LinkedIn",
    "naukri": "Naukri",
    "workday": "Workday",
    "company": "Career site",
    "greenhouse": "Greenhouse",
    "lever": "Lever",
    "manual": "Manual",
}


def moment(value):
    return datetime.fromisoformat(value).astimezone()


def ago(value):
    if not value:
        return "Not checked yet"
    elapsed = int((datetime.now().astimezone() - moment(value)).total_seconds())
    if elapsed < 60:
        return "Just now"
    if elapsed < 3600:
        return f"{elapsed // 60} min ago"
    if elapsed < 86400:
        return f"{elapsed // 3600} hr ago"
    return moment(value).strftime("%b %d")


def number(key, maximum=None):
    raw = request.form.get(key, "").strip()
    if raw:
        val = float(raw)
        if not math.isfinite(val) or val < 0 or (maximum is not None and val > maximum):
            raise ValueError("Enter a valid nonnegative number.")
        return val


def items(key, sep=","):
    return list(dict.fromkeys(x.strip() for x in request.form.get(key, "").split(sep) if x.strip()))


def activities(conn, days):
    today = date.today()
    dates = [today - timedelta(days=n) for n in reversed(range(days))]
    buckets = {
        str(d): {"day": d.strftime("%a"), "label": d.strftime("%b %d"), "found": 0, "sent": 0}
        for d in dates
    }
    for column, name in [("found", "found"), ("applied_at", "sent")]:
        for row in conn.execute(
            f"""SELECT date({column},'localtime'),count(*) FROM records
            WHERE {column}>=? GROUP BY 1""",
            (str(dates[0] - timedelta(days=1)),),
        ):
            if row[0] in buckets:
                buckets[row[0]][name] = row[1]
    return list(buckets.values())


def csv_export(rows):
    output = io.StringIO()
    writer = csv.writer(output)
    fields = (
        "id",
        "company",
        "title",
        "location",
        "source",
        "url",
        "status",
        "score",
        "reason",
        "found",
        "applied_at",
        "profile_id",
        "resume",
    )
    writer.writerow(fields)
    for row in rows:
        values = [row[name] for name in fields]
        writer.writerow(
            [
                "'" + v if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@")) else v
                for v in values
            ]
        )
    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=applications.csv"},
    )


def create_app(root=None, *, engine=None):
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=secrets.token_hex(32),
        MAX_CONTENT_LENGTH=5 * 1024 * 1024 + 65536,
        SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_NAME="jobpilot",
        TRUSTED_HOSTS=["localhost", "127.0.0.1"],
    )
    engine = engine or Engine(root or Path.cwd())
    app.extensions["jobpilot"] = engine
    app.jinja_env.filters["experience_sections"] = experience_sections
    app.jinja_env.filters.update(ago=ago, moment=moment, source=lambda s: SOURCE_NAMES.get(s, s))

    @app.before_request
    def local_only():
        if request.remote_addr not in ("127.0.0.1", "::1"):
            abort(403)
        if request.endpoint == "static":
            return
        if request.path.startswith("/api/extension/"):
            auth = request.headers.get("Authorization", "")
            if not auth.startswith("Bearer ") or len(auth) < 30:
                abort(401)
            try:
                token = get_secret("extension_token")
            except Exception:  # noqa: BLE001 - fail closed on unavailable or locked Keychain
                token = None
            if not token or not secrets.compare_digest(auth.encode(), ("Bearer " + token).encode()):
                abort(401)
        else:
            session.setdefault("csrf", secrets.token_urlsafe(32))
            if request.method == "POST":
                origin = request.headers.get("Origin")
                if origin and urlsplit(origin).netloc != request.host:
                    abort(403)
                if not secrets.compare_digest(
                    request.form.get("csrf", "").encode(), session["csrf"].encode()
                ):
                    abort(403)
        g.db = db.connect(engine.folder)

    @app.teardown_request
    def close(_error):
        if conn := g.pop("db", None):
            conn.close()

    @app.after_request
    def headers(response):
        response.headers.update(
            {
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Referrer-Policy": "same-origin",
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'self'; object-src 'none'; frame-ancestors 'none'; "
                "base-uri 'none'; form-action 'self'; style-src 'self'",
            }
        )
        return response

    def stats():
        return {
            row[0]: row[1]
            for row in g.db.execute("SELECT status,count(*) FROM applications GROUP BY status")
        }

    @app.context_processor
    def layout():
        counts = stats()
        return {
            "configured_feeds": len(engine.config["companies"]),
            "auto_submit": engine.enabled("forms") and engine.config["forms"].get("auto_submit") is True,
            "labels": LABELS,
            "profile": db.profile(g.db),
            "draft": db.profile(g.db, "draft"),
            "tap_count": sum(counts.get(s, 0) for s in TAPS),
            "paused": db.state(g.db, "paused") == "1",
            "last": db.state(g.db, "last_feeds"),
            "csrf": session["csrf"],
            "today": date.today(),
            "revision": revision(),
            "taps": TAPS,
            "counts": counts,
        }

    def revision():
        return str(g.db.execute("SELECT max(id) FROM events").fetchone()[0] or 0)

    def tap_rows(limit):
        return g.db.execute(
            """SELECT * FROM records WHERE status IN (?,?,?,?,?)
            ORDER BY found DESC LIMIT ?""",
            (*TAPS, limit),
        ).fetchall()

    @app.get("/")
    def dashboard():
        days = 14 if request.args.get("days") == "14" else 7
        series = activities(g.db, days)
        high = max(max(s["found"], s["sent"]) for s in series)
        ceiling = max(4, math.ceil(high / 4) * 4)
        duplicates = g.db.execute("SELECT count(*) FROM sightings WHERE duplicate=1").fetchone()[0]
        found, sent = g.db.execute("SELECT count(*),count(applied_at) FROM records").fetchone()
        return render_template(
            "dashboard.html",
            page="dashboard",
            title="Dashboard",
            series=series,
            days=days,
            ceiling=ceiling,
            duplicates=duplicates,
            sent=sent,
            found=found,
            pending=tap_rows(3),
            rows=g.db.execute("SELECT * FROM records ORDER BY found DESC LIMIT 6"),
        )

    @app.get("/taps")
    def your_taps():
        return render_template("taps.html", page="taps", title="Your taps", rows=tap_rows(-1))

    @app.get("/applications")
    def applications():
        status = request.args.get("status", "")
        query = request.args.get("q", "")[:160].strip()
        page = max(1, request.args.get("page", 1, type=int))
        where = " WHERE (?='' OR status=?) AND instr(lower(company||' '||title||' '||location||' '||source),lower(?))>0"
        params = (status, status, query)
        total = g.db.execute("SELECT count(*) FROM records" + where, params).fetchone()[0]
        rows = g.db.execute(
            "SELECT * FROM records" + where + " ORDER BY found DESC LIMIT 25 OFFSET ?",
            (*params, (page - 1) * 25),
        )
        return render_template(
            "applications.html",
            page="applications",
            title="Applications",
            rows=rows,
            status=status,
            query=query,
            total=total,
            current=page,
        )

    @app.get("/applications.csv")
    def export():
        return csv_export(g.db.execute("SELECT * FROM records ORDER BY found DESC"))

    @app.get("/duplicates")
    def duplicates():
        logs = g.db.execute("""SELECT s.*, j.company, j.title FROM sightings s JOIN jobs j ON j.id=s.job_id
            WHERE duplicate=1 ORDER BY seen DESC LIMIT 250""")
        holds = g.db.execute(
            "SELECT * FROM records WHERE status='possible_duplicate' ORDER BY found DESC"
        )
        return render_template(
            "duplicates.html", page="duplicates", title="Duplicate protection", logs=logs, holds=holds
        )

    @app.get("/events")
    def history():
        rows = g.db.execute("SELECT * FROM events ORDER BY id DESC LIMIT 300")
        return render_template("events.html", page="events", title="Activity log", rows=rows)

    @app.get("/jobs/<int:key>")
    def detail(key):
        job = db.record(g.db, key) or abort(404)
        versions = g.db.execute(
            "SELECT * FROM sightings WHERE job_id=? ORDER BY seen DESC LIMIT 30", (key,)
        )
        return render_template(
            "detail.html",
            page="applications",
            title=job["title"],
            job=job,
            guide_form=field_guide.form_for(job["company"]),
            document=preview(engine.folder / job["resume"]) if job["resume"] else None,
            match=json.loads(job["match_data"] or "{}"),
            answers=json.loads(job["answers"] or "{}"),
            previous=db.record(g.db, job["possible_match"]),
            versions=versions,
        )

    @app.post("/jobs")
    def add():
        job = {
            key: request.form.get(key, "")
            for key in ("url", "title", "company", "description", "location")
        }
        job["source"] = "manual"
        try:
            result = ingest(g.db, job, engine.config.get("company_aliases"))
        except ValueError as exc:
            flash(str(exc), "error")
            return redirect("/applications")
        flash(
            "Already recorded. Duplicate blocked."
            if result["duplicate"]
            else "Job added to your workspace."
        )
        return redirect(url_for("detail", key=result["id"]))

    @app.post("/jobs/<int:key>/<action>")
    def decide(key, action):
        try:
            human_action(g.db, key, action)
            flash("Decision recorded.")
        except ValueError as exc:
            flash(str(exc), "error")
        return redirect("/taps")

    @app.post("/jobs/<int:key>/description")
    def enrich(key):
        job = db.record(g.db, key) or abort(404)
        if job["source"] not in SOCIAL or job["description"] or job["status"] != "review":
            abort(409)
        description = request.form.get("description", "").strip()
        if not description or len(description) > 80000 or "\x00" in description:
            flash("Enter a description of up to 80,000 characters.", "error")
        else:
            ingest(g.db, job | {"description": description}, engine.config.get("company_aliases"))
            flash("Details added. This posting will be checked again.")
        return redirect(url_for("detail", key=key))

    @app.get("/resume/<int:key>")
    def download(key):
        job = db.record(g.db, key) or abort(404)
        if not job["resume"] or not (engine.folder / job["resume"]).is_file():
            abort(404)
        return send_file(engine.folder / job["resume"], as_attachment=True)

    @app.get("/profile")
    def profile_page():
        return render_template("profile.html", page="profile", title="Résumé & profile")

    @app.errorhandler(RequestEntityTooLarge)
    def too_large(_error):
        flash("Upload a résumé under 5 MiB.", "error")
        return redirect("/profile", code=303)

    @app.post("/profile/upload")
    def upload():
        file = request.files.get("resume")
        if file and file.filename:
            try:
                save_profile(g.db, engine.folder, file.filename, file.read())
                flash("Profile extracted. Review your details before activating it.")
            except ValueError as exc:
                flash(str(exc), "error")
        else:
            flash("Choose a PDF, DOCX or TXT file.", "error")
        return redirect("/profile")

    @app.get("/master/<int:key>")
    def master(key):
        row = g.db.execute("SELECT * FROM profiles WHERE id=?", (key,)).fetchone() or abort(404)
        return send_file(
            engine.folder / row["original"],
            as_attachment=True,
            mimetype="application/octet-stream",
            download_name=row["filename"],
        )

    @app.post("/profile/review")
    def review():
        try:
            key = int(request.form["id"])
            if request.form.get("action") == "discard":
                with db.transaction(g.db):
                    if db.state(g.db, "draft") == str(key):
                        db.put(g.db, "draft", "")
                        db.event(g.db, "profile", "Pending profile dismissed")
                return redirect("/profile")
            changes = {
                k: request.form.get(k, "").strip() for k in ("name", "email", "phone", "location")
            }
            changes.update(
                years=number("years", 100),
                skills=items("skills"),
                links=items("links", "\n"),
                education=items("education", "\n"),
                experience=items("experience", "\n"),
            )
            if not changes["name"] or "@" not in changes["email"] or not changes["skills"]:
                raise ValueError("Confirm your name, email and at least one skill.")
            activate(g.db, key, changes)
            flash("Your profile is active. Open jobs will be checked again.")
        except ValueError as exc:
            flash(str(exc), "error")
        return redirect("/profile")

    @app.route("/field-guide", methods=["GET", "POST"])
    def application_guide():
        source = request.form if request.method == "POST" else request.args
        selected = source.get("form", "general")
        if selected not in field_guide.FORMS:
            abort(404)
        if request.method == "POST":
            allowed = {
                field.key
                for _, fields in field_guide.LAYOUTS[selected]
                for field in fields
                if field.key in field_guide.EDITABLE
            }
            keys = set(source) - {"csrf", "form", "field_revision"}
            if keys - allowed or any(len(source.getlist(k)) != 1 for k in source):
                abort(400)
            try:
                with db.transaction(g.db):
                    field_guide.save(
                        g.db,
                        db.profile(g.db),
                        {k: source[k] for k in keys},
                        source.get("field_revision", ""),
                    )
                flash("Saved for future applications. Existing applications are unchanged.")
            except ValueError as exc:
                flash(str(exc), "error")
            return redirect(url_for("application_guide", form=selected))
        profile = db.profile(g.db)
        return render_template(
            "field_guide.html",
            title="Application guide",
            page="guide",
            selected=selected,
            forms=field_guide.FORMS,
            field_revision=field_guide.revision(g.db, profile),
            groups=field_guide.groups(g.db, profile, selected),
        )

    @app.route("/settings", methods=["GET", "POST"])
    def settings():
        if request.method == "POST":
            try:
                prefs = {
                    k: items(k)
                    if k in ("roles", "cities")
                    else number(k, 100 if k.endswith("years") else None)
                    for k in PREFERENCES
                }
                for key in ("salary", "years"):
                    lo, hi = prefs["min_" + key], prefs["max_" + key]
                    if hi is not None and lo is not None and lo > hi:
                        raise ValueError("A minimum cannot exceed its maximum.")
                answers = {k: request.form.get(k, "").strip() for k in ANSWER_LABELS}
                for line in items("other", "\n"):
                    k, sep, v = line.partition("=")
                    if not sep or not k.strip() or k.strip() in (*ANSWER_LABELS, "why_company"):
                        raise ValueError("Use a unique question = answer on each line.")
                    answers[k.strip()] = v.strip()
                with engine.guard:
                    path = engine.root / "settings.yml"
                    current = yaml.safe_load(path.read_bytes()) or {}
                    if current.get("mode") != engine.config["mode"]:
                        raise ValueError("Restart after changing modes.")
                    private_write(
                        path,
                        yaml.safe_dump(current | prefs, sort_keys=False, allow_unicode=True).encode(),
                    )
                    engine.config.update(prefs)
                    with db.transaction(g.db):
                        g.db.execute("DELETE FROM answers")
                        g.db.executemany(
                            "INSERT INTO answers VALUES(?,?)", [(k, v) for k, v in answers.items() if v]
                        )
                        db.event(g.db, "settings", "Search preferences and answers updated")
                flash("Settings saved for future matches.")
            except ValueError as exc:
                flash(str(exc), "error")
            return redirect("/settings")
        return render_template(
            "settings.html",
            page="settings",
            title="Settings",
            settings=engine.config,
            answers=db.answers(g.db),
            answer_labels=ANSWER_LABELS,
        )

    @app.post("/settings/companies")
    def companies():
        try:
            with engine.guard:
                path = engine.root / "settings.yml"
                config = yaml.safe_load(path.read_bytes())
                boards = list(config.get("companies", []))
                if config.get("mode") != "live" or boards != engine.config["companies"]:
                    raise ValueError("Reload Jobpilot after editing settings.yml.")
                if request.form.get("action") == "remove":
                    i = int(request.form["index"])
                    if (
                        not 0 <= i < len(boards)
                        or request.form["company"] != boards[i]["company"]
                        or (request.form["board"] != (boards[i].get("board") or boards[i].get("url")))
                    ):
                        raise ValueError("The list changed. Refresh and try again.")
                    boards.pop(i)
                    message = "Feed removed. Existing job history is preserved."
                else:
                    if engine.enabled("forms"):
                        raise ValueError("Disable company forms before adding new sources.")
                    entry = validate_board(
                        *(request.form.get(k, "") for k in ("source", "company", "board", "region"))
                    )

                    def identity(board):
                        return (
                            board["source"],
                            board.get("region") or "global",
                            (board.get("url") or board.get("board") or "").rstrip("/").casefold(),
                        )

                    if any(identity(existing) == identity(entry) for existing in boards):
                        raise ValueError("That feed is already configured.")
                    boards.append(entry)
                    message = "Feed saved. Use Run check to fetch postings now."
                config["companies"] = boards
                private_write(path, yaml.safe_dump(config, sort_keys=False, allow_unicode=True).encode())
                engine.config["companies"] = boards
                db.event(g.db, "settings", message)
                flash(message)
        except ValueError as exc:
            flash(str(exc), "error")
        return redirect("/settings#feeds")

    @app.post("/toggle")
    def toggle():
        with db.transaction(g.db):
            paused = db.state(g.db, "paused") != "1"
            db.put(g.db, "paused", int(paused))
            db.event(g.db, "pause" if paused else "resume", "Paused" if paused else "Resumed")
        flash("Paused. In-progress work may finish." if paused else "Monitoring resumed.")
        return redirect("/")

    @app.post("/check")
    def check():
        if db.state(g.db, "paused") != "1":
            engine.signal.set()
            flash("Check requested. Results will refresh automatically.")
        return redirect("/")

    @app.get("/api/status")
    def status():
        return jsonify(
            revision=revision(),
            paused=db.state(g.db, "paused") == "1",
            mode=engine.config["mode"],
            counts=stats(),
        )

    @app.post("/api/extension/jobs")
    def capture():
        data = request.get_json()
        if not isinstance(data, dict):
            abort(400)
        if data.get("source") not in SOCIAL:
            data["source"] = "manual"
        try:
            result = ingest(g.db, data, engine.config.get("company_aliases"))
        except (TypeError, ValueError):
            return jsonify(error="Invalid job data"), 400
        return jsonify(**result, dashboard_url="http://127.0.0.1:8765/jobs/" + str(result["id"]))

    @app.get("/api/extension/jobs/<int:key>/packet")
    def packet(key):
        if not engine.enabled("forms") or db.state(g.db, "draft") or db.state(g.db, "paused") == "1":
            abort(403)
        job = db.record(g.db, key) or abort(404)
        user = db.profile(g.db)
        if (
            not user
            or job["profile_id"] != user["id"]
            or job["status"] != "review"
            or job["source"] in SOCIAL
            or job["submit_started"]
            or job["possible_match"]
            or not job["resume"]
        ):
            abort(403)
        from .forms import packet_fields

        packet = packet_fields(job, user["data"], json.loads(job["answers"]), engine.config) or abort(
            403
        )
        path = engine.folder / job["resume"]
        return jsonify(
            **packet,
            url=job["url"],
            resume_filename=path.name,
            resume_base64=base64.b64encode(path.read_bytes()).decode(),
        )

    return app
