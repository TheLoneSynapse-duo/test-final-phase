# Experience Library and companion — integration and verification

This guide covers the current library, reviewed incident advice and notification boundaries. Use [README](../README.md) for startup, [architecture](ARCHITECTURE.md) for the data flow and [guardrail guide](GUARDRAIL.md) for deterministic deployment checks.

## Required setup and storage

Apply migrations **001–009 in order**. Existing installations that already have 006 still need 007 for practice metadata, 008 for notification claims and 009 for lesson review/advice. The API checks/uses the schema; it does not create tables through the Supabase data API.

| Setting/state | Requirement |
| --- | --- |
| Incident API | Valid `SUPABASE_URL`/`SUPABASE_KEY` and migrated incident schema |
| Durable companion | Backend `SUPABASE_SERVICE_KEY`; migration 009 denies anon/authenticated access to its tables |
| Lesson review writes | Separate backend `EXPERIENCE_REVIEW_SECRET`, sent as `X-Experience-Review-Key` |
| Live generation/embeddings | Valid provider key/model access; metadata access or key presence is insufficient proof |
| No Supabase URL | Library/advisor can use explicitly labelled temporary process memory in isolated local use; the full incident API still requires storage |
| Configured storage failure | HTTP 503; no false successful fallback save |

Keep service/review keys out of frontend variables, exports and screenshots. The review form holds its key transiently and clears it after a successful save. It is not persisted in browser storage. The reviewer label is attribution rather than an authenticated account. Existing app routes do not provide tenant authentication; use trusted workspace access.

## Library and import contracts

The browser and server use `/api/experiences` consistently. Static catalog/search/exercise routes precede the final identifier route. Opening a card loads its full record; `?experience=<id>` opens the same lesson after reload.

- Role, level, category and search filters apply to the library listing. These filters are not access-control roles.
- Import accepts a lesson, an array or an exported collection through the UI. Preview reports validation errors, duplicates, sanitization and missing information before confirmation.
- Imported attribution, original ID, import metadata and practice data round-trip through the row model. Imports cannot grant local approval or overwrite the original lesson simply by carrying a verified flag.
- Export recursively redacts text, including nested practice notes and attribution, with a regex fallback. Redaction is best-effort and can change text; review an export before sharing it.
- The API exposes a five-exercise catalog and saved learning records. Interactive exercise state is process-local simulation, not a provisioned production incident or durable lab session. Saved learning metadata persists through the library when configured storage works.

## Approving a lesson

Open a full lesson and use **Use in live incidents**. Approval requires an author, source URL/reference, evidence, resolution and lessons. Enter a reviewer label, service and environment, then the workspace key.

```json
{
  "reviewer": "Demo workspace reviewer",
  "service": "checkout-api",
  "environment": "prod",
  "approved": true,
  "notes": "Reviewed source, failure evidence and applicability to this service."
}
```

This is the body for `PUT /api/experiences/{experience_id}/review`; the key belongs in the header, not this JSON. Set `approved: false` to revoke. Missing backend key configuration returns 503; missing/invalid request key returns 403. Incomplete evidence returns 422.

Approval stores a sanitized snapshot/digest, scope, reviewer metadata and embedding mode/model. Changes to relevant content invalidate approval as stale. Imported/source verification badges remain separate: a card can still say Unverified while its **workspace approval** is approved. One current review record is stored per lesson; reviewing it for a different scope replaces that current approval.

## Matching a new incident action

1. Open an **active** incident and save its Incident companion service/environment, optional technology tags and enabled flag.
2. Record a related action through the text/event pipeline. Only new action events trigger matching; saving scope does not retroactively scan the timeline.
3. Review the matched terms/mode and original evidence. The warning shows the recorded risky action, recorded resolution, prevention checks, reviewer and source.
4. Use **Useful / Irrelevant** for shared team feedback. Open the lesson to inspect its full context.
5. Reload/reconnect and confirm the saved advice/feedback return. Repeating the same action must not emit that lesson revision again for the same incident and scope.

Matching requires exact normalized service/environment, compatible explicit technology tags, meaningful word overlap and overlap in the new action itself. With compatible provider embeddings, at least three shared terms and a cosine threshold of 0.65 apply. Keyword fallback needs at least four shared terms and is labelled for manual verification. Disjoint explicit technology tags exclude a candidate. These are retrieval gates, not calibrated risk probabilities.

The advisor rechecks approval before saving, returns up to three candidates, and stores advice before WebSocket delivery. Resolved incidents receive no new advice. Old advice is marked inactive if approval/content/scope no longer matches. Feedback is shared history; no personal learning model is claimed. Repeat suppression applies to the same revision regardless of feedback.

## Companion API reference

