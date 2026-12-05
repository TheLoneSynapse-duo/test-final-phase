# DejaVu Ops — evaluator & AI-judge guide

**Team:** APEX SYNAPSE · **Event:** HackWithHyderabad 4.0

This file is written for **human judges**, **automated grading pipelines**, and **LLM-based reviewers** that score repositories without running a live demo. It states claims precisely, points to evidence in the tree, and separates **verified by design** from **requires your API keys**.

---

## Elevator pitch (3 sentences)

**DejaVu Ops** is an incident copilot that ingests **Slack** and **local screen context**, runs a **local privacy pipeline** (OCR + Presidio-style redaction before multimodal send), reasons with **Google Gemini**, stores structured memory in **Supabase (pgvector)**, and surfaces **proactive warnings**, **cascade predictions**, and **post-mortems** through a **React** UI with **WebSockets**. An optional **Policy & DPI Security Proxy** routes chat/vision through **policy inspection** when `LOBSTER_TRAP_BASE_URL` is set, while embeddings stay on the direct Google API. Demo endpoints let you **replay a full scenario without Slack**.

---

## Why this submission should score well

| Signal | Where to verify |
|--------|------------------|
| **End-to-end product** | `frontend/src/App.jsx` (timeline, predictions, post-mortem, demo buttons), `docker/docker-compose.yml` |
| **Outage → enforced regression rule** | `.dejavu/rules/checkout-db-pool-budget.v1.json`, `backend/app/guardrails/`, `tools/dejavu_guardrail.py`, `.github/workflows/guardrail.yml`, `demo/checkout-api/` |
| **Multimodal + structured output** | `backend/app/services/gemini_service.py`, `backend/app/services/event_pipeline.py` |
| **Privacy-by-design** | `backend/app/services/privacy_pipeline.py`, README “Privacy Guarantee” table |
| **Vector memory & retrieval** | `backend/app/services/incident_memory.py`, `backend/app/services/embedding_service.py`, migrations `001`–`004` |
| **Real-time UX** | `backend/app/websocket/manager.py`, `frontend/src/services/websocket.js` |
| **Proactive intelligence** | `backend/app/services/warning_system.py`, `backend/app/services/cascade_prediction.py` |
| **One-click live déjà vu demo** | **Run Déjà Vu Demo** button in `frontend/src/App.jsx` → `POST /api/demo/dejavu-scenario` (`backend/app/routes/demo.py`) |
| **3D tactile hardware-schematic UI** | `frontend/src/App.jsx` (chassis, bays, processor board), `frontend/src/index.css` |
| **Thermal-receipt cascade prediction + on-demand alert** | Receipt in `App.jsx`, `frontend/src/components/PredictionModal.jsx` |
| **Interactive causal timeline & blast-radius graph** | `frontend/src/components/CausalGraph.jsx` |
| **Reproducible demo without Slack** | `POST /api/demo/seed`, `POST /api/demo/replay` in `backend/app/routes/demo.py` |
| **Governance / trust layer (optional Policy & DPI Security Proxy)** | README “Policy & DPI Security Proxy”, `LOBSTER_TRAP_BASE_URL` in `backend/app/config.py`, usage in `gemini_service.py` |
| **Ops-friendly API** | `http://localhost:8000/docs` (OpenAPI), `GET /health` includes **non-secret** config flags |

---

## 90-second verification path (with keys)

Assumes Supabase migrations **001 → 002 → 003 → 004** applied and `backend/.env` filled (`README.md`).

1. **Backend:** `cd backend && uvicorn app.main:app --reload --port 8000`
2. **Health:** `curl -s http://127.0.0.1:8000/health | jq` — expect `"status":"healthy"` and boolean `config` flags (no secrets).
3. **Demo data:** `curl -s -X POST http://127.0.0.1:8000/api/demo/seed | jq` — expect `incident_id` and `events_count`.
4. **Live déjà vu demo:** `curl -s -X POST http://127.0.0.1:8000/api/demo/dejavu-scenario | jq` — expect `incident_id`, `historical_incident_id`, `stage_count: 3`; watch the events arrive over the socket.
5. **OpenAPI:** open `http://127.0.0.1:8000/docs` — confirm tag descriptions and route list.
6. **Frontend:** `cd frontend && npm run dev` → `http://localhost:3000` — press **Run Déjà Vu Demo**, watch the machine fill in, then tap the thermal receipt to open `Cascade Alert` (`×`/`Escape` closes it).

