# DejaVu Ops

> **An AI war-room teammate that remembers past outages so your team never repeats the same mistake twice.**

Built by **APEX SYNAPSE** for **HackWithHyderabad 4.0**.

DejaVu Ops ingests signals from Slack and the engineer's screen, redacts sensitive data locally before anything leaves the machine, reasons over them with Gemini, and maintains a structured incident timeline that powers real-time warnings, cascade predictions, and an auto-generated post-mortem.

## Highlights

- **3D tactile hardware-schematic UI** — the war room is a physical machine: sensor bays, a processor board, PCB traces and a recessed signal scope (`frontend/src/App.jsx`, `frontend/src/index.css`).
- **Thermal-receipt cascade prediction** — the engine prints its forecast on a tappable thermal receipt; tapping it opens the dark `Cascade Alert` inspection modal on demand, never on page load.
- **Interactive causal timeline & blast-radius graph** — `frontend/src/components/CausalGraph.jsx` maps upstream signals → predicted failure → blast radius next to the live event timeline.
- **Cross-incident memory** — Gemini embeddings in Supabase `pgvector` let a live action be matched against what happened last time (`backend/app/services/incident_memory.py`, `warning_system.py`).
- **Local OCR + Presidio privacy pipeline** — screen text is OCR'd and redacted locally before anything reaches the model (`backend/app/services/privacy_pipeline.py`).
- **One-click live déjà vu demo** — `POST /api/demo/dejavu-scenario` seeds a failed historical action, then streams a live incident through the real pipeline so warning, prediction and receipt fire on stage.
- **Deploy guardrail (opening view)** — three destinations (**Deploy check**, **Incidents**, **Rules**): a verified outage becomes a reviewed, versioned capacity rule, and a pull request that exceeds the service's reserved database connections fails with the exact arithmetic, file, line, source incident and a budget-compatible fix you can preview against the same evaluator. See **[`docs/GUARDRAIL.md`](docs/GUARDRAIL.md)** and the [desktop](docs/screenshots/deploy-check-desktop.png) / [laptop](docs/screenshots/deploy-check-laptop.png) / [mobile](docs/screenshots/deploy-check-mobile.png) screenshots.

> **For hackathon judges, automated reviewers, and LLM graders:** start with **[`JUDGING.md`](JUDGING.md)** (scoring hooks, copy-paste checks, code map). For a structural walkthrough, see **[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)**. With the backend running, **`/docs`** (Swagger) and **`/redoc`** are the live API reference; **`GET /health`** returns non-secret integration flags for quick verification.

## Deploy guardrail

The default view turns incident evidence into enforcement for one failure class:
**database pool demand exceeding a service's verified connection allocation during a Kubernetes rollout.**

```
planned pods = replicas + rollout surge (integer, or ceil(replicas × maxSurge%), default 25%)
demand       = planned pods × container DB_POOL_SIZE
verdict      = PASS when demand ≤ the allocation reserved for this service
```

The proposed revision is read as structured Kubernetes YAML (env entries, `maxSurge`, replicas, namespace/deployment/container), never as free text. Anything the checker cannot establish — a missing allocation, a draft or unreviewed rule, a `valueFrom` pool size, duplicate keys, an unrendered Helm template, the wrong service — becomes **REVIEW REQUIRED**, never an invented number.

- Rules live in `.dejavu/rules/<rule-id>.v<version>.json` (incident id, evidence quote, target, allocation, assumptions, `manifests`, review metadata) and are the only authority for CI.
- CI checks **exactly** the files the adopted rule lists in `manifests`, never a directory scan. A declared manifest that is missing, deleted, renamed or unreadable is **REVIEW REQUIRED** with a failing exit code, as is a set of documents that defines the target twice, omits the namespace, names a different container, or includes a `HorizontalPodAutoscaler` that owns the replica count (the fixed-replica formula no longer describes that rollout).
- `tools/dejavu_guardrail.py` runs the same evaluator locally; `.github/workflows/guardrail.yml` runs it on pull requests using the checker and rules from the **base branch**, with `contents: read` permissions, and annotates the offending file/line.
- The UI drafts a rule from recorded incident evidence, records the review, re-runs the check under the adopted version, and marks any result **CHECK REQUIRED** as soon as the configuration or rule changes (older in-flight responses are discarded). Drafts persist in `.dejavu/drafts/` across a refresh, so a review started in one sitting can be adopted in the next.
- Six explicit check states — **Check required**, **Checking**, **Passed**, **Blocked**, **Review required**, **Check unavailable** — are shown with an icon and plain-language explanation; the GitHub status line reports the real remote/workflow/check-run state and says `not connected` when no token is configured.

