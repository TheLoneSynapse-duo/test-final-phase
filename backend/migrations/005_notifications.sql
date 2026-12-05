-- Notification preferences table
-- Stores developer notification preferences (singleton row)
CREATE TABLE IF NOT EXISTS notification_preferences (
    id TEXT PRIMARY KEY DEFAULT 'singleton',
    enabled BOOLEAN NOT NULL DEFAULT FALSE,
    service TEXT NOT NULL DEFAULT 'checkout-api',
    environment TEXT NOT NULL DEFAULT 'prod',
    slack_channel TEXT NOT NULL DEFAULT 'guardrail',
    events TEXT[] NOT NULL DEFAULT '{"blocked", "review_required", "unavailable", "passed_after_correction"}',
    test_destination TEXT NOT NULL DEFAULT 'guardrail',
    slack_configured BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Check events table
-- Stores check events from GitHub Actions workflow runs
CREATE TABLE IF NOT EXISTS notification_events (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    event_id TEXT NOT NULL UNIQUE,
    service TEXT NOT NULL,
    environment TEXT NOT NULL,
    pull_request TEXT,
    commit_sha TEXT NOT NULL,
    workflow_run_id TEXT,
    workflow_run_attempt INTEGER,
    rule_id TEXT NOT NULL,
    rule_version INTEGER NOT NULL,
    check_state TEXT NOT NULL,
    conclusion TEXT,
    summary TEXT NOT NULL DEFAULT '',
    offending_file TEXT,
    offending_line INTEGER,
    offending_text TEXT,
    calculation TEXT,
    suggested_math TEXT,
    suggested_setting TEXT,
    allocation INTEGER,
    peak_pods INTEGER,
    incident_id TEXT,
    evidence_quote TEXT,
    local_command TEXT,
    timestamp TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_notification_events_event_id ON notification_events(event_id);
CREATE INDEX IF NOT EXISTS idx_notification_events_service_env ON notification_events(service, environment);
CREATE INDEX IF NOT EXISTS idx_notification_events_pull_request ON notification_events(pull_request);
CREATE INDEX IF NOT EXISTS idx_notification_events_timestamp ON notification_events(timestamp);

-- Notification deliveries table
-- Tracks delivery state for each event (pending/sent/retrying/failed)
CREATE TABLE IF NOT EXISTS notification_deliveries (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    event_id TEXT NOT NULL REFERENCES notification_events(event_id) ON DELETE CASCADE,
    service TEXT NOT NULL,
    environment TEXT NOT NULL,
    pull_request TEXT,
    commit_sha TEXT,
    channel TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('pending', 'sent', 'retrying', 'failed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    last_attempt_at TIMESTAMPTZ,
    last_error TEXT,
    message_ts TEXT,
    next_retry_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_notification_deliveries_event_id ON notification_deliveries(event_id);
CREATE INDEX IF NOT EXISTS idx_notification_deliveries_state ON notification_deliveries(state);
CREATE INDEX IF NOT EXISTS idx_notification_deliveries_next_retry ON notification_deliveries(next_retry_at);
CREATE INDEX IF NOT EXISTS idx_notification_deliveries_service_env ON notification_deliveries(service, environment);

-- PR revision tracker
-- Tracks the latest processed commit SHA per (service, environment, PR)
-- Used to prevent older commits finishing late from overwriting newer results
CREATE TABLE IF NOT EXISTS notification_pr_revisions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    service TEXT NOT NULL,
    environment TEXT NOT NULL,
    pull_request TEXT NOT NULL,
    commit_sha TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    rule_version INTEGER NOT NULL,
    check_state TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (service, environment, pull_request, check_state)
);

CREATE INDEX IF NOT EXISTS idx_notification_pr_revisions_service_env_pr ON notification_pr_revisions(service, environment, pull_request);
