"""Offline fixtures only. No Keychain, networking, Gmail or Accessibility required."""

import base64
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from jobpilot.sources import alerts, collect, feeds


def _poll(*boards):
    return list(collect({"mode": "live", "companies": list(boards)}, "feeds", None, None))


@pytest.mark.parametrize("kind", ["feeds", "mail", "notifications"])
def test_missing_mode_never_uses_providers(kind, monkeypatch):
    hook = MagicMock(side_effect=AssertionError("unexpected external read"))
    monkeypatch.setattr(feeds, "_read", hook)
    monkeypatch.setattr(alerts.subprocess, "run", hook)
    enabled = {"enabled": True}
    cfg = {
        "companies": [{"source": "lever", "company": "E", "board": "e"}],
        "gmail": enabled,
        "notifications": enabled,
    }
    assert list(collect(cfg, kind, hook, hook)) == []
    hook.assert_not_called()


def test_validate_boards_without_network(monkeypatch):
    network = MagicMock(side_effect=AssertionError("Validation must be offline"))
    monkeypatch.setattr(feeds, "_read", network)
    monkeypatch.setattr(feeds.socket, "getaddrinfo", network)
    workday = "https://acme.wd5.myworkdayjobs.com/en-US/Careers"
    careers = "https://careers.example.org/openings"
    assert feeds.validate_board("greenhouse", " Acme ", " acme-1 ") == {
        "company": "Acme",
        "source": "greenhouse",
        "board": "acme-1",
    }
    assert feeds.validate_board("lever", "Acme", "acme_2", "EU") == {
        "company": "Acme",
        "source": "lever",
        "board": "acme_2",
        "region": "eu",
    }
    assert feeds.validate_board("workday", "Acme", workday + "/") == {
        "company": "Acme",
        "source": "workday",
        "url": workday,
    }
    assert feeds.validate_board("company", "Acme", careers) == {
        "company": "Acme",
        "source": "company",
        "url": careers,
    }
    network.assert_not_called()


@pytest.mark.parametrize(
    ("source", "company", "board", "region"),
    [
        ("linkedin", "Acme", "acme", ""),
        ("lever", "  ", "acme", ""),
        ("greenhouse", "A\nB", "acme", ""),
        ("lever", "Acme", "", ""),
        ("lever", "Acme", "acme", "other"),
        ("greenhouse", "Acme", "acme", "eu"),
        ("greenhouse", "Acme", "https://jobs.example.org/acme", ""),
        ("lever", "Acme", "../acme", ""),
        ("workday", "Acme", "https://acme.wd5.myworkdayjobs.com/", ""),
        ("workday", "Acme", "https://acme.wd5.myworkdayjobs.com.evil.org/Careers", ""),
        ("company", "Acme", "https://www.linkedin.com/jobs", ""),
        ("company", "Acme", "https://naukri.com/jobs", ""),
        ("company", "Acme", "https://user:private@example.org/jobs", ""),
        ("company", "Acme", "https://example.org/jobs?token=private", ""),
        ("company", "Acme", "https://127.0.0.1/jobs", ""),
        ("company", "Acme", "http://jobs.example.org", ""),
    ],
)
def test_invalid_board_configuration(source, company, board, region):
    with pytest.raises(ValueError) as error:
        feeds.validate_board(source, company, board, region)
    assert "private" not in str(error.value)


def test_feed_isolation_and_requirements(monkeypatch):
    def read(url):
        if "greenhouse" in url:
            assert "?content=true" in url
            return json.dumps(
                {
                    "jobs": [
                        {
                            "id": 12,
                            "title": "Engineer",
                            "location": {"name": "London"},
                            "absolute_url": "https://boards.greenhouse.io/e/jobs/12",
                            "content": "&lt;p&gt;SQL&lt;/p&gt;",
                        },
                        {"internal_job_id": None},
                    ]
                }
            )
        assert url == "https://api.eu.lever.co/v0/postings/example?mode=json"
        return json.dumps(
            [
                {
                    "id": "abc",
                    "text": "Tech Lead",
                    "descriptionPlain": "Build systems",
                    "hostedUrl": "https://jobs.eu.lever.co/example/abc",
                    "lists": [{"text": "Minimum", "content": "<li>4 years Python</li>"}],
                }
            ]
        )

    monkeypatch.setattr(feeds, "_read", read)
    error, greenhouse, lever = _poll(
        {"source": "lever", "company": "Bad", "board": "secret/feed"},
        {"source": "greenhouse", "board": "example", "company": "E"},
        {"source": "lever", "region": "eu", "board": "example", "company": "E"},
    )
    assert "error" in error and "secret" not in error["error"]
    assert greenhouse["description"] == "SQL"
    assert greenhouse["location"] == "London" and greenhouse["external_id"] == "12"
    assert "4 years Python" in lever["description"]


