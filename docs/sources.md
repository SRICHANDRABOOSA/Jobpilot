# Connecting job sources

Manage approved public boards in **Settings → Company feeds**. Jobpilot uses the configured role list to filter company postings before saving them. Use **Run check** after adding a board. Gmail, notification reading and employer forms require independent configuration. The YAML below illustrates advanced settings. Replace the placeholders with the actual employers and restart after editing YAML manually.

```yaml
mode: live
companies:
  - source: greenhouse
    company: Example One
    board: exampleone
  - source: lever
    company: Example Two
    board: exampletwo
    # region: eu
  - source: workday
    company: Example Three
    url: https://examplethree.wd5.myworkdayjobs.com/en-US/Careers
    search: Engineer
  - source: company
    company: Example Four
    url: https://careers.example.org/openings
    link_selector: "a.job-link"
gmail:
  enabled: false
notifications:
  enabled: false
```

## Company sources

* The [Greenhouse Job Board API](https://docs.greenhouse.io/job-board.html) uses the employer's
  board token. Supply the token from the board URL, without the hostname or job ID. General prospect
  forms are excluded.
* The [Lever Postings API](https://github.com/lever/postings-api) uses the employer slug in the
  hosted jobs path. Set `region: eu` for the EU instance.
* The Workday adapter handles a subset of employer-authorized
  [public career pages](https://job-data-labs.github.io/guides/workday-jobs-api/).
  It uses the site's CXS listing and details endpoints, which can change. Supply the public board
  URL in the format shown, with no query or job suffix. Each check takes the first 20 returned
  postings, with an optional search term. Other domains and authenticated feeds are unsupported.
* `company` reads static JobPosting JSON-LD from the configured page. Set `link_selector` for up to
  ten distinct same-host job detail links containing JobPosting data. Omit the selector for a
  single job page or one already containing full postings. Check that each posting has its own
  canonical HTTPS link. JavaScript-only sites need another source.
* Use the same company name across boards to improve duplicate detection. For Workday and static
  pages, Jobpilot checks robots.txt and stops on disallowed paths or pacing directives. Sources
  do not follow redirects or log in. A detected access challenge, HTTP error or rate limit stops
  reading that board for this check. Disable the source if access changes. Only enable permitted
  feeds, even if a URL is public. No LinkedIn or Naukri web scraping or third-party scraper is used.

## Gmail job alerts

1. Install the optional integrations dependencies. Enable the Gmail API and create a Desktop OAuth
   client following [Google's Python quickstart](https://developers.google.com/workspace/gmail/api/quickstart/python).
   Use a dedicated OAuth client. Keep its downloaded JSON outside this project.
2. With the virtual environment active on your Mac, run
   `jobpilot gmail-auth /path/to/client.json`. Complete the browser consent for Gmail read-only.
   Jobpilot stores the client and refreshable authorization in macOS Keychain under
   `gmail_client` and `gmail_token`. Protect or remove the downloaded client file afterward.
3. Enable `gmail.enabled` in live mode and restart. If authorization expires, repeat the command.
   To disconnect, disable it and revoke the grant in Google Account settings.

For an external Google app in **Testing**, [Google expires Gmail authorization after seven days](https://support.google.com/cloud/answer/15549945).
To renew it, run the same `jobpilot gmail-auth` command with your original desktop client file,
review Google's read-only permission and check **Activity log** for the next successful mail check.
Keep the client file private. The desktop client does not need to be recreated every week.

[Gmail read-only](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/get)
grants mailbox-wide read capability. Jobpilot restricts its own queries to the 50 newest candidates
within one day. It requests IDs, then just From, Subject and Authentication-Results metadata.
Only accepted individual messages are opened. Threads, attachments and unrelated messages are
never requested separately. The reader does not mark mail as read. It ignores attached files,
verification mail, codes and replies. Complete every OTP and CAPTCHA yourself on the site.

The alert sender must be `jobalerts-noreply@linkedin.com`, `jobs-noreply@linkedin.com`,
`jobs-listings@linkedin.com` or `naukrialerts@naukri.com`, with a matching Gmail DMARC pass
and an English subject containing “job alert”, “job alerts”, “new jobs”, “jobs matching”
or “jobs you might like”. For recognized LinkedIn Job Alerts and LinkedIn Jobs senders,
the reader also accepts “engineer”, “developer”, “analyst”, “scientist”, “hiring”, “job at”
or “other jobs” in the subject. Naukri Jobmail and Naukri Job Alerts can use “jobmail”.
Some alerts will be missed. The parser imports direct job links
and nearby title, employer and location text. It discards URL tracking parameters and
never follows email links. Incomplete leads can require manual review. Open the original
posting yourself to verify it. LinkedIn and Naukri submissions are always manual.

## Optional Mac banners

Enable `notifications.enabled` in live mode only if you want the process to inspect visible banners.
Allow the host process to use Accessibility and System Events in macOS Privacy & Security if prompted.
These are broad permissions. The reader checks the first label of visible Notification Center groups,
returning only LinkedIn lines containing a direct job URL. It cannot open or dismiss banners.
This is best effort for macOS versions exposing banner static text. Hidden previews, banners without
a titled link and newer UI layouts may produce no jobs. Leave this off when using the extension
or email alone.

### Salary filters

When filtering by salary, add `salary_currency: INR` (or the currency you actually use) to each relevant Lever or static company board. Jobpilot uses the stated minimum annual amount when the structured data has that currency. It does not convert currencies, guess units from prose or annualize hourly pay. Other sources, missing data and unknown units require manual compensation review when a salary filter is active.
