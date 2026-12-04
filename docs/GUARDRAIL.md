# Deploy guardrail — incident → reviewed rule → PR failure

One failure class, enforced end to end: **database pool demand exceeding a
service's verified connection allocation during a Kubernetes rollout.**

```
incident evidence  →  draft rule  →  review + adopt  →  PR check  →  fix  →  same check passes
```

The verdict is deterministic arithmetic. No model sits in the verdict path, so
the number in the pull request is the number a reviewer can reproduce by hand.

## The model

For the selected Deployment:

```
planned pods   = spec.replicas + rollout surge
surge          = maxSurge (integer), or ceil(replicas × maxSurge%) — Kubernetes' own rounding
                 maxSurge defaults to 25% when not declared; strategy Recreate has no surge
demand         = planned pods × container DB_POOL_SIZE
budget         = the allocation reserved for THIS service (never the database's global max_connections)
verdict        = PASS when demand ≤ budget, FAIL when it does not
```

`planned pods` uses the complete **proposed** configuration, so a PR that only
changes `replicas` still inherits the pool setting from the file it is proposing.

A missing or unreadable input is never guessed:

| Situation | Verdict |
| --- | --- |
| no rule / rule still a draft / rule not reviewed | NEEDS_REVIEW |
| allocation missing or not positive | NEEDS_REVIEW |
| `spec.replicas` absent (autoscaler or default ambiguity) | NEEDS_REVIEW |
| `DB_POOL_SIZE` absent, empty, non-numeric, or from `valueFrom` | NEEDS_REVIEW |
| duplicate YAML keys or duplicate env entries | NEEDS_REVIEW |
| unrendered Helm template | NEEDS_REVIEW (render it first) |
| wrong namespace / wrong Deployment / unsupported kind | NEEDS_REVIEW |
| unsupported `strategy.type` | NEEDS_REVIEW |

Assumptions are printed with every verdict: one pool per pod, no pgbouncer or
pool overflow, no HPA modelling, and old pods draining rather than counted.

## Rule format

Rules are versioned JSON files under `.dejavu/rules/<rule-id>.v<version>.json`
and are the **only** authority for CI. A rule is enforceable when
`status: "active"` **and** `review.status: "reviewed"`.

```json
{
  "schema_version": 1,
  "rule_id": "checkout-db-pool-budget",
  "version": 1,
  "status": "active",
  "class": "k8s-deployment-db-pool",
  "incident": { "id": "INC-…", "title": "…", "resolved_at": "…", "url": "…" },
  "evidence": { "reference": "INC-…/event-…", "quote": "17 pods offered 255 connections…" },
  "target": { "namespace": "prod", "deployment": "checkout-api", "container": "checkout-api" },
  "allocation": { "connections": 160, "source": "capacity review 2026-03-10" },
  "model": { "class": "k8s-deployment-db-pool", "pool_env_var": "DB_POOL_SIZE" },
  "assumptions": ["one pool per pod"],
  "review": { "status": "reviewed", "reviewed_by": ["@sre"], "reviewed_at": "…", "pull_request": "#12" }
}
```

The repository ships one adopted rule (`checkout-db-pool-budget` v1) created
from the bundled demonstration incident
(`.dejavu/fixtures/incident-checkout-pool-2026-03.json`). The fixture is labelled
as a demonstration fixture everywhere it appears.

## Run it

```bash
# backend
cd backend && python -m uvicorn app.main:app --host 127.0.0.1 --port 8000

# frontend (new terminal)
cd frontend && npm install && npm run dev -- --host 127.0.0.1 --port 3000
```

The guardrail is the default view; the war room is one click away in the header.

## Local CLI (same evaluator as the API)

```bash
# the failure
python tools/dejavu_guardrail.py check --rules .dejavu/rules \
  --rule checkout-db-pool-budget \
  --head demo/checkout-api/unsafe --path deployment.yaml \
  --base demo/checkout-api/base
# → FAIL 17 × 15 = 255 > 160, over by 95 · line 28 · suggest DB_POOL_SIZE: "9"
# exit code 1

# the correction, same rule and allocation
python tools/dejavu_guardrail.py check --rules .dejavu/rules \
  --rule checkout-db-pool-budget \
  --head demo/checkout-api/fixed --path deployment.yaml \
  --base demo/checkout-api/base
# → PASS 17 × 9 = 153 <= 160, passes with 7 spare · exit code 0
```

