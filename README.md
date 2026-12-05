# DejaVu Ops

**Turn incident experience into reviewed advice and reproducible pre-merge checks.**

Built by **APEX SYNAPSE** for **HackWithHyderabad 4.0**.

DejaVu Ops combines an incident workspace, a shared Experience Library and a deterministic deployment guardrail. Developers retrieve evidence from previous failures during an incident, approve a lesson for their service, and adopt a supported capacity rule that checks proposed Kubernetes deployments before merge.

The guardrail enforces **one failure class: database connection-pool demand exceeding a service's verified allocation during a rollout**. Retrieved lessons and AI forecasts are advisory; they do not automatically become blocking rules.

## What is implemented

| Area | Current behavior |
| --- | --- |
| Deploy check | Structured YAML evaluation, arithmetic, offending line, source incident and a suggested pool size previewed with the same evaluator |
| Rules | Evidence-backed drafts, explicit allocation/reviewer input, adoption and version history; CI trusts rules committed to the base branch |
| Incidents | Structured events, historical-action warnings, AI-assisted cascade predictions, causal graph and draft/final post-mortems |
| Experiences | Role/category filters, full lessons, attribution, JSON import/export, duplicate detection, copied links and pending rule drafts |
| Incident companion | Workspace-approved lessons matched to new actions using scope and technical evidence, with shared Useful/Irrelevant feedback |
| Notifications | Guardrail check notifications with database persistence, retries, deduplication and expiring delivery claims |
| Screen context | Local capture performs OCR/redaction and sends text; uploaded images are processed on the API host before model use |

The header has **four destinations: Deploy check, Incidents, Rules and Experiences**. Deploy check opens by default; a copied experience link opens its lesson directly.

## Documentation

| Guide | Purpose |
| --- | --- |
| [JUDGING.md](JUDGING.md) | Pitch, reproducible demo, code evidence and judging limits |
| [Architecture](docs/ARCHITECTURE.md) | Runtime boundaries, storage, matching and real-time behavior |
| [Deploy guardrail](docs/GUARDRAIL.md) | Capacity model, rule format, CLI, CI and adoption workflow |
| [Integration and verification](docs/INTEGRATION_FIXES.md) | Library/companion setup, API contracts, tests and troubleshooting |

