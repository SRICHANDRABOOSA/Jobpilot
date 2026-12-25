"""Resolve identities inside a SQLite writer transaction before anything enters the queue."""

import hashlib
import json
import math
import re
import unicodedata
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from rapidfuzz import fuzz

from .db import event, now, transaction

SOCIAL = ("linkedin", "naukri")
SOURCES = (*SOCIAL, "greenhouse", "workday", "lever", "company", "manual")
TRACKING = {
    "ref",
    "source",
    "src",
    "referrer",
    "trk",
    "trackingid",
    "refid",
    "gh_src",
    "fbclid",
    "gclid",
    "lever-source",
    "lever-origin",
    "lipi",
    "origin",
    "campaign",
}
LOCATIONS = {
    "bangalore": "bengaluru",
    "bombay": "mumbai",
    "gurgaon": "gurugram",
    "nyc": "new york",
    "sf": "san francisco",
}
TITLES = {
    "sr": "senior",
    "jr": "junior",
    "swe": "software engineer",
    "dev": "developer",
    "eng": "engineer",
    "sde": "software development engineer",
    "ii": "2",
    "iii": "3",
    "i": "1",
}


def words(text):
    text = unicodedata.normalize("NFKC", text).casefold().replace("&", " and ")
    return " ".join(re.findall(r"[\w+#]+", text.replace("_", " ")))


def normalize(text, aliases):
    return " ".join(aliases.get(t, t) for t in words(text).split())


def employer(text):
    value = words(text)
    return re.sub(
        r"(?: (?:llc|inc|ltd|limited|pvt|private|corp|corporation|plc|llp|gmbh|co))+$", "", value
    )


def city(text):
    value = normalize(text, LOCATIONS)
    return (
        re.sub(
            r"\b(?:karnataka|maharashtra|telangana|india|united states|usa|hybrid|onsite)\b", "", value
        ).strip()
        or value
    )


def canonical(url):
    p = urlsplit(url.strip())
    if (
        p.scheme not in ("https", "http")
        or not p.hostname
        or p.username is not None
        or p.password is not None
        or "\\" in url
        or any(ord(c) < 33 for c in url)
        or not re.fullmatch(r"[\w.-]+", p.hostname)
    ):
        raise ValueError("Provide a valid HTTPS job link without credentials.")
    host = p.hostname.lower().removeprefix("www.").rstrip(".")
    if not host or any(not part for part in host.split(".")):
        raise ValueError("The job link needs a valid hostname.")
    if p.port and p.port != (443 if p.scheme == "https" else 80):
        host += f":{p.port}"
    path = re.sub(r"/+", "/", p.path.rstrip("/"))
    params = [
        (k, v)
        for k, v in parse_qsl(p.query, keep_blank_values=True)
        if k.lower() not in TRACKING and not k.lower().startswith("utm_")
    ]
    # Preserve hash-based application routes. Drop ordinary page anchors.
    fragment = p.fragment if p.fragment.startswith(("/", "!")) or "=" in p.fragment else ""
    if host == "linkedin.com" or host.endswith(".linkedin.com"):
        match = re.search(r"/jobs/view/(?:[^/]*-)?(\d+)$", path)
        lid = match[1] if match else dict(params).get("currentJobId")
        if lid and lid.isdigit():
            return "https://linkedin.com/jobs/view/" + lid
    if host == "naukri.com" or host.endswith(".naukri.com"):
        match = re.fullmatch(r"/job-listings-.*-(\d+)", path)
        if match:
            return "https://naukri.com/job-listings-" + match[1]
    return urlunsplit(("https", host, path, urlencode(sorted(params)), fragment))