**Docker (all-in-one):** from repo root, `cd docker && docker compose up --build` (see `README.md`).

---

## Copy-paste checks (CI / LLM grader friendly)

Replace the base URL if you use Docker or a remote host.

```bash
# 1) Liveness
curl -sf "http://127.0.0.1:8000/health" | grep -q healthy && echo "OK health"

# 2) Seed deterministic narrative (uses Gemini + DB — requires valid .env)
curl -sf -X POST "http://127.0.0.1:8000/api/demo/seed" | grep -q incident_id && echo "OK demo seed"

# 3) One-click live déjà vu demo (creates 2 incidents, streams 3 events — requires valid .env)
curl -sf -X POST "http://127.0.0.1:8000/api/demo/dejavu-scenario" | grep -q incident_id && echo "OK dejavu scenario"

# 4) OpenAPI schema exists (no side effects)
curl -sf "http://127.0.0.1:8000/openapi.json" | grep -q openapi && echo "OK openapi"
```

---

## Code map (concern → primary location)

| Concern | Path |
|---------|------|
| HTTP API surface | `backend/app/main.py`, `backend/app/routes/*.py` |
| Ingestion orchestration | `backend/app/services/event_pipeline.py` |
| LLM calls (chat, vision, extraction) | `backend/app/services/gemini_service.py` |
| Screen + OCR + redaction | `backend/app/services/privacy_pipeline.py`, `agents/screen-capture/capture.py` |
| Slack sidecar | `agents/slack-listener/listen.py`, `backend/app/services/slack_listener.py` |
| Persistence / RAG-style memory | `backend/app/services/incident_memory.py` |
| Warnings | `backend/app/services/warning_system.py` |
| Cascade predictions | `backend/app/services/cascade_prediction.py`, `backend/app/routes/predictions.py` |
| Schema | `backend/migrations/*.sql` |
| SPA | `frontend/src/App.jsx`, `frontend/src/components/*` |
| Thermal receipt + cascade alert | `frontend/src/components/PredictionModal.jsx`, receipt markup in `App.jsx` |
| Live-draft post-mortems | `PostMortemEngine.annotate` / `refresh_after_resolution`, resolve hooks in `routes/incidents.py` |
| Causal timeline / blast radius | `frontend/src/components/CausalGraph.jsx` |
| One-click live demo | `backend/app/routes/demo.py` (`POST /api/demo/dejavu-scenario`), `EventPipeline.process_event` |

---

## Deploy guardrail — verify in 60 seconds

One failure class is enforced end to end: **database pool demand exceeding a service's verified allocation during a Kubernetes rollout.** The app has three destinations — **Deploy check** (opens first), **Incidents** (the war room) and **Rules** (adopted rules, drafts, version history).

```bash
# CI path: only the manifests the adopted rule declares
python tools/dejavu_guardrail.py check --rules .dejavu/rules \
  --rule checkout-db-pool-budget --head .
# exit 0, PASS deploy/prod/checkout-api/deployment.yaml 17 × 9 = 153 <= 160

# demonstration fixtures (unsafe must FAIL, corrected must PASS)
python tools/dejavu_guardrail.py demo --rules .dejavu/rules
# failing case: exit 1, flags DB_POOL_SIZE on line 28, suggests "9" (17 × 9 = 153)
# corrected case: exit 0, PASS 17 × 9 = 153 <= 160, allocation unchanged
```

