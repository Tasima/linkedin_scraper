-- Two working lists of companies, keyed by LinkedIn slug:
--   site_creation_shortlist  no website (NULL; blanks are stored as NULL)
--   audit_shortlist          has a website
-- A company is on at most one of them: the repository moves it between the
-- two in one transaction (Postgres has no unique constraint across tables).
--
-- source        who wrote the row last: 'db' (businesses table) or
--               'linkedin_scrape' (a `companies --shortlist` run)
-- first_source  who put the company on a shortlist first (kept across moves)
-- business_id   the matching businesses row, when the slug is in that table

CREATE TABLE site_creation_shortlist (
  id            text PRIMARY KEY,
  linkedin_url  text NOT NULL,
  business_id   text REFERENCES businesses(id) ON DELETE SET NULL,
  name          text,
  industry      text,
  size          text,
  location      text,                      -- db: "city, region"; scrape: headquarters
  website       text,
  first_source  text NOT NULL CHECK (first_source IN ('db', 'linkedin_scrape')),
  source        text NOT NULL CHECK (source IN ('db', 'linkedin_scrape')),
  source_detail text,                      -- e.g. the search a scrape run used
  added_at      timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT site_creation_shortlist_no_website CHECK (website IS NULL)
);

CREATE TABLE audit_shortlist (
  id            text PRIMARY KEY,
  linkedin_url  text NOT NULL,
  business_id   text REFERENCES businesses(id) ON DELETE SET NULL,
  name          text,
  industry      text,
  size          text,
  location      text,
  website       text NOT NULL,
  first_source  text NOT NULL CHECK (first_source IN ('db', 'linkedin_scrape')),
  source        text NOT NULL CHECK (source IN ('db', 'linkedin_scrape')),
  source_detail text,
  added_at      timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT audit_shortlist_has_website CHECK (btrim(website) <> '')
);

CREATE INDEX site_creation_shortlist_location_idx ON site_creation_shortlist (lower(location));
CREATE INDEX site_creation_shortlist_industry_idx ON site_creation_shortlist (lower(industry));
CREATE INDEX site_creation_shortlist_source_idx   ON site_creation_shortlist (source);
CREATE INDEX audit_shortlist_location_idx         ON audit_shortlist (lower(location));
CREATE INDEX audit_shortlist_industry_idx         ON audit_shortlist (lower(industry));
CREATE INDEX audit_shortlist_source_idx           ON audit_shortlist (source);

INSERT INTO schema_migrations (name) VALUES ('003_shortlists.sql') ON CONFLICT DO NOTHING;