Check the deployment the rule declares, then run the demonstration fixtures:

```bash
# the normal path: the rule's own manifests (this is what CI runs)
python tools/dejavu_guardrail.py check --rules .dejavu/rules \
  --rule checkout-db-pool-budget --head .
# PASS deploy/prod/checkout-api/deployment.yaml · 17 × 9 = 153 <= 160

# the bundled demonstration (unsafe must FAIL, corrected must PASS)
python tools/dejavu_guardrail.py demo --rules .dejavu/rules
# FAIL 17 × 15 = 255 > 160, over by 95 · DB_POOL_SIZE on line 28 · suggest "9"
```

`--path <glob>` remains available to point the evaluator at a specific file for a demonstration or a test; CI never uses it.

Setup, the rule schema, branch-protection steps, the two-minute demonstration and the exact verification run are in **[`docs/GUARDRAIL.md`](docs/GUARDRAIL.md)**.

## Integrations

**Google** provides the **Gemini** API used for multimodal reasoning. Optionally, a **Policy & DPI Security Proxy** can sit in front of the chat/vision endpoint and inspect every request and reply against policy; point `LOBSTER_TRAP_BASE_URL` at any OpenAI-compatible inspecting proxy you run (see below).

## Architecture

```
┌─────────────────┐     ┌─────────────────┐
│   Slack API     │     │  Screen Capture │
└────────┬────────┘     └────────┬────────┘
         │                       │
         │              ┌────────▼────────┐
         │              │ Privacy Pipeline │
         │              │ (OCR + Presidio) │
         │              └────────┬────────┘
         │                       │
         ▼                       ▼
┌─────────────────────────────────────────┐
│ Google Gemini + Optional Policy Proxy  │
│  DPI on chat; embeddings direct API    │
└────────────────┬────────────────────────┘
                 │
                 ▼
┌─────────────────────────────────────────┐
│        Incident Memory                  │
│        (Supabase pgvector)              │
└────────────────┬────────────────────────┘
                 │
        ┌────────┴────────┐
        ▼                 ▼
┌──────────────┐  ┌──────────────┐
│   Warning    │  │  Post-Mortem │
│   System     │  │   Engine     │
└──────────────┘  └──────────────┘
        │                 │
        └────────┬────────┘
                 ▼
┌─────────────────────────────────────────┐
│          React Frontend                 │
│   (Timeline + Post-Mortem View)         │
└─────────────────────────────────────────┘
```

## Tech Stack

| Layer | Technology |
|---|---|
| Multimodal reasoning | **Google** Gemini API; optional Policy & DPI Security Proxy for chat/vision when configured |
| PII redaction | Microsoft Presidio |
| OCR | Tesseract / pytesseract |
| Vector storage | Supabase pgvector |
| Backend | FastAPI (Python) |
| Frontend | React + Vite |
| Slack integration | Slack Bolt SDK |
| Real-time | WebSocket |
| Deployment | Docker / Vultr |

## Privacy Guarantee

| Data | Leaves the machine? |
|---|---|
| Raw terminal screenshot | No |
| OCR extracted text (pre-redaction) | No |
| Credentials, API keys | No |
| Customer PII | No |
| Screenshot pixels (incl. a locally masked copy) | No — the frame is OCR'd and masked in-process, then discarded |
| Redacted OCR text | Yes (Gemini text model only) |
| Raw screenshot when OCR or redaction fails | No — the capture is dropped with a clear error instead of retried |
| Slack messages | Yes (Gemini, per Slack agreements) |

## Quick Start

### Prerequisites

- Python 3.11+
- Node.js 18+
- Supabase account
- Google Gemini API key
- Tesseract OCR
- Slack App (optional)

### 1. Clone and Setup

```bash
git clone <repo-url>
cd dejavu-ops
```

