# Deploy guardrail — incident evidence to a pre-merge check

The supported failure class is **database connection-pool demand exceeding a service's verified allocation during a Kubernetes rollout**. The evaluator produces deterministic arithmetic; it does not ask a model to decide PASS/FAIL.

[README](../README.md) covers startup and [JUDGING](../JUDGING.md) provides the demo. [Reviewed incident advice](INTEGRATION_FIXES.md) is a separate feature: a related lesson does not automatically become an executable rule.

## Capacity model

```text
planned pods = spec.replicas + rollout surge
surge        = integer maxSurge, or ceil(replicas × maxSurge%)
               default RollingUpdate surge: 25%; Recreate surge: 0
demand       = planned pods × selected container's configured pool size
budget       = verified connections reserved for this service
PASS         = demand <= budget
```

The default environment variable is `DB_POOL_SIZE`. The checker reads the complete proposed YAML revision, so a replica-only edit still uses that revision's pool value. It checks the service reservation, not the database's global `max_connections`.

### Assumptions that constrain the result

- One selected container pool per pod; one process/pool per pod in the bundled example.
- No accounting for extra worker processes, other containers' pools, overflow or external poolers such as PgBouncer.
- Old-revision pods are treated as replaced/draining; their simultaneous open connections are **not** added to new-revision demand. The formula is not a complete rollout upper bound.
- A matching HPA found in the checked documents requires review; the checker does not inspect a live cluster or discover HPAs outside those documents.
- Helm templates must be rendered before checking. External ConfigMap/Secret values are not resolved automatically.

Unknown topologies are not all automatically detectable. A PASS applies only to the printed model and verified assumptions; it is not a general deployment-safety certificate.

## Rules and the bundled example

Adopted rules live in `.dejavu/rules/<rule-id>.v<version>.json`. They must have `status: active`, `review.status: reviewed`, valid target/evidence/manifest fields and a positive allocation with an explicit source.

| Field | Role |
| --- | --- |
| `rule_id`, `version`, `class` | Stable identity, version and supported `k8s-deployment-db-pool` class |
| `incident`, `evidence` | Source incident, reference and recorded quote |
| `target` | Exact namespace, Deployment and container |
| `manifests` | Repository-relative YAML paths that CI must check |
| `allocation` | Verified reservation and its source |
| `model`, `assumptions` | Pool setting and model boundaries |
| `review` | Review state, reviewer labels, timestamp and optional PR reference |

The repository includes [v1](../.dejavu/rules/checkout-db-pool-budget.v1.json) and [v2](../.dejavu/rules/checkout-db-pool-budget.v2.json); **v2 is the latest checked-in version**. It targets namespace `prod`, Deployment/container `checkout-api`, and [deploy/prod/checkout-api/deployment.yaml](../deploy/prod/checkout-api/deployment.yaml), with 160 reserved connections. Its [incident fixture](../.dejavu/fixtures/incident-checkout-pool-2026-03.json) is labelled demonstration data.

Drafts under `.dejavu/drafts/` are saved/readable without inventing an allocation. An incomplete or pending rule cannot authorize PASS/FAIL. Adoption validates the required review/allocation fields, writes a new version and returns a commit command. It does not push, open a PR or modify the base branch automatically.

## Reproduce locally

From the repository root; these CLI checks do not need Gemini, Slack or Supabase:

```bash
python -m pip install pyyaml
python tools/dejavu_guardrail.py check --rules .dejavu/rules \
  --rule checkout-db-pool-budget --head .
# PASS: (13 + 4) × 9 = 153 <= 160; seven spare connections.

python tools/dejavu_guardrail.py demo --rules .dejavu/rules
# Unsafe fixture: (13 + 4) × 15 = 255 > 160, 95 over.
# Corrected fixture: (13 + 4) × 9 = 153 <= 160.
```

For a result artifact or a comparison with a fetched base branch:

```bash
python tools/dejavu_guardrail.py check --rules .dejavu/rules \
  --rule checkout-db-pool-budget --base origin/main --head . \
  --result-file /tmp/dejavu-check-result.json
```

`check` exit codes are `0` PASS, `1` FAIL, `2` review-required/unusable input. `--github` emits annotations and an Actions summary. The result file carries a structured conclusion on pass, block and review-required paths. The `demo` subcommand presents multiple fixture results in one run.

`--path <glob>` is available for targeted demonstrations/tests. CI uses rule-declared manifests instead of that override or a directory scan.

## Review-required and unavailable cases

| Situation | Behavior |
| --- | --- |
| Missing, draft or unreviewed rule; missing/nonpositive allocation | No authorized PASS/FAIL; review required |
| Missing, empty, nonnumeric or `valueFrom` pool | Review required; value is not guessed |
| Missing replica count, unsupported rollout strategy, duplicate YAML/env keys | Review required |
| Unrendered Helm | Review required; render first |
| Missing namespace, wrong target or absent exact container | Review required; no inferred namespace or single-container shortcut |
| Duplicate target identity in one/across declared files | Review required |
| HPA in checked documents targeting this Deployment | Review required; fixed-replica model is insufficient |
| Declared manifest missing, deleted, renamed, unreadable or invalid path | Failing check; no neighboring file is substituted |
| Rule declares no manifest paths | No usable check scope; unavailable/unusable rule |
| API unreachable in UI | Check unavailable; preserve entered content and offer retry |

