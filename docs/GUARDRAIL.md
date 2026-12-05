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

The app has three destinations in the chassis header:

| Destination | What it is for |
| --- | --- |
| **Deploy check** (opens first) | Evidence → rule → proposed configuration → verdict and next action |
| **Incidents** | The existing war room: live timeline, causal graph, post-mortem; **Create draft rule** hands the selected incident to Deploy check |
| **Rules** | Adopted rules, drafts awaiting review and the version history behind each limit |

Deploy check always shows the selected service, environment, rule version and
configuration revision together, and each verdict is one of six explicit states:

| State | Meaning |
| --- | --- |
| **Check required** | The configuration changed since the last evaluation; the old verdict was discarded |
| **Checking** | The evaluator is running on this exact revision |
| **Passed** | Demand fits the allocation reserved for this service |
| **Blocked** | Demand exceeds the allocation; the calculation and offending setting are shown |
| **Review required** | An input cannot be established (unreviewed rule, `valueFrom` pool size, missing replicas…) |
| **Check unavailable** | The guardrail API could not be reached; the entered content is kept and **Retry** re-runs it |

Editing the configuration invalidates the previous verdict; editing the evidence,
allocation or reviewer invalidates the recorded review, so a new draft version is
required.

GitHub status in the status bar comes from the real integration: the git origin,
HEAD, whether `.github/workflows/guardrail.yml` is present, and the
`capacity guardrail` check-runs for HEAD when `GITHUB_TOKEN` (with `checks:read`)
is set. Without a token it says **GitHub · not connected** and explains why; it
never shows a fabricated green check.

![Deploy check, desktop](screenshots/deploy-check-desktop.png)

## Local CLI (same evaluator as the API)

```bash
# the normal path (and what CI runs): the rule's declared manifests only
python tools/dejavu_guardrail.py check --rules .dejavu/rules \
  --rule checkout-db-pool-budget --head .
# → PASS deploy/prod/checkout-api/deployment.yaml 17 × 9 = 153 <= 160 · exit 0

# the bundled demonstration: unsafe must FAIL, corrected must PASS
python tools/dejavu_guardrail.py demo --rules .dejavu/rules
# → FAIL 17 × 15 = 255 > 160, over by 95 · DB_POOL_SIZE line 28 · suggest "9"
# → PASS 17 × 9 = 153 <= 160, passes with 7 spare, allocation still 160
```

`--path <glob>` still exists for pointing a single demonstration or test at an
explicit file. It is never used by CI: the workflow reads the `manifests` array
from the trusted rule, so a pull request cannot redirect the check.

### Which files are checked, and what counts as ambiguity

The adopted rule lists repository-relative `.yaml`/`.yml` paths in `manifests`.
That list is the entire scope of the check.

| Situation | Verdict |
| --- | --- |
| A declared manifest is missing, deleted, renamed, unreadable, duplicated, absolute or contains `..` | **REVIEW REQUIRED**, failing exit code (`missing-manifest` / `invalid-manifest-path`) |
| The rule declares no manifests | **CHECK UNAVAILABLE** — CI cannot know what to check |
| Two documents in one file define the same namespace/name | **REVIEW REQUIRED** (`duplicate-target`) — one of them is unreviewed |
| Two declared files define the same namespace/name | **REVIEW REQUIRED** (`duplicate-target`) — which one applies is ambiguous |
| `metadata.namespace` is missing | **REVIEW REQUIRED** (`missing-namespace`) |
| The target container does not exist exactly | **REVIEW REQUIRED** (`missing-container`) — no single-container shortcut |
| A `HorizontalPodAutoscaler` in the target namespace (or without a namespace) targets the Deployment | **REVIEW REQUIRED** (`autoscaled-capacity`) — `replicas + surge` does not describe the peak |
| An HPA targets a different Deployment | Ignored; the verdict is unchanged |
| The declared files contain no target Deployment at all | **REVIEW REQUIRED** (`no-deployment`) |

Bootstrap order: the workflow runs the checker **and rules** from the base
branch. Until the update is merged, the base checker predates rule-declared
manifests, so the workflow stops first with a single actionable error asking for
that merge rather than issuing a verdict from a stale scan.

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
on GitHub from this machine (no push or remote command was performed). The CLI
it calls is verified locally against the same fixtures, including the
base-checker bootstrap guard.

## Demonstration script (two minutes)

The same sequence is in `README.md` and `JUDGING.md`, in the order the UI
presents it. The three demonstration cases are labelled demo data in the UI:
**Unsafe rollout**, **Corrected rollout**, **Missing evidence**.

