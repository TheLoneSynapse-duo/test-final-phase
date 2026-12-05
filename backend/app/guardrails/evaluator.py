"""Evaluate one proposed Deployment against one adopted rule.

The evaluator is pure: rules, manifest text and the base revision in, a verdict
out. It is imported unchanged by the HTTP API, the local CLI and the tests.
"""

from __future__ import annotations

import hashlib
from typing import Dict, List, Optional

from . import capacity
from .capacity import ReviewRequired, math_sentence, plan, suggest_pool_size
from .manifest import DeploymentDocument, HpaDocument, ManifestError, parse_resources
from .rules import SUPPORTED_CLASS, validate_rule

VERDICT_PASS = "PASS"
VERDICT_FAIL = "FAIL"
VERDICT_REVIEW = "NEEDS_REVIEW"


def _sha256(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _rule_problems_for_ci(rule: dict) -> List[dict]:
    problems = validate_rule(rule)
    if problems:
        return problems
    if rule.get("status") != "active":
        return [{"code": "rule-draft", "message": "rule status is 'draft'; only an adopted (active) rule can authorise a verdict"}]
    if (rule.get("review") or {}).get("status") != "reviewed":
        return [{"code": "rule-unreviewed", "message": "rule review is not complete; adopt it through review before enforcing"}]
    return []


def _select(
    document: DeploymentDocument,
    target: dict,
) -> tuple[Optional[DeploymentDocument], Optional[ReviewRequired]]:
    """Match the manifest against the rule's target service, exactly.

    Identity is namespace + name. A Deployment that omits its namespace is not
    assumed to be the target: the same object could exist in several namespaces.
    """
    if not document.name:
        return None, ReviewRequired("missing-name", "the Deployment has no metadata.name", path=document.path)
    if document.name != target["deployment"]:
        return None, ReviewRequired(
            "wrong-deployment",
            f"this file declares Deployment {document.name!r}, but the rule targets {target['deployment']!r}",
            path=document.path,
        )
    if not document.namespace:
        return None, ReviewRequired(
            "missing-namespace",
            f"Deployment {document.name!r} does not declare metadata.namespace, so its identity is ambiguous; "
            f"the rule targets namespace {target['namespace']!r}",
            path=document.path,
            line=document.metadata_name_line,
        )
    if document.namespace != target["namespace"]:
        return None, ReviewRequired(
            "wrong-namespace",
            f"Deployment {document.name!r} is in namespace {document.namespace!r}, "
            f"but the rule targets {target['namespace']!r}",
            path=document.path,
        )
    return document, None


def _hpa_targets(hpa: HpaDocument, target: dict) -> bool:
    """True when this autoscaler can own the selected Deployment's replica count.

    An HPA without a namespace is treated as targeting: its ownership is
    ambiguous, and ambiguity must never become a PASS.
    """
    if hpa.target_kind and hpa.target_kind != "Deployment":
        return False
    if hpa.target_name != target["deployment"]:
        return False
    if hpa.namespace is None:
        return True
    return hpa.namespace == target["namespace"]


def _hpa_issue(hpa: HpaDocument, target: dict) -> dict:
    bounds = ""
    if hpa.min_replicas is not None or hpa.max_replicas is not None:
        bounds = f" (minReplicas={hpa.min_replicas}, maxReplicas={hpa.max_replicas})"
    return {
        "code": "autoscaled-capacity",
        "message": (
            f"HorizontalPodAutoscaler {hpa.name!r}{bounds} in {hpa.path} targets Deployment "
            f"{target['deployment']!r}. Autoscaled capacity is not modelled in this version: "
            "the fixed-replica calculation (replicas + surge) would understate demand, so this "
            "needs a supported autoscaler model before a verdict is possible."
        ),
        "path": hpa.path,
    }


def _container(document: DeploymentDocument, target: dict):
    """The rule's container must exist by name; a lookalike is not substituted."""
    container = document.container(target["container"])
    if container is not None:
        return container, None
    names = document.container_names()
    return None, ReviewRequired(
        "missing-container",
        f"container {target['container']!r} is not declared; found {names or 'no containers'}. "
        "The guardrail does not guess which container owns the pool.",
        path=document.path,
    )


def _parse(path: str, content: str):
    try:
        deployments, hpas, issues = parse_resources(path, content)
    except ManifestError as exc:
        raise ReviewRequired("unreadable-manifest", str(exc), path=path, line=exc.line) from exc
    return deployments, hpas, issues


def _pool_line(plan_obj) -> Optional[dict]:
    entry = plan_obj.pool_env
    if not entry or not entry.line_number:
        return None
    return {
        "setting": entry.name,
        "line_number": entry.line_number,
        "text": entry.line_text,
    }


def _base_snapshot(base_path, base_content, rule, container_name) -> Optional[dict]:
    if not base_content:
        return None
    try:
        documents, _hpas, _issues = _parse(base_path or "base", base_content)
    except ReviewRequired:
        return None
    for document in documents:
        if document.name != rule["target"]["deployment"]:
            continue
        if document.namespace and document.namespace != rule["target"]["namespace"]:
            continue
        container = document.container(container_name)
        if container is None:
            return None
        try:
            plan_obj = plan(document, container, rule.get("model", {}).get("pool_env_var", capacity.DEFAULT_POOL_ENV_VAR))
        except ReviewRequired:
            return {
                "replicas": document.replicas,
                "pool": container.env.get(rule.get("model", {}).get("pool_env_var", capacity.DEFAULT_POOL_ENV_VAR)).value
                if container.env.get(rule.get("model", {}).get("pool_env_var", capacity.DEFAULT_POOL_ENV_VAR))
                else None,
                "max_surge": document.max_surge_raw,
            }
        return {
            "replicas": plan_obj.replicas,
            "max_surge": document.max_surge_raw,
            "surge": plan_obj.surge,
            "pool": plan_obj.connections_per_pod,
            "planned_pods": plan_obj.planned_pods,
            "required": plan_obj.planned_pods * plan_obj.connections_per_pod,
        }
    return None


def _change_summary(base: Optional[dict], head: dict) -> str:
    if not base:
        return "new file (no base revision)"
    parts = []
    if base.get("replicas") != head.get("replicas"):
        parts.append(f"replicas {base.get('replicas')} → {head.get('replicas')}")
    if base.get("pool") != head.get("pool"):
        parts.append(f"pool/pod {base.get('pool')} → {head.get('pool')}")
    if base.get("planned_pods") != head.get("planned_pods"):
        parts.append(f"peak pods {base.get('planned_pods')} → {head.get('planned_pods')}")
    return "; ".join(parts) if parts else "no capacity-relevant change"


def _review(rule: dict, problems: List[dict], *, path: str, revision: Optional[str], extra: Optional[dict] = None) -> dict:
    verdict = {
        "verdict": VERDICT_REVIEW,
        "message": "REVIEW REQUIRED — " + " ".join(p["message"] for p in problems),
        "rule": _rule_view(rule),
        "file": {"path": path, "revision": revision},
        "calculation": None,
        "change": None,
        "flagged": None,
        "checks": problems,
        "evidence": _evidence_view(rule),
        "local_command": local_command(rule),
        "assumptions": _assumptions(rule),
    }
    if extra:
        verdict.update(extra)
    return verdict


def _rule_view(rule: dict) -> dict:
    return {
        "rule_id": rule.get("rule_id"),
        "version": rule.get("version"),
        "status": rule.get("status"),
        "review_status": (rule.get("review") or {}).get("status"),
        "allocation": (rule.get("allocation") or {}).get("connections"),
        "allocation_source": (rule.get("allocation") or {}).get("source"),
        "target": rule.get("target"),
        "manifests": list(rule.get("manifests") or []),
        "pool_env_var": (rule.get("model") or {}).get("pool_env_var", capacity.DEFAULT_POOL_ENV_VAR),
    }


def _evidence_view(rule: dict) -> dict:
    incident = rule.get("incident") or {}
    evidence = rule.get("evidence") or {}
    return {
        "incident_id": incident.get("id"),
        "incident_title": incident.get("title"),
        "resolved_at": incident.get("resolved_at"),
        "note": incident.get("note"),
        "reference": evidence.get("reference"),
        "quote": evidence.get("quote"),
    }


def _assumptions(rule: dict) -> List[str]:
    return list(rule.get("assumptions") or []) + list(capacity.ASSUMPTIONS)


def local_command(rule: dict) -> str:
    return (
        "python tools/dejavu_guardrail.py check "
        f"--rules .dejavu/rules --rule {rule.get('rule_id')} "
        "--base origin/HEAD --head ."
    )


def evaluate(
    rule: dict,
    *,
    path: str,
    content: str,
    base_path: Optional[str] = None,
    base_content: Optional[str] = None,
    revision: Optional[str] = None,
) -> dict:
    """Run the deterministic check. Never guesses: unresolved input is REVIEW."""
    revision = revision or _sha256(content)[:12]

    problems = _rule_problems_for_ci(rule)
    if problems:
        return _review(rule, problems, path=path, revision=revision)

    if rule.get("class") != SUPPORTED_CLASS:
        return _review(
            rule,
            [{"code": "unsupported-class", "message": f"rule class {rule.get('class')!r} is not supported"}],
            path=path,
            revision=revision,
        )

    target = rule["target"]
    env_var = (rule.get("model") or {}).get("pool_env_var", capacity.DEFAULT_POOL_ENV_VAR)
    allocation = rule["allocation"]["connections"]

    try:
        documents, hpas, issues = _parse(path, content)
    except ReviewRequired as exc:
        return _review(rule, [exc.as_issue()], path=path, revision=revision)

    if not documents:
        return _review(
            rule,
            [{
                "code": "no-deployment",
                "message": f"{path} contains no supported apps/v1 Deployment" + (
                    f" ({issues[0]['message']})" if issues else ""
                ),
            }],
            path=path,
            revision=revision,
        )

    candidates = [d for d in documents if d.name == target["deployment"]]
    if not candidates:
        names = ", ".join(repr(d.name) for d in documents) or "none"
        return _review(
            rule,
            [{
                "code": "wrong-deployment",
                "message": f"{path} declares {names}, but the rule targets {target['deployment']!r} "
                           f"in namespace {target['namespace']!r}",
            }],
            path=path,
            revision=revision,
        )

    if len(candidates) > 1:
        return _review(
            rule,
            [{
                "code": "duplicate-target",
                "message": (
                    f"{path} declares Deployment {target['deployment']!r} {len(candidates)} times. "
                    "Two definitions of the same identity can disagree, so the configuration is ambiguous "
                    "until exactly one remains."
                ),
                "path": path,
            }],
            path=path,
            revision=revision,
        )

    autoscalers = [_hpa_issue(hpa, target) for hpa in hpas if _hpa_targets(hpa, target)]
    if autoscalers:
        return _review(rule, autoscalers, path=path, revision=revision)

    document, mismatch = _select(candidates[0], target)
    if mismatch:
        return _review(rule, [mismatch.as_issue()], path=path, revision=revision)

    assert document is not None
    cont, container_note = _container(document, target)
    if cont is None:
        return _review(rule, [container_note.as_issue()], path=path, revision=revision)

    checks: List[dict] = []
    if isinstance(container_note, dict):
        checks.append(container_note)
    if cont.duplicate_env:
        return _review(
            rule,
            [{
                "code": "duplicate-env",
                "message": f"container {cont.name!r} declares {', '.join(sorted(set(cont.duplicate_env)))} more than once; "
                           "conflicting values must be resolved before the check is meaningful",
                "path": path,
            }],
            path=path,
            revision=revision,
        )

    try:
        plan_obj = plan(document, cont, env_var)
    except ReviewRequired as exc:
        return _review(rule, [exc.as_issue()], path=path, revision=revision)

    required, math_text, headroom = math_sentence(plan_obj.planned_pods, plan_obj.connections_per_pod, allocation)
    passed = required <= allocation
    flagged = _pool_line(plan_obj) if not passed else None
    base = _base_snapshot(base_path, base_content, rule, cont.name)

    head_snapshot = {
        "replicas": plan_obj.replicas,
        "max_surge": document.max_surge_raw,
        "surge": plan_obj.surge,
        "pool": plan_obj.connections_per_pod,
        "planned_pods": plan_obj.planned_pods,
        "required": required,
        "key": f"{plan_obj.replicas}/{plan_obj.connections_per_pod}/{plan_obj.surge}",
    }

    suggested_pool = suggest_pool_size(plan_obj.planned_pods, allocation)
    suggestion = None
    if suggested_pool and suggested_pool > 0:
        s_required, s_math, s_headroom = math_sentence(plan_obj.planned_pods, suggested_pool, allocation)
        suggestion = {
            "pool_size": suggested_pool,
            "math": s_math,
            "headroom": s_headroom,
            "required": s_required,
            "setting": f'{env_var}: "{suggested_pool}"',
            "explanation": (
                f"{suggested_pool} connections per pod across {plan_obj.planned_pods} planned pods = {s_required}, "
                f"which fits the {allocation}-connection allocation. "
                "Throughput at the smaller pool still needs its own load verification."
            ),
        }

    calculation = {
        "replicas": plan_obj.replicas,
        "max_surge_setting": document.max_surge_raw,
        "surge": plan_obj.surge,
        "surge_reason": plan_obj.surge_reason,
        "planned_pods": plan_obj.planned_pods,
        "connections_per_pod": plan_obj.connections_per_pod,
        "pool_env_var": env_var,
        "pool_line": plan_obj.pool_env.line_number,
        "required_connections": required,
        "allocation": allocation,
        "headroom": headroom,
        "passed": passed,
        "math": math_text,
        "suggested_pool_size": suggestion["pool_size"] if suggestion else None,
        "suggested_math": suggestion["math"] if suggestion else None,
        "suggestion": suggestion,
    }

    verdict = VERDICT_PASS if passed else VERDICT_FAIL
    message = (
        f"PASS — {math_text}; rule {rule['rule_id']} v{rule['version']} holds."
        if passed
        else f"FAIL — {math_text}. Rule {rule['rule_id']} v{rule['version']} "
             f"(incident {rule['incident']['id']}) forbids this rollout."
    )

    return {
        "verdict": verdict,
        "message": message,
        "rule": _rule_view(rule),
        "file": {
            "path": path,
            "namespace": document.namespace or target["namespace"],
            "namespace_declared": bool(document.namespace),
            "deployment": document.name,
            "container": cont.name,
            "revision": revision,
        },
        "calculation": calculation,
        "change": {"base": base, "head": head_snapshot, "summary": _change_summary(base, head_snapshot)},
        "flagged": (
            {
                "path": path,
                "line_number": flagged["line_number"],
                "text": flagged["text"],
                "setting": flagged["setting"],
            }
            if flagged
            else None
        ),
        "checks": checks,
        "evidence": _evidence_view(rule),
        "assumptions": _assumptions(rule),
        "local_command": local_command(rule),
    }


def annotate(verdict: dict, github: bool = False) -> List[str]:
    """Plain-text lines, or GitHub Actions `::error` annotations."""
    lines: List[str] = []
    calc = verdict.get("calculation") or {}
    flagged = verdict.get("flagged")

    if verdict["verdict"] == VERDICT_FAIL and flagged and github:
        lines.append(
            f"::error file={flagged['path']},line={flagged['line_number']},"
            f"title=DejaVu guardrail: pool demand exceeds allocation::"
            f"{calc['math']} (rule {verdict['rule']['rule_id']} v{verdict['rule']['version']}); "
            f"incident {verdict['evidence']['incident_id']}; "
            f"suggest {calc['suggested_math']} by setting {calc['suggestion']['setting'] if calc.get('suggestion') else ''}"
        )
    elif verdict["verdict"] == VERDICT_REVIEW and github:
        lines.append(
            f"::error title=DejaVu guardrail: review required::"
            f"{' '.join(c['message'] for c in verdict['checks'])}"
        )
    return lines


def cross_file_issues(rule: dict, manifests: List[dict]) -> List[dict]:
    """Ambiguity that only appears when every declared manifest is considered.

    `manifests` is a list of `{"path": str, "deployments": [...], "hpas": [...]}`
    as produced by `parse_resources`. Duplicate identities and autoscalers are
    detected across files, which a per-file evaluation cannot see.
    """
    target = rule["target"]
    issues: List[dict] = []

    matches = [
        (entry["path"], document.namespace)
        for entry in manifests
        for document in entry.get("deployments", [])
        if document.name == target["deployment"]
    ]
    if len(matches) > 1:
        locations = ", ".join(f"{path} ({namespace or 'no namespace'})" for path, namespace in matches)
        issues.append({
            "code": "duplicate-target",
            "message": (
                f"Deployment {target['deployment']!r} is declared in {len(matches)} documents ({locations}). "
                "The rule can only be enforced against exactly one definition of a service."
            ),
            "path": matches[0][0],
        })

    seen = set()
    for entry in manifests:
        for hpa in entry.get("hpas", []):
            if not _hpa_targets(hpa, target):
                continue
            key = (hpa.path, hpa.name)
            if key in seen:
                continue
            seen.add(key)
            issues.append(_hpa_issue(hpa, target))

    return issues


def missing_manifest_verdict(rule: dict, path: str, *, detail: Optional[str] = None) -> dict:
    """A declared manifest that is gone is a failing review, never a green no-op."""
    message = detail or (
        f"the rule declares {path} as the manifest for {rule['target']['namespace']}/"
        f"{rule['target']['deployment']}, but that file does not exist in the proposed revision "
        "(deleted, renamed, or never committed)."
    )
    return _review(
        rule,
        [{"code": "missing-manifest", "message": message, "path": path}],
        path=path,
        revision=None,
    )
