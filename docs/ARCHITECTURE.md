# DejaVu Ops — architecture

See [README](../README.md) for setup, [JUDGING](../JUDGING.md) for the demo and [guardrail details](GUARDRAIL.md) for the executable model.

## Product paths

| Path | Trigger | Result | Authority |
| --- | --- | --- | --- |
| Incident memory | Text/image ingestion or explicit demo event | Timeline, historical-action warnings, cascade forecasts and post-mortems | Recorded events plus model-assisted analysis |
| Reviewed companion | A new action in an active, scoped incident | Sourced lesson advice and shared feedback | Workspace-approved, unchanged lesson content |
| Deployment guardrail | CLI/API check of proposed YAML | PASS, FAIL or review-required result | Adopted rule with verified allocation and explicit assumptions |

Advice does not promote itself into an executable rule. An approved lesson can suggest a separate draft; CI enforces only adopted rule files committed to the base branch.

## Runtime boundaries

```mermaid
flowchart TD
  Text["Slack or manual text"] --> Pipeline["Event pipeline"]
  Upload["Uploaded image on API host"] --> Privacy["OCR and redaction"]
  Capture["Local capture and redaction"] --> Pipeline
  Privacy --> Pipeline
  Pipeline --> Memory["Incident memory"]
  Pipeline --> Analysis["Historical warnings and forecasts"]
  Pipeline --> Advisor["Reviewed lesson advisor"]
  Library["Experience Library and approvals"] --> Advisor
  Memory --> DB[("Supabase")]
  Library --> DB
  Advisor --> DB
  Analysis --> UI["React via API and WebSocket"]
  Advisor --> UI
```

The local capture agent sends sanitized text, not screenshots. Uploaded images have already crossed to the API host before server-side OCR/redaction. Manual/Slack text does not have a universal redaction gate before classification/storage. The advisor independently sanitizes its own retrieval inputs.

```mermaid
flowchart TD
  Evidence["Incident or lesson evidence"] --> Draft["Pending rule"]
  Draft --> Review["Allocation and reviewer input"]
  Review --> File["Adopted versioned file"]
  File --> Base["Commit and merge to base"]
  Base --> Check["Trusted-base checker"]
  Proposed["Proposed declared manifests"] --> Check
  Check --> Result["Arithmetic and verdict"]
```

The guardrail evaluator uses no model to determine the verdict. The current UI has a bundled `checkout-api`/`prod` target; it is not a general service discovery interface.

## Incident pipeline

`routes/events.py` accepts text/image events. `EventPipeline.process_text_event` extracts event candidates with Gemini, falling back to heuristic extraction when needed, embeds them and saves them through `IncidentMemory`. Explicit demo events use `process_event` to skip classification while preserving the persistence/warning/advisor paths.

On action events, two independent retrieval paths can run:

- `WarningSystem` searches historical incident actions/outcomes and can request a co-responder recommendation.
- `ExperienceAdvisor` checks the active incident and its saved scope, then retrieves approved library lessons with concrete technical overlap.

With sufficient incident context, the pipeline also asks `CascadePredictionService` for a forecast. These forecasts are estimates, not calibrated probabilities or proofs of future failure. Advisory failures are isolated so the new incident event can still be recorded.

Post-mortems are generated on request. An active incident's report is a draft; resolution schedules regeneration and a WebSocket update. Storage keeps the latest report and attempts to remove superseded reports only after saving its replacement. This is not a fully transactional reporting/version-history system.

## Reviewed lesson lifecycle

1. Library create/import stores an unapproved lesson. Source-verification metadata is separate from local approval.
2. `PUT /api/experiences/{id}/review` checks `X-Experience-Review-Key` against backend `EXPERIENCE_REVIEW_SECRET` using constant-time comparison.
3. Approval requires attribution, evidence, resolution and lessons, and records an explicit service/environment and reviewer label. The label is not an authenticated identity.
4. The advisor stores a sanitized content snapshot, digest, embedding/model/mode and review metadata. Private practice metadata is excluded from the snapshot.
5. An active incident must have enabled context in `experience_incident_contexts`. Matching requires exact normalized service/environment. Disjoint explicit technology tags exclude a candidate.
6. Matching uses recent observations and the new action. Semantic matching requires a compatible embedding model/mode plus at least three meaningful shared terms and action overlap; fallback requires at least four terms and is labelled keyword retrieval.
7. Up to three ranked candidates are saved with stable IDs derived from incident, lesson content and scope. Insert-on-conflict suppresses repeats, including concurrent attempts. Advice is saved before socket/channel delivery.
8. Useful/Irrelevant feedback updates the saved advisory. Content edits invalidate approval; revoked/stale lessons stop matching. Previously saved advice is marked inactive when its review/scope changes.

Irrelevant feedback is a shared annotation, not a trained personalization model. Repeat suppression applies to the same lesson revision even without feedback. The matcher retrieves relevant history; it does not classify every current action as safe/unsafe.

## Storage

