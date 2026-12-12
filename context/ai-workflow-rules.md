# AI workflow rules

Rules for any AI agent changing this repo. If a rule conflicts with a direct
instruction from the user, follow the user and say which rule you overrode.

## Before building
1. Read the six context files. Use `docs/architecture.drawio` (or
   `tools/gen_drawio.py`'s output) to find the module you need, rather than
   grepping blind.
2. For anything bigger than a bug fix, lead with the strongest argument
   against the proposed design. Give the failure mode, the assumption it rests
   on, the cheapest test that would settle it, and your predicted result.
   Then build.
3. Label claims as **verified** (with a file:line or command output),
   **asserted**, or **estimated**. Don't let an estimate turn into a fact
   later in the session.

## While building
- Keep to the layering in architecture.md: CLI → Scrapers → Core / Models /
  Callbacks. Core never imports upward.
- Don't break the interface contract in ui-context.md (stdout-only JSON, exit
  codes, `__all__`) without saying so explicitly in the change description.
- Put new behaviour behind the existing injection seams (`run_command`
  kwargs, `JobFeedScraper(fetch_page=, detail_scraper=)`) so it can be tested
  without a browser.
- Don't add dependencies without saying why; the manifests already carry
  unused ones.

## Never
- Never run live scrapes against LinkedIn from tests, CI or an agent session
  unless the user asks for it in that session. Accounts get rate-limited or
  restricted.
- Never commit `.env`, `linkedin_session.json`, `li_at` values or scraped
  personal data. `.gitignore` covers the defaults; check `git status` anyway.
- Never put a real cookie or credentials in a test fixture, a sample or a
  diagram.
- Never mark, skip or delete a failing test to get a green run.

## Before finishing
- `pytest -m "not integration"` must pass. If the only failures are the
  browser-launching tests listed in progress-tracker and Chromium isn't
  installed, say so; don't claim green.
- If you changed modules, classes, imports, CLI dispatch or the feed loop, run
  `python3 tools/gen_drawio.py` and commit the regenerated
  `docs/architecture.drawio`.
- Update progress-tracker.md: what changed, dated, and any new known issue.
