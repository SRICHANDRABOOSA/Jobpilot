"""Narrow, opt-in adapter for single-page, same-origin company application forms."""

import json
import re
from pathlib import Path
from urllib.parse import urlsplit

from .config import get_secret, origin, set_secret

COMPANY = {"company", "greenhouse", "lever", "workday"}
PROFILE_KEYS = {"name", "email", "phone", "location", "years"}
SOCIAL_HOST = re.compile(r"(?:^|\.)(?:linkedin|naukri|lnkd|naukriindia)\.", re.IGNORECASE)


def _allowed_url(url, site):
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        prefix = site["path_prefix"]
        expected = origin(site["origin"])
        return (
            parsed.scheme == "https"
            and "https://" + parsed.netloc == expected == site["origin"]
            and host.isascii()
            and "." in host
            and not host.endswith((".", ".local", ".localhost"))
            and not host.split(".")[-1].isdigit()
            and not SOCIAL_HOST.search(host)
            and prefix.startswith("/")
            and prefix.endswith("/")
            and parsed.path.startswith(prefix)
            and not re.search(r"\\|[\x00-\x20]", url)
            and not re.search(r"(?i)%(?:25|2e|2f|5c)|(?:^|/)\.{1,2}(?:/|$)", parsed.path)
        )
    except (AttributeError, KeyError, TypeError, ValueError):
        return False


def resolve_site(job, config):
    """Return only a single unambiguous mapping. Manual links can only get a fill packet."""
    forms = config.get("forms", {})
    if (
        config.get("mode") != "live"
        or forms.get("enabled") is not True
        or job.get("source") not in COMPANY | {"manual"}
        or job.get("possible_match")
        or not job.get("company")
    ):
        return None
    matches = [
        site
        for site in forms.get("sites", [])
        if isinstance(site, dict)
        and site.get("company") == job["company"]
        and _allowed_url(job.get("url", ""), site)
    ]
    return matches[0] if len(matches) == 1 else None


def packet_fields(job, profile, answers, config):
    """Release only explicitly mapped fields. Missing answers require a person."""
    site = resolve_site(job, config)
    if not site or not isinstance(site.get("fields"), dict):
        return None
    selectors = [site.get("form"), site.get("resume"), *site["fields"].values()]
    if not all(isinstance(s, str) and s.strip() for s in selectors) or len(set(selectors)) != len(
        selectors
    ):
        return None
    fields = {}
    for key, selector in site["fields"].items():
        value = (profile if key in PROFILE_KEYS else answers).get(key)
        if value is None or not str(value).strip():
            return None
        fields[selector] = str(value).strip()
    if not fields:
        return None
    return {"fields": fields, "resume_selector": site["resume"], "form_selector": site["form"]}


class _Stop(Exception):
    """Contains only safe, user-facing messages."""


class _Challenge(_Stop):
    pass


_CHALLENGE = r"""() => {
  const words = /captcha|\botp\b|one[- ]time (?:pass|code)|verification code|two[- ](?:factor|step)|verify (?:your|you|that)|security check|are you (?:a )?(?:human|robot)|access denied|unusual traffic|too many requests|already applied/i;
  const markers = /captcha|turnstile|challenge-platform|one-time-code|otp|verification[-_ ]?code|security[-_ ]?code/i;
  return words.test(document.title + " " + document.body.innerText)
    || Array.from(document.querySelectorAll('input,textarea,iframe,script[src],[class],[id]')).some(el =>
      [el.id,el.className,el.name,el.src,el.autocomplete,el.title,el.placeholder].some(t => markers.test(t)))
    || !!document.querySelector("[data-sitekey],iframe,dialog[open]");
}"""


def _check(page, site):
    if not _allowed_url(page.url, site):
        raise _Stop("Page moved outside the approved job path.")
    if page.evaluate(_CHALLENGE):
        raise _Challenge("Verification or a site safeguard needs your attention. Check the site.")


