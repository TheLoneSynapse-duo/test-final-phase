-- Persist the prediction retrospective that PostMortemEngine already generates.
-- Without this column, saving a post-mortem for an incident that has cascade
-- predictions fails with a "column does not exist" error.
ALTER TABLE post_mortems
    ADD COLUMN IF NOT EXISTS prediction_retrospective JSONB;
