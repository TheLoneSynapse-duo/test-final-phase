# DejaVu Ops — judging and demo guide

**Team:** APEX SYNAPSE · **Event:** HackWithHyderabad 4.0

Use this guide to reproduce the submission's behavior and inspect its evidence. The bundled incidents/lessons are labelled demo material. Test results below describe a specific verified implementation, not a guarantee of production readiness or a predicted hackathon score.

## Pitch

DejaVu Ops turns incident experience into practical developer checks. A reviewed lesson can surface with its original evidence when an engineer proposes a related incident action; a supported database-pool lesson can also become a separately reviewed, versioned rule that checks a Kubernetes deployment before merge. The demo makes the result inspectable: source incident, capacity arithmetic, offending configuration, suggested correction and the same check passing after the correction.

## What to evaluate

| Capability | Concrete evidence | Boundary |
| --- | --- | --- |
| Deterministic pre-merge check | [Evaluator](backend/app/guardrails/evaluator.py), [capacity model](backend/app/guardrails/capacity.py), [CLI](tools/dejavu_guardrail.py) | One supported capacity class; printed assumptions matter |
| Traceable rule review | [Rules](backend/app/guardrails/rules.py), [adopted v2](.dejavu/rules/checkout-db-pool-budget.v2.json) | API adoption writes a file; CI uses it after commit/merge |
| Trusted-base CI | [Guardrail workflow](.github/workflows/guardrail.yml) | Path-filtered; repository merge policy determines whether failure blocks merging |
| Shared developer experience | [Library service](backend/app/services/experience_library.py), [UI](frontend/src/components/Experiences.jsx) | Imports preserve attribution but cannot grant live approval |
| Reviewed incident companion | [Advisor](backend/app/services/experience_advisor.py), [pipeline](backend/app/services/event_pipeline.py), [review/API routes](backend/app/routes/experiences.py) | Exact scope, technical evidence and valid approval; always advisory |
| Persistent feedback and reload | [Companion UI](frontend/src/components/ExperienceAdvisor.jsx), [migration 009](backend/migrations/009_experience_advisor.sql) | Shared team feedback; temporary memory without configured storage |
| Guardrail notifications | [Dispatcher](backend/app/guardrails/notifications.py), [durable stores](backend/app/guardrails/notification_storage.py) | Configured integrations required; at-least-once delivery |
| Text-only model context for screenshots | [Privacy pipeline](backend/app/services/privacy_pipeline.py), [capture agent](agents/screen-capture/capture.py) | Local capture stays local; uploaded images reach the API host |
| Incident analysis | [Historical warnings](backend/app/services/warning_system.py), [predictions](backend/app/services/cascade_prediction.py), [post-mortems](backend/app/services/postmortem_engine.py) | AI output needs review; no calibrated accuracy claim |

## Fast verification without external credentials

From the repository root, using Python 3.11+:

```bash
python -m pip install -r backend/requirements/test.txt
python tools/dejavu_guardrail.py check --rules .dejavu/rules \
  --rule checkout-db-pool-budget --head .
python tools/dejavu_guardrail.py demo --rules .dejavu/rules
python -m pytest backend/tests -q
```

Expected arithmetic:

| Input | Calculation | Result |
| --- | --- | --- |
| Checked-in deployment | `(13 + 4) × 9 = 153 <= 160` | PASS, seven connections spare |
| Unsafe demo fixture | `(13 + 4) × 15 = 255 > 160` | FAIL, 95 over allocation |
| Corrected demo fixture | `(13 + 4) × 9 = 153 <= 160` | PASS; allocation unchanged |

The `check` command returns 0 for PASS, 1 for FAIL and 2 for review-required/unusable input. The `demo` command presents both fixture outcomes in one run; inspect its printed case results.

## Live demo prerequisites