The UI presents six states: **Check required**, **Checking**, **Passed**, **Blocked**, **Review required** and **Check unavailable**. Input edits invalidate the old result; responses are tied to the evaluated input/rule so late results do not replace a newer verdict.

## UI walkthrough

Start the API and frontend using [README setup](../README.md#quick-start). The four header destinations are Deploy check, Incidents, Rules and Experiences.

| Action | Expected result |
| --- | --- |
| Open Deploy check and choose Unsafe rollout | `17 × 15 = 255 > 160`, offending pool setting, source evidence and model assumptions |
| Preview suggested fix | Pool 15 becomes 9; the same evaluator returns `17 × 9 = 153 <= 160` |
| Keep correction / Discard | Keep the corrected content, or restore/re-evaluate the earlier content |
| Edit YAML after a PASS | Check required replaces the stale verdict |
| Select Missing evidence | Review required for the referenced pool setting |
| Create a draft from incident/lesson evidence | Pending version; no made-up connection reservation |
| Enter verified allocation, source and reviewer; Review & adopt | New local adopted rule; commit instruction and re-evaluation |
| Open Rules | Current/draft versions, evidence and review metadata |

The initial checked-in version is v2. A clean library-to-rule flow creates v3; later local drafts/adoptions can change that number. Use the version shown by the API rather than hardcoding a future version in a presentation. Line numbers likewise differ between the inline editor and fixture files; use the current result's annotation.

Creating a rule from a database lesson is independent of approving that lesson for incident retrieval. The lesson approval form's shared key protects that advisory review operation; it does not add authenticated identity/authorization to every existing rule-management route.

![Historical desktop layout reference](screenshots/deploy-check-desktop.png)

[Desktop](screenshots/deploy-check-desktop.png), [laptop](screenshots/deploy-check-laptop.png) and [mobile](screenshots/deploy-check-mobile.png) captures document an earlier guardrail layout. Their rule labels are not proof of the latest version or the companion UI; current executable evidence is in the tests.

## Pull-request workflow and merge policy

[.github/workflows/guardrail.yml](../.github/workflows/guardrail.yml) fetches the base branch, extracts its checker/rules, and checks the proposed files at the PR head with `contents: read`. This prevents a PR from relaxing the rule that evaluates itself. A bootstrap check rejects a base checker that lacks declared-manifest support.

The workflow is **path-filtered** to YAML, rule/checker code and its workflow file. Documentation-only changes normally do not trigger it. A failing check prevents a merge only when repository policy requires the check; configuring that policy is a repository-owner action. Align required-check and skipped-workflow behavior so unrelated changes are not left waiting for a check that never runs.

API adoption is local file persistence. Commit/review/merge the adopted JSON into the base branch before expecting it to govern another PR. A container deployment also needs repository assets and durable rule storage; the current backend-only image does not package all root-level assets.

The GitHub status endpoint reads the repository origin/HEAD/workflow and queries check-runs when `GITHUB_TOKEN` or `GH_TOKEN` is configured. Without it, the UI reports not connected. Health/configuration flags do not substitute for a hosted check result.

## Notification reporting

The check writes `/tmp/guardrail-result.json`; the workflow's reporting step consumes that actual artifact with the real PR head SHA, PR number and workflow identity. Missing/unreadable results are unavailable, never replaced by a demo failure.

Set the Actions repository variable `APP_URL` to the backend origin and secret `NOTIFICATION_SECRET` to the same value as the backend. Enable matching preferences and configure a valid bot/channel. Ingest checks `X-Notification-Secret`; delivery uses saved events, stable IDs, retries and expiring leases. Unconfigured reporting is skipped; a reporting failure is non-blocking for the capacity verdict. Incident companion summaries use a separate best-effort path, not this queue.

## Verification evidence

The implementation merged in PR #6 passed **295 offline backend tests**, **two browser workflows** and the production frontend build in [hosted code checks](https://github.com/TheLoneSynapse-duo/test-final-phase/actions/runs/47498096328). The capacity workflow has a [successful hosted run](https://github.com/TheLoneSynapse-duo/test-final-phase/actions/runs/47495436565); it is no longer accurate to describe hosted execution as unobserved.

Tests cover capacity boundaries and surge rounding, declared-file selection, missing/deleted paths, duplicate targets, HPAs, external settings, rule review, saved drafts, import-to-adoption and input/result handling. They do not prove the bundled model covers an arbitrary real topology. Re-run the commands above for the current checkout and inspect [integration verification](INTEGRATION_FIXES.md) for test environment details.
