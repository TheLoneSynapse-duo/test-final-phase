"""What the guardrail checks, and what it refuses to guess.

These tests drive the CLI the way CI does — the manifest list comes from the
trusted rule, never from a directory scan — and cover the ambiguity cases that
used to produce a PASS: a safe document hiding an unsafe one, duplicate
identities across files, autoscalers owning the replica count, and manifests
that were deleted or renamed.
"""

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from app.guardrails import evaluate  # noqa: E402


def load_cli():
    spec = importlib.util.spec_from_file_location(
        "dejavu_guardrail_under_test", ROOT / "tools" / "dejavu_guardrail.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def rule(manifests, **overrides):
    base = {
        "schema_version": 1,
        "rule_id": "checkout-db-pool-budget",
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
        "manifests": list(manifests),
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
    base.update(overrides)
    return base


def deployment(
    *,
    replicas=13,
    surge="4",
    pool="9",
    namespace="prod",
    name="checkout-api",
    container="checkout-api",
):
    namespace_line = f"  namespace: {namespace}\n" if namespace else ""
    return (
        "apiVersion: apps/v1\n"
        "kind: Deployment\n"
        "metadata:\n"
        f"  name: {name}\n"
        f"{namespace_line}"
        "spec:\n"
        f"  replicas: {replicas}\n"
        "  strategy:\n"
        "    type: RollingUpdate\n"
        "    rollingUpdate:\n"
        f"      maxSurge: {surge}\n"
        "      maxUnavailable: 0\n"
        "  template:\n"
        "    metadata:\n"
        "      labels:\n"
        f"        app: {name}\n"
        "    spec:\n"
        "      containers:\n"
        f"        - name: {container}\n"
        "          image: registry.example.com/checkout-api:v2.14.1\n"
        "          env:\n"
        "            - name: DB_HOST\n"
        '              value: "postgres-primary"\n'
        "            - name: DB_POOL_SIZE\n"
        f'              value: "{pool}"\n'
    )


def hpa_document(target="checkout-api", namespace="prod", name="checkout-api-hpa"):
    namespace_line = f"  namespace: {namespace}\n" if namespace else ""
    return (
        "apiVersion: autoscaling/v2\n"
        "kind: HorizontalPodAutoscaler\n"
        "metadata:\n"
        f"  name: {name}\n"
        f"{namespace_line}"
        "spec:\n"
        "  scaleTargetRef:\n"
        "    apiVersion: apps/v1\n"
        "    kind: Deployment\n"
        f"    name: {target}\n"
        "  minReplicas: 13\n"
        "  maxReplicas: 30\n"
    )


def write(root: Path, relative: str, content: str) -> None:
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def make_repo(tmp_path: Path, manifests, files, **rule_overrides):
    head = tmp_path / "head"
    head.mkdir(parents=True, exist_ok=True)
    for relative, content in files.items():
        write(head, relative, content)
    rules = tmp_path / "rules"
    rules.mkdir(parents=True, exist_ok=True)
    (rules / "checkout-db-pool-budget.v1.json").write_text(
        json.dumps(rule(manifests, **rule_overrides)), encoding="utf-8"
    )
    return head, rules


def run_check(head, rules, capsys, *extra):
    cli = load_cli()
    code = cli.main([
        "check",
        "--rules", str(rules),
        "--rule", "checkout-db-pool-budget",
        "--head", str(head),
        *extra,
    ])
    return code, capsys.readouterr().out


# ── normal CI: only the declared manifest is checked ────────────────────────


def test_normal_ci_passes_the_corrected_deployment_while_the_unsafe_demo_exists(tmp_path, capsys):
    manifests = ["deploy/prod/checkout-api/deployment.yaml"]
    head, rules = make_repo(tmp_path, manifests, {
        "deploy/prod/checkout-api/deployment.yaml": deployment(pool="9"),
        "demo/checkout-api/unsafe/deployment.yaml": deployment(pool="15"),
    })

    code, out = run_check(head, rules, capsys)

    assert code == 0, out
    assert "PASS: deploy/prod/checkout-api/deployment.yaml" in out
    assert "demo/checkout-api/unsafe" not in out
    assert "153 <= 160" in out


def test_the_selected_unsafe_deployment_fails(tmp_path, capsys):
    manifests = ["demo/checkout-api/unsafe/deployment.yaml"]
    head, rules = make_repo(tmp_path, manifests, {
        "demo/checkout-api/unsafe/deployment.yaml": deployment(pool="15"),
    })

    code, out = run_check(head, rules, capsys)

    assert code == 1, out
    assert "FAIL" in out
    assert "255 > 160" in out
    assert 'value: "15"' in out


# ── ambiguity that used to be a false PASS ─────────────────────────────────


def test_safe_document_followed_by_an_unsafe_one_with_the_same_identity_requires_review(tmp_path, capsys):
    manifests = ["deploy/prod/checkout-api/deployment.yaml"]
    head, rules = make_repo(tmp_path, manifests, {
        "deploy/prod/checkout-api/deployment.yaml": deployment(pool="9") + "\n---\n" + deployment(pool="15"),
    })

    code, out = run_check(head, rules, capsys)

    assert code == 2, out
    assert "duplicate-target" in out


def test_duplicate_identities_across_checked_files_require_review(tmp_path, capsys):
    manifests = [
        "deploy/prod/checkout-api/deployment.yaml",
        "deploy/prod/checkout-api/deployment-copy.yaml",
    ]
    head, rules = make_repo(tmp_path, manifests, {
        "deploy/prod/checkout-api/deployment.yaml": deployment(pool="9"),
        "deploy/prod/checkout-api/deployment-copy.yaml": deployment(pool="15"),
    })

    code, out = run_check(head, rules, capsys)

    assert code == 2, out
    assert "duplicate-target" in out
    assert "2 documents" in out


def test_hpa_targeting_the_selected_deployment_requires_review(tmp_path, capsys):
    manifests = [
        "deploy/prod/checkout-api/deployment.yaml",
        "deploy/prod/checkout-api/hpa.yaml",
    ]
    head, rules = make_repo(tmp_path, manifests, {
        "deploy/prod/checkout-api/deployment.yaml": deployment(pool="9"),
        "deploy/prod/checkout-api/hpa.yaml": hpa_document(),
    })

    code, out = run_check(head, rules, capsys)

    assert code == 2, out
    assert "autoscaled-capacity" in out
    assert "Autoscaled capacity is not modelled" in out


def test_an_unrelated_hpa_does_not_affect_the_selected_service(tmp_path, capsys):
    manifests = [
        "deploy/prod/checkout-api/deployment.yaml",
        "deploy/prod/payments-api/hpa.yaml",
    ]
    head, rules = make_repo(tmp_path, manifests, {
        "deploy/prod/checkout-api/deployment.yaml": deployment(pool="9"),
        "deploy/prod/payments-api/hpa.yaml": hpa_document(target="payments-api"),
    })

    code, out = run_check(head, rules, capsys)

    assert code == 0, out
    assert "154" not in out and "153 <= 160" in out


def test_hpa_without_a_namespace_is_treated_as_targeting(tmp_path, capsys):
    manifests = [
        "deploy/prod/checkout-api/deployment.yaml",
        "deploy/prod/checkout-api/hpa.yaml",
    ]
    head, rules = make_repo(tmp_path, manifests, {
        "deploy/prod/checkout-api/deployment.yaml": deployment(pool="9"),
        "deploy/prod/checkout-api/hpa.yaml": hpa_document(namespace=None),
    })

    code, out = run_check(head, rules, capsys)

    assert code == 2, out
    assert "autoscaled-capacity" in out


# ── identity and input errors ───────────────────────────────────────────────


def test_missing_namespace_is_review_not_an_assumption():
    verdict = evaluate(
        rule(["deploy/prod/checkout-api/deployment.yaml"]),
        path="deploy/prod/checkout-api/deployment.yaml",
        content=deployment(namespace=None),
    )
    assert verdict["verdict"] == "NEEDS_REVIEW"
    assert verdict["checks"][0]["code"] == "missing-namespace"


def test_wrong_namespace_is_review():
    verdict = evaluate(
        rule(["deploy/prod/checkout-api/deployment.yaml"]),
        path="deploy/prod/checkout-api/deployment.yaml",
        content=deployment(namespace="staging"),
    )
    assert verdict["verdict"] == "NEEDS_REVIEW"
    assert verdict["checks"][0]["code"] == "wrong-namespace"


def test_container_must_match_exactly_even_with_a_single_container():
    verdict = evaluate(
        rule(["deploy/prod/checkout-api/deployment.yaml"]),
        path="deploy/prod/checkout-api/deployment.yaml",
        content=deployment(container="checkout-worker"),
    )
    assert verdict["verdict"] == "NEEDS_REVIEW"
    assert verdict["checks"][0]["code"] == "missing-container"


def test_missing_target_manifest_fails_the_required_check(tmp_path, capsys):
    manifests = ["deploy/prod/checkout-api/deployment.yaml"]
    head, rules = make_repo(tmp_path, manifests, {
        "deploy/prod/checkout-api/deployment.yaml": deployment(pool="9"),
    })
    (head / "deploy/prod/checkout-api/deployment.yaml").unlink()

    code, out = run_check(head, rules, capsys)

    assert code == 2, out
    assert "missing-manifest" in out
    assert "deleted, renamed, or never committed" in out


def test_rule_without_declared_manifests_fails_the_check(tmp_path, capsys):
    head, rules = make_repo(tmp_path, [], {
        "deploy/prod/checkout-api/deployment.yaml": deployment(pool="9"),
    })

    code, out = run_check(head, rules, capsys)

    assert code == 2, out
    assert "manifests must list the repository paths" in out


def test_declared_manifests_without_the_target_deployment_require_review(tmp_path, capsys):
    manifests = ["deploy/prod/payments-api/deployment.yaml"]
    head, rules = make_repo(tmp_path, manifests, {
        "deploy/prod/payments-api/deployment.yaml": deployment(name="payments-api", container="payments-api"),
    })

    code, out = run_check(head, rules, capsys)

    assert code == 2, out
    assert "no-deployment" in out


# ── the correction under the unchanged allocation ──────────────────────────


def test_correction_passes_under_the_unchanged_allocation():
    active = rule(["deploy/prod/checkout-api/deployment.yaml"])
    failing = evaluate(active, path="deploy/prod/checkout-api/deployment.yaml", content=deployment(pool="15"))
    assert failing["verdict"] == "FAIL"
    assert failing["calculation"]["allocation"] == 160
    suggestion = failing["calculation"]["suggestion"]["pool_size"]
    assert suggestion == 9

    corrected = evaluate(
        active,
        path="deploy/prod/checkout-api/deployment.yaml",
        content=deployment(pool=str(suggestion)),
    )
    assert corrected["verdict"] == "PASS"
    assert corrected["calculation"]["allocation"] == 160
    assert corrected["calculation"]["math"] == "17 × 9 = 153 <= 160, passes with 7 spare"


def test_editing_a_passing_configuration_changes_the_evaluated_revision():
    active = rule(["deploy/prod/checkout-api/deployment.yaml"])
    first = evaluate(active, path="deploy/prod/checkout-api/deployment.yaml", content=deployment(pool="9"))
    second = evaluate(active, path="deploy/prod/checkout-api/deployment.yaml", content=deployment(pool="15"))

    assert first["verdict"] == "PASS"
    assert second["verdict"] == "FAIL"
    assert first["file"]["revision"] != second["file"]["revision"]