With the API running, [Swagger](http://localhost:8000/docs), [ReDoc](http://localhost:8000/redoc) and [OpenAPI JSON](http://localhost:8000/openapi.json) describe the routes. `/health` reports liveness and whether selected settings are present; it does **not** validate credentials, migrations or provider access.

## Quick start

Use Python 3.11+ and Node.js 20 locally. CI uses Python 3.12 and Node.js 20. The full incident API requires Supabase and a usable Gemini configuration. Slack and local capture are optional integrations.

```bash
git clone https://github.com/TheLoneSynapse-duo/test-final-phase.git
cd test-final-phase
```

### Configure the backend

```bash
cd backend
python -m venv .venv
source .venv/bin/activate
# Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install -r requirements/base.txt pyyaml
cp .env.example .env
# Fill backend/.env with your configuration; never commit it.
```

Set `SUPABASE_URL`, `SUPABASE_KEY` and `GEMINI_API_KEY`. Set `SUPABASE_SERVICE_KEY` for backend-only advisor tables and durable server operations. To approve/revoke lessons, configure a separate random `EXPERIENCE_REVIEW_SECRET`; enter it in the lesson review form, never in frontend environment variables.

### Apply the database migrations

Run each complete SQL file in the Supabase SQL editor **in order**. Existing installations must apply their missing migrations.

| Order | File | Purpose |
| --- | --- | --- |
| 001 | [001_initial_schema.sql](backend/migrations/001_initial_schema.sql) | Incident/event memory and vector search |
| 002 | [002_predictions_table.sql](backend/migrations/002_predictions_table.sql) | Predictions |
| 003 | [003_co_responder.sql](backend/migrations/003_co_responder.sql) | Co-responder support |
| 004 | [004_postmortem_retrospective.sql](backend/migrations/004_postmortem_retrospective.sql) | Post-mortem lifecycle |
| 005 | [005_notifications.sql](backend/migrations/005_notifications.sql) | Notification preferences, events and deliveries |
| 006 | [006_experiences.sql](backend/migrations/006_experiences.sql) | Experience Library |
| 007 | [007_experience_practice.sql](backend/migrations/007_experience_practice.sql) | Practice metadata compatibility |
| 008 | [008_notification_claims.sql](backend/migrations/008_notification_claims.sql) | Expiring delivery claims |
| 009 | [009_experience_advisor.sql](backend/migrations/009_experience_advisor.sql) | Approvals, incident scope and saved advice |

Migration 009 denies anon/authenticated database roles access to its tables; use the service role key **on the backend only**. The data API does not create missing tables.

### Start the API and frontend

From `backend/`, with the virtual environment active:

```bash
python -m uvicorn app.main:app --reload --port 8000
```

In a second terminal, from the repository root:

```bash
npm ci --prefix frontend
npm run dev --prefix frontend
```

Open [http://localhost:3000](http://localhost:3000). Vite proxies `/api` and `/ws` to port 8000.

## Try the deployment guardrail

```text
planned pods = replicas + rollout surge
surge        = integer maxSurge, or ceil(replicas × percentage); default 25%
demand       = planned pods × selected container's DB_POOL_SIZE
PASS         = demand <= verified allocation reserved for this service
```

`Recreate` has no surge. The model assumes one pool per pod and does not establish a universal rollout upper bound. Old-revision connection overlap, multiple worker pools, other containers, overflow and external poolers need separate capacity analysis.

From the repository root, with PyYAML installed:

```bash
python tools/dejavu_guardrail.py check --rules .dejavu/rules \
  --rule checkout-db-pool-budget --head .
# Checked-in deployment: 17 × 9 = 153 <= 160; exit 0.

python tools/dejavu_guardrail.py demo --rules .dejavu/rules
# Demonstrates unsafe 17 × 15 = 255 > 160 and corrected 17 × 9 = 153 <= 160.
```

The bundled target is `prod/checkout-api`, with 160 reserved connections and rule versions v1/v2; v2 is the latest checked-in version. This is labelled demonstration evidence, not a real customer incident.

CI checks exactly the adopted rule's `manifests`, using the **base branch's checker and rules**. Missing or ambiguous inputs require review and fail the CLI check. An API-adopted rule becomes CI authority only after its file is committed and merged into that base branch. See [the guardrail guide](docs/GUARDRAIL.md).

## Turn a lesson into live incident advice

1. Open **Experiences**, read the lesson and inspect its source/evidence. Imported and bundled demo lessons start unapproved for live matching.
2. In **Use in live incidents**, enter a reviewer label and service/environment, then approve with the workspace key. Approval requires attribution, evidence, a resolution and lessons. It is separate from the card's source-verification badge.
3. Open an active incident. Save the same scope and optional technology tags in **Incident companion**, with **Check new actions** enabled.
4. Submit a related action. Matching uses recent observations plus the new action, requires technical word overlap and excludes disjoint explicit technology tags. Compatible embeddings add a semantic threshold; unavailable/incompatible embeddings use labelled keyword fallback.
5. Inspect the recorded action, evidence, resolution and prevention checks. **Useful / Irrelevant** stores shared team feedback; **Open lesson** opens the source. Advice reloads after reconnect, and repeats for the same incident/content/scope are suppressed.

Edits to relevant content invalidate approval; revocation stops future matching. Resolved incidents receive no new advice. Old advice is marked inactive when its review or scope changes. An advisory match does not prove an action is unsafe and never automatically blocks a merge.

With no Supabase URL, the library/advisor can use temporary process memory in isolated local use; the full incident API still needs Supabase. Configured storage failures return 503 rather than silently claiming an in-memory save succeeded. Exercise runs are process-local; saved learning records retain practice metadata through the library.

## Notifications without watching the dashboard

| Path | Setup | Delivery behavior |
| --- | --- | --- |
| Guardrail CI notifications | Backend `NOTIFICATION_SECRET`, valid `SLACK_BOT_TOKEN`, enabled matching preferences; Actions repository variable `APP_URL` and secret `NOTIFICATION_SECRET` | Saved events/deliveries, retries and 60-second claims; at-least-once behavior during send/save failures |
| Incident companion summaries | Valid backend `SLACK_BOT_TOKEN` and `SLACK_INCIDENT_CHANNEL` | Best-effort summary after saving advice; this path has no durable retry queue |

Actions `APP_URL` is the backend origin; its secret must match the backend. Notification-reporting failures do not change the capacity verdict. Preferences support service/environment/event filters and a test destination; testing sends a real message when configured.

## Privacy boundaries

| Input/path | Actual boundary |
| --- | --- |
| Local screen capture | OCR/redaction runs on the engineer's machine. Only sanitized text is posted; pixels remain local. |
| Browser/API image upload | Image bytes reach the API host. OCR/redaction runs there; the model receives text, not pixels. |
| Screen processing failure | Capture is rejected; there is no model retry with the raw image. |
| Slack/manual text | Can be sent to the model and stored in incident memory; this path has no universal pre-ingestion redaction guarantee. |
| Advisor retrieval | Sanitizes its lesson snapshots and incident text before embedding; it does not retroactively sanitize the original incident pipeline. |
| Library export | Recursively redacts text, including nested practice/attribution fields, with a regex fallback. |

Credential patterns and optional Presidio reduce disclosure risk; the regex fallback has more limited personal-data coverage. Detection can miss secrets or PII. Test with synthetic data before sensitive use. Event text is sent as query parameters by the capture/manual API paths, so protect API/proxy logs as well as the database.

`LOBSTER_TRAP_BASE_URL` optionally routes text completions to `<base>/chat/completions`, including declared intent metadata. Embeddings still call Google directly. Proxy configuration is not proof of policy coverage. The ingestion pipeline does not send images to a vision model.

## Configuration

[backend/app/config.py](backend/app/config.py) defines settings. Start the API from `backend/` to load `backend/.env`.

| Variable | Purpose |
| --- | --- |
| `SUPABASE_URL`, `SUPABASE_KEY` | Incident database connection |
| `SUPABASE_SERVICE_KEY` | Backend-only access, including protected advisor tables |
| `GEMINI_API_KEY` | Generation and embeddings |
| `GEMINI_MODEL` | Default `gemini-3.5-flash-lite`; explicit values override it |
| `GEMINI_EMBEDDING_MODEL` | Default `gemini-embedding-001`, requests 768 dimensions; legacy incident SQL uses 1536 (see architecture) |
| `GEMINI_VISION_MODEL` | Legacy field; screen ingestion remains text-only |
| `LOBSTER_TRAP_BASE_URL` | Optional text-completion proxy base URL |
| `EXPERIENCE_REVIEW_SECRET` | Workspace key for lesson approval/revocation |
| `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`, `SLACK_SIGNING_SECRET` | Slack credentials |
| `SLACK_INCIDENT_CHANNEL` | Incident/lesson channel; incoming listener compares the Slack channel ID |
| `SLACK_NOTIFIER_CHANNEL` | Default guardrail notification destination |
| `NOTIFICATION_SECRET` | Shared secret checked by notification ingest |
| `NOTIFICATION_MAX_RETRIES`, `NOTIFICATION_RETRY_BASE_SECONDS` | Guardrail delivery retry settings |
| `WARNING_SIMILARITY_THRESHOLD` | Historical warning threshold, separate from companion matching |
| `CORS_ORIGINS` | JSON array of allowed frontend origins |
| `HOST`, `PORT`, `SCREEN_CAPTURE_INTERVAL` | API/capture connection and interval settings |

The rule loader reads `DEJAVU_RULE_DIR`/`DEJAVU_DRAFT_DIR`; GitHub status reads `GITHUB_TOKEN`/`GH_TOKEN`. Deployed frontends use public `VITE_API_BASE_URL` for the backend origin. Never put service/review secrets in `VITE_` variables.

Generation/embedding SDK calls use verified HTTPS REST transport, bounded requests and background threads. The advisor waits five seconds for its embedding before keyword fallback; an underlying SDK call can continue up to its 30-second limit. The legacy `google-generativeai` dependency still emits a deprecation warning.

## Optional agents and deployment

Install Tesseract on the capture machine. From `backend/`, with its environment active:

```bash
python -m pip install -r requirements/screen-capture.txt
PYTHONPATH=. DEFAULT_INCIDENT_ID=YOUR_INCIDENT_UUID CAPTURE_MODE=interval \
  python ../agents/screen-capture/capture.py
# CAPTURE_MODE=keystroke selects the alternative local capture mode.

PYTHONPATH=. DEFAULT_INCIDENT_ID=YOUR_INCIDENT_UUID \
  python ../agents/slack-listener/listen.py
```

Replace `YOUR_INCIDENT_UUID` with an incident created in the app. These examples use POSIX environment syntax. `PYTHONPATH=.` supplies backend imports, and the working directory supplies `.env`. The Slack sidecar has its own pipeline/process and does not share the API WebSocket hub; validate Socket Mode, attachment ingestion and frontend push behavior separately. FastAPI does not start it.

[Compose](docker/docker-compose.yml) runs from `docker/` with `docker compose up --build`, using `backend/.env`, API port 8000 and UI port 3000. The current container build contexts do not package repository-root `.dejavu`, `deploy` and `tools` assets. Supply those assets and persistent rule storage for a complete hosted guardrail demo; the documented local demo uses the full checkout.

For split deployment, configure frontend `VITE_API_BASE_URL`, backend `CORS_ORIGINS`, and the API host's `PORT`. [Railway configuration](backend/railway.toml) and the [backend Dockerfile](backend/Dockerfile) are included. These files do not prove a live deployment is ready.

## Tests and verification

From the repository root:

```bash
python -m pip install -r backend/requirements/test.txt uvicorn
python -m pytest backend/tests -q
npm ci --prefix frontend
npm run build --prefix frontend
(cd frontend && npx playwright install chromium && npm run test:e2e)
```

Browser tests launch a test API and Vite on ports 8000/3000. Keep them free: local Playwright may otherwise reuse existing servers. Linux may require `npx playwright install --with-deps chromium`.

The merged companion implementation passed **295 offline backend tests, two browser workflows and the production frontend build** in [hosted CI](https://github.com/TheLoneSynapse-duo/test-final-phase/actions/runs/47498096328). The checked-in deployment also passes the local capacity check at 153/160 connections. External provider/delivery boundaries are replaced in tests; this does not prove live Slack delivery, OCR accuracy, migrations or quotas in another environment. See [integration verification](docs/INTEGRATION_FIXES.md).

## Limits

- One executable capacity-rule class and one bundled UI target; CPU/memory/retry lessons remain advisory.
- Capacity arithmetic depends on the printed assumptions; old-revision connection overlap, multiple worker pools and external poolers are not modelled.
- Review uses a shared workspace key and attribution label, not authenticated reviewer identities. The wider prototype lacks tenant authentication and needs trusted access.
- AI forecasts/retrieval require human review. No measured prediction accuracy, prevented-outage count or guaranteed hackathon outcome is claimed.
- Rule adoption writes local files. Persistent deployment storage and committing rules into CI authority remain operator responsibilities.

## Team and license

**APEX SYNAPSE** · [MIT](LICENSE).
