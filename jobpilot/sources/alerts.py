"""Read selected job alerts. Never open the linked websites or handle verification codes."""

import base64
import json
import re
import subprocess
import sys
from collections import OrderedDict
from email.utils import getaddresses
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
SENDERS = {
    "jobalerts-noreply@linkedin.com": "linkedin",
    "jobs-noreply@linkedin.com": "linkedin",
    "jobs-listings@linkedin.com": "linkedin",
    "naukrialerts@naukri.com": "naukri",
}
PHRASES = ("job alert", "job alerts", "new jobs", "jobs matching", "jobs you might like")
# Some official alerts put only the employer and job title in the subject.
# Require a recognized alert label as well as the address and DMARC check for those.
TITLE_SUBJECTS = {
    "linkedin": (
        {"linkedin job alerts", "linkedin jobs"},
        ("engineer", "developer", "analyst", "scientist", "hiring", "job at", "other jobs"),
    ),
    "naukri": ({"naukri jobmail", "naukri job alerts"}, ("jobmail",)),
}
SUBJECTS = PHRASES + tuple(s for _, terms in TITLE_SUBJECTS.values() for s in terms)
QUERY = (
    "newer_than:1d {"
    + " ".join("from:" + s for s in SENDERS)
    + "} {"
    + " ".join(f'subject:"{s}"' for s in SUBJECTS)
    + "}"
)
_SEEN = OrderedDict()  # IDs only. Persistent job identity is enforced in SQLite.


def _check_scopes(credentials):
    if set(credentials.granted_scopes or credentials.scopes or ()) != {SCOPE}:
        raise ValueError("Grant only Gmail read-only access.")


