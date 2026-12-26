# Discovery adapter for OpenOutFind

OpenOutFind finds people through one call: a BetterContact Lead Finder search. A search has up to four filters (job-title words, a company tag phrase, a place, a seniority) plus an employee band. The answer is up to 200 rows and a total count. Lead Finder needs a paid plan, and it covers Zimbabwe thinly.

`linkedin-scraper discovery` answers the same call from a local Postgres index of people and their employers, which it fills from LinkedIn company pages. OpenOutFind posts to this service instead of Lead Finder. Its walk, qualifier and export run unchanged.

The contract is the fork's `docs/discovery-data-shape.md`. This page says how this source meets it.

## Setup

This repo needs Python 3.11+, because `icu4py`, the word splitter OpenOutFind matches with, has no older wheels.

```bash
pip install -e ".[discovery]"
docker compose up -d
linkedin-scraper db migrate                               # migration 004: discovery_companies, discovery_people

linkedin-scraper discovery index --city harare --limit 20 # People tabs of 20 businesses not indexed yet
linkedin-scraper discovery index --search gold --industry-id mining --location-id zimbabwe --search-limit 10 --country Zimbabwe
linkedin-scraper discovery profiles --limit 50            # replace guessed titles and places
linkedin-scraper discovery stats                          # what a search can reach

export LINKEDIN_DISCOVERY_TOKEN=$(openssl rand -hex 24)   # or put it in .env
linkedin-scraper discovery serve -v                       # http://127.0.0.1:8765/api/v2/lead_finder/async
```

The fork (needs its custom discovery source support):

```bash
OPENOUTFIND_LEAD_FINDER_URL=http://127.0.0.1:8765/api/v2/lead_finder/async
OPENOUTFIND_LEAD_FINDER_KEY=<the same token>
OPENOUTFIND_HUB_URL=off
```

**LinkedIn's terms and the hub.** Scraping LinkedIn is against its user agreement. The operator accepted that exposure for local use. The fork must never share this source's rows with the OpenOutFind hub: with a custom Lead Finder URL set, `harvest` skips `share_profiles` and `share_companies` whatever `OPENOUTFIND_HUB_URL` says. Set the hub off anyway.

## The API

What the fork's `bettercontact.search_and_poll` expects:

| Request | Answer |
|:--|:--|
| `POST /api/v2/lead_finder/async` with `{"filters", "limit", "offset"}` | `200 {"request_id": "<hex>"}` |
| `GET /api/v2/lead_finder/async/<id>` | `200 {"status": "terminated", "leads": [rows], "summary": {"leads_found": N}, "credits_consumed": 0, "source": "linkedin_scraper"}` |

The search runs when the request is submitted, so the first poll finds it finished. Answers wait in memory for 10 minutes, at most 1,000 at a time.

| Failure | Status | What the fork reads |
|:--|:--|:--|
| Missing or wrong `X-API-Key` | 401 | `provider_auth`: the run ends |
| A filter it cannot search on | 422, with the reason as `{"error"}` | `provider_rejected`: that search is dead, and the reason is logged |
| Not JSON, or a body over 64 KiB | 400 | `provider_rejected` |
| Unknown or expired request id | 404 | an outage, once the fork treats a custom URL's poll 404 so |
| The database is down | 503 | `provider_unavailable`: an outage, nothing recorded |

The server binds `127.0.0.1` unless you pass `--allow-remote`, because the index holds scraped personal data. It refuses to start without a token, or while rows were written by another analyzer version. `-v` logs one line per search (filters, count, rows, milliseconds), never the key or row contents. It never redirects.

### What is refused, and why

A dead search in OpenOutFind convicts every stricter search for good. Lead Finder answers an unknown key with unfiltered rows and an unknown value with an empty page, so a mistake there reads as success or as a dead search. This source refuses both with a 422 instead:

- a body key other than `filters`, `limit` and `offset`, or one of them missing;
- `limit` outside 1–200 (Lead Finder refuses 250 too), or a negative `offset`;
- an unknown filter key;
- an `include` list without exactly one non-blank string;
- `exact_match: true`;
- a place whose country is not on the fork's list (`California` alone, `Narnia`). The refusal suggests close names;
- a seniority off the 12;
- a headcount band below 1, or with max below min;
- `company_linkedin_url` that is not a LinkedIn company URL, or names a company not in the index.

## Matching

Each filter matches exactly as the fork's local matcher, `Terms.matches`, does. The analyzers are a verbatim copy of the fork's `core/pipeline/analyzers.py`: `linkedin_scraper/discovery/analyzers.py` names the fork commit it was copied from. Every column a search compares is computed in Python at write time, so the SQL only compares what the analyzers already split.

