"""HTTP surface for the deploy guardrail.

The authority is the rule file under `.dejavu/rules/`, not a number typed into
a form: `/evaluate` takes a rule id, loads that rule, and runs the same
evaluator the CLI runs. There is no fallback limit.
"""

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..guardrails import capacity
from ..guardrails.evaluator import evaluate as run_evaluate
from ..guardrails.rules import (
    RuleError,
    build_draft,
    default_rule_dir,
    find_rule,
    load_rules,
    projects_root,
    save_rule,
    summarise,
    validate_rule,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/guardrails", tags=["guardrails"])

FIXTURE_PATH = projects_root() / ".dejavu" / "fixtures" / "incident-checkout-pool-2026-03.json"


# ── privacy: sanitize before anything is echoed back ────────────────────────

_SANITIZER = None

_FALLBACK_REDACTIONS = [
    (re.compile(r"AKIA[0-9A-Z]{16}"), "[AWS_KEY]"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "[EMAIL]"),
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b"), "[IP]"),
    (
        re.compile(
            r"(?i)(api[_-]?key|secret[_-]?key|access[_-]?token|password)"
            r"\s*[:=]\s*[\"']?[\w\-]{6,}"
        ),
        r"\1=[REDACTED]",
    ),
    (re.compile(r"(?i)\b[a-z0-9-]+\.(?:internal|local|corp|private|intranet)\b"), "[HOSTNAME]"),
]


def sanitize_report(text: str) -> str:
    """Redact PII/secrets with the project PrivacyPipeline, degrading safely."""
    global _SANITIZER
    if _SANITIZER is None:
        try:
            from ..services.privacy_pipeline import PrivacyPipeline

            _SANITIZER = PrivacyPipeline()
        except Exception as exc:  # missing OCR/spacy model must not break the API
            logger.warning("PrivacyPipeline unavailable, using regex redaction: %s", exc)
            _SANITIZER = False

    if _SANITIZER:
        try:
            redacted, _ = _SANITIZER.redact_text(text)
            return redacted
        except Exception as exc:
            logger.warning("PrivacyPipeline redaction failed, using regex redaction: %s", exc)

    for pattern, replacement in _FALLBACK_REDACTIONS:
        text = pattern.sub(replacement, text)
    return text


# ── request models ──────────────────────────────────────────────────────────


class ExtractRequest(BaseModel):
    """Incident evidence to mine for a rule constraint."""

    report: str


class DraftRequest(BaseModel):
    incident_id: Optional[str] = None
    event_id: Optional[str] = None
    allocation: Optional[int] = None
    allocation_source: Optional[str] = None
    namespace: str = "prod"
    deployment: str = "checkout-api"
    container: str = "checkout-api"
    pool_env_var: str = capacity.DEFAULT_POOL_ENV_VAR
    rule_id: Optional[str] = None
    title: Optional[str] = None
    evidence_quote: Optional[str] = None


class AdoptRequest(BaseModel):
    rule: dict
    reviewed_by: List[str] = Field(default_factory=list)
    pull_request: Optional[str] = None


class EvaluateRequest(BaseModel):
    """A proposed Deployment revision checked against a selected rule."""

    rule_id: str
    version: Optional[int] = None
    path: str = "deployment.yaml"
    content: str
    base_path: Optional[str] = None
    base_content: Optional[str] = None
    revision: Optional[str] = None


# ── rules ───────────────────────────────────────────────────────────────────


@router.get("/rules", summary="List versioned rules under .dejavu/rules")
async def list_rules():
    rules, issues = load_rules(default_rule_dir())
    return {
        "rule_dir": str(default_rule_dir()),
        "rules": [summarise(rule) for rule in rules],
        "issues": issues,
    }


@router.get("/rules/{rule_id}", summary="Read one rule, newest version unless ?version=")
async def get_rule(rule_id: str, version: Optional[int] = None):
    try:
        loaded = find_rule(rule_id, version, default_rule_dir())
    except RuleError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"rule": loaded.rule, "path": str(loaded.path)}


@router.get("/incidents/demo", summary="Demonstration incident with recorded evidence (bundled fixture)")
async def demo_incident():
    if not FIXTURE_PATH.exists():
        raise HTTPException(status_code=404, detail=f"fixture missing at {FIXTURE_PATH}")
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    fixture["available"] = True
    return fixture


