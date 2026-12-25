"""Bounded reads of configured career boards, without credentials or cross-origin redirects."""

import html
import ipaddress
import json
import re
import socket
from urllib.parse import unquote, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup

AGENT = "Jobpilot/1.0"
DENIED = ("local", "localhost", "internal")


class FeedStopped(Exception):
    """Safe, static status for the dashboard."""


def _host(url):
    p = urlsplit(url)
    host = p.hostname
    if (
        p.scheme != "https"
        or not host
        or p.netloc != host
        or "." not in host
        or len(host) > 253
        or not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host)
        or re.search(r"(?:^|\.)(?:linkedin|lnkd|naukri|naukriindia)\.", host)
        or any(host == s or host.endswith("." + s) for s in DENIED)
        or any(c.isspace() or ord(c) < 32 or c == "\\" for c in url)
    ):
        raise FeedStopped("Only permitted public HTTPS company hosts are supported.")
    return host


def _read(url, *, payload=None, robots=False):
    host = _host(url)
    for entry in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM):
        if not ipaddress.ip_address(entry[4][0]).is_global:
            raise FeedStopped("Only public hosts are supported.")
    with requests.Session() as session:
        # Do not implicitly pick up .netrc credentials or a user's logged-in session.
        session.trust_env = False
        with session.request(
            "POST" if payload is not None else "GET",
            url,
            json=payload,
            headers={"User-Agent": AGENT},
            allow_redirects=False,
            stream=True,
            timeout=(5, 12),
        ) as res:
            if robots and res.status_code == 404:
                return ""
            if res.status_code != 200:
                raise FeedStopped(f"HTTP {res.status_code}. Check access before continuing.")
            content = bytearray()
            for chunk in res.iter_content(65536):
                content.extend(chunk)
                if len(content) > 16 * 1024 * 1024:
                    raise FeedStopped("Feed exceeds 16 MiB.")
    text = content.decode("utf-8-sig", errors="replace")
    if re.search(
        r"(?i)verify you are human|cf-chl-|cf-turnstile|h-captcha|g-recaptcha|"
        r"<title>[^<]*(?:captcha|access denied|just a moment)|enter (?:the )?one.time code",
        text,
    ):
        raise FeedStopped("Verification required. Open the site manually.")
    return text


def _permitted_reader(base):
    """Read robots once for a configured HTML or Workday board. Fail closed on fetch errors."""
    host = _host(base)
    rules = RobotFileParser()
    rules.parse(_read("https://" + host + "/robots.txt", robots=True).splitlines())

    def read(url, **kwargs):
        if _host(url) != host or not rules.can_fetch(AGENT, url):
            raise FeedStopped("Link outside configured site or disallowed by robots.txt.")
        # Avoid conflicting with per-site pacing. A normal cycle reads multiple details.
        if rules.crawl_delay(AGENT) or rules.request_rate(AGENT):
            raise FeedStopped("Site sets request pacing. Use an approved feed instead.")
        return _read(url, **kwargs)

    return read


def _plain(value):
    return BeautifulSoup(html.unescape(value or ""), "html.parser").get_text(" ", strip=True)


def _job(board, url, uid, title, location, description):
    _host(url)
    return {
        "source": board["source"],
        "company": board["company"],
        "title": title,
        "url": url,
        "external_id": str(uid or ""),
        "location": location or "",
        "description": description,
    }


def _board_id(board):
    value = board["board"]
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", value) or not any(c.isalnum() for c in value):
        raise FeedStopped("Provide the board identifier without a host or path.")
    return value


def _workday_endpoint(url):
    host = _host(url)
    domain = re.fullmatch(r"([a-z0-9-]+)\.wd\d+\.myworkdayjobs\.com", host)
    path = re.fullmatch(r"/(?:[a-zA-Z]{2,3}-[a-zA-Z]{2}/)?([a-zA-Z0-9_-]+)", urlsplit(url).path)
    if not domain or not path or "?" in url or "#" in url:
        raise FeedStopped("Use the public Workday board URL, including the site name.")
    return f"https://{host}/wday/cxs/{domain[1]}/{path[1]}"


def validate_board(source: str, company: str, board: str, region: str = "") -> dict:
    """Build one settings entry without contacting a provider or resolving DNS."""
    if not all(isinstance(field, str) for field in (source, company, board, region)):
        raise ValueError("Provide a source, company and board.")
    source, region = source.strip().lower(), region.strip().lower()
    company, board = company.strip(), board.strip()
    if not company.isprintable() or len(company) > 200 or not any(c.isalnum() for c in company):
        raise ValueError("Enter a company name of up to 200 characters.")
    if source not in ("greenhouse", "lever", "workday", "company"):
        raise ValueError("Choose a supported company source.")
    entry = {"source": source, "company": company}
    if region == "eu" and source == "lever":
        entry["region"] = "eu"
    elif region not in ("", "global"):
        raise ValueError("Only Lever supports the EU region.")
    try:
        if source in ("greenhouse", "lever"):
            entry["board"] = _board_id({"board": board})
        else:
            if len(board) > 4096 or "?" in board or "#" in board:
                raise ValueError("Enter a public HTTPS board URL without a query or fragment.")
            if source == "workday":
                board = board.rstrip("/")
                _workday_endpoint(board)
            else:
                _host(board)
            entry["url"] = board
    except FeedStopped as exc:
        raise ValueError(str(exc)) from exc
    return entry


