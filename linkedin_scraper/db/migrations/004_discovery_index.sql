-- The discovery index: people and their employers in the shape OpenOutFind's
-- discovery reads (BetterContact Lead Finder rows), answered locally by
-- `linkedin-scraper discovery serve`. See docs/discovery-adapter.md.
--
-- The *_words / *_phrases columns are the text as OpenOutFind's analyzers split
-- it (linkedin_scraper/discovery/analyzers.py, a copy of the fork's), computed in
-- Python at write time, and so are live and state_key, so a search compares exactly
-- what the fork's matcher compares. analyzer_version says which copy wrote them; the server
-- refuses to start while any row is stale (`discovery reindex` recomputes them).

CREATE TABLE discovery_companies (
  linkedin_url      text PRIMARY KEY,          -- https://www.linkedin.com/company/<slug>
  slug              text NOT NULL UNIQUE,      -- lowercased <slug>, for the company filter
  business_id       text REFERENCES businesses(id) ON DELETE SET NULL,
  source            text NOT NULL CHECK (source IN ('businesses', 'url', 'search')),
  source_detail     text,                      -- e.g. the search a run used
  name              text,
  domain            text,                      -- host, lowercased, no www.; NULL for social/link hubs
  industry          text,                      -- LinkedIn's industry label
  description       text,
  employees_min     integer,
  employees_max     integer,                   -- NULL for an open band (10,001+)
  hq_city           text,
  hq_country        text,                      -- a discovery.vocab.COUNTRIES spelling
  tags              text[] NOT NULL DEFAULT '{}',  -- specialties, one tag per item
  tag_phrases       text[] NOT NULL DEFAULT '{}',  -- each tag's analyzed words, space-joined
  analyzer_version  integer NOT NULL,
  scraped_at        timestamptz,
  created_at        timestamptz NOT NULL DEFAULT now(),
  updated_at        timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE discovery_people (
  profile_url         text PRIMARY KEY,        -- https://www.linkedin.com/in/<handle>
  company_url         text REFERENCES discovery_companies(linkedin_url) ON DELETE SET NULL,
  full_name           text,
  headline            text,
  job_title           text,
  title_source        text CHECK (title_source IN ('profile', 'headline')),
  seniority           text CHECK (seniority IN (
                        'owner', 'founder', 'c_suite', 'partner', 'vp', 'head',
                        'director', 'manager', 'senior', 'mid-level', 'entry', 'intern')),
  location_raw        text,
  state               text,                    -- as LinkedIn writes it
  state_key           text,                    -- state, Python-lowercased (what a search compares)
  country             text,                    -- a discovery.vocab.COUNTRIES spelling
  location_source     text CHECK (location_source IN ('profile', 'company')),
  title_words         text[] NOT NULL DEFAULT '{}',
  live                boolean NOT NULL,        -- the headline holds a letter (the fork's is_live_profile)
  analyzer_version    integer NOT NULL,
  profile_scraped_at  timestamptz,
  seen_at             timestamptz NOT NULL DEFAULT now(),
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX discovery_people_title_words_idx ON discovery_people USING gin (title_words);
CREATE INDEX discovery_people_country_idx     ON discovery_people (country, state_key);
CREATE INDEX discovery_people_seniority_idx   ON discovery_people (seniority);
CREATE INDEX discovery_people_company_idx     ON discovery_people (company_url);
CREATE INDEX discovery_people_unprofiled_idx  ON discovery_people (seen_at) WHERE profile_scraped_at IS NULL;

INSERT INTO schema_migrations (name) VALUES ('004_discovery_index.sql') ON CONFLICT DO NOTHING;