def _inspect(page, form, selectors, *, ready=False):
    """Reject extra controls, changed forms, bad native validation and hidden duplicates."""
    ok = page.evaluate(
        """({form, selectors, ready}) => {
          const [f, ...others] = document.querySelectorAll(form);
          if (others.length || !(f instanceof HTMLFormElement) || f.method !== 'post'
              || new URL(f.action).origin !== location.origin || f.noValidate
              || !['', '_self'].includes(f.target) || f.querySelector('[contenteditable]')) return false;
          const fields = selectors.map(s => {
            const nodes = f.querySelectorAll(s);
            return nodes.length === 1 ? nodes[0] : null;
          });
          if (fields.includes(null) || new Set(fields).size !== fields.length) return false;
          if (fields.some(el => el.form !== f || !el.name || el.disabled || el.readOnly)) return false;
          return Array.from(f.elements).every(el =>
            ['hidden', 'submit', 'button', 'fieldset', 'reset'].includes(el.type) || fields.includes(el))
            && (!ready || f.checkValidity());
        }""",
        {"form": form, "selectors": selectors, "ready": ready},
    )
    if not ok:
        raise _Stop("Unmapped fields, invalid answers or unexpected form settings. Complete manually.")


def _submit_action(button):
    action = button.evaluate("""el => {
        const f = el.form;
        if (!f || el.type !== 'submit' || el.disabled || el.formNoValidate ||
            ['formaction','formmethod','formtarget','formenctype'].some(a => el.hasAttribute(a))
            || new URL(f.action).origin !== location.origin || f.method !== 'post') return null;
        return f.action;
    }""")
    if not action:
        raise _Stop("Unrecognized submit control. Check this form manually.")
    return action


class _Network:
    """Allow at most one native POST per authorized action. Unexpected writes stop the flow."""

    def __init__(self, site):
        self.site = site
        self.action = None
        self.stopped = False
        self.post_status = None

    def response(self, response):
        if response.request.method == "POST":
            self.post_status = response.status

    def stop_redirects(self, page):
        """Stop HTTP redirects before Chromium can replay a native POST with a file."""
        session = page.context.new_cdp_session(page)

        def inspect_response(event):
            result = {"requestId": event["requestId"]}
            if 300 <= event.get("responseStatusCode", 0) < 400:
                self.stopped = True
                session.send("Fetch.failRequest", result | {"errorReason": "Aborted"})
            else:
                session.send("Fetch.continueRequest", result)

        session.on("Fetch.requestPaused", inspect_response)
        session.send(
            "Fetch.enable", {"patterns": [{"resourceType": "Document", "requestStage": "Response"}]}
        )

    def route(self, route):
        req = route.request
        if req.method == "GET" and (not req.is_navigation_request() or _allowed_url(req.url, self.site)):
            return route.continue_()
        if req.method == "POST" and req.is_navigation_request() and req.url == self.action:
            self.action = None
            return route.continue_()
        self.stopped = True
        return route.abort()

    def click(self, page, button):
        action = _submit_action(button)
        _check(page, self.site)
        if self.stopped or not _allowed_url(action, self.site):
            raise _Stop("Unexpected navigation or form write. Check the site manually.")
        self.action = action
        self.post_status = None
        button.click()
        if self.post_status in (401, 403, 429):
            raise _Challenge("Access denied or rate limited. Check the site manually.")
        if self.action or self.stopped or not self.post_status or not 200 <= self.post_status < 300:
            raise _Stop("Unexpected form response. Verify the result manually.")


def _login(page, site, credentials, network):
    login = site["login"]
    if not credentials or not all(credentials):
        raise _Stop("Configure the approved site account in Keychain first.")
    success = page.locator(login["success"])
    if success.is_visible():
        return
    form = login["form"]
    _inspect(page, form, [login["username"], login["password"]])
    target = page.locator(form)
    user = target.locator(login["username"])
    password = target.locator(login["password"])
    if password.get_attribute("type") != "password" or user.evaluate(
        "e=>!['text','email'].includes(e.type)"
    ):
        raise _Stop("Unexpected sign-in fields.")
    _check(page, site)
    user.fill(credentials[0])
    _check(page, site)
    password.fill(credentials[1])
    network.click(page, target.locator(login["button"]))
    _check(page, site)
    success.wait_for(state="visible")


def _session_key(site, username):
    return "session:" + site["origin"] + ":" + username


