-- Migration 006: Experience Library tables
-- Provides durable storage for shared developer experiences

CREATE TABLE IF NOT EXISTS experiences (
    id TEXT PRIMARY KEY,
    schema_version INTEGER NOT NULL DEFAULT 1,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    relevant_roles TEXT[] NOT NULL DEFAULT '{}',
    experience_level TEXT NOT NULL DEFAULT 'intermediate',
    technology_tags TEXT[] NOT NULL DEFAULT '{}',
    service_tags TEXT[] NOT NULL DEFAULT '{}',
    mistake_category TEXT NOT NULL DEFAULT 'deployment_configuration',
    symptoms TEXT[] NOT NULL DEFAULT '{}',
    impact TEXT,
    contributing_action TEXT,
    contributing_configuration TEXT,
    evidence TEXT,
    root_cause_confidence REAL NOT NULL DEFAULT 0.5,
    actions_attempted TEXT[] NOT NULL DEFAULT '{}',
    outcomes TEXT[] NOT NULL DEFAULT '{}',
    resolution TEXT,
    lessons TEXT[] NOT NULL DEFAULT '{}',
    prevention_checklist TEXT[] NOT NULL DEFAULT '{}',
    source JSONB NOT NULL DEFAULT '{}',
    incident_date TEXT,
    published_at TEXT,
    updated_at TEXT,
    verification_status TEXT NOT NULL DEFAULT 'unverified',
    content_fingerprint TEXT,
    imported_from_id TEXT,
    import_date TEXT,
    importing_user TEXT,
    local_notes TEXT,
    local_practice JSONB,
    review_status TEXT NOT NULL DEFAULT 'pending'
);

CREATE TABLE IF NOT EXISTS imported_experiences (
    id TEXT PRIMARY KEY,
    original_experience_id TEXT NOT NULL,
    original_author TEXT,
    original_source TEXT,
    original_incident_date TEXT,
    import_date TEXT NOT NULL,
    importing_user TEXT,
    local_notes TEXT,
    review_status TEXT NOT NULL DEFAULT 'pending',
    is_update BOOLEAN NOT NULL DEFAULT FALSE
);

-- Indexes for common queries
CREATE INDEX IF NOT EXISTS idx_experiences_mistake_category ON experiences(mistake_category);
CREATE INDEX IF NOT EXISTS idx_experiences_experience_level ON experiences(experience_level);
CREATE INDEX IF NOT EXISTS idx_experiences_verification_status ON experiences(verification_status);
CREATE INDEX IF NOT EXISTS idx_experiences_published_at ON experiences(published_at DESC);
CREATE INDEX IF NOT EXISTS idx_experiences_content_fingerprint ON experiences(content_fingerprint);
CREATE INDEX IF NOT EXISTS idx_imported_experiences_original ON imported_experiences(original_experience_id);
