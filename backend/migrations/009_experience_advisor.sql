-- Reviewed advice is separate from imported content and executable deployment rules.
CREATE TABLE IF NOT EXISTS public.experience_reviews (
    id TEXT PRIMARY KEY REFERENCES public.experiences(id) ON DELETE CASCADE,
    service TEXT NOT NULL,
    environment TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('approved', 'revoked')),
    payload JSONB NOT NULL
);
CREATE INDEX IF NOT EXISTS experience_review_scope ON public.experience_reviews(service, environment, status);

CREATE TABLE IF NOT EXISTS public.experience_incident_contexts (
    id UUID PRIMARY KEY REFERENCES public.incidents(id) ON DELETE CASCADE,
    payload JSONB NOT NULL
);
CREATE TABLE IF NOT EXISTS public.experience_advisories (
    id UUID PRIMARY KEY,
    incident_id UUID NOT NULL REFERENCES public.incidents(id) ON DELETE CASCADE,
    payload JSONB NOT NULL
);
CREATE INDEX IF NOT EXISTS experience_advisory_incident ON public.experience_advisories(incident_id);

-- Only the backend service role can read/write these review decisions and snapshots.
ALTER TABLE public.experience_reviews ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.experience_incident_contexts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.experience_advisories ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.experience_reviews, public.experience_incident_contexts, public.experience_advisories FROM anon, authenticated;
GRANT ALL ON public.experience_reviews, public.experience_incident_contexts, public.experience_advisories TO service_role;