def _fill(page, site, packet, resume_path):
    form = packet["form_selector"]
    fields = packet["fields"]
    selectors = [*fields, packet["resume_selector"]]
    target = page.locator(form)
    target.wait_for(state="visible")
    if target.evaluate("f=>f.enctype !== 'multipart/form-data'"):
        raise _Stop("Form upload encoding not supported.")
    _check(page, site)
    _inspect(page, form, selectors)
    for selector, value in fields.items():
        field = target.locator(selector)
        kind = field.evaluate("el => el.type")
        _check(page, site)
        if kind == "select-one":
            field.select_option(value=value)
        elif kind in {"text", "textarea", "email", "url", "number", "tel"}:
            field.fill(value)
        else:
            raise _Stop("This question needs your input.")
    _check(page, site)
    file = target.locator(packet["resume_selector"])
    if not file.is_visible() or file.get_attribute("type") != "file":
        raise _Stop("Check the résumé field on the company site.")
    file.set_input_files(resume_path)
    _check(page, site)
    _inspect(page, form, selectors, ready=True)
    if any(target.locator(k).input_value() != v for k, v in fields.items()) or not file.evaluate(
        "e=>e.files.length === 1 && !!e.files[0].size"
    ):
        raise _Stop("The site changed the answers. Review the form manually.")


def prepare(
    job: dict,
    profile: dict,
    answers: dict,
    resume_path: Path,
    config: dict,
    *,
    submit: bool = False,
    credentials: tuple[str, str] | None = None,
) -> dict:
    """Run one isolated browser attempt. Never retry or infer success from a click."""
    site = resolve_site(job, config)
    packet = packet_fields(job, profile, answers, config)
    if not site or not packet or job["source"] not in COMPANY:
        return {"status": "review", "reason": "No eligible company form or a saved answer is missing."}
    if submit and not (
        submit is True
        and config["forms"].get("auto_submit") is True
        and site.get("auto_submit") is True
        and site.get("success")
        and site.get("submit_button")
    ):
        return {"status": "review", "reason": "Automatic submission is disabled or incompletely mapped."}

    attempted = False
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                channel=config["forms"].get("channel"), headless=True, chromium_sandbox=True
            )
            context = browser.new_context(accept_downloads=False, service_workers="block")
            network = _Network(site)
            context.route("**/*", network.route)
            context.on("response", network.response)
            context.set_default_timeout(8000)
            login = site.get("login")
            session = credentials and login and login.get("reuse_session") is True
            if session:
                saved = get_secret(_session_key(site, credentials[0]))
                if saved:
                    context.add_cookies(json.loads(saved))
            page = context.new_page()
            network.stop_redirects(page)
            try:
                result = page.goto(job["url"], wait_until="domcontentloaded", timeout=20000)
                if not result or result.status in (401, 403, 429):
                    raise _Challenge("Access denied or rate limited. Check the site manually.")
                if not result.ok or page.url != job["url"]:
                    raise _Stop("The job URL changed or is unavailable.")
                _check(page, site)
                if login:
                    _login(page, site, credentials, network)
                    if session:
                        cookies = [
                            c
                            for c in context.cookies()
                            if c["secure"] and c["domain"] == urlsplit(site["origin"]).hostname
                        ]
                        set_secret(_session_key(site, credentials[0]), json.dumps(cookies))
                if page.url != job["url"]:
                    raise _Stop("The site moved to a different page after login. Review manually.")
                _fill(page, site, packet, resume_path)
                if network.stopped:
                    raise _Stop("Unexpected form behavior. Check the site manually.")
                if not submit:
                    return {
                        "status": "review",
                        "reason": "Test fill completed. Browser closed without submitting.",
                    }
                success = page.locator(site["success"])
                if success.is_visible():
                    raise _Stop("Confirmation already present. Verify the application manually.")
                button = page.locator(site["form"]).locator(site["submit_button"])
                _submit_action(button)
                _check(page, site)
                attempted = True
                network.click(page, button)
                _check(page, site)
                success.wait_for(state="visible")
                _check(page, site)
                return {
                    "status": "submitted",
                    "reason": "Company site displayed the configured confirmation.",
                }
            except Exception:
                if page.url and _allowed_url(page.url, site) and page.evaluate(_CHALLENGE):
                    raise _Challenge(
                        "Verification or a site safeguard needs your attention. Check the site."
                    )
                raise
            finally:
                browser.close()
    except _Challenge as exc:
        return {
            "status": "blocked",
            "reason": str(exc) + (" Verify submission status." if attempted else ""),
        }
    except Exception as exc:  # noqa: BLE001 - Browser errors may contain personal data.
        if attempted:
            return {
                "status": "uncertain",
                "reason": "Submission could not be confirmed. Check before retrying.",
            }
        reason = (
            str(exc)
            if isinstance(exc, _Stop)
            else "Check browser installation, mapping and site access."
        )
        return {"status": "review", "reason": reason}