| State | Location | Persistence behavior |
| --- | --- | --- |
| Incidents/events/predictions/post-mortems | Supabase, migrations 001–004 | Full incident API needs configured storage |
| Notification preferences/events/deliveries | Supabase, migrations 005/008 | Authoritative configured storage, stable IDs, retries and delivery leases |
| Experience content/import/practice metadata | `experiences`, migrations 006/007 | Durable with configured storage; explicit temporary memory otherwise |
| Reviews/scope/advisories/feedback | Migration 009 tables | Backend service role access; configured failures surface as 503 |
| Adopted rules | `.dejavu/rules/*.json` | Files on API host; CI authority after commit/merge |
| Rule drafts | `.dejavu/drafts/*.json` | Files on API host; never authorize PASS/FAIL |
| Interactive exercise run state | API process dictionary | Lost on restart/across workers; saving learning creates a library record |
| WebSocket subscriptions/prediction tasks | Process memory | No shared cross-process pub/sub broker |

The embedding service requests **768 dimensions** by default. Migration 001 still declares the incident vector column/RPC at **1536 dimensions**; `IncidentMemory` contains dimension-normalization/retry compatibility code. These are different facts: a successful model call does not prove an existing database's vector schema is aligned. Validate the target schema/retrieval and re-embed consistently before changing models or dimensions. Advisor embeddings are stored in review JSON and compared only when their recorded model/mode is compatible.

No configured library/advisor/notification storage failure is reported as a successful temporary save. The optional memory modes are not production durability. The full application does not become an offline incident server simply because the library has a memory fallback.

## Delivery and real-time updates

The API's `ConnectionManager` sends incident-scoped WebSocket messages. The companion subscribes to `experience_warning` and `experience_advisor_status` and reloads saved warnings, with a ten-second poll as a recovery path. Refreshing or reconnecting does not depend on replaying a lost socket message.

The Slack sidecar runs its own `EventPipeline` and process-local WebSocket manager. It shares configured database state, not the API's live connection hub. Multiple API workers likewise require shared pub/sub for consistent push delivery; that broker is not implemented here. Socket Mode/attachment behavior needs live integration validation.

| Delivery path | Mechanism | Failure behavior |
| --- | --- | --- |
| Guardrail check notifications | Authenticated ingest → saved event/delivery → periodic worker | Retries and expiring 60-second claims; at-least-once during send/save races |
| Incident lesson summary | Saved advice → existing incident Slack channel | Best-effort, five-second bounded SDK call off event loop; no retry queue |
| Browser companion | WebSocket update plus warning API/poll | Saved database advice survives reconnect when durable storage is configured |

The notification worker shares stores with the HTTP routes and starts when a Slack bot token is configured. Preferences control whether matching service/environment/event types are sent. Newer numeric workflow run IDs prevent stale completion ordering from overwriting newer notification context; arbitrary SHAs are not treated as clocks.

## Provider and privacy boundaries

Generation uses `GEMINI_MODEL` (default `gemini-3.5-flash-lite`); embeddings use `GEMINI_EMBEDDING_MODEL` (default `gemini-embedding-001`). SDK calls use verified HTTPS REST transport and bounded worker-thread requests. The advisor's five-second application wait can fall back before the underlying 30-second SDK request completes.

`LOBSTER_TRAP_BASE_URL` switches text completions to an OpenAI-compatible proxy and passes declared intent metadata. Embeddings bypass that proxy. The legacy vision configuration field is retained, but the screenshot ingestion path is text-only. Proxy/model presence is not an independently validated security policy.

Credential patterns, Presidio and regex fallbacks reduce disclosure risk. Manual/Slack input, API query strings, logs and previously stored incident events have separate exposure boundaries; see [README privacy boundaries](../README.md#privacy-boundaries). Review keys/service keys belong only on the backend or in the transient review request, never in public frontend configuration.

## Source map

| Concern | Primary files |
| --- | --- |
| App/configuration | `backend/app/main.py`, `backend/app/config.py` |
| Event ingestion | `backend/app/routes/events.py`, `backend/app/services/event_pipeline.py` |
| Incident memory and providers | `incident_memory.py`, `embedding_service.py`, `gemini_service.py` under `backend/app/services/` |
| Companion | `experience_advisor.py`, `routes/experiences.py`, `frontend/src/components/ExperienceAdvisor.jsx` |
| Library and practice | `experience_library.py`, `frontend/src/components/Experiences.jsx`, `backend/app/guardrails/exercises.py` |
| Executable rules | `backend/app/guardrails/`, `tools/dejavu_guardrail.py`, `.github/workflows/guardrail.yml` |
| Notification persistence | `backend/app/guardrails/notification_storage.py`, `notifications.py` |
| Frontend shell/check/rules | `App.jsx`, `components/GuardrailCheck.jsx`, `components/RulesView.jsx` under `frontend/src/` |
| Causal graph and alerts | `frontend/src/components/CausalGraph.jsx`, `PredictionModal.jsx` |
| Offline/browser verification | `backend/tests/`, `frontend/tests/experiences.spec.js`, `backend/tests/ui_server.py` |

## Deployment boundaries

Use the full repository checkout for the local demonstration. Current backend container contexts omit repository-root rule/fixture/CLI assets; deployed guardrails need explicit packaging/mounts and persistent rule/draft storage. Supabase storage alone does not persist adopted local files.

Shared-key lesson review is a prototype control. Other application routes do not provide tenant/user authentication; put the service behind trusted access. Future hardening needs identity-backed authorization, shared pub/sub, a consistent vector migration strategy and broader supported capacity models. These are extension points, not delivered features.
