-- verified becomes a status instead of true/false (NULL = not checked yet):
--   VERIFIED   LinkedIn's company search returned the page
--   NOT_FOUND  the search missed it, but the page exists
--   DELETED    the page redirects to /company/unavailable/
--   MOVED      the page redirects to another slug (see resolved_linkedin_url)

ALTER TABLE businesses ADD COLUMN resolved_linkedin_url text;

ALTER TABLE businesses ALTER COLUMN verified TYPE text
  USING CASE verified WHEN true THEN 'VERIFIED' WHEN false THEN 'NOT_FOUND' END;

ALTER TABLE businesses ADD CONSTRAINT businesses_verified_check
  CHECK (verified IN ('VERIFIED', 'NOT_FOUND', 'DELETED', 'MOVED'));

INSERT INTO schema_migrations (name) VALUES ('002_verified_status.sql') ON CONFLICT DO NOTHING;
