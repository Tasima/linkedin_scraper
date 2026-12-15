-- Businesses imported from the Zimbabwe business list export.
-- The export's "locality" column is stored as "city".

CREATE TABLE IF NOT EXISTS schema_migrations (
  name        text PRIMARY KEY,
  applied_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE businesses (
  id            text PRIMARY KEY,            -- LinkedIn slug (the export's id)
  name          text,
  linkedin_url  text NOT NULL UNIQUE,        -- canonical https://www.linkedin.com/company/<slug>/
  industry      text,
  size          text,                        -- LinkedIn size bucket, e.g. '11-50'
  founded       smallint,                    -- the export's 0 (unknown) is stored as NULL
  city          text,
  region        text,
  country       text NOT NULL DEFAULT 'zimbabwe',
  website       text,
  verified      boolean,                     -- NULL = not checked, true = found, false = not found
  verified_at   timestamptz,
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX businesses_city_idx     ON businesses (lower(city));
CREATE INDEX businesses_region_idx   ON businesses (lower(region));
CREATE INDEX businesses_industry_idx ON businesses (lower(industry));
CREATE INDEX businesses_verified_idx ON businesses (verified);

-- Docker's initdb runs this file directly; record it so `db migrate` skips it.
INSERT INTO schema_migrations (name) VALUES ('001_businesses.sql') ON CONFLICT DO NOTHING;