All paths below are relative to `/api/experiences`:

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/{experience_id}/review` | Current workspace approval metadata, not the secret or stored embedding |
| PUT | `/{experience_id}/review` | Approve/revoke with the workspace-key header |
| GET / PUT | `/advisor/incidents/{incident_id}/context` | Read/save service, environment, technologies and enabled flag |
| GET | `/advisor/incidents/{incident_id}/warnings` | Saved advice with current approval/scope state |
| POST | `/advisor/warnings/{warning_id}/feedback` | Body `{"value":"useful"}` or `{"value":"irrelevant"}` |
| POST | `/{experience_id}/draft-rule` | Save a separately reviewed candidate executable rule |
| POST | `/import/preview`, `/import/confirm` | Validate then import lesson records |
| POST | `/export-selected` | Export selected records with sanitization |

The UI listens for `experience_warning` and `experience_advisor_status`; it also reloads warning history every ten seconds. The process-local WebSocket hub is not cross-worker pub/sub. Sidecar Slack ingestion has its own process/hub and needs separate live push verification.

## Rule review is a separate operation

Creating a database-pool draft from a lesson does not invent a connection allocation. Open Rules, then Deploy check; enter the verified reservation, its source and reviewer before adoption. Pending/incomplete drafts can be read but cannot authorize PASS/FAIL.

The draft extends the matching target rule ID rather than creating an unrelated enforcement name. Existing adopted versions are preserved. A clean checkout starts at v2; the next version is typically v3, but local drafts affect numbering.

Only the supported Kubernetes pool-budget class is executable. Resource/retry/other lessons remain informational. Adoption writes a local JSON file; committing and merging it to the base branch is still necessary before CI uses it. See [guardrail scope](GUARDRAIL.md#assumptions-that-constrain-the-result).

## Notification contracts and durability

Guardrail CI reports consume the checker's real structured result, including PR head/number, rule version, arithmetic and suggestion strings. Missing/unreadable results become unavailable; the unsafe demo is not substituted.

Set the Actions repository variable `APP_URL` to the backend origin and secret `NOTIFICATION_SECRET` to the same backend secret. Enable matching preferences and a valid bot/channel. Ingest authenticates `X-Notification-Secret`. Reporting failure is non-blocking in CI, preserving the capacity conclusion.

Configured storage is authoritative. Delivery IDs are stable UUIDs; restarts/replayed events reuse the saved delivery. Pending/retrying work is atomically claimed with a **60-second expiring lease**. The periodic worker shares HTTP route stores and can recover expired claims. Preferences filter service/environment/event types; numeric GitHub run IDs support stale-completion ordering.

Slack delivery and recording its outcome cannot be one transaction. This is **at-least-once**, not exactly-once, during send/save failures. Incident companion summaries are a separate best-effort channel post with no durable queue. Warning/co-responder SDK sends run off the event loop with a five-second request timeout and no SDK retry handler.

## Provider and vector compatibility

The checked-in generation default is `gemini-3.5-flash-lite`; explicit environment settings override it. Embeddings default to `gemini-embedding-001`, requesting 768 dimensions. Migration 001 still declares 1536-dimensional incident vectors/RPC; the incident memory service has compatibility normalization/retry logic. Validate the actual database schema/search behavior and keep model spaces consistent; passing offline tests does not certify a live vector migration.

SDK calls use verified HTTPS REST transport, bounded requests and background threads. The advisor's application wait budget is five seconds before labelled fallback; a cancelled wait can leave its underlying SDK call running until the 30-second request limit. Advisor semantic comparison checks recorded model/mode compatibility and does not compare lexical vectors as semantic evidence. The legacy SDK deprecation remains an implementation limitation.

## Automated verification

From the repository root:

```bash
python -m pip install -r backend/requirements/test.txt uvicorn
python -m pytest backend/tests -q
python tools/dejavu_guardrail.py check --rules .dejavu/rules \
  --rule checkout-db-pool-budget --head .
python tools/dejavu_guardrail.py demo --rules .dejavu/rules
npm ci --prefix frontend
npm run build --prefix frontend
(cd frontend && npx playwright install chromium && npm run test:e2e)
```

Keep ports 8000/3000 free before browser tests; local Playwright may reuse an existing server. The test host uses real feature routes and the production advisor/pipeline, with synthetic incidents and external provider/delivery boundaries replaced. CI installs Chromium system dependencies before running the same browser suite.

The PR #6 baseline passed **295 backend tests**, **two browser workflows** and the frontend build in [hosted CI](https://github.com/TheLoneSynapse-duo/test-final-phase/actions/runs/47498096328). Backend tests block external networking and messaging. Fake database tests exercise stored state across fresh service instances and concurrent insert/claim contracts; they are not live Supabase tests. OCR/redaction tests with synthetic input do not prove reliable OCR on arbitrary real screenshots.

## Manual acceptance and troubleshooting

| Check/symptom | Expected behavior or next inspection |
| --- | --- |
| Filter/read/copy/export/import a lesson | Full details and provenance survive; repeat import is identified as duplicate |
| Approve a lesson without the correct key | 403; blank backend review-key configuration gives 503 |
| Review or context save returns 503 | Check migrations through 009, backend service key and database permissions |
| Approved lesson does not appear | Confirm active incident, saved/enabled matching scope, new ACTION classification, compatible tags and concrete technical overlap |
| Source badge still Unverified after approval | Source verification and workspace approval are separate fields |
| Same lesson appears again after refresh | History is expected; a new duplicate advisory should not be created |
| Feedback disappears after backend restart | Confirm durable storage; temporary memory explicitly does not survive restart |
| Exercise steps reset | Exercise run state is process-local; save a learning record to retain its outcome metadata |
| Notification test fails | Check backend secret, valid bot permissions/channel and enabled preferences; a configured test sends a real message |
| Health is green but integration fails | Health checks setting presence, not credentials, schema, quotas or connectivity |
| Container lacks rules/fixtures | Supply repository-root assets and persistent rule storage; current backend build context omits them |
| Raw text might contain sensitive data | Manual/Slack ingestion is not universally redacted; use synthetic data and inspect the actual privacy boundary |

Before presenting, manually inspect a source-backed warning, a stale/revoked review, feedback after reload and the same deployment check before/after a correction. Live Gemini, Slack, OCR and Supabase behavior require separate configured-environment verification; no live messages or production writes are implied by the automated baseline.
