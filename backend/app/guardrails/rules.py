"""Versioned JSON rules under `.dejavu/rules/` — the authority for CI.

A rule is only enforceable once its file is committed to the base branch with
`status: active` and a completed review block. Drafts live in the same format
but never evaluate as PASS/FAIL; they come back as REVIEW REQUIRED.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

SCHEMA_VERSION = 1
SUPPORTED_CLASS = "k8s-deployment-db-pool"
FILENAME_RE = re.compile(r"^(?P<rule_id>[a-z0-9][a-z0-9-]*)\.v(?P<version>\d+)\.json$")


class RuleError(Exception):
    """A rule that cannot be used at all."""


def default_rule_dir() -> Path:
    override = os.environ.get("DEJAVU_RULE_DIR")
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[3] / ".dejavu" / "rules"


def default_draft_dir() -> Path:
    """Drafts live beside the adopted rules but are never CI authority."""
    override = os.environ.get("DEJAVU_DRAFT_DIR")
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[3] / ".dejavu" / "drafts"


def projects_root() -> Path:
    return Path(__file__).resolve().parents[3]


@dataclass
class LoadedRule:
    rule: dict
    path: Path
    problems: List[dict]

    @property
    def usable(self) -> bool:
        return not self.problems


def validate_rule(rule: dict) -> List[dict]:
    """Everything a rule needs before it can be enforced or adopted."""
    problems: List[dict] = []

    def require(condition: bool, code: str, message: str) -> None:
        if not condition:
            problems.append({"code": code, "message": message})

    require(isinstance(rule, dict), "not-an-object", "rule must be a JSON object")
    if not isinstance(rule, dict):
        return problems

    require(rule.get("schema_version") == SCHEMA_VERSION, "schema", f"schema_version must be {SCHEMA_VERSION}")
    require(bool(rule.get("rule_id")), "rule-id", "rule_id is required")
    require(isinstance(rule.get("version"), int) and rule.get("version", 0) >= 1, "version", "version must be an integer >= 1")
    require(rule.get("class") == SUPPORTED_CLASS, "class", f"class must be {SUPPORTED_CLASS!r}")

    incident = rule.get("incident") or {}
    require(bool(incident.get("id")), "incident-id", "incident.id is required (the rule must trace to an incident)")
    require(bool(incident.get("title")), "incident-title", "incident.title is required")

    evidence = rule.get("evidence") or {}
    require(bool((evidence.get("quote") or "").strip()), "evidence-quote", "evidence.quote is required")
    require(bool(evidence.get("reference")), "evidence-reference", "evidence.reference is required")

    target = rule.get("target") or {}
    require(bool(target.get("namespace")), "target-namespace", "target.namespace is required")
    require(bool(target.get("deployment")), "target-deployment", "target.deployment is required")
    require(bool(target.get("container")), "target-container", "target.container is required")

    manifests = rule.get("manifests")
    require(
        isinstance(manifests, list) and bool(manifests),
        "manifests",
        "manifests must list the repository paths this rule enforces "
        "(e.g. deploy/prod/checkout-api/deployment.yaml); CI checks exactly those files",
    )
    if isinstance(manifests, list):
        for entry in manifests:
            ok = isinstance(entry, str) and bool(entry.strip()) and "\\" not in entry
            ok = ok and not entry.startswith("/") and ".." not in Path(entry).parts
            ok = ok and entry.lower().endswith((".yaml", ".yml"))
            require(
                ok,
                "manifest-path",
                f"manifest path {entry!r} must be a repository-relative .yaml/.yml path without '..'",
            )

    allocation = rule.get("allocation") or {}
    connections = allocation.get("connections")
    require(
        isinstance(connections, int) and connections > 0,
        "allocation",
        "allocation.connections must be a positive integer (the service's verified allocation)",
    )
    require(bool(allocation.get("source")), "allocation-source", "allocation.source is required")

    review = rule.get("review") or {}
    require(review.get("status") in ("pending", "reviewed"), "review-status", "review.status must be 'pending' or 'reviewed'")
    require(rule.get("status") in ("draft", "active"), "status", "status must be 'draft' or 'active'")

    return problems


def load_rules(directory: Optional[Path] = None) -> Tuple[List[LoadedRule], List[dict]]:
    """Load every `*.vN.json` rule file; invalid files are reported, not fatal."""
    directory = Path(directory) if directory else default_rule_dir()
    rules: List[LoadedRule] = []
    issues: List[dict] = []
    if not directory.exists():
        # An empty rules directory is a valid state (nothing adopted yet); the
        # evaluator still refuses to produce a verdict without a usable rule.
        return rules, []

    for path in sorted(directory.glob("*.json")):
        match = FILENAME_RE.match(path.name)
        try:
            rule = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            issues.append({"code": "rule-unreadable", "message": f"{path.name}: {exc}"})
            continue

        problems = validate_rule(rule)
        if match:
            if rule.get("rule_id") != match.group("rule_id"):
                problems.append({
                    "code": "filename",
                    "message": f"{path.name} declares rule_id {rule.get('rule_id')!r}",
                })
            if rule.get("version") != int(match.group("version")):
                problems.append({
                    "code": "filename",
                    "message": f"{path.name} declares version {rule.get('version')!r}",
                })
        else:
            problems.append({"code": "filename", "message": f"{path.name} does not match <rule_id>.v<version>.json"})

        rules.append(LoadedRule(rule=rule, path=path, problems=problems))
        for problem in problems:
            issues.append({"code": problem["code"], "message": f"{path.name}: {problem['message']}"})

    return rules, issues


def find_rule(rule_id: str, version: Optional[int] = None, directory: Optional[Path] = None) -> LoadedRule:
    rules, _ = load_rules(directory)
    candidates = [r for r in rules if r.rule.get("rule_id") == rule_id]
    if not candidates:
        raise RuleError(
            f"No rule '{rule_id}' under {(Path(directory) if directory else default_rule_dir())}. "
            "Adopt a reviewed rule into .dejavu/rules/ first."
        )
    if version is not None:
        candidates = [r for r in candidates if r.rule.get("version") == version]
        if not candidates:
            raise RuleError(f"Rule '{rule_id}' has no version {version}.")
    candidates.sort(key=lambda r: r.rule.get("version", 0), reverse=True)
    loaded = candidates[0]
    if loaded.problems:
        detail = "; ".join(p["message"] for p in loaded.problems)
        raise RuleError(f"Rule '{rule_id}' is not usable: {detail}")
    return loaded


def summarise(loaded: LoadedRule) -> dict:
    rule = loaded.rule
    return {
        "rule_id": rule.get("rule_id"),
        "version": rule.get("version"),
        "status": rule.get("status"),
        "title": rule.get("title"),
        "class": rule.get("class"),
        "target": rule.get("target"),
        "manifests": list(rule.get("manifests") or []),
        "allocation": rule.get("allocation", {}).get("connections"),
        "allocation_source": rule.get("allocation", {}).get("source"),
        "review": rule.get("review"),
        "incident": rule.get("incident"),
        "evidence": rule.get("evidence"),
        "assumptions": rule.get("assumptions", []),
        "source_path": str(loaded.path),
        "problems": loaded.problems,
    }


def next_version(rule_id: str, directory: Optional[Path] = None) -> int:
    rules, _ = load_rules(directory)
    versions = [r.rule.get("version", 0) for r in rules if r.rule.get("rule_id") == rule_id]
    return max(versions, default=0) + 1


def build_draft(
    *,
    rule_id: str,
    version: int,
    incident: dict,
    evidence_reference: str,
    evidence_quote: str,
    target: dict,
    allocation_connections: Optional[int],
    allocation_source: str,
    pool_env_var: str = "DB_POOL_SIZE",
    assumptions: Optional[Iterable[str]] = None,
    title: Optional[str] = None,
    manifests: Optional[Iterable[str]] = None,
) -> dict:
    """A draft rule generated from recorded incident evidence. Not CI-enforceable."""
    return {
        "schema_version": SCHEMA_VERSION,
        "rule_id": rule_id,
        "version": version,
        "status": "draft",
        "class": SUPPORTED_CLASS,
        "title": title or f"{target.get('deployment', 'service')} database pool budget",
        "incident": {
            "id": incident.get("id"),
            "title": incident.get("title"),
            "resolved_at": incident.get("resolved_at"),
            "url": incident.get("url"),
        },
        "evidence": {
            "reference": evidence_reference,
            "quote": (evidence_quote or "").strip(),
        },
        "target": {
            "namespace": target.get("namespace"),
            "deployment": target.get("deployment"),
            "container": target.get("container"),
        },
        "manifests": list(manifests or [
            f"deploy/{target.get('namespace')}/{target.get('deployment')}/deployment.yaml"
        ]),
        "allocation": {
            "connections": allocation_connections,
            "unit": "connections",
            "source": allocation_source,
        },
        "model": {
            "class": SUPPORTED_CLASS,
            "pool_env_var": pool_env_var,
            "count_surge_pods": True,
        },
        "assumptions": list(assumptions or []),
        "review": {
            "status": "pending",
            "reviewed_by": [],
            "reviewed_at": None,
            "pull_request": None,
        },
    }


def save_rule(
    rule: dict,
    directory: Optional[Path] = None,
    allow_overwrite: bool = False,
    *,
    allow_incomplete_draft: bool = False,
) -> Path:
    problems = validate_rule(rule)
    # Missing capacity evidence may be saved for review, never enforced/adopted.
    incomplete_draft = (
        allow_incomplete_draft
        and rule.get("status") == "draft"
        and (rule.get("review") or {}).get("status") == "pending"
    )
    blocking = [
        problem for problem in problems
        if not (incomplete_draft and problem["code"] in {"allocation", "allocation-source"})
    ]
    if blocking:
        raise RuleError("; ".join(p["message"] for p in blocking))
    directory = Path(directory) if directory else default_rule_dir()
    directory.mkdir(parents=True, exist_ok=True)
    filename = f"{rule['rule_id']}.v{rule['version']}.json"
    path = directory / filename
    if path.exists() and not allow_overwrite:
        raise RuleError(f"{path.name} already exists; bump the rule version instead of overwriting history")
    path.write_text(json.dumps(rule, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    return path