async def _load_incident(incident_id: Optional[str]) -> tuple[dict, str]:
    """Fixture first for the demo, live Supabase when the id names a real incident."""
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8")) if FIXTURE_PATH.exists() else None
    if fixture and (not incident_id or incident_id == fixture["id"]):
        return fixture, "fixture"

    if incident_id:
        try:
            from uuid import UUID

            from ..services.incident_memory import IncidentMemory

            memory = IncidentMemory()
            incident = await memory.get_incident(UUID(incident_id))
            if incident:
                events = await memory.get_events(UUID(incident_id))
                return {
                    "id": str(incident.id),
                    "title": incident.title,
                    "status": incident.status.value,
                    "resolved_at": incident.resolved_at.isoformat() if incident.resolved_at else None,
                    "events": [
                        {
                            "id": str(event.id),
                            "type": event.type.value,
                            "actor": event.actor,
                            "timestamp": event.timestamp.isoformat(),
                            "content": event.content,
                        }
                        for event in events
                    ],
                    "source": "supabase",
                }, "supabase"
        except Exception as exc:  # no live database is a valid local mode
            logger.info("Incident %s not loaded from Supabase: %s", incident_id, exc)

    if fixture:
        return fixture, "fixture"
    raise HTTPException(status_code=404, detail="No incident fixture and no incident store available.")


def _evidence(incident: dict, event_id: Optional[str], explicit: Optional[str]) -> tuple[str, str]:
    if explicit and explicit.strip():
        return explicit.strip(), "provided by reviewer"
    for event in incident.get("events", []):
        if not event_id or event.get("id") == event_id:
            if event.get("content"):
                return event["content"], (
                    f"{incident['id']}/{event['id']}" if incident.get("id") else event["id"]
                )
    raise HTTPException(status_code=422, detail="The incident has no evidence event to quote.")


@router.post("/rules/draft", summary="Create a draft rule from recorded incident evidence")
async def draft_rule(payload: DraftRequest):
    incident, incident_source = await _load_incident(payload.incident_id)
    quote, reference = _evidence(incident, payload.event_id, payload.evidence_quote)

    base_id = payload.rule_id or f"{payload.deployment}-db-pool-budget"
    existing, _ = load_rules(default_rule_dir())
    version = 1 + max(
        [r.rule.get("version", 0) for r in existing if r.rule.get("rule_id") == base_id],
        default=0,
    )

    rule = build_draft(
        rule_id=base_id,
        version=version,
        incident={
            "id": incident.get("id"),
            "title": incident.get("title"),
            "resolved_at": incident.get("resolved_at"),
            "url": incident.get("url") or (str(FIXTURE_PATH.relative_to(projects_root())) if incident_source == "fixture" else None),
            "note": incident.get("source") if incident_source == "fixture" else None,
        },
        evidence_reference=reference,
        evidence_quote=sanitize_report(quote),
        target={
            "namespace": payload.namespace,
            "deployment": payload.deployment,
            "container": payload.container,
        },
        allocation_connections=payload.allocation,
        allocation_source=payload.allocation_source
        or "unresolved: record the service's reserved connection allocation before adoption",
        pool_env_var=payload.pool_env_var,
        title=payload.title,
    )

    problems = validate_rule(rule)
    return {
        "rule": rule,
        "filename": f"{rule['rule_id']}.v{rule['version']}.json",
        "incident_source": incident_source,
        "issues": problems,
        "ready_for_review": not problems,
        "next_step": (
            "Review the allocation and evidence, then adopt: POST /api/guardrails/rules/adopt. "
            "The rule only becomes CI authority once the file is merged to the base branch."
        ),
    }


