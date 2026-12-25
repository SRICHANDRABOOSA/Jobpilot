# Jobpilot

A local Python dashboard and background worker for macOS. Jobpilot uses one live SQLite workspace. It checks configured public sources, keeps real postings, and prepares applications for your review. **Employer forms and automatic submission are off by default.**

## Start here

Run these commands from the project root. The project uses Python 3.11 or newer and pins 3.12 for development.

```sh
uv sync --locked --all-extras
source .venv/bin/activate
python -m jobpilot serve
```

If the virtual environment already exists, activate it and run the last command. For a fresh machine without uv, use an installed Python 3.12.

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[integrations,test]'
python -m jobpilot serve
```

Open [the dashboard](http://127.0.0.1:8765). Leave the process running. Ctrl+C stops it. The server listens on IPv4 loopback only. Use one server per workspace and a trusted local user account. Other processes on this Mac may be able to read the local dashboard. Do not publish it or reverse proxy it.

## Set up your live workspace

1. Open **Résumé & profile**. If your profile is already confirmed, review your skills and experience. Otherwise upload a text-based PDF, DOCX or TXT up to 5 MiB and confirm the extracted fields. See [résumé extraction and matching](docs/resume.md).
2. Set **Settings → Job preferences** and **Saved answers**. Enter your target titles, acceptable locations, current and expected annual salaries, notice period and approved answers. Keep secrets out of saved answers. Missing annual compensation requires manual review when a salary filter is active.
3. Use **Settings → Company feeds** to manage authorized public boards. Add a company and its Greenhouse or Lever identifier, Workday URL or supported public careers URL. **Run check** requests a refresh. Title filters limit company intake before storage. Leaving the title filter empty imports every fetched role. New settings affect future matches.
4. **Applications → Add job** accepts a job URL and details you enter yourself. The app never scrapes the link. Open a prepared job to read its tailored résumé and answers. Choose **Download DOCX** to keep a copy. Only use **I already submitted** after applying on the employer site.
5. **Your taps** tracks reviews, verification holds and uncertain outcomes. **Applications** includes the full history and CSV export. **Pause monitoring** persists across restarts. Work already in progress may finish.

## Saved application details

Open **Application guide** from the sidebar or a job page. Choose **Common fields**, **Birlasoft** or **Turgon AI**, then search for a question. Each row shows where the answer goes and lets you copy it. Choose **Save changes** to update editable answers across the views. Edit contact details in **Résumé & profile** and salary, notice period, work modes and address lines in **Settings**.

The guide keeps current, permanent and preferred locations separate. Your preferred location does not change the job search filter. Use **Review first** to check answers that depend on the opening. Enter identity numbers, date of birth, attachments and declarations directly on the employer’s site. The guide is stored locally in the live database. It stays available when you confirm an updated résumé with the same email. Prepared applications keep their previous answers.

Opening or saving the guide never fills or submits an external form. See [company forms](docs/forms.md) for the separate browser integration.

## How duplicate protection works

- Every source, extension capture and manual entry uses the same intake function. A SQLite `BEGIN IMMEDIATE` transaction resolves identities and writes the job, queue record, identity aliases, sightings and events together. Source posting IDs are scoped to the employer or platform. URLs discard tracking noise, normalize host and path, preserve job-bearing query fields and distinguish hash routes.
- Employer suffixes, known city spellings and common title abbreviations normalize across boards. Add explicit aliases to `company_aliases`, for example `{"NS Labs": "North Star Laboratories"}`, before importing. Identical normalized employer, role and location can merge across sources. Reposts also undergo description fingerprint and fuzzy text checks. Conflicting requisitions, near matches and incomplete locations can enter **Check duplicate**. Compare against the original, then merge or keep separate. A job kept separate needs manual submission.
- The rules are conservative heuristics. Different listings can share a title and city. Review blocked discoveries, especially during first setup. A job with a changed employer or sufficiently different wording may evade detection. Keep the same database and back it up. Activity on external sites or other devices is invisible until you record it.
- Queue claims have a 15-minute lease. A worker may resume interrupted matching after expiry. The app commits a unique, irreversible submission reservation **before** calling a submit-capable adapter. It never automatically retries a reserved attempt. An interrupted submission becomes **Check result** after the lease expires. Check the employer record before deciding. The application log keeps one current outcome per job, plus an event history.

## Enable individual integrations

The first run copies [the settings template](jobpilot/settings.yml) to `./settings.yml`. The dashboard uses `.jobpilot/live` for its database, profile versions and tailored documents. A fresh installation contains no generated jobs, accounts or saved answers.

1. Keep `forms.enabled: false` and both automatic submission switches off while setting up. Stop and restart Jobpilot after manually editing YAML. Dashboard changes take effect without a restart.
2. Configure one permitted board. Follow [company feeds, Gmail read-only OAuth and Mac banners](docs/sources.md). Greenhouse, Lever, selected Workday boards and static JobPosting pages are supported. The check intervals are ten minutes for boards and one minute for enabled Gmail and Mac alerts. Delivery delays, sleep, queue length and provider limits affect response time.
3. Optionally enable [OpenAI ranking and match review](docs/resume.md). To receive generic alerts through ntfy.sh, subscribe to a long random private topic, run `jobpilot secret ntfy_topic`, optionally `jobpilot secret ntfy_token`, and set `ntfy.enabled: true`. Other subscribers to that topic can read its alerts. Jobpilot sends only a local job number and status. Local alerts are always in **Activity log**.
4. Read [Playwright, site mappings, Keychain login and Chrome companion](docs/forms.md) before enabling forms. Live fill tests can disclose data to the employer page. **Real submission requires** live mode, a confirmed résumé, a fitting company posting, an explicitly mapped and permitted form, `forms.enabled`, `forms.auto_submit`, and the specific site's `auto_submit` all set to true. Supply unique success and submit selectors. Start with one controlled site. Enabling processing on a new board can ingest existing listings.
5. Use the optional [Manifest V3 extension](extension/) for user-initiated captures. LinkedIn and Naukri use alerts, shared details and manual submission. No automatic registration, third-party scraping, OTP retrieval, CAPTCHA solving or control evasion is included. A detected verification request stops the form. Address it directly with the site. An alert without a description can be completed from the job detail page. No application service can guarantee universal form support or confirmation.

Use `jobpilot account https://careers.example.org user@example.com` to store existing credentials or add `--generate` for a fresh site password for manual registration. Secrets, optional login cookies, Gmail tokens and the extension token use macOS Keychain under `jobpilot-local`. Original uploads, dismissed drafts, generated files, profile data, saved answers and application history are private local files, **unencrypted at the application level**. Keep FileVault on. Protect exported CSVs. For a consistent backup, stop Jobpilot and copy `.jobpilot/` and `settings.yml` to encrypted storage. Restore both before restarting. Keep Keychain credentials separate.