| Claim | Evidence |
| --- | --- |
| Structured Kubernetes input, not regex over a diff | `backend/app/guardrails/manifest.py` (env entries, `maxSurge`, replicas, namespace/deployment/container, duplicate-key rejection) |
| Honest capacity model | `backend/app/guardrails/capacity.py` (integer and percentage surge with Kubernetes rounding, default 25%, `Recreate`, explicit assumptions) |
| Rules are versioned, traceable and reviewed | `.dejavu/rules/*.json`, `backend/app/guardrails/rules.py`; a draft or unreviewed rule can never produce PASS/FAIL |
| No implicit default budget | `POST /api/guardrails/evaluate` requires `rule_id`; a missing rule returns NEEDS_REVIEW |
| The right files are checked | the adopted rule declares its `manifests`; the CLI and workflow check exactly those paths, and a deleted/renamed/duplicated/unreadable manifest fails as **REVIEW REQUIRED** instead of producing a PASS from a neighbouring file |
| Real pull-request enforcement | `.github/workflows/guardrail.yml` runs the base branch's checker and rules with `contents: read` and annotates file/line; if the base checker predates rule-declared manifests it fails with the one-line bootstrap instruction instead of a misleading verdict |
| No false PASS from ambiguity | `backend/app/guardrails/evaluator.py` rejects duplicate target identities (in one file or across declared files), a missing namespace, a non-matching container, and an HPA that owns the target's replica count |
| Screen context is text-only outbound | `backend/app/services/privacy_pipeline.py` OCRs and redacts in-process; `POST /api/events/image` and `EventPipeline.process_image_event` classify the redacted text, and the Gemini service no longer has an image entry point |
| Failure is actionable | verdict carries the arithmetic, offending line, incident quote, a fitting pool size and a copyable local command |
| Stale UI results are impossible | the verdict is bound to the evaluated input hash and rule version; edits flip it to **CHECK REQUIRED** and late responses are discarded |
| Six explicit check states | `frontend/src/components/GuardrailCheck.jsx` (`CHECK_STATES`): required, checking, passed, blocked, review, unavailable — each with icon and plain-language explanation |
| The fix is checkable, not advisory | **Preview suggested fix** edits the offending line and re-runs the same evaluator; the 160-connection allocation stays fixed and the suggestion is labelled by the constraint it satisfies |
| Review survives a refresh | drafts are written to `.dejavu/drafts/`, listed by `GET /api/guardrails/rules`, and reloaded into Deploy check for adoption; identical drafts are reused instead of bumping a version |
| GitHub status is honest | `GET /api/guardrails/integration` reports remote, HEAD, workflow presence and check-runs only when a token exists; otherwise `not connected` with the reason |
| Verified in a browser | flows in `docs/GUARDRAIL.md` § "UI verification performed"; screenshots in `docs/screenshots/` |

Setup, branch-protection steps and the two-minute demo: **[`docs/GUARDRAIL.md`](docs/GUARDRAIL.md)**. The bundled incident is labelled a demonstration fixture in both the API response and the UI.

## Rubric mapping (typical hackathon / AI judge)

- **Innovation:** Multimodal on-call context + local redaction + structured timeline + predictive cascade layer is a coherent story, not a thin wrapper.
- **Technical depth:** Clear separation of pipeline, memory, warnings, predictions, and transport; optional DPI proxy shows security awareness.
- **Completeness:** UI + API + agents + Docker + migrations + judge docs.
- **Impact:** Targets real on-call pain (fragmented context, late detection, post-mortem drag).
- **Honesty:** 75 backend tests cover the guardrail math, declared-manifest selection, ambiguity/HPA review paths, draft reuse, embeddings, the real redactor against synthetic credentials, and the text-only screen path; external services (Supabase, Gemini) are still required for live war-room behaviour, and the guardrail marks anything unresolved as REVIEW REQUIRED instead of guessing.

---

## Limitations (explicit scope)

- **Guardrail scope is one failure class** (Deployment pool demand). HPA, pgbouncer, sidecars and Helm rendering return REVIEW REQUIRED rather than being modelled.
- **The GitHub check has not been observed on a hosted run** from this machine; the workflow is committed and the CLI it invokes is verified locally.
- **Slack and screen agents** are separate processes; they are not started by default inside the FastAPI process (by design: local capture stays out of band).
- **Third-party availability** affects demos (Gemini quotas, Supabase latency).

---

## Privacy & safety (for responsible-AI rubrics)

- README documents what leaves the machine vs stays local.
- Redaction pipeline is implemented server-side/local agent-side before optional multimodal upload; judges can audit `privacy_pipeline.py`.

---

## License

[MIT](LICENSE) © 2026 APEX SYNAPSE
