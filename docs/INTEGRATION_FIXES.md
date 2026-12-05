# Experience Library integration verification

The Experience Library uses `/api/experiences` consistently in the browser and API.
Static catalog/search routes precede the identifier route. Opening a card fetches
the complete record, and a copied experience link opens the same record on reload.

## Database setup

Run migrations 001–008 in order for a fresh database. Existing installations that
already ran 006 must still apply `backend/migrations/007_experience_practice.sql` and
`backend/migrations/008_notification_claims.sql`.
The API checks the schema; it does not attempt to create SQL tables through the
Supabase data API. Configure the backend service key or a database key with the
required table permissions in `.env`.

With no Supabase URL, the library runs in temporary, single-process memory for a
local demonstration. When Supabase is configured, connection/query/write failures
return HTTP 503. They never silently turn a failed durable save into temporary
memory. Practice metadata and import attribution round-trip through the row model.

## Review and enforcement

Creating a rule from a database-pool lesson saves a pending draft with no invented
connection allocation. Open Rules, then Deploy check, enter the verified reserved
connection count, its source, and a reviewer before adopting the draft. Incomplete
drafts are readable but cannot be adopted or enforced. New drafts receive a new
version; an existing adopted version is never overwritten.

Automatic enforcement currently supports the Kubernetes database-pool budget
class only. CPU/memory lessons remain informational and do not claim executable
guardrails. Adoption writes a local rule file; committing/merging it into the base
branch is still required before CI uses it.

## Notifications

The checker writes a structured result for pass, block and review-required paths.
The notifier consumes that file and identifies the PR head commit and PR number.
A missing/unreadable result is reported as unavailable; it never substitutes the
unsafe demo fixture. `suggested_math` uses the string type expected by the API.
An unconfigured notification service is skipped without altering the capacity
check result. Configure `APP_URL` and `NOTIFICATION_SECRET` in GitHub and the
corresponding backend environment values to enable live delivery.

## Verification

```bash
python -m pip install -r backend/requirements/test.txt
python -m pytest backend/tests -q
python tools/dejavu_guardrail.py demo --rules .dejavu/rules
npm ci --prefix frontend
npm run build --prefix frontend
# Browser integration test (requires Chromium and uvicorn):
npm exec --prefix frontend -- playwright install chromium
(cd frontend && npm run test:e2e)
```

Tests run without external networking or developer credentials. The HTTP suite
uses the actual generated CLI notification payload and the receiving API model.
Storage tests share a fake persisted database across fresh service instances;
they do not constitute a live Supabase integration test.

Browser smoke test with the backend and frontend running:

1. Open Experiences; verify the bundled lessons load. Filter by developer role.
2. Open the database-pool lesson; check evidence, lessons and source attribution.
3. Create a draft; verify the success message and Review draft action are visible.
4. Review it in Rules/Deploy check. Confirm adoption requires a positive allocation
   and an explicit source, and preserves the experience's evidence.
5. Select a lesson and export it. Import the JSON into a separate local library,
   inspect the preview, and confirm attribution and practice notes survive.
6. Re-import the same lesson; verify it is identified as a duplicate.
7. Reload a copied experience link and check it opens the complete record.
8. Check at a narrow mobile viewport; cards, filters and details should fit.

Live Gemini, Slack and Supabase behavior still requires configured integrations.
API keys and `.env` are intentionally excluded from this change.

## Notification durability

Delivery IDs are stable UUIDs, matching the database column. The configured
notification database is authoritative on reads and writes; a failed save returns
503 and never reports a temporary cache as durable. Replayed events reuse their
existing delivery after restart. Pending and retrying deliveries are claimed with
a 60-second database lease, so another worker cannot send the same record while
that lease is active. Expired leases allow recovery after a worker crash.

The background worker shares the HTTP route stores, and disabled preferences
prevent sends. Newer workflow runs are not suppressed merely because an older
commit already sent an alert. Ordering uses numeric GitHub run IDs when available;
ambiguous IDs are not treated as proof of commit order. Slack and database writes
cannot form one transaction, so this is at-least-once delivery, not an exactly-once
guarantee during failures between sending and recording the outcome.

The generation default is `gemini-3.5-flash-lite`, documented at
https://ai.google.dev/gemini-api/docs/models . An explicit `GEMINI_MODEL` value still
overrides it. Model metadata access alone does not prove generation or quota works.

Google SDK calls use verified HTTPS REST transport and bounded request timeouts.
Embedding requests run off the event loop so a slow provider does not freeze
other requests. TLS verification remains enabled. Notification reporting is
non-blocking in CI: reporting failure cannot turn a passing capacity check into a
failed guardrail check.
