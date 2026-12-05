-- Leases prevent concurrent workers from sending the same pending/retry record.
-- Expired leases are recoverable after a worker crash.
ALTER TABLE notification_deliveries
    ADD COLUMN IF NOT EXISTS claimed_until TIMESTAMPTZ;
