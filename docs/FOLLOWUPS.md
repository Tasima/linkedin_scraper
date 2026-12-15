# Follow-ups

Work that was deliberately left out, or found while building something, and not done yet. Each item says why it was left out and what doing it would take.

## Shortlists (site creation and audit)

Added in migration `003_shortlists.sql`, `linkedin_scraper/db/shortlist.py`, `db shortlist build|list` and `companies --shortlist`.

### Left out when planning

1. **A scrape doesn't update `businesses.website`.** `companies --shortlist` writes only to the shortlist tables, as asked. So a website found on LinkedIn stays out of `businesses`, and `db find` still shows the old value. *To do:* an opt-in flag (`--update-businesses`) that sets `businesses.website` when the slug matches.
2. **A scraped company not already in `businesses` isn't added there.** Same reason as 1. *To do:* the same flag could insert a `businesses` row built from the scraped `Company`.
3. **Builds don't prune.** If a business is later found `DELETED` or `MOVED`, it stays on its list until removed by hand. *To do:* make `db shortlist build` delete shortlist rows (source `db`) whose business is now `DELETED`/`MOVED`, and report a `removed` count.
4. **No workflow columns.** There's no status (contacted, in progress, done), owner or notes column. *To do:* a migration adding `status text` with a CHECK, plus `notes`, and a `db shortlist set` command.
5. **Social and link-hub URLs count as a website.** A Facebook page, Instagram, linktr.ee or wa.me link puts a company on the audit list, as decided. *To do:* if that changes, put a domain list in `shortlist_for()` (`models/shortlist.py`) and keep the URL on the site-creation row (that table's `CHECK (website IS NULL)` would need relaxing).
6. **"No website" vs "parsing missed it".** `CompanyScraper` returns `website=None` both when LinkedIn shows none and when the About page markup changed and the parser missed it. Both land on site-creation. *To do:* record whether the About page's overview section was found at all, and send "section missing" pages to `failed` instead.
7. **No remove command and no history.** There's no `db shortlist remove`, and moves between lists aren't logged (only `first_source`, `added_at` and `updated_at` survive). *To do:* a remove command, and a `shortlist_events` table written by `ShortlistRepository.add()` if history matters.
8. **Python retrieval is not documented.** The CLI (JSON and `--csv`) is the supported way to read the lists. `ShortlistRepository.find()/count()` work, but the README has no example for them.

### Found while building

9. **Moved pages and duplicate slugs.** A scrape stores a moved company under its new slug, but `businesses` (and a DB build) know it by the old slug. If that business hasn't been checked by `db verify` yet, the same company can be on the lists twice, under the old and the new slug, and the scraped row won't get a `business_id`. *To do:* in `shortlist_companies()`, also look up `businesses.resolved_linkedin_url` and the requested (old) slug, and delete the old-slug shortlist row when the page moved.
10. **No resume for `companies --shortlist`.** A re-run searches again and re-opens every result page, including companies already shortlisted by an earlier scrape. *To do:* a `--skip-existing` flag that checks `ShortlistRepository.locate()` before scraping.
11. **Scraping is heavier than it needs to be.** `CompanyScraper.scrape()` also scrolls the About page for headcount and related pages, which a shortlist doesn't use. *To do:* a `scrape_overview()` (or `include_related=False`) path that reads only the overview fields.
12. **Website values are only trimmed.** `http://` vs `https://`, `www.`, case and trailing slashes aren't normalised, so the same site can be written several ways. *To do:* normalise in `clean_website()` if the audit list is matched against anything else.
13. **Size formats differ by source.** DB rows have LinkedIn size buckets (`11-50`), while scraped rows have the About page text (`51-200 employees`). So `db shortlist list --size` matches only one source. *To do:* map the scraped text to the bucket in `entry_from_company()`.
14. **Concurrent writers can race.** `ShortlistRepository.add()` reads both tables and then writes, without row locks. That's fine for one CLI run at a time, but two runs at once could leave a company on both lists. *To do:* take `pg_advisory_xact_lock(hashtext(id))` at the start of `add()`.