| Time | Action | What the judge sees |
| --- | --- | --- |
| 0:00 | Open `http://127.0.0.1:3000` | **Deploy check** with `checkout-api` · `prod` · the newest adopted rule (`v2`) · a configuration revision, the **Blocked** verdict and the calculation |
| 0:10 | Point at the left panel | Incident title and date, the recorded rollout evidence (`13 replicas + maxSurge 4, DB_POOL_SIZE=15` → 255 connections), the 160-connection allocation and its source, rule v1 **reviewed**, working **Read incident** / **Open in Incidents** links |
| 0:25 | Point at the right panel | `17 × 15 = 255 > 160, over by 95`, offending `value: "15"` on line 21, **Fits this allocation: DB_POOL_SIZE "9"** → `17 × 9 = 153 <= 160, passes with 7 spare`, assumptions and the copyable CLI command |
| 0:40 | Press **Preview suggested fix** | The editor's line 21 changes to `value: "9"` and the *same* evaluator re-runs: **Passed**, allocation still 160. **Keep correction** keeps it; **Discard** restores the original and re-checks |
| 0:55 | Press **Reset demo** | Back to the unsafe rollout, **Blocked** |
| 1:05 | Change **Allocation** to `160` if needed and press **Create draft rule** | Draft `checkout-db-pool-budget.v2.json` written to `.dejavu/drafts/`, shown as *awaiting review*; pressing it again reuses that draft instead of inventing a version |
| 1:20 | Press **Review & adopt** | Rule v2 becomes active with reviewer metadata and the exact `git add … && git commit` command; the check re-runs under v2 and is still **Blocked** for the unsafe file |
| 1:35 | Open **Rules** | v2 *Active rule*, v1 *Superseded*, the evidence quote, allocation and capacity assumptions, and the change from v1 (allocation unchanged; reviewers changed) |
| 1:45 | Back to Deploy check, choose **Missing evidence** | **Review required** — `DB_POOL_SIZE comes from valueFrom (ConfigMap/Secret)`, an input the checker refuses to guess |
| 1:55 | Run the CLI command printed in the result panel | `FAIL 17 × 15 = 255 > 160, over by 95` — same evaluator, same rule file, exit code 1 |

The 160-connection allocation never moves between the failing and passing
versions: only the pool setting moves, from 15 to 9. `demo/checkout-api/unsafe/deployment.yaml`
has the same setting on line 28; the inline demonstration file in the editor
shows it on line 21.

## Verification performed

```bash
PYTHONIOENCODING=utf-8 python -m pytest backend/tests -q      # 54 passed
cd frontend && npm run build                                  # exit 0 (vite build)
python -m py_compile backend/app/guardrails/*.py backend/app/routes/guardrails.py tools/dejavu_guardrail.py
python tools/dejavu_guardrail.py check …                      # exit 1 unsafe / exit 0 fixed
```

Covered by tests: the 2×10 → 20×15 diff failing at 300, 8 replicas + 2 surge × 12
failing at 120, missing rule, missing allocation, duplicate keys, duplicate env
entries, ordinary env syntax, replica-only diffs inheriting the pool, wrong
service/namespace, external configuration, near-limit pass, exact boundary,
unsafe edit after a PASS, draft/unreviewed rules, unrendered Helm, and twelve
held-out configurations with hand-computed expectations.

## UI verification performed

Driven through the running app in a real browser (1440 × 900, 1055 × 900 and
390 × 844 viewports), against the local API:

- Blocked → **Preview suggested fix** → Passed (`17 × 9 = 153`) → **Keep correction**; allocation unchanged.
- **Discard** restores the previous file and re-checks; **Reset demo** restores the unsafe case.
- Editing the file after a PASS flips the verdict to **Check required** with the old result discarded.
- Creating a draft twice reuses `checkout-db-pool-budget.v2.json`; **Refresh** keeps the draft reviewable and the Rules tab shows *Awaiting review* → after adoption *Active rule* + *Superseded* v1.
- Stopping the API turns the verdict into **Check unavailable** with the file intact and a **Retry** that recovers.
- A deliberately delayed older `evaluate` response (slow first request, fast second) is discarded: the UI keeps the newer verdict.
- **Missing evidence** returns **Review required** with `referenced-pool-setting`.
- No uncaught browser exceptions; the only failed request is `GET /api/postmortems/incident/{id}` (404) for an incident with no stored post-mortem.

Screenshots: `docs/screenshots/deploy-check-desktop.png` (three-panel layout),
`deploy-check-laptop.png` (1055 px) and `deploy-check-mobile.png` (390 px). The
desktop capture is scaled to fit the capture pane; the 1440-wide layout itself was
verified by panel geometry (columns 433 / 505 / 433 px).

## Known limits

- One failure class by design: pool demand of a Deployment. HPA, pgbouncer,
  multi-container sidecars and Helm rendering are reported as REVIEW REQUIRED,
  not modelled.
- The UI's adoption writes the rule into `.dejavu/rules/` on the machine running
  the API; it is CI authority only after that file is committed to the base
  branch, which is why the UI prints the commit command and says so.
- The live GitHub check has not been observed on a hosted run (see above).