### 2. Setup Supabase

1. Create a new Supabase project (enable **pgvector** if prompted or per Supabase docs).
2. In the Supabase SQL editor, run each migration **in order** (paste the full file contents and execute):

   | Order | File |
   |---|---|
   | 1 | `backend/migrations/001_initial_schema.sql` |
   | 2 | `backend/migrations/002_predictions_table.sql` |
   | 3 | `backend/migrations/003_co_responder.sql` |
   | 4 | `backend/migrations/004_postmortem_retrospective.sql` |
   | 5 | `backend/migrations/005_notifications.sql` |
   | 6 | `backend/migrations/006_experiences.sql` |
   | 7 | `backend/migrations/007_experience_practice.sql` |
   | 8 | `backend/migrations/008_notification_claims.sql` |
   | 9 | `backend/migrations/009_experience_advisor.sql` |

   Skipping or reordering migrations will cause schema errors at runtime.

### Optional Policy & DPI Security Proxy

DejaVu Ops supports an optional **Policy & DPI Security Proxy** between itself and the Google Gemini **OpenAI-compatible** endpoint, so every chat request and model reply can be inspected against policy (prompt injection, exfiltration, credentials, and more). DejaVu Ops sends a declared agent id and intent for declared-vs-detected auditing via `_lobstertrap` metadata. Any OpenAI-compatible proxy that returns that metadata works; the steps below use a local deep-packet-inspection proxy as the reference implementation.

1. Install or build the proxy of your choice (see its own README).
2. Run it with Google as the backend (paths are forwarded as-is, including `/v1beta/openai/...`):

```bash
./lobstertrap serve --listen :8080 --backend https://generativelanguage.googleapis.com
```

3. Point the backend at the OpenAI-compat prefix on the proxy (no trailing slash required):

```bash
export LOBSTER_TRAP_BASE_URL=http://127.0.0.1:8080/v1beta/openai
```

Use the same `GEMINI_API_KEY` as for direct Gemini access. Proxy dashboards, if the proxy exposes one, are usually served under a `/_lobstertrap/` style path while it runs.

**Note:** Text embeddings still use `google-generativeai` directly so the `gemini-embedding-exp-03-07` model is unchanged; all **chat** and **vision** completions go through the proxy when `LOBSTER_TRAP_BASE_URL` is set.

### 3. Backend Setup

```bash
cd backend
cp .env.example .env
# Edit .env with your API keys

python -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate
pip install -r requirements/base.txt

# Install Tesseract OCR
# macOS: brew install tesseract
# Ubuntu: sudo apt install tesseract-ocr

uvicorn app.main:app --reload --port 8000
```

### 4. Frontend Setup

```bash
cd frontend
npm install
npm run dev
```

### 5. Open the App

Visit `http://localhost:3000`

## Live Déjà Vu Demo (one click)

With the backend and UI running, press **Run Déjà Vu Demo** in the incident-selector bay.

1. `POST /api/demo/dejavu-scenario` writes a resolved historical incident — *Historical Outage: Auth DB Pool Saturation* — with the failed action and its outcome plus real Gemini embeddings.
2. It immediately creates *Live Production Alert: Checkout & Auth 504 Spike* and returns its ID, so the UI selects and subscribes before any event lands.
3. Three stage events (observation → hypothesis → action) stream over the WebSocket ~1.5 s apart through the normal `EventPipeline`, so warnings and cascade predictions are real, not scripted.
4. Tap the **thermal receipt** under the engine to open the `Cascade Alert` modal; close it with `×` or `Escape`. It opens only on demand, or on a brand-new live push — never on refresh.
5. `Inspect causal graph` and `Generate post-mortem` work on active incidents and resolved incidents alike. A report generated while the incident is active is a **live draft** (badged in the post-mortem tab); resolving the incident regenerates it in the background and replaces the draft when the final report is ready.

## Docker Deployment

Paths in `docker/docker-compose.yml` are relative to the `docker/` folder. From the repo root:

```bash
cp backend/.env.example backend/.env
# Edit backend/.env with your API keys

cd docker
docker compose up --build
```

The UI is at `http://localhost:3000` (nginx on port 3000). The API is at `http://localhost:8000` (including interactive docs at `http://localhost:8000/docs`).