def test_workday_calls_only_board_and_job(monkeypatch):
    url = "https://acme.wd5.myworkdayjobs.com/en-US/Careers"
    path = "/job/SF/Dev_R123"
    read = MagicMock(
        side_effect=[
            "",
            json.dumps({"jobPostings": [{"title": "Dev", "externalPath": path, "locationsText": "SF"}]}),
            json.dumps({"jobPostingInfo": {"jobDescription": "<p>Python</p>", "jobReqId": "R123"}}),
        ]
    )
    monkeypatch.setattr(feeds, "_read", read)
    (job,) = _poll({"source": "workday", "company": "Acme", "url": url, "search": "Dev"})
    assert read.call_args_list[1].kwargs["payload"]["searchText"] == "Dev"
    assert read.call_args.args[0] == "https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/Careers" + path
    assert job["description"] == "Python" and job["url"] == url + path
    assert job["external_id"] == "R123"


def test_company_same_host_static_job(monkeypatch):
    board = {
        "source": "company",
        "company": "Acme",
        "url": "https://example.org/jobs",
        "link_selector": "a.job",
    }
    read = MagicMock(
        side_effect=[
            "",
            '<a class="job" href="https://elsewhere.org/1">Other</a><a class="job" href="/2">Job</a>',
            (
                '<script type="application/ld+json">{"@graph":[{"@type":"JobPosting","title":"Dev",'
                '"jobLocation":{"address":{"addressLocality":"Mumbai"}},"description":"<p>Python</p>"}]}</script>'
            ),
        ]
    )
    monkeypatch.setattr(feeds, "_read", read)
    (job,) = _poll(board)
    assert job["url"] == "https://example.org/2" and job["location"] == "Mumbai"
    assert read.call_count == 3


@pytest.mark.parametrize(
    "host", ["www.linkedin.com", "naukri.com", "localhost", "127.0.0.1", "abc.local"]
)
def test_prohibited_hosts_are_never_read(host, monkeypatch):
    read = MagicMock()
    monkeypatch.setattr(feeds, "_read", read)
    (error,) = _poll({"source": "company", "company": "Bad", "url": f"https://{host}/jobs"})
    assert "error" in error
    read.assert_not_called()


def test_robots_and_challenge_stop(monkeypatch):
    board = {"source": "company", "company": "E", "url": "https://example.org/blocked"}
    with monkeypatch.context() as m:
        read = MagicMock(return_value="User-agent: *\nDisallow: /blocked")
        m.setattr(feeds, "_read", read)
        assert "disallowed" in _poll(board)[0]["error"]
        assert read.call_count == 1
    monkeypatch.setattr(feeds.socket, "getaddrinfo", lambda *a, **kw: [(0, 0, 0, 0, ("8.8.8.8",))])
    session = MagicMock()
    monkeypatch.setattr(feeds.requests, "Session", session)
    req = session.return_value.__enter__.return_value.request
    result = req.return_value.__enter__.return_value
    result.status_code = 200
    result.iter_content.return_value = [b"<title>CAPTCHA</title>"]
    assert "Verification" in _poll(board)[0]["error"]
    assert req.call_count == 1 and req.call_args.kwargs["allow_redirects"] is False


def test_gmail_filters_before_requesting_body(monkeypatch):
    api = MagicMock()
    monkeypatch.setattr(alerts, "_messages", lambda *_: api)
    monkeypatch.setattr(alerts, "_SEEN", alerts.OrderedDict())
    api.list.return_value.execute.return_value = {"messages": [{"id": str(i)} for i in range(4)]}
    accepted = "LinkedIn Jobs <jobalerts-noreply@linkedin.com>"
    auth = "mx.google.com; dmarc=pass (p=REJECT) header.from=linkedin.com"

    def metadata(sender=accepted, subject="New jobs", authentication=auth):
        return {
            "payload": {
                "headers": [
                    {"name": "From", "value": sender},
                    {"name": "Subject", "value": subject},
                    {"name": "Authentication-Results", "value": authentication},
                ]
            }
        }

    body = b"Engineer\nAcme\nBerlin\nView job: https://www.linkedin.com/comm/jobs/view/1234/?trk=private"
    api.get.return_value.execute.side_effect = [
        metadata("other@example.org"),
        metadata(subject="New jobs OTP"),
        metadata(authentication=""),
        metadata(),
        {
            "payload": {
                "mimeType": "text/plain",
                "body": {"data": base64.urlsafe_b64encode(body).decode()},
            }
        },
    ]
    (job,) = alerts.gmail_jobs(None, None)
    query = api.list.call_args.kwargs["q"]
    assert "newer_than:1d" in query
    assert "from:jobalerts-noreply@linkedin.com" in query
    assert 'subject:"new jobs"' in query
    assert "subject:engineer" in query.lower().replace('"', "")
    assert [c.kwargs["format"] for c in api.get.call_args_list] == ["metadata"] * 4 + ["full"]
    assert api.get.call_args.kwargs["id"] == "3"
    assert job["url"] == "https://www.linkedin.com/jobs/view/1234"
    assert (job["title"], job["company"], job["location"]) == ("Engineer", "Acme", "Berlin")
    assert list(alerts.gmail_jobs(None, None)) == []
    assert len(api.get.call_args_list) == 5