def _annual(board, currency, period, amount):
    """Use the guaranteed lower bound only in explicitly configured annual units."""
    if not currency or currency != board.get("salary_currency"):
        return None
    if str(period).casefold() not in ("year", "yearly", "annual", "annually", "per-year"):
        return None
    if type(amount) in (int, float) and 0 < amount < 10**12:
        return amount
    return None


def _greenhouse(board):
    url = f"https://boards-api.greenhouse.io/v1/boards/{_board_id(board)}/jobs?content=true"
    for item in json.loads(_read(url))["jobs"]:
        if item.get("internal_job_id", True) is None:
            continue  # general interest / prospect form
        yield _job(
            board,
            item["absolute_url"],
            item["id"],
            item["title"],
            (item.get("location") or {}).get("name"),
            _plain(item.get("content")),
        )


def _lever(board):
    host = "api.eu.lever.co" if board.get("region") == "eu" else "api.lever.co"
    url = f"https://{host}/v0/postings/{_board_id(board)}?mode=json"
    for item in json.loads(_read(url)):
        parts = [item.get("descriptionPlain") or _plain(item.get("description"))]
        # Required skills frequently appear only in lists, outside the top-level description.
        for group in item.get("lists", []):
            parts.extend([group.get("text", ""), _plain(group.get("content"))])
        parts.append(item.get("additionalPlain") or _plain(item.get("additional")))
        salary = item.get("salaryRange") or {}
        job = _job(
            board,
            item["hostedUrl"],
            item["id"],
            item["text"],
            (item.get("categories") or {}).get("location"),
            "\n".join(filter(None, parts)),
        )
        job["salary"] = _annual(board, salary.get("currency"), salary.get("interval"), salary.get("min"))
        yield job


def _workday(board):
    url = board["url"].rstrip("/")
    endpoint = _workday_endpoint(url)
    read = _permitted_reader(url)
    query = {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": board.get("search", "")}
    items = json.loads(read(endpoint + "/jobs", payload=query))["jobPostings"]
    for item in items[:20]:
        part = item["externalPath"]
        if (
            not part.startswith("/job/")
            or ".." in unquote(part)
            or any(c in unquote(part) for c in "?#\\")
        ):
            raise FeedStopped("Unexpected Workday detail path.")
        detail = json.loads(read(endpoint + part))["jobPostingInfo"]
        yield _job(
            board,
            url + part,
            detail.get("jobReqId") or part.rsplit("_", 1)[-1],
            detail.get("title") or item["title"],
            detail.get("location") or item.get("locationsText"),
            _plain(detail.get("jobDescription")),
        )


def _postings(value):
    if isinstance(value, list):
        for item in value:
            yield from _postings(item)
    elif isinstance(value, dict):
        if value.get("@type") == "JobPosting":
            yield value
        for key in ("@graph", "itemListElement", "item", "mainEntity"):
            if key in value:
                yield from _postings(value[key])


def _page_jobs(board, url, page):
    for node in page.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(node.get_text())
        except ValueError:
            continue
        for posting in _postings(data):
            link = urljoin(url, posting.get("url") or url)
            if _host(link) != _host(url):
                continue
            places = posting.get("jobLocation", [])
            locations = []
            for place in places if isinstance(places, list) else [places]:
                address = place.get("address", {}) if isinstance(place, dict) else {}
                if isinstance(address, dict):
                    locations.append(address.get("addressLocality"))
            location = ", ".join(filter(None, locations))
            if posting.get("jobLocationType") == "TELECOMMUTE":
                location = location or "Remote"
            uid = posting.get("identifier")
            job = _job(
                board,
                link,
                uid.get("value") if isinstance(uid, dict) else uid,
                posting["title"],
                location,
                _plain(posting.get("description")),
            )
            salary = posting.get("baseSalary")
            if isinstance(salary, dict) and isinstance(salary.get("value"), dict):
                value = salary["value"]
                job["salary"] = _annual(
                    board,
                    salary.get("currency"),
                    value.get("unitText"),
                    value.get("minValue", value.get("value")),
                )
            yield job


def _company(board):
    url = board["url"]
    read = _permitted_reader(url)
    page = BeautifulSoup(read(url), "html.parser")
    jobs = list(_page_jobs(board, url, page))
    if board.get("link_selector"):
        links = dict.fromkeys(
            urljoin(url, a["href"]) for a in page.select(board["link_selector"]) if a.has_attr("href")
        )
        for link in list(links)[:10]:
            if _host(link) == _host(url) and link != url:
                jobs.extend(_page_jobs(board, link, BeautifulSoup(read(link), "html.parser")))
    if not jobs:
        raise FeedStopped("No static JobPosting data. Check this page manually.")
    yield from jobs


def board_jobs(board):
    adapters = {"greenhouse": _greenhouse, "lever": _lever, "workday": _workday, "company": _company}
    yield from adapters[board["source"]](board)