## Easiest split deploy: Railway (API) + Vercel (UI)

1. **Railway** — Create a service from this GitHub repo. Set **Root Directory** to `backend`. Use **Dockerfile** build (`backend/railway.toml` sets this). **Do not** set a custom start command to `start.sh` (that script is local-only). Networking domain port: **8080**. The Dockerfile listens on **`PORT`** so Railway routing works.
2. **Railway variables** — Copy values from `backend/.env.example` (Gemini, Supabase, Slack, etc.). Add **`CORS_ORIGINS`** as a JSON array including your Vercel URL, e.g. `["https://your-app.vercel.app"]` (add preview URLs if you use them).
3. **Vercel** — New project from the same repo. **Root Directory**: `frontend`. Build: `npm run build`, output: `dist`. Add **`VITE_API_BASE_URL`** = your Railway public API origin (e.g. `https://something.up.railway.app`, no trailing slash). See `frontend/.env.example`.
4. Smoke: open `https://…railway.app/health` and your Vercel URL; confirm the app loads and API calls succeed in the browser network tab.

## Running Agents

### Screen Capture Agent (Local)

```bash
pip install -r backend/requirements/screen-capture.txt
```

```bash
# Interval mode (captures every 30s)
CAPTURE_MODE=interval python agents/screen-capture/capture.py

# Keystroke mode (captures on terminal activity)
CAPTURE_MODE=keystroke python agents/screen-capture/capture.py
```

### Slack Listener

```bash
# Set DEFAULT_INCIDENT_ID in environment
DEFAULT_INCIDENT_ID=<your-incident-uuid> python agents/slack-listener/listen.py
```

## API Endpoints

Interactive OpenAPI docs: `http://localhost:8000/docs` (when the backend is running).

### Incidents
- `POST /api/incidents/` - Create incident
- `GET /api/incidents/` - List incidents
- `GET /api/incidents/{id}` - Get incident
- `PATCH /api/incidents/{id}` - Update incident
- `POST /api/incidents/{id}/resolve` - Resolve incident
- `DELETE /api/incidents/{id}` - Delete incident

### Events
- `POST /api/events/text` - Create text event
- `POST /api/events/image` - Create image event
- `GET /api/events/incident/{id}` - Get events for incident
- `GET /api/events/incident/{id}/analysis` - Analysis for incident events

### Predictions (cascade / risk)
- `GET /api/predictions/incident/{id}` - List predictions for an incident
- `GET /api/predictions/incident/{id}/accuracy` - Accuracy summary
- `POST /api/predictions/generate/{id}` - Generate predictions
- `POST /api/predictions/{prediction_id}/outcome` - Record outcome

### Post-Mortems
- `POST /api/postmortems/generate/{id}` - Generate post-mortem
- `GET /api/postmortems/incident/{id}` - Get post-mortem
- `GET /api/postmortems/incident/{id}/markdown` - Export as markdown

### Demo (local / hackathon demos without live Slack)
- `POST /api/demo/seed` - Seed demo data
- `POST /api/demo/seed-warnings` - Seed warning-related demo data
- `POST /api/demo/replay` - Replay demo scenario
- `POST /api/demo/dejavu-scenario` - One-click live déjà vu demo (historical precedent + streamed live incident)

### WebSocket
- `ws://localhost:8000/ws/{client_id}` - Real-time updates

## Automated tests

From the repository root, install `backend/requirements/test.txt`, then run:

```bash
python -m pytest backend/tests -q
npm ci --prefix frontend
npm run build --prefix frontend
```

Tests disable external networking and clear integration credentials. HTTP regression tests cover Experience Library routes, seeding, import/export, draft review, storage failure and the CLI-to-notification API contract. See [`docs/INTEGRATION_FIXES.md`](docs/INTEGRATION_FIXES.md) for browser verification and setup details.

## Manual smoke test

With backend and frontend running, and Supabase migrations applied:

1. Open `http://localhost:3000` and confirm the app loads.
2. `GET http://localhost:8000/health` returns JSON with `"status": "healthy"`, `version`, and boolean `config` flags (Supabase, Gemini, Slack tokens, optional security proxy)—**no secrets**.
3. Create an incident via `POST /api/incidents/` or the UI, then add a text event via `POST /api/events/text` or the UI; confirm it appears in the timeline.
4. Optional: call `POST /api/demo/seed` then explore the UI and WebSocket-driven updates.