@pytest.mark.parametrize(
    ("sender", "dmarc", "prefix", "expected"),
    [
        ("LinkedIn Job Alerts", "pass", "", "linkedin"),
        ("Random Sender", "pass", "", None),
        ("LinkedIn Job Alerts", "fail", "", None),
        ("LinkedIn Job Alerts", "pass", "Verification: ", None),
        ("LinkedIn Job Alerts", "pass", "OTP: ", None),
        ("LinkedIn Job Alerts", "pass", "Code: ", None),
        ("LinkedIn Job Alerts", "pass", "Re: ", None),
        ("LinkedIn Job Alerts", "pass", "Fwd: ", None),
    ],
)
def test_gmail_linkedin_title_only_alert(sender, dmarc, prefix, expected):
    payload = {
        "headers": [
            {"name": "From", "value": f"{sender} <jobalerts-noreply@linkedin.com>"},
            {"name": "Subject", "value": f"{prefix}Acme Applied AI Engineer"},
            {
                "name": "Authentication-Results",
                "value": f"mx.google.com; dmarc={dmarc} header.from=linkedin.com",
            },
        ]
    }
    assert alerts._allowed(payload) == expected


def test_linkedin_alert_card_uses_employer_and_location_not_badge():
    url = "https://www.linkedin.com/comm/jobs/view/1234/?trk=private"
    html = (
        f'<a href="{url}">Applied AI Engineer</a>'
        f'<a href="{url}"><b>Applied AI Engineer</b>'
        "<span>Acme&nbsp;·&nbsp;Hyderabad, India (Hybrid)</span>"
        "<span>Actively recruiting</span></a>"
        f'<a href="{url}">Apply now</a>'
    )
    (job,) = alerts._parse_alert("linkedin", [("text/html", html)])
    assert job["title"] == "Applied AI Engineer"
    assert job["company"] == "Acme"
    assert job["location"] == "Hyderabad, India (Hybrid)"
    assert job["url"] == "https://www.linkedin.com/jobs/view/1234"


def test_naukri_jobmail_accepts_authenticated_alert_only():
    headers = [
        {"name": "From", "value": "Naukri Jobmail <naukrialerts@naukri.com>"},
        {"name": "Subject", "value": "7 jobs in your JobMail"},
        {"name": "Authentication-Results", "value": "mx.google.com; dmarc=pass header.from=naukri.com"},
    ]
    assert alerts._allowed({"headers": headers}) == "naukri"
    headers[0]["value"] = "Unknown <naukrialerts@naukri.com>"
    assert alerts._allowed({"headers": headers}) is None


def test_naukri_rejects_redirects():
    html = (
        '<a href="https://www.naukri.com/job-listings-qa-911?trk=private">QA at Acme</a>'
        '<a href="https://www.naukri.com.other.org/job-listings-qa-912">QA</a>'
        '<a href="https://www.naukri.com/redirect/to">Apply</a>'
    )
    (job,) = alerts._parse_alert("naukri", [("text/html", html)])
    assert job["url"] == "https://www.naukri.com/job-listings-qa-911"
    assert job["company"] == "Acme"


def test_notification_direct_title(monkeypatch):
    monkeypatch.setattr(alerts.sys, "platform", "darwin")
    monkeypatch.setattr(
        alerts.subprocess,
        "run",
        MagicMock(
            return_value=SimpleNamespace(stdout="Dev at Acme https://www.linkedin.com/jobs/view/42/\n")
        ),
    )
    (job,) = alerts.notification_jobs()
    assert job["external_id"] == "42" and job["company"] == "Acme"


def test_gmail_scope_is_readonly():
    alerts._check_scopes(SimpleNamespace(granted_scopes=None, scopes=[alerts.SCOPE]))
    with pytest.raises(ValueError):
        alerts._check_scopes(SimpleNamespace(granted_scopes=[alerts.SCOPE, "other"]))


def test_only_use_matching_annual_salary():
    from jobpilot.sources.feeds import _annual

    board = {"salary_currency": "INR"}
    assert _annual(board, "INR", "yearly", 900000) == 900000
    assert _annual(board, "USD", "yearly", 900000) is None
    assert _annual(board, "INR", "monthly", 75000) is None
    assert _annual({}, "INR", "yearly", 900000) is None
