# Progress tracker

Only facts go here: what happened, when, and the evidence. Plans and goals go
under "Next", and only the owner writes them.

## Log
| Date | Change | Evidence |
|---|---|---|
| 2026-11-27 | Upstream added the `linkedin-scraper` CLI | commit 9ed182c (joeyism) |
| 2026-11-30 | Upstream released 3.1.4 | commit 56d57fd |
| 2026-12-12 | Fork: fixes from a full-repo code review, merged as PR #1 | commits cebc183, a38ba33 |
| 2026-12-12 | Fork: added the six-file context system, `tools/gen_drawio.py` and `docs/architecture.drawio` | this commit |

## Known issues (found by the 2026-12-12 scan; reproduce with `python3 tools/gen_drawio.py`, page 6)
- **Unused dependencies.**
  - `requirements.txt` declares aiofiles, click, psycopg2-binary, py2neo,
    pyyaml, requests and sqlalchemy, and the package imports none of them.
  - `pyproject.toml` / `setup.py` declare `requests` and `aiofiles`, also
    unused, so every install pulls them in.
  - Actual third-party imports: playwright, pydantic, lxml, python-dotenv.
- **5 tests launch a browser but aren't marked `integration`**:
  `test_browser.py` (4) and `test_auth.py::test_is_logged_in_false` (1). So
  `pytest -m "not integration"` still needs a matching Chromium. Verified
  2026-12-12: 121 passed, 5 failed with
  `Executable doesn't exist .../chrome-headless-shell`, because a newer
  Playwright was installed than the browser present.
- **No test file imports** `linkedin_scraper/callbacks.py` directly
  (`tests/conftest.py` uses `SilentCallback` as a fixture only).
- **Size hotspots:** `scrapers/person.py` 1,260 LOC and `scrapers/job_feed.py`
  658 LOC, out of 6,218 package LOC.
- **Upstream metadata:** `setup.py` / `pyproject.toml` URLs and author still
  point at joeyism.

## Next
_(owner to fill)_
