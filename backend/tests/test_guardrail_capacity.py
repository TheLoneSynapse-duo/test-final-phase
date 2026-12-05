"""Guardrail evaluator: structured manifests, capacity math, and review paths.

Expected numbers below are computed by hand from the Kubernetes rule
(peak pods = replicas + ceil(replicas × maxSurge%), demand = peak × pool),
independently of the implementation.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.guardrails import evaluate


def rule(**overrides):
    base = {
        "schema_version": 1,
        "rule_id": "test-db-pool-budget",
        "version": 1,
        "status": "active",
        "class": "k8s-deployment-db-pool",
        "title": "checkout pool budget",
        "incident": {
            "id": "INC-TEST-1",
            "title": "checkout pool saturation during rollout",
            "resolved_at": "2026-03-14T14:48:00Z",
        },
        "evidence": {
            "reference": "INC-TEST-1/event-rollout",
            "quote": "17 pods offered 255 connections against the 160 reserved for checkout.",
        },
        "target": {"namespace": "prod", "deployment": "checkout-api", "container": "checkout-api"},
        "manifests": ["deploy/prod/checkout-api/deployment.yaml"],
        "allocation": {"connections": 160, "source": "capacity review 2026-03-10"},
        "model": {"class": "k8s-deployment-db-pool", "pool_env_var": "DB_POOL_SIZE"},
        "assumptions": ["one pool per pod"],
        "review": {
            "status": "reviewed",
            "reviewed_by": ["@sre"],
            "reviewed_at": "2026-03-15T09:12:00Z",
            "pull_request": "#12",
        },
    }
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            base[key] = {**base[key], **value}
        else:
            base[key] = value
    return base


def deployment(
    *,
    replicas=13,
    surge="4",
    pool="15",
    namespace="prod",
    name="checkout-api",
    container="checkout-api",
    pool_env="DB_POOL_SIZE",
    show_pool=True,
    strategy="RollingUpdate",
):
    lines = [
        "apiVersion: apps/v1",
        "kind: Deployment",
        "metadata:",
        f"  name: {name}",
    ]
    if namespace is not None:
        lines.append(f"  namespace: {namespace}")
    lines.append("spec:")
    if replicas is not None:
        lines.append(f"  replicas: {replicas}")
    lines.append("  strategy:")
    lines.append(f"    type: {strategy}")
    if surge is not None:
        lines.append("    rollingUpdate:")
        lines.append(f"      maxSurge: {surge}")
        lines.append("      maxUnavailable: 0")
    lines.extend([
        "  template:",
        "    metadata:",
        "      labels:",
        "        app: checkout-api",
        "    spec:",
        "      containers:",
        f"        - name: {container}",
        "          image: registry.example.com/checkout-api:v2.14.0",
        "          env:",
        "            - name: DB_HOST",
        '              value: "postgres-primary"',
    ])
    if show_pool:
        lines.extend([
            f"            - name: {pool_env}",
            f'              value: "{pool}"',
        ])
    return "\n".join(lines) + "\n"


def run(content, *, base=None, budget=160, **rule_overrides):
    verdict_rule = rule(**{"allocation": {"connections": budget, "source": "test"}}, **rule_overrides)
    return evaluate(
        verdict_rule,
        path="deploy/prod/checkout-api/deployment.yaml",
        content=content,
        base_path="deploy/prod/checkout-api/deployment.yaml",
        base_content=base,
    )


# ── the two cases named in the brief ───────────────────────────────────────


def test_real_diff_from_two_pods_of_ten_to_twenty_of_fifteen_fails_at_300():
    # base: 2 replicas, 25% surge -> 1 surge pod -> 3 × 10 = 30
    base = deployment(replicas=2, surge="25%", pool="10")
    # head: 20 replicas, 25% surge -> 5 surge pods -> 25 × 15 = 375 ... the brief's
    # fixture pins an explicit surge so the arithmetic is exactly 20 × 15 = 300.
    head = deployment(replicas=20, surge="0", pool="15")
    verdict = run(head, base=base, budget=100)

    assert verdict["verdict"] == "FAIL"
    assert verdict["calculation"]["planned_pods"] == 20
    assert verdict["calculation"]["required_connections"] == 300
    assert verdict["calculation"]["math"] == "20 × 15 = 300 > 100, over by 200"
    assert verdict["change"]["base"]["required"] == 30
    assert verdict["change"]["summary"] == "replicas 2 → 20; pool/pod 10 → 15; peak pods 3 → 20"


def test_eight_replicas_plus_two_surge_at_twelve_connections_fails_at_120():
    verdict = run(deployment(replicas=8, surge="2", pool="12"), budget=100)
    assert verdict["verdict"] == "FAIL"
    assert verdict["calculation"]["planned_pods"] == 10
    assert verdict["calculation"]["required_connections"] == 120
    assert verdict["calculation"]["math"] == "10 × 12 = 120 > 100, over by 20"


# ── ruled-out inputs ────────────────────────────────────────────────────────


def test_missing_verified_allocation_is_review_not_a_pass():
    verdict = run(deployment(), budget=0)
    assert verdict["verdict"] == "NEEDS_REVIEW"
    codes = {check["code"] for check in verdict["checks"]}
    assert "allocation" in codes
    assert verdict["calculation"] is None


def test_draft_rule_cannot_authorise_a_verdict():
    verdict = run(deployment(), status="draft")
    assert verdict["verdict"] == "NEEDS_REVIEW"
    assert verdict["checks"][0]["code"] == "rule-draft"


def test_unreviewed_rule_is_not_enforced():
    verdict = run(deployment(), review={"status": "pending"})
    assert verdict["verdict"] == "NEEDS_REVIEW"
    assert verdict["checks"][0]["code"] == "rule-unreviewed"


def test_evidence_is_required():
    verdict = run(deployment(), evidence={"quote": "  "})
    assert verdict["verdict"] == "NEEDS_REVIEW"
    assert any(check["code"] == "evidence-quote" for check in verdict["checks"])


def test_duplicate_yaml_keys_are_rejected():
    content = deployment().replace("spec:\n  replicas: 13", "spec:\n  replicas: 13\n  replicas: 20")
    verdict = run(content)
    assert verdict["verdict"] == "NEEDS_REVIEW"
    assert "duplicate" in verdict["checks"][0]["message"].lower()


def test_duplicate_env_entries_are_rejected():
    content = deployment() + '            - name: DB_POOL_SIZE\n              value: "3"\n'
    verdict = run(content)
    assert verdict["verdict"] == "NEEDS_REVIEW"
    assert verdict["checks"][0]["code"] == "duplicate-env"


def test_wrong_namespace_is_review():
    verdict = run(deployment(namespace="staging"))
    assert verdict["verdict"] == "NEEDS_REVIEW"
    assert verdict["checks"][0]["code"] == "wrong-namespace"
    assert "staging" in verdict["checks"][0]["message"]


def test_wrong_deployment_is_review():
    verdict = run(deployment(name="payments-api"))
    assert verdict["verdict"] == "NEEDS_REVIEW"
    assert verdict["checks"][0]["code"] == "wrong-deployment"


def test_referenced_external_configuration_is_review():
    content = deployment(show_pool=False) + (
        '            - name: DB_POOL_SIZE\n'
        "              valueFrom:\n"
        "                configMapKeyRef:\n"
        "                  name: checkout-config\n"
        "                  key: db_pool_size\n"
    )
    verdict = run(content)
    assert verdict["verdict"] == "NEEDS_REVIEW"
    assert verdict["checks"][0]["code"] == "referenced-pool-setting"


def test_missing_pool_setting_is_review():
    verdict = run(deployment(show_pool=False))
    assert verdict["verdict"] == "NEEDS_REVIEW"
    assert verdict["checks"][0]["code"] == "missing-pool-setting"


def test_missing_replicas_is_review():
    verdict = run(deployment(replicas=None))
    assert verdict["verdict"] == "NEEDS_REVIEW"
    assert verdict["checks"][0]["code"] == "missing-replicas"


def test_unrendered_helm_template_is_review():
    content = "{{- if .Values.enabled }}\n" + deployment()
    verdict = run(content)
    assert verdict["verdict"] == "NEEDS_REVIEW"
    assert "helm" in verdict["checks"][0]["message"].lower()


def test_unsupported_strategy_is_review():
    content = deployment().replace("    type: RollingUpdate", "    type: BlueGreen")
    verdict = run(content)
    assert verdict["verdict"] == "NEEDS_REVIEW"
    assert verdict["checks"][0]["code"] == "unsupported-strategy"


# ── structured reading ──────────────────────────────────────────────────────


def test_ordinary_kubernetes_env_syntax_is_read():
    verdict = run(deployment(pool="12"))
    assert verdict["calculation"]["connections_per_pod"] == 12
    assert verdict["calculation"]["pool_env_var"] == "DB_POOL_SIZE"
    assert verdict["calculation"]["required_connections"] == 17 * 12
    assert verdict["calculation"]["pool_line"] == 25


def test_unquoted_env_value_is_read():
    content = deployment(pool="12").replace('value: "12"', "value: 12")
    assert run(content)["calculation"]["connections_per_pod"] == 12


def test_replica_only_diff_inherits_the_head_revision_pool():
    base = deployment(replicas=2, surge="4", pool="15")
    head = deployment(replicas=17, surge="4", pool="15")
    verdict = run(head, base=base)
    # Head carries the pool from the complete proposed configuration: 21 × 15 = 315.
    assert verdict["calculation"]["connections_per_pod"] == 15
    assert verdict["calculation"]["required_connections"] == 315
    assert verdict["change"]["summary"] == "replicas 2 → 17; peak pods 6 → 21"
    assert verdict["verdict"] == "FAIL"


def test_recreate_strategy_has_no_surge_pods():
    content = deployment(replicas=8, surge=None, pool="12", strategy="Recreate")
    verdict = run(content, budget=96)
    assert verdict["calculation"]["surge"] == 0
    assert verdict["calculation"]["planned_pods"] == 8
    assert verdict["verdict"] == "PASS"


def test_default_surge_is_twenty_five_percent_rounded_up():
    content = deployment(replicas=13, surge=None, pool="10")
    verdict = run(content, budget=1000)
    assert verdict["calculation"]["surge"] == 4  # ceil(13 × 0.25) = 4
    assert "default 25%" in verdict["calculation"]["surge_reason"]


def test_percentage_surge_rounds_up():
    content = deployment(replicas=5, surge="10%", pool="1")
    verdict = run(content, budget=1000)
    assert verdict["calculation"]["surge"] == 1  # ceil(0.5) = 1


# ── verdict usefulness ──────────────────────────────────────────────────────


def test_failure_names_the_line_incident_and_a_fitting_pool():
    verdict = run(deployment())
    assert verdict["verdict"] == "FAIL"
    assert verdict["flagged"] == {
        "path": "deploy/prod/checkout-api/deployment.yaml",
        "line_number": 25,
        "text": 'value: "15"',
        "setting": "DB_POOL_SIZE",
    }
    assert verdict["evidence"]["incident_id"] == "INC-TEST-1"
    assert verdict["evidence"]["quote"].startswith("17 pods offered")
    assert verdict["calculation"]["suggested_pool_size"] == 9
    assert verdict["calculation"]["suggested_math"] == "17 × 9 = 153 <= 160, passes with 7 spare"
    assert "throughput" in verdict["calculation"]["suggestion"]["explanation"].lower()
    assert "--rule test-db-pool-budget" in verdict["local_command"]


def test_safe_change_near_the_limit_passes():
    verdict = run(deployment(replicas=13, surge="4", pool="9"), budget=160)
    assert verdict["verdict"] == "PASS"
    assert verdict["calculation"]["headroom"] == 7
    assert verdict["flagged"] is None


def test_exact_allocation_boundary_passes():
    verdict = run(deployment(replicas=5, surge="0", pool="20"), budget=100)
    assert verdict["verdict"] == "PASS"
    assert verdict["calculation"]["headroom"] == 0


def test_one_connection_over_the_boundary_fails():
    verdict = run(deployment(replicas=5, surge="0", pool="21"), budget=100)
    assert verdict["verdict"] == "FAIL"
    assert verdict["calculation"]["math"] == "5 × 21 = 105 > 100, over by 5"


def test_unsafe_edit_after_a_previous_pass_is_re_evaluated():
    first = run(deployment(pool="9"))
    second = run(deployment(pool="15"))
    assert first["verdict"] == "PASS"
    assert second["verdict"] == "FAIL"
    assert first["file"]["revision"] != second["file"]["revision"]


# ── held-out table (expected values computed by hand) ──────────────────────

HELD_OUT = [
    # (replicas, maxSurge, pool, budget, planned_pods, required, verdict, math)
    (13, "4", 15, 160, 17, 255, "FAIL", "17 × 15 = 255 > 160, over by 95"),
    (13, "4", 9, 160, 17, 153, "PASS", "17 × 9 = 153 <= 160, passes with 7 spare"),
    (2, "25%", 10, 160, 3, 30, "PASS", "3 × 10 = 30 <= 160, passes with 130 spare"),
    (8, "2", 12, 100, 10, 120, "FAIL", "10 × 12 = 120 > 100, over by 20"),
    (20, "25%", 15, 100, 25, 375, "FAIL", "25 × 15 = 375 > 100, over by 275"),
    (5, "0", 20, 100, 5, 100, "PASS", "5 × 20 = 100 <= 100, passes with 0 spare"),
    (5, "0", 21, 100, 5, 105, "FAIL", "5 × 21 = 105 > 100, over by 5"),
    (10, "10%", 9, 100, 11, 99, "PASS", "11 × 9 = 99 <= 100, passes with 1 spare"),
    (10, "10%", 10, 100, 11, 110, "FAIL", "11 × 10 = 110 > 100, over by 10"),
    (3, "100%", 40, 160, 6, 240, "FAIL", "6 × 40 = 240 > 160, over by 80"),
    (1, None, 100, 100, 2, 200, "FAIL", "2 × 100 = 200 > 100, over by 100"),
    (4, "1", 25, 100, 5, 125, "FAIL", "5 × 25 = 125 > 100, over by 25"),
]


def test_held_out_configurations():
    failures = []
    for replicas, surge, pool, budget, pods, required, verdict_name, math in HELD_OUT:
        content = deployment(replicas=replicas, surge=surge, pool=pool)
        verdict = run(content, budget=budget)
        calc = verdict["calculation"] or {}
        actual = (calc.get("planned_pods"), calc.get("required_connections"), verdict["verdict"], calc.get("math"))
        expected = (pods, required, verdict_name, math)
        if actual != expected:
            failures.append(f"{replicas}/{surge}/{pool}@{budget}: expected {expected}, got {actual}")
    assert not failures, "\n".join(failures)