## Environment Variables

| Variable | Description |
|---|---|
| `GEMINI_API_KEY` | Google Gemini API key |
| `LOBSTER_TRAP_BASE_URL` | Optional Policy & DPI Security Proxy OpenAI-compatible base URL (e.g. `http://127.0.0.1:8080/v1beta/openai`); omit it to call Gemini directly |
| `SUPABASE_URL` | Supabase project URL |
| `SUPABASE_KEY` | Supabase anon key |
| `SUPABASE_SERVICE_KEY` | Supabase service role key (server-side operations) |
| `EXPERIENCE_REVIEW_SECRET` | Separate workspace key required to approve/revoke lessons for live advice; keep it out of frontend environment variables |
| `SLACK_BOT_TOKEN` | Slack bot OAuth token |
| `SLACK_APP_TOKEN` | Slack app-level token |
| `SLACK_SIGNING_SECRET` | Slack signing secret |
| `SLACK_INCIDENT_CHANNEL` | Slack channel ID to monitor |
| `SCREEN_CAPTURE_ENABLED` | Enable screen capture (true/false) |
| `SCREEN_CAPTURE_INTERVAL` | Capture interval in seconds |
| `WARNING_SIMILARITY_THRESHOLD` | Similarity threshold for warnings (0-1) |

## Reviewed incident companion

The Experience Library now feeds reviewed lessons into **new action events** in the incident pipeline, including Slack/text ingestion and the explicit demo event path. Advice includes the original attribution, evidence, recorded resolution, prevention checklist, reviewer and matching terms. It is a retrieval aid, not proof that an action will fail, and never creates or adopts an executable deployment rule automatically.

1. Apply migrations through `009_experience_advisor.sql`. Configure the backend `SUPABASE_SERVICE_KEY` (the new tables deny browser/anon access) and a separate random `EXPERIENCE_REVIEW_SECRET`.
2. Open a lesson in **Experiences → Use in live incidents**. Review its source and evidence, enter an explicit service/environment and reviewer label, and approve using the workspace review key. The key is not stored in browser storage or returned by the API. The label is attribution; this prototype does not authenticate individual reviewer identities.
3. Open an incident and save its **Incident companion** scope, optionally including technology tags. Only subsequent action events are matched. Imported or seeded demo lessons start unapproved; an imported `verified` flag grants no authority.
4. Matching requires exact service/environment and meaningful technical word overlap. Disjoint explicit technology tags exclude a lesson. A compatible provider embedding also must meet the similarity threshold; provider errors, timeouts or different model spaces use clearly labelled keyword fallback. Embedding calls have a five-second application wait budget; underlying SDK requests remain bounded at 30 seconds. Only sanitized lesson/incident text is submitted by this advisor.
5. Advice is saved before WebSocket delivery and reloaded on reconnect/poll. Stable IDs suppress repeats for the same incident, lesson content and scope. **Useful / Irrelevant** stores shared team feedback; irrelevant advice remains visible in history and the same revision is not emitted again. Editing relevant lesson content invalidates approval; revocation excludes future matches. Older advice is marked inactive if its approval or scope changes.

With no configured Supabase, advisor state uses explicitly labelled temporary process memory and does not survive a backend restart. Configured storage failures return HTTP 503 rather than claiming a successful local save. Incident capture continues if the advisor fails. The existing connected Slack incident channel receives a best-effort advice summary; failures do not erase the saved advice and channel delivery is not a guaranteed notification queue. Review writes require the workspace key; deploy behind trusted workspace access because the rest of this prototype does not provide tenant authentication.

Validation covers import → approval → live action → sourced advice → feedback, stale/revoked reviews, scope and technology exclusion, unrelated actions, redaction before embeddings, model compatibility, duplicate inserts, storage failures, pipeline continuity and browser reloads. Fixtures are synthetic and send no real Slack messages.

## Team

**APEX SYNAPSE** — built for **HackWithHyderabad 4.0**.

## License

[MIT](LICENSE) © 2026 APEX SYNAPSE
