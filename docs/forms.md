# Company forms and Chrome companion

Leave forms disabled during setup. Use the isolated browser tests below before enabling an approved site.

## Application guide

The local guide matches employer questions to saved answers. Printed labels do not identify browser controls. Selecting an employer in the guide never enables a browser mapping. The guide links on job pages use the employer name, with common fields for other employers.

For new prepared applications, the worker can use saved keys such as `first_name`, `last_name`, `current_company`, `designation`, `linkedin_url`, `github_url`, `bachelor_institute` and `bachelor_university`. Use `current_city` for just the city and `location` for the full current location. Keep `notice_days` separate from `minimum_join_days`. The former comes from the notice period in Settings. The latter is the earliest possible start. Confirm it for each opening.

Fields marked **Review first** and **Fill manually** stay out of the guide’s prepared answers. Only an independently approved selector mapping can send a saved answer to a site. The full list of reusable keys is in [field_guide.py](../jobpilot/field_guide.py).

## Optional company form

Only enable an employer site that permits your intended use. First try a test listing controlled by you or the employer. **A live fill can expose your answers, credentials and résumé to the page before submission.** Keep both submission flags off during testing.

Install the integration dependencies from the project root and activate the environment described in the README. Run `python -m playwright install chromium`, or use an installed Chrome with `channel: chrome` under `forms`. Configure the generated `settings.yml` and restart the worker. This fictional site shows the format. Replace the employer, path and selectors with ones verified on the actual page.

```yaml
mode: live
forms:
  enabled: true
  auto_submit: false
  sites:
    - company: Forest
      origin: https://careers.example.org
      path_prefix: /jobs/
      auto_submit: false
      form: "form#application"
      fields:
        name: "#full-name"
        email: "#contact"
        phone: "#mobile"
        years: "#experience"
        notice_period: "#notice"
        why_company: "#motivation"
      resume: "#cv"
      submit_button: "button#apply"
      success: "#application-received"
```

- Use one exact company name as supplied by the feed, lowercase HTTPS origin with no trailing slash, and a path prefix beginning and ending in `/`. Avoid shared paths containing other employers. Scope job pages, form actions and confirmation pages to that prefix. The browser stops navigation redirects, including redirects that would repeat a POST.
- Use unique CSS selectors. Field, file and button selectors must be inside the configured form. Available profile keys are `name`, `email`, `phone`, `location` and `years`. Answer keys include `current_salary`, `expected_salary`, `notice_period`, `work_authorization`, `relocation` and `why_company`. Map only answers you intend to send. Match the expected units and exact select option values.
- The adapter supports a single visible native multipart POST form, text controls, numbers, a single select and a visible DOCX upload. It leaves custom widgets, checkboxes, attestations, iframes, missing answers, extra inputs, multi-step flows and unsupported sites for manual review. Discovery through a feed does not guarantee support for its application form.
- Test fill runs in a temporary headless browser, then closes it and returns the job for review. The Chrome companion below can fill a supported page in your own tab. Manual links and social listings never enter automatic submission.
- To enable actual submission, verify the job mapping first, including a unique, visible **post-submission receipt** selector, then set **both** `forms.auto_submit` and that site's `auto_submit` to YAML `true`. The worker also requires a matching, eligible company job and a database reservation. It clicks once. A missing confirmation, interrupted attempt or blocked verification needs a person to check the actual employer record. Never resubmit an uncertain application without checking.
- Verification detection is conservative and heuristic. A recognizable CAPTCHA, OTP prompt, rate limit or access check stops automation. Jobpilot leaves an alert in the dashboard. Complete any required verification on the site yourself. Use manual review for sites using unusual or delayed challenges.

### Existing account and optional session reuse

Account registration, password changes and all verification happen manually on the employer site. Store an existing account in live mode with `jobpilot account https://careers.example.org user@example.com`. For a new password, add `--generate`, retrieve it from macOS Keychain under `jobpilot-local` and complete the registration yourself. The command does not create an external account.

For a same-page, same-origin native POST sign-in, add the following under the employer entry. The form must have just username and password inputs plus its submit button and any hidden fields. The authenticated page must show the configured success element and the application for this job. Federated logins and redirects to separate identity providers require manual review.

```yaml
login:
  form: "form#login"
  username: "input#username"
  password: "input#password"
  button: "button#sign-in"
  success: "#signed-in"
  reuse_session: false
```

With `reuse_session: true`, the browser stores only secure exact-host cookies in Keychain under a key scoped to the origin and username. To clear them, disable reuse and remove that session entry from Keychain. Sign-in may occur during a live fill even when auto-submit is off.

## Optional Chrome companion

1. Start Jobpilot on its default loopback address, `http://127.0.0.1:8765`. Run `jobpilot extension-token` in a private terminal on the Mac. Treat this token like a password. It can authorize eligible application data and résumés.
2. At `chrome://extensions`, enable Developer mode, click **Load unpacked** and choose this project's `extension/` folder. Open the toolbar popup on a job page and enter the token under **Connect this browser session**. Chrome keeps it in session storage. Disconnect in the popup or rotate it with `jobpilot extension-token --rotate`.
3. Review the active tab title, type the company and location and paste the description you are allowed to share. Check that the current URL contains no credentials or private session parameters. Click **Save posting and current URL**. Open the returned job in Jobpilot to see its status and prepared materials. Job IDs refer to the current live workspace.
4. On LinkedIn and Naukri, use the normal site controls yourself. There is no page scraping, background navigation, injected form script or submission on those platforms. The extension uses the tab title and URL and the details you enter.
5. On a permitted, mapped company form, wait for the job to reach review with a tailored résumé. Open the exact recorded URL, enter the Jobpilot ID and choose **Fill mapped form**. This explicitly releases the mapped answers and DOCX to the page. Check all fields and submit yourself if appropriate. If verification appears or anything changes, inspect the form manually. The popup has no submit command.

The extension has host access only to loopback. It uses temporary active-tab permission when opened. The background worker talks to the fixed local service, and only injects a company content script after an explicit fill request and a successful eligibility check. Fill packets require live mode, enabled forms, a reviewed profile and an eligible job with no prior attempt or duplicate hold.

## Offline verification

```sh
python -m pytest tests/test_forms.py
JOBPILOT_BROWSER_TESTS=1 python -m pytest tests/test_forms.py
# With an installed Chrome instead of a downloaded Chromium
JOBPILOT_BROWSER_TESTS=1 JOBPILOT_CHROME_CHANNEL=chrome python -m pytest tests/test_forms.py
```

The optional tests use offline browser contexts and fixture HTML. No real employer receives the test data. In the second command, the Playwright Chromium installation is required.