@router.post("/rules/adopt", summary="Complete review and write the rule into .dejavu/rules")
async def adopt_rule(payload: AdoptRequest):
    rule = dict(payload.rule)
    reviewers = [r.strip() for r in payload.reviewed_by if r and r.strip()]
    if not reviewers:
        raise HTTPException(status_code=422, detail="At least one reviewer is required to adopt a rule.")

    rule["status"] = "active"
    rule["review"] = {
        "status": "reviewed",
        "reviewed_by": reviewers,
        "reviewed_at": datetime.now(timezone.utc).isoformat(),
        "pull_request": payload.pull_request,
    }
    problems = validate_rule(rule)
    if problems:
        raise HTTPException(
            status_code=422,
            detail="; ".join(p["message"] for p in problems),
        )

    try:
        path = save_rule(rule, default_rule_dir())
    except RuleError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    try:
        display_path = Path(path).resolve().relative_to(projects_root()).as_posix()
    except ValueError:  # rule dir outside the repository (tests, external store)
        display_path = Path(path).as_posix()

    return {
        "saved_at": str(path),
        "rule": rule,
        "commit_command": f"git add {display_path} "
                          f"&& git commit -m 'guardrail: adopt {rule['rule_id']} v{rule['version']}'",
    }


# ── evidence extraction (helps a reviewer write the draft) ─────────────────


_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[\[\(\"A-Z0-9])")
_ALLOCATION_PATTERNS = [
    re.compile(r"(?i)max_connections\s*(?:=|:|is|of)\s*(\d{1,6})"),
    re.compile(r"(?i)(\d{1,6})\s*(?:reserved\s+)?connections?\s+(?:reserved|allocated|budgeted)"),
    re.compile(r"(?i)(?:reserved|allocation|budget)[^.\n]{0,24}?(\d{1,6})\s*connections?"),
]


def _extract_allocation(text: str) -> tuple[Optional[int], str]:
    sentences = [s.strip() for s in _SENTENCE_SPLIT.split(text.strip()) if s.strip()]
    for pattern in _ALLOCATION_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        value = int(match.group(1))
        needle = re.compile(rf"\b{value}\b")
        for sentence in sentences:
            if needle.search(sentence) and re.search(r"(?i)connection|pool|budget|reserved", sentence):
                return value, sentence
        return value, sentences[0] if sentences else ""
    for sentence in sentences:
        if re.search(r"(?i)max_connections|connection (?:limit|budget)|pool", sentence):
            return None, sentence
    return None, sentences[0] if sentences else ""


@router.post("/extract", summary="Mine an allocation candidate and evidence sentence from incident text")
async def extract_evidence(payload: ExtractRequest):
    if not payload.report.strip():
        raise HTTPException(status_code=400, detail="Provide the outage report text in 'report'.")
    sanitized = sanitize_report(payload.report)
    candidate, sentence = _extract_allocation(sanitized)
    return {
        "sanitized_report": sanitized,
        "allocation_candidate": candidate,
        "justifying_sentence": sentence,
        "needs_allocation": candidate is None,
        "redactions_applied": sanitized != payload.report,
    }


# ── evaluation ─────────────────────────────────────────────────────────────


def _rule_missing(rule_id: str, detail: str) -> dict:
    """A missing rule is a review outcome, not a crash: no verdict is invented."""
    return {
        "verdict": "NEEDS_REVIEW",
        "message": f"REVIEW REQUIRED — {detail}",
        "rule": {"rule_id": rule_id, "version": None, "status": None, "review_status": None},
        "file": {"path": None, "revision": None},
        "calculation": None,
        "change": None,
        "flagged": None,
        "checks": [{"code": "rule-missing", "message": detail}],
        "evidence": {},
        "assumptions": list(capacity.ASSUMPTIONS),
        "local_command": "python tools/dejavu_guardrail.py check --rules .dejavu/rules --rule "
                         f"{rule_id} --head .",
    }


@router.post("/evaluate", summary="Evaluate a proposed Deployment against an adopted rule")
async def evaluate_change(payload: EvaluateRequest):
    if not payload.content.strip():
        raise HTTPException(status_code=400, detail="Provide the proposed Deployment in 'content'.")

    try:
        loaded = find_rule(payload.rule_id, payload.version, default_rule_dir())
    except RuleError as exc:
        return _rule_missing(payload.rule_id, str(exc))

    return run_evaluate(
        loaded.rule,
        path=payload.path,
        content=payload.content,
        base_path=payload.base_path,
        base_content=payload.base_content,
        revision=payload.revision,
    )