def clean_job(raw):
    job = {}
    for key, limit in (
        ("company", 200),
        ("title", 240),
        ("description", 80000),
        ("url", 4096),
        ("location", 240),
        ("external_id", 250),
        ("source", 40),
    ):
        text = str(raw.get(key) or "").strip()
        if len(text) > limit or "\x00" in text:
            raise ValueError(f"Invalid or oversized {key}")
        job[key] = text
    job["source"] = job["source"].lower() or "manual"
    if job["source"] not in SOURCES or not words(job["title"]) or not employer(job["company"]):
        raise ValueError("Include a supported source, company and job title.")
    host = urlsplit(canonical(job["url"])).hostname
    if not job["url"].startswith("https://"):
        raise ValueError("Only HTTPS job links are accepted.")
    for name in SOCIAL:
        if host == f"{name}.com" or host.endswith(f".{name}.com"):
            job["source"] = name
    skills = raw.get("required_skills") or []
    if not isinstance(skills, list) or len(skills) > 100 or not all(isinstance(x, str) for x in skills):
        raise ValueError("Expected a list of skills.")
    job["required_skills"] = json.dumps(skills)
    for key in ("min_years", "max_years", "salary"):
        number = raw.get(key)
        if number not in (None, ""):
            number = float(number)
            if not math.isfinite(number) or number < 0:
                raise ValueError("Invalid numeric requirement")
        job[key] = number if number != "" else None
    return job


def keys(job, aliases):
    link = canonical(job["url"])
    host = urlsplit(link).hostname
    source = job["source"]
    name = employer(job["company"])
    job["company_key"] = {employer(k): employer(v) for k, v in aliases.items()}.get(name, name)
    job["title_key"] = normalize(job["title"], TITLES)
    job["location_key"] = city(job["location"])
    desc = words(job["description"])
    job["description_key"] = hashlib.sha256(desc.encode()).hexdigest() if len(desc) >= 100 else ""
    # Board IDs are scoped to the employer. Social network IDs are global to the platform.
    namespace = source if source in SOCIAL else f"{source}:{job['company_key']}"
    if source in ("manual", "company"):
        namespace += ":" + host
    job["namespace"] = namespace
    identities = {"url:" + link: "Canonical URL"}
    if job["external_id"]:
        identities[f"id:{namespace}:{job['external_id'].casefold()}"] = "Posting ID"
    return identities


def compare(job, old):
    """Return a confidence tier and human-readable evidence; never auto-merge fuzzy results."""
    exact_company = job["company_key"] == old["company_key"]
    exact_description = bool(job["description_key"]) and job["description_key"] == old["description_key"]
    if not exact_company and (
        not exact_description or fuzz.ratio(job["company_key"], old["company_key"]) < 82
    ):
        return 0, ""
    a, b = job["title_key"], old["title_key"]
    title_similarity = fuzz.token_sort_ratio(a, b)
    same_city = job["location_key"] == old["location_key"] and bool(job["location_key"])
    distinct_ids = (
        job["namespace"] == old["namespace"]
        and job["external_id"]
        and old["external_id"]
        and job["external_id"].casefold() != old["external_id"].casefold()
    )
    if title_similarity < 74 and not exact_description:
        return 0, ""
    if exact_company and a == b and same_city and not distinct_ids:
        return 2, "Company, normalized title and location"
    if exact_description and title_similarity >= 74:
        return 1, "Same description and similar role"
    if (
        not same_city
        and job["location_key"]
        and old["location_key"]
        and (
            title_similarity < 90 or fuzz.token_set_ratio(job["location_key"], old["location_key"]) < 90
        )
    ):
        return 0, ""
    if title_similarity >= 93 or (title_similarity >= 80 and same_city):
        return 1, "Similar title or conflicting requisition IDs"
    if job["description_key"] and old["description_key"]:
        score = fuzz.token_sort_ratio(words(job["description"])[:4000], words(old["description"])[:4000])
        if score >= 84:
            return 1, f"Similar job description ({round(score)}%)"
    return 0, ""


def _enrich_alert(db, job_id, job, stamp):
    """Fill an incomplete social lead only. Never use user input to enable a company submit."""
    if not job["description"]:
        return False
    original = db.execute(
        """SELECT * FROM records WHERE id=? AND source IN ('linkedin','naukri')
        AND description='' AND status IN ('queued','processing','review')
        AND submit_started IS NULL AND user_decided=0""",
        (job_id,),
    ).fetchone()
    if not original:
        return False
    db.execute(
        """UPDATE jobs SET description=?,description_key=?,location=?,location_key=?,
               company=?,company_key=? WHERE id=?""",
        (
            job["description"],
            job["description_key"],
            original["location"] or job["location"],
            original["location_key"] or job["location_key"],
            job["company"]
            if original["company"].startswith("Employer unlisted")
            else original["company"],
            job["company_key"]
            if original["company"].startswith("Employer unlisted")
            else original["company_key"],
            job_id,
        ),
    )
    db.execute(
        """UPDATE applications SET status='queued',claim=NULL,updated=?,reason='Details added'
               WHERE job_id=?""",
        (stamp, job_id),
    )
    event(db, "queued", "Full posting added to the original alert", job_id, stamp)
    return True


