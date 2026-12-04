-- Decimal precision from the SEC num.tsv dcml column.
-- Additive only: existing rows keep working, and running this twice is safe.
-- Run after 002_loader.sql.

ALTER TABLE facts ADD COLUMN IF NOT EXISTS dcml INTEGER;
