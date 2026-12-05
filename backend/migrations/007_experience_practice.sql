-- Existing installations must run this after migration 006.
-- CREATE TABLE IF NOT EXISTS in 006 cannot add a column to an existing table.
ALTER TABLE experiences ADD COLUMN IF NOT EXISTS local_practice JSONB;