def authorize_gmail(get_secret, set_secret, client_json=None):
    """Interactive setup only. A scheduled read never opens an authorization prompt."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    raw = client_json or get_secret("gmail_client")
    info = json.loads(raw or "{}")
    app = info.get("installed", {})
    if (
        app.get("auth_uri")
        not in {
            "https://accounts.google.com/o/oauth2/auth",
            "https://accounts.google.com/o/oauth2/v2/auth",
        }
        or app.get("token_uri") != "https://oauth2.googleapis.com/token"
    ):
        raise ValueError("Use a Google Desktop OAuth client JSON.")
    flow = InstalledAppFlow.from_client_config(
        {"installed": app}, [SCOPE], autogenerate_code_verifier=True
    )
    credentials = flow.run_local_server(
        host="127.0.0.1", port=0, timeout_seconds=180, prompt="consent", access_type="offline"
    )
    _check_scopes(credentials)
    if not credentials.refresh_token:
        raise ValueError("Gmail did not grant offline access.")
    set_secret("gmail_client", raw)
    set_secret("gmail_token", credentials.to_json())


def _messages(get_secret, set_secret):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    saved = json.loads(get_secret("gmail_token") or "{}")
    if set(saved.get("scopes", [])) != {SCOPE}:
        raise ValueError("Run gmail-auth for read-only access.")
    credentials = Credentials.from_authorized_user_info(saved, [SCOPE])
    if not credentials.valid:
        credentials.refresh(Request())
        _check_scopes(credentials)
        set_secret("gmail_token", credentials.to_json())
    return build("gmail", "v1", credentials=credentials, cache_discovery=False).users().messages()


def _allowed(payload):
    headers = {}
    for h in payload["headers"]:
        headers.setdefault(h["name"].lower(), []).append(h["value"])
    addresses = getaddresses(headers.get("from", []))
    if len(addresses) != 1 or len(headers.get("subject", [])) != 1:
        return None
    name, address = addresses[0]
    source = SENDERS.get(address.lower())
    subject = " ".join(headers["subject"][0].casefold().split())
    if not source or re.search(
        r"^(?:re|fw|fwd)\s*:|\b(?:otp|verify|verification|security|password|codes?|"
        r"passcode|sign[ -]?in|login|one[ -]?time|authenticate|authentication|2fa|mfa)\b",
        subject,
    ):
        return None
    labels, title_terms = TITLE_SUBJECTS[source]
    phrases = PHRASES + title_terms if name.strip().casefold() in labels else PHRASES
    if not any(re.search(r"\b" + re.escape(s) + r"\b", subject) for s in phrases):
        return None
    # Require Gmail's own authentication result, in addition to the exact From address.
    auth = headers.get("authentication-results", [""])[0].strip().lower()
    if not re.match(r"mx\.google\.com\s*;", auth) or not re.search(
        rf"\bdmarc=pass\b[^;]*\bheader\.from={source}\.com(?=\s|;|$)", auth
    ):
        return None
    return source


def _body_parts(node, depth=0):
    if depth > 8 or node.get("filename"):
        return
    mime = node.get("mimeType", "")
    if mime in {"text/html", "text/plain"}:
        raw = node.get("body", {}).get("data", "")
        if 0 < len(raw) < 2_000_000:
            yield mime, base64.urlsafe_b64decode(raw + "===").decode("utf-8", errors="replace")
    elif mime.startswith("multipart/"):
        for part in node.get("parts", []):
            yield from _body_parts(part, depth + 1)


def _direct_link(source, url):
    """Rebuild direct URLs, removing email IDs, redirects and tracking tokens."""
    try:
        p = urlsplit(url)
    except ValueError:
        return None
    if p.scheme != "https" or p.netloc not in (f"{source}.com", f"www.{source}.com", f"in.{source}.com"):
        return None
    if source == "linkedin":
        match = re.fullmatch(r"/(?:comm/)?jobs/view/(?:[\w%-]+-)?(\d+)/?", p.path)
        if match:
            return match[1], "https://www.linkedin.com/jobs/view/" + match[1]
    elif source == "naukri":
        match = re.fullmatch(r"/job-listings-[\w%-]+-(\d+)/?", p.path)
        if match:
            return match[1], "https://www.naukri.com" + p.path.rstrip("/")


def _links(mime, body):
    if mime == "text/html":
        page = BeautifulSoup(body, "html.parser")
        for anchor in page.select("a[href]"):
            lines = list(anchor.stripped_strings)
            if lines:
                yield anchor["href"], lines
    else:
        context = []
        for line in body.splitlines():
            if not line.strip():
                context = []
                continue
            urls = re.findall(r'https://[^\s<>"\']+', line)
            for url in urls:
                label = line.partition(url)[0].strip(" :-")
                if label.lower() in ("", "view job", "apply"):
                    yield url, context[-3:]
                else:
                    yield url, [label]
            context = [] if urls else [*context[-2:], line.strip()]


def _parse_alert(source, parts):
    records = {}
    for mime, body in parts:
        for url, lines in _links(mime, body):
            direct = _direct_link(source, url)
            if not direct or not lines:
                continue
            uid, link = direct
            title = lines[0].removeprefix("LinkedIn: ").strip()
            if not title or title.lower() in ("view job", "apply", "apply now", "view & apply"):
                continue
            company = lines[1] if len(lines) >= 2 else ""
            location = lines[2] if len(lines) >= 3 else ""
            # LinkedIn cards put the employer and location on a single line.
            # Later lines contain badges such as "Actively recruiting".
            card = re.split(r"\s+·\s+", company, maxsplit=1) if source == "linkedin" else []
            if len(card) == 2:
                company, location = card
            elif " at " in title:
                title, company = title.rsplit(" at ", 1)
            if uid in records and not company:
                continue
            records[uid] = {
                "source": source,
                "external_id": uid,
                "url": link,
                "title": title.strip()[:240],
                "company": company.strip()[:200] or f"Employer unlisted ({source} {uid})",
                "location": location.strip()[:240],
                "description": "",
            }
    yield from records.values()


def gmail_jobs(get_secret, set_secret):
    api = _messages(get_secret, set_secret)
    result = api.list(
        userId="me", q=QUERY, maxResults=50, includeSpamTrash=False, fields="messages(id)"
    ).execute()
    for item in result.get("messages", []):
        mid = item["id"]
        if mid in _SEEN:
            continue
        metadata = api.get(
            userId="me",
            id=mid,
            format="metadata",
            metadataHeaders=["From", "Subject", "Authentication-Results"],
            fields="payload(headers)",
        ).execute()
        source = _allowed(metadata["payload"])
        if source:
            message = api.get(userId="me", id=mid, format="full", fields="payload").execute()
            yield from _parse_alert(source, _body_parts(message["payload"]))
        _SEEN[mid] = True
        if len(_SEEN) > 1024:
            _SEEN.popitem(last=False)


# Best effort on versions of macOS exposing banner static text. Never click, open, or dismiss.
_BANNERS = """
set linesOut to ""
tell application "System Events"
    tell process "NotificationCenter"
        if not (exists window 1) then return ""
        set banners to groups of UI element 1 of scroll area 1 of group 1 of window 1
        repeat with banner in banners
            set labels to value of static texts of banner
            if (count of labels) > 0 and item 1 of labels contains "LinkedIn" then
                repeat with labelText in labels
                    if labelText contains "linkedin.com/jobs/view/" then
                        set linesOut to linesOut & labelText & linefeed
                    end if
                end repeat
            end if
        end repeat
    end tell
end tell
return linesOut
"""


def notification_jobs():
    if sys.platform != "darwin":
        raise OSError("Only available on macOS.")
    result = subprocess.run(
        ["/usr/bin/osascript", "-e", _BANNERS], capture_output=True, text=True, timeout=5, check=True
    )
    yield from _parse_alert("linkedin", [("text/plain", result.stdout)])