Follow [README setup](README.md#quick-start): install dependencies, apply migrations **001–009**, configure the backend and run the API/frontend. Use the full checkout for root-level rules and fixtures. Live incident storage needs Supabase; model-backed behavior needs provider access. Lesson approval also needs backend `SUPABASE_SERVICE_KEY` and `EXPERIENCE_REVIEW_SECRET`.

The four navigation destinations are **Deploy check**, **Incidents**, **Rules** and **Experiences**. `/health` confirms process liveness/configuration presence; a green health response alone proves neither migration completion nor valid credentials.

## Demo sequence

| Step | Action | Evidence to show |
| --- | --- | --- |
| 1 | Open Deploy check and select **Unsafe rollout** | Latest checked-in rule v2, source incident, 160 reserved connections and `255 > 160` |
| 2 | Preview the suggested fix | Pool changes from 15 to 9; the same evaluator produces `153 <= 160` |
| 3 | Choose **Missing evidence** | Review required for the unresolved `valueFrom` pool; no invented value |
| 4 | Open Experiences and the database-pool lesson | Full evidence, recorded resolution, lessons, attribution and demo source label |
| 5 | Approve it in **Use in live incidents** | Explicit reviewer label, `checkout-api`/`prod`, workspace key; source verification remains a separate concept |
| 6 | Open/create an active incident and save the companion scope | Same service/environment, optional `postgresql` tag, new-action checking enabled |
| 7 | Submit a related deployment/pool action | Advice with matched terms/mode, source evidence, resolution and prevention checks |
| 8 | Mark it Irrelevant, reload, and submit the same action again | Feedback/history retained and no repeated advisory for that lesson revision |
| 9 | Create a rule draft from the lesson | Pending draft with no fabricated allocation; review requires a positive reservation, its source and a reviewer |

A useful synthetic action is: `Deploying checkout-api: increase PostgreSQL database connection pool size during rollout to clear connection exhaustion.` Classification and provider access affect a live run; the browser suite tests the same pipeline with a deterministic action/provider boundary.

Do not use a real secret as a privacy-demo payload. Do not enter real review keys on a projected screen; prepare the approval before presenting, or use a separate disposable demo key in an isolated environment.

## Incident replay and post-mortems

In **Incidents**, **Run Déjà Vu Demo** calls `POST /api/demo/dejavu-scenario`. It creates a synthetic historical failure and a live incident, then streams three known event types through the ordinary event pipeline. Embeddings can fall back to lexical retrieval, and forecasts depend on provider output; the button does not guarantee a particular warning or forecast.

This scenario exercises historical incident memory. It does **not** automatically approve Experience Library lessons or configure the new incident's companion scope. Set those explicitly to demonstrate reviewed advice.

A post-mortem generated during an active incident is a draft. Resolution schedules regeneration; a failed refresh leaves the earlier report available for manual retry. The causal graph and receipt show the selected incident's data, not measured proof of causation.

## Verified baseline

On 5 December 2026, the implementation merged in [PR #6](https://github.com/TheLoneSynapse-duo/test-final-phase/pull/6) passed:

- **295 offline backend tests**.
- **Two Playwright browser workflows**: library import/export/copied links/rule adoption, and approval → live advice → feedback → reload.
- **Production frontend build**.
- **Local adopted-rule capacity check**, 153/160 connections.

[Hosted code checks](https://github.com/TheLoneSynapse-duo/test-final-phase/actions/runs/47498096328) confirm the backend/browser/build baseline. A [successful hosted guardrail run](https://github.com/TheLoneSynapse-duo/test-final-phase/actions/runs/47495436565) provides separate workflow evidence. Guardrail Actions use path filters, so documentation-only changes do not normally trigger that workflow.

The automated suite blocks/replaces external integrations and uses synthetic fixtures. It does not certify real Slack delivery, OCR extraction quality, the target database's migrations or another account's model quotas. See [integration verification](docs/INTEGRATION_FIXES.md) for commands and failure cases.

## Questions the team must answer honestly

| Judge question | Current answer |
| --- | --- |
| Does this prevent every repeat incident? | No. It retrieves reviewed lessons and enforces one explicit capacity model. |
| Can imported advice immediately block code? | No. Live approval and executable rule adoption are distinct review paths. |
| Is the capacity result a general Kubernetes safety proof? | No. It excludes old-revision connection overlap, extra worker/container pools, overflow and external poolers. Matching HPAs require review. |
| Does a reviewer label prove identity? | No. A shared workspace key authorizes lesson review; the label is attribution. |
| Is Slack delivery guaranteed? | No. CI notifications have retries/leases; incident lesson summaries are best-effort. |
| Does all sensitive data stay on the developer's machine? | No. Local capture is text-only outbound, but image uploads reach the API host and manual/Slack text can reach model/storage. Redaction has detection limits. |
| Are saved rules automatically deployed to CI? | No. Adopted local files must be committed and merged into the base branch. |
| Has production impact been measured? | No measured outage reduction, MTTR improvement or prediction accuracy is claimed. |

## Further evidence

- [Architecture and trust boundaries](docs/ARCHITECTURE.md)
- [Guardrail model, CLI and review cases](docs/GUARDRAIL.md)
- [Library/companion integration and verification](docs/INTEGRATION_FIXES.md)
- [License](LICENSE)
