# Résumé upload and matching

## Check your profile

1. Open [Résumé & profile](http://127.0.0.1:8765/profile) and select **Upload résumé**. Use a TXT, DOCX or text-based PDF of up to 5 MiB. The app reads the document locally. Uploading a résumé does not require an AI key.
2. Check the automatically filled name, email, phone, location, links, skills, work history, education and years. Expand **View extracted text** to verify reading order. The queue waits while the draft is pending.
3. Choose **Confirm profile** to use this version or **Discard draft** to keep the current profile. Confirming a new version can reevaluate pending jobs. Previous application records keep their original document references.
4. Open the matching application or select **View tailored résumé** in **Your taps**. The local preview reads the saved DOCX attached to this job and shows its headings, bullets and bold skill matches. Text wraps to fit the screen, so page breaks may differ in Word. Use **Download DOCX** to inspect the original formatting. Review the document and drafted answers before enabling submission on any site.

Use a single column and headings such as *Skills*, *Experience* and *Education*. Put contact details near the top. List skills separated by commas. Write out profile URLs because links behind icons or labels may be missing from the text. The extractor recognizes common English-language résumé layouts. Scanned images require conversion to selectable text before upload. Use an unlocked PDF with at most 20 pages, a standard DOCX without macros, or UTF-8 text. The app limits extracted text to 100,000 characters and about 3,000 lines.

A stated duration such as “5 years of experience” takes precedence. Otherwise the app estimates duration from date ranges under work history, counting overlapping months once. Year-only ranges use January. Check estimates carefully, particularly for gaps, internships, concurrent work and partial years. If the extractor lacks sufficient evidence, the field stays blank.

The profile editor updates values used in forms and matching. A skill still needs to appear in the uploaded text to count as evidence. Tailoring preserves the master wording, moves relevant skills to the front of simple lists and emphasizes them in context. It rebuilds the document in Word and does not preserve the original layout. Upload a corrected file to change the source text.

The local workspace stores original files, draft and confirmed profiles and generated documents. Keep the entire `.jobpilot` directory private and include it in encrypted backups. Discarding a draft releases the queue but leaves its stored version on disk.

## How to read match results

- **Fit** requires full coverage of identified mandatory skills and a compatible experience range. Title and description keywords supplement structured requirements. The score is the percentage of identified skills covered. A high score alone cannot authorize submission.
- **Skipped** means a required skill is missing or a known constraint such as experience, role, city or salary conflicts with the profile or preferences. The salary filter compares numeric annual values. A missing value sends an otherwise eligible posting to manual review when a salary filter is active. Use consistent currency and units.
- **Review** covers missing requirements, unknown experience, conflicting ranges and specific technology tenure that general work history cannot establish.

Keyword checks can miss uncommon requirements or treat a technology name in prose as mandatory. Review a sample of results against real postings before relying on them. Open-ended drafts cover common fit and motivation questions using the candidate’s relevant skills. Unrecognized questions have no automatic draft. Enter other approved answers in settings.

## Optional AI check

Local matching works without an API key. To enable the optional check, install the integrations extra and store your key in macOS Keychain with `jobpilot secret openai_key`. Set `openai.enabled` to `true` in the active `settings.yml` and restart Jobpilot.

The OpenAI Responses API receives the task, job title, up to 6,000 characters of posting text, relevant skill names and total years. Each eligible job can make up to three paid calls with `gpt-4.1-mini` and `store=False`. Review these fields for sensitive information. The client never sends the master upload, full profile or saved form answers as separate fields.

The model can flag uncertainty or rank supplied skill indices. Local checks run first. Model prose never enters the résumé or answer. If the fit check fails, the job goes to review. If optional ranking fails during document preparation, the app keeps the local order.

Run `python -m pytest -q tests/test_resume*.py` in the project environment for synthetic fixtures across formats, posting decisions, document generation and mocked AI responses.