## Background operation on macOS

`jobpilot once` runs a check and processes up to 100 jobs without serving the dashboard. For a foreground session that prevents idle sleep, use `caffeinate -i .venv/bin/python -m jobpilot serve`. Closing the lid or losing connectivity may still interrupt checks.

To start at login and restart on exit, first stop the foreground instance. From the project root with the virtual environment active, generate a launch agent with the absolute working directory and interpreter path.

```sh
mkdir -p "$HOME/Library/LaunchAgents"
agent="$HOME/Library/LaunchAgents/local.jobpilot.dashboard.plist"
jobpilot launch-agent > "$agent"
plutil -lint "$agent"
launchctl bootstrap "gui/$(id -u)" "$agent"
launchctl print "gui/$(id -u)/local.jobpilot.dashboard"
```

Check `.jobpilot/worker.log` for errors. Use `launchctl kickstart -k "gui/$(id -u)/local.jobpilot.dashboard"` to restart after changes. Stop it with `launchctl bootout "gui/$(id -u)" "$agent"` and move the plist out of LaunchAgents to disable startup. Recreate it after moving this project. This is a user login agent and needs an active user session.

## Verification and code map

```sh
python -m pytest -q
# Optional isolated browser fixtures with installed Google Chrome
JOBPILOT_BROWSER_TESTS=1 JOBPILOT_CHROME_CHANNEL=chrome python -m pytest -q
# Or install Playwright's own browser, then omit the channel variable
python -m playwright install chromium
JOBPILOT_BROWSER_TESTS=1 python -m pytest -q
```

Tests use synthetic documents, temporary SQLite workspaces, mocked integration responses and local browser fixtures. No live submission or account is required. The browser checks are opt-in.

- [Storage](jobpilot/db.py), [deduplication](jobpilot/dedupe.py), [worker and transitions](jobpilot/engine.py)
- [Résumé parsing and tailoring](jobpilot/resume.py), [matching](jobpilot/matching.py), [form adapter](jobpilot/forms.py)
- [Sources](jobpilot/sources/), [dashboard](jobpilot/web.py), [scheduler and CLI](jobpilot/cli.py)
- The bundled icon sprite uses [Lucide icons](jobpilot/static/lucide-license.txt).