| Filter | Row column | Match |
|:--|:--|:--|
| `lead_job_title` | `title_words` (the analyzed job title) | every query word present, any order, stopwords dropped; hyphenated words also match joined (`co-founder` = `cofounder`) |
| `company_keywords` | `tag_phrases` (each tag's words) | the phrase adjacent and in order inside **one** tag; no stemming; a hyphen only splits |
| `lead_location` | `country` (the list's spelling), `state_key` | the country equal; the state equal, or the row has no state (a stateless row matches any state of its country) |
| `lead_seniority` | `seniority` | equal |
| `company_linkedin_url` | the company's `slug` | equal (case, `www`, a trailing slash ignored). Not sent by the fork today; ready for its hybrid idea |
| `company_headcount_min`/`_max` | `employees_min`/`_max` | the bands overlap; a company with no band is left out when a band is sent |
| (always) | `live` | the headline holds a letter; the fork drops rows without one, so they are never returned or counted |

`tests/test_discovery_parity.py` runs more than a thousand searches written by the fork's own `Terms.written(...).to_filters()` against a seeded index. It checks that the index returns exactly the rows `Terms.matches` picks from the same corpus. It needs `OPENOUTFIND_SRC` (a fork checkout) and `TEST_DATABASE_URL`.

`leads_found` is the true count of the index at every offset. Pages are ordered by profile URL, so paging is stable.

## Where each row field comes from

Two passes fill the index. `discovery index` reads company pages and their People tabs: one navigation per company, plus paging. `discovery profiles` visits each person once, for the top card and the experience list (about two page loads).

| Row field | After `index` (People-tab card) | After `profiles` |
|:--|:--|:--|
| `contact_linkedin_profile_url` | the card's link: `https://www.linkedin.com/in/<handle>`, no trailing slash. Member-id links (`/in/ACoA…`) are skipped, so one person never becomes two leads | the URL the visit landed on (renamed handles are re-keyed) |
| `contact_full_name` | the card | the profile |
| `contact_headline` | the card's subtitle | the profile's headline |
| `contact_job_title` | guessed from the headline: the text before ` \| `, ` · ` or ` • `, then before ` at ` or `@` | the title of the **first experience at the indexed company**: one linked to its page, else one whose company name matches (compared without case, punctuation or words like Ltd, Pvt, Holdings). The headline guess stays when no experience matches |
| `contact_seniority` | from the title by rules, first match wins: owner, founder, c_suite, partner, vp, head, director, manager, senior, intern, entry; blank when nothing matches | recomputed from the profile title |
| `contact_location_country` | the company's country | the profile location's last part, when it is a listed country (LinkedIn spellings like `Türkiye` are mapped). Otherwise the company's stays |
| `contact_location_state` | none | the location's second-to-last part, only when it has three or more parts (`Harare, Harare Province, Zimbabwe`). With two parts the first may be a city |
| `contact_industry` | never set: profiles no longer show one | never set |
| `company_name`, `company_industry` | the company page | — |
| `company_domain` | the website's host, `www.` dropped. **None** for social and link-hub hosts (Facebook, Instagram, linktr.ee, wa.me, …), which would file every such company under one OpenOutFind company | — |
| `company_keywords` | the specialties, then LinkedIn's industry label, split on commas, a leading `and` dropped, deduplicated. No tag holds a comma | — |
| `company_employees_range_start`/`_end` | the size band (`51-200 employees` → 51, 200; `10,001+` → 10001, open) | — |
| `company_linkedin_url`, `company_description`, `company_head_quarters_city`/`_country` | the company page | — |

A company's country comes from `businesses.country` first. Otherwise it comes from the headquarters text, when its last part is a listed country. Otherwise it comes from `--country`. LinkedIn's location filter is looser than "headquartered in" (a Zimbabwe search returns some Johannesburg firms), so an HQ that names a country beats `--country`.

When a card shows someone at a different company than the index has on file, the person moved. What their old profile visit said is dropped, and they are queued for a new visit. A profile visit's values always beat a card's guesses.

Every value is cut to the fork's 200-character column limits. A missing value is a missing key, never `"N/A"`. Row shape: `linkedin-scraper schema discovery-row`.

## Keeping in step with the fork

- **Analyzers.** When the fork changes `core/pipeline/analyzers.py`, copy it over `linkedin_scraper/discovery/analyzers.py`, keeping the header with the new commit. Bump `ANALYZER_VERSION` in `discovery/index.py`, then run `linkedin-scraper discovery reindex`. The server refuses to start until every row is reindexed.
- **Seniority rules, and which tags a company gets (`rows.search_tags`).** Same: bump `ANALYZER_VERSION` and reindex.
- **Countries.** `discovery/vocab.py` holds a copy of the fork's `COUNTRIES` (207 names) and `as_place`. Re-copy when the fork changes them.
- **The parity test** catches drift in matching: run it after any of the above.

## Choices made, and what is left open

Calls made for this source (each consistent with the fork's matcher, which ignores headcount):

- Headcount matches on band overlap. Lead Finder's own semantics here are unmeasured.
- A state search counts stateless rows of the country, as the fork's matcher does. Until `profiles` fills in states, a state search counts about as many people as its country.
- A company search run without `--country` leaves people at companies whose HQ names no country without a country. They don't match place searches until `profiles` reaches them. That is honest, but they stay invisible to the walk meanwhile.
- The industry label is a tag of every company, beside its specialties. OpenOutFind's composed searches always hold a tag, so companies without specialties were never found: in the first 40 Harare companies, 158 of 291 people. The label is broad and sometimes wrong. The `tags` column still holds the specialties alone, and `discovery stats` counts both (`with_specialties`, `with_tags`).

Open items are in [FOLLOWUPS.md](FOLLOWUPS.md#discovery-adapter-for-openoutfind).