def _hold_conflict(db, ids, stamp):
    # The landing URL and source ID bridge two existing records. Never retry a past
    # attempt. Prefer to preserve the record furthest along, stop any second worker.
    records = [db.execute("SELECT * FROM records WHERE id=?", (i,)).fetchone() for i in ids]
    records.sort(key=lambda r: (not (r["submit_started"] or r["applied_at"]), r["id"]))
    keep = records[0]["id"]
    for other in records[1:]:
        held = db.execute(
            """UPDATE applications SET status='possible_duplicate',claim=NULL,
            reason='A new posting links two existing jobs',updated=?
            WHERE job_id=? AND submit_started IS NULL AND user_decided=0
            AND status IN ('queued','processing','review','error','skipped')""",
            (stamp, other["id"]),
        )
        if held.rowcount:
            db.execute("UPDATE jobs SET possible_match=? WHERE id=?", (keep, other["id"]))
    return keep


def ingest(db, raw, aliases=None, when=None):
    job = clean_job(raw)
    identities = keys(job, aliases or {})
    stamp = when or now()
    with transaction(db):
        matches = []
        for key, evidence in identities.items():
            row = db.execute("SELECT job_id FROM identities WHERE key=?", (key,)).fetchone()
            if row:
                matches.append((2, row[0], evidence))
        if not matches:
            # Check every candidate in the employer block, including historic applications.
            candidates = db.execute(
                """SELECT * FROM jobs WHERE company_key=? OR
                (description_key=? AND description_key!='') ORDER BY id""",
                (job["company_key"], job["description_key"]),
            )
            for candidate in candidates:
                tier, reason = compare(job, candidate)
                if tier == 2 and job["external_id"]:
                    # This ID did not hit above. Any prior ID in that same namespace
                    # is a different requisition, even if we saw it as a secondary alias.
                    prefix = f"id:{job['namespace']}:"
                    if db.execute(
                        """SELECT 1 FROM identities WHERE job_id=? AND
                        substr(key,1,length(?))=?""",
                        (candidate["id"], prefix, prefix),
                    ).fetchone():
                        tier, reason = 1, "Different requisition ID on the same board"
                if tier:
                    matches.append((tier, candidate["id"], reason))
                    if tier == 2:
                        break
        tier, target, reason = max(matches, default=(0, None, "New posting"), key=lambda x: x[0])
        if tier == 2:
            job_id = target
            exact_ids = {m[1] for m in matches if m[0] == 2}
            if len(exact_ids) > 1:
                job_id = _hold_conflict(db, exact_ids, stamp)
                reason = "Conflicting URL and posting ID • suppressed"
                event(db, "conflict", reason, job_id, stamp)
            elif _enrich_alert(db, job_id, job, stamp):
                reason += " • description added"
            db.execute("UPDATE jobs SET last_seen=max(last_seen,?) WHERE id=?", (stamp, job_id))
            status = db.execute("SELECT status FROM applications WHERE job_id=?", (job_id,)).fetchone()[
                0
            ]
        else:
            job.update(found=stamp, last_seen=stamp, possible_match=target)
            columns = ",".join(job)
            params = ",".join(":" + k for k in job)
            job_id = db.execute(f"INSERT INTO jobs({columns}) VALUES({params})", job).lastrowid
            status = "possible_duplicate" if tier else "queued"
            db.execute(
                "INSERT INTO applications(job_id,status,updated,reason) VALUES(?,?,?,?)",
                (job_id, status, stamp, reason),
            )
            event(db, status, reason, job_id, stamp)
        db.executemany("INSERT OR IGNORE INTO identities VALUES(?,?)", [(k, job_id) for k in identities])
        db.execute(
            "INSERT INTO sightings(job_id,source,url,seen,reason,duplicate) VALUES(?,?,?,?,?,?)",
            (job_id, job["source"], job["url"], stamp, reason, int(tier == 2)),
        )
        return {"id": job_id, "status": status, "duplicate": tier == 2}