Exit codes: `0` PASS, `1` FAIL, `2` NEEDS REVIEW / unusable rule. With
`--github` (or in Actions) the failure is emitted as a file/line annotation and
the run summary is written to `$GITHUB_STEP_SUMMARY`.

## Pull-request enforcement

`.github/workflows/guardrail.yml` runs on `pull_request`, installs only
`pyyaml`, fetches the base branch, materialises the **checker and rules from the
base branch**, then evaluates the proposed files in the PR head. Workflow
permissions are `contents: read` — the job never writes to the repository.

Make the check required:

1. Open the repository → **Settings → Branches → Branch protection rules** →
   edit the rule for `main`.
2. Enable **Require status checks to pass before merging**.
3. Search for the check named **`capacity guardrail`** (job `capacity-guardrail`
   in `.github/workflows/guardrail.yml`) and select it.
4. Save. A PR that violates an adopted rule cannot be merged until the check
   passes; the check also blocks `NEEDS_REVIEW`, so a PR cannot bypass a rule by
   deleting the setting.

**Unverified hosted step:** the workflow is committed but has not been executed
on GitHub from this machine (no push was performed). The CLI it calls is
verified locally against the same fixtures.

## Demonstration script (two minutes)

| Time | Action | What the judge sees |
| --- | --- | --- |
| 0:00 | Open `http://127.0.0.1:3000` (guardrail is the default view) | Stepper: incident → draft → adopt → PR check |
| 0:15 | Left panel, incident dropdown stays on the demonstration fixture; click the **rollout** evidence row | The recorded rollout action: 13 replicas, maxSurge 4, pool 15 → 255 connections against 160 reserved |
| 0:35 | Set **verified allocation** to `160`, press **Create draft rule** | Draft `checkout-db-pool-budget.v2.json` with incident id, evidence quote, target, allocation, assumptions; review pending |
| 0:55 | Press **Review & adopt** | Rule adopted for this session with reviewer metadata and the exact `git add … && git commit` command; enforcement begins once merged to the base branch |
| 1:05 | Fixture **1 · Unsafe rollout** | **FAIL**, `17 × 15 = 255 > 160, over by 95`, offending `value: "15"` on line 28, source incident quote, suggested `DB_POOL_SIZE: "9"`, copyable local command |
| 1:30 | Show `.github/workflows/guardrail.yml` / run the CLI command from the card | Same math and same annotation locally; branch-protection steps make it a required merge gate |
| 1:40 | Fixture **2 · Corrected deployment** | **PASS**, `17 × 9 = 153 <= 160, passes with 7 spare`, same rule v1 and same 160-connection allocation |
| 1:50 | Edit `value: "9"` to anything else | Verdict flips to **CHECK REQUIRED** (the old green result is discarded), then **Run Guardrail Check** evaluates the new revision and shows its input hash |

The capacity budget is unchanged between the failing and passing versions: only
the pool setting moves, from 15 to 9.

## Verification performed

```bash
PYTHONIOENCODING=utf-8 python -m pytest backend/tests -q      # 52 passed
cd frontend && npm run build                                  # exit 0
python -m py_compile backend/app/guardrails/*.py backend/app/routes/guardrails.py tools/dejavu_guardrail.py
python tools/dejavu_guardrail.py check …                      # exit 1 unsafe / exit 0 fixed
```

Covered by tests: the 2×10 → 20×15 diff failing at 300, 8 replicas + 2 surge × 12
failing at 120, missing rule, missing allocation, duplicate keys, duplicate env
entries, ordinary env syntax, replica-only diffs inheriting the pool, wrong
service/namespace, external configuration, near-limit pass, exact boundary,
unsafe edit after a PASS, draft/unreviewed rules, unrendered Helm, and twelve
held-out configurations with hand-computed expectations.

## Known limits

- One failure class by design: pool demand of a Deployment. HPA, pgbouncer,
  multi-container sidecars and Helm rendering are reported as REVIEW REQUIRED,
  not modelled.
- The UI's adoption writes the rule into `.dejavu/rules/` on the machine running
  the API; it is CI authority only after that file is committed to the base
  branch, which is why the UI prints the commit command and says so.
- The live GitHub check has not been observed on a hosted run (see above).
