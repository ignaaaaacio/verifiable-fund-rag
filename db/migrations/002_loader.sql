-- FundRAG loader columns. Run after 001_init.sql in the Supabase SQL editor.
-- Additive only: existing rows keep working, and running this twice is safe.

ALTER TABLE funds ADD COLUMN IF NOT EXISTS family TEXT;
ALTER TABLE funds ADD COLUMN IF NOT EXISTS fund_type TEXT;
ALTER TABLE funds ADD COLUMN IF NOT EXISTS net_assets NUMERIC;
ALTER TABLE funds ADD COLUMN IF NOT EXISTS net_assets_date DATE;
ALTER TABLE funds ADD COLUMN IF NOT EXISTS main_class_id TEXT;

ALTER TABLE share_classes ADD COLUMN IF NOT EXISTS class_type TEXT;
ALTER TABLE share_classes ADD COLUMN IF NOT EXISTS is_main BOOLEAN NOT NULL DEFAULT FALSE;

ALTER TABLE filings ADD COLUMN IF NOT EXISTS form TEXT;
ALTER TABLE filings ADD COLUMN IF NOT EXISTS effective_date DATE;
ALTER TABLE filings ADD COLUMN IF NOT EXISTS source_zip TEXT;

ALTER TABLE facts ADD COLUMN IF NOT EXISTS dims JSONB NOT NULL DEFAULT '{}';
ALTER TABLE facts ADD COLUMN IF NOT EXISTS qtrs INTEGER;
ALTER TABLE facts ADD COLUMN IF NOT EXISTS version TEXT;

ALTER TABLE passages ADD COLUMN IF NOT EXISTS tag TEXT;
ALTER TABLE passages ADD COLUMN IF NOT EXISTS chunk_index INTEGER NOT NULL DEFAULT 0;

CREATE INDEX IF NOT EXISTS facts_tag ON facts (tag);
CREATE INDEX IF NOT EXISTS passages_series_section ON passages (series_id, section);
