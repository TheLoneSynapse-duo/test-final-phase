"""HTTP surface for the deploy guardrail.

The authority is the rule file under `.dejavu/rules/`, not a number typed into
a form: `/evaluate` takes a rule id, loads that rule, and runs the same
evaluator the CLI runs. There is no fallback limit.
"""

import json
import logging
import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from fastapi import APIRouter, Header, HTTPException, Query
from pydantic import BaseModel, Field

from app.config import settings

from ..guardrails import capacity
from ..guardrails.evaluator import evaluate as run_evaluate
from ..guardrails.notifications import (
    CheckEvent,
    DeliveryState,
    NotificationPreferences,
    NotificationDispatcher,
    _test_delivery,
)
from ..guardrails.notification_storage import (
    _build_supabase_stores,
    SupabaseNotificationPRRevisionStore,
)
from ..guardrails.rules import (
    RuleError,
    build_draft,
    default_draft_dir,
    default_rule_dir,
    find_rule,
    load_rules,
    projects_root,
    save_rule,
    summarise,
    validate_rule,
)

import hmac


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
    manifests: Optional[List[str]] = None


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


@router.get("/rules", summary="List adopted rules and awaiting-review drafts")
async def list_rules():
    adopted, adopted_issues = load_rules(default_rule_dir())
    drafts, draft_issues = load_rules(default_draft_dir())
    entries = []
    for loaded, source in [(rule, "rules") for rule in adopted] + [(rule, "drafts") for rule in drafts]:
        item = summarise(loaded)
        item["source"] = source
        entries.append(item)
    return {
        "rule_dir": str(default_rule_dir()),
        "draft_dir": str(default_draft_dir()),
        "rules": entries,
        "issues": adopted_issues + draft_issues,
    }


@router.get("/rules/{rule_id}", summary="Read one rule, newest version unless ?version=")
async def get_rule(rule_id: str, version: Optional[int] = None, source: Optional[str] = Query(None)):
    directory = default_draft_dir() if source == "drafts" else default_rule_dir()
    if source == "drafts":
        drafts, _ = load_rules(directory)
        matches = [item for item in drafts if item.rule.get("rule_id") == rule_id
                   and (version is None or item.rule.get("version") == version)]
        if not matches:
            raise HTTPException(status_code=404, detail="Draft rule not found")
        loaded = max(matches, key=lambda item: item.rule.get("version", 0))
    else:
        try:
            loaded = find_rule(rule_id, version, directory)
        except RuleError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
    return {"rule": loaded.rule, "path": str(loaded.path), "issues": loaded.problems}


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

    if incident_id and fixture and incident_id == fixture.get("id"):
        return fixture, "fixture"
    raise HTTPException(status_code=404, detail=f"Incident {incident_id} was not found in the incident store.")


def _evidence(incident: dict, event_id: Optional[str], explicit: Optional[str]) -> tuple[str, str]:
    """Pick the event that actually establishes the limit, not merely the first one.

    A rollout note that records replicas, surge and pool size is better evidence
    for a capacity rule than the alert that opened the incident.
    """
    if explicit and explicit.strip():
        return explicit.strip(), "provided by reviewer"

    candidates = [
        event for event in incident.get("events", [])
        if (not event_id or event.get("id") == event_id) and event.get("content")
    ]
    if not candidates:
        raise HTTPException(status_code=422, detail="The incident has no evidence event to quote.")

    signals = (r"(?i)maxsurge", r"(?i)pool_size|pool size", r"(?i)\bconnections?\b", r"(?i)\breplicas\b")

    def strength(event: dict) -> int:
        text = event.get("content") or ""
        return sum(1 for pattern in signals if re.search(pattern, text))

    best = max(candidates, key=strength)  # max keeps the earliest event on a tie
    return best["content"], (
        f"{incident['id']}/{best['id']}" if incident.get("id") else best["id"]
    )


async def _make_draft(payload: DraftRequest) -> tuple[dict, dict]:
    incident, incident_source = await _load_incident(payload.incident_id)
    quote, reference = _evidence(incident, payload.event_id, payload.evidence_quote)
    evidence_quote = sanitize_report(quote)

    base_id = payload.rule_id or f"{payload.deployment}-db-pool-budget"
    manifests = payload.manifests or [
        f"deploy/{payload.namespace}/{payload.deployment}/deployment.yaml"
    ]
    adopted, _ = load_rules(default_rule_dir())
    drafts, _ = load_rules(default_draft_dir())

    # Regenerating the same draft (e.g. after a refresh) must not invent a new
    # version: identical inputs return the draft that is already awaiting review.
    reusable = None
    for loaded in sorted(drafts, key=lambda r: r.rule.get("version", 0), reverse=True):
        existing = loaded.rule
        if existing.get("rule_id") != base_id:
            continue
        if (existing.get("incident") or {}).get("id") != incident.get("id"):
            continue
        if (existing.get("allocation") or {}).get("connections") != payload.allocation:
            continue
        if (existing.get("allocation") or {}).get("source") != (
            payload.allocation_source
            or "unresolved: record the service's reserved connection allocation before adoption"
        ):
            continue
        if ((existing.get("evidence") or {}).get("quote") or "").strip() != evidence_quote.strip():
            continue
        if list(existing.get("manifests") or []) != list(manifests):
            continue
        reusable = existing
        break

    version = reusable["version"] if reusable else 1 + max(
        [r.rule.get("version", 0) for r in adopted + drafts if r.rule.get("rule_id") == base_id],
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
        evidence_quote=evidence_quote,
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
        manifests=manifests,
    )

    if reusable:
        rule = reusable

    problems = validate_rule(rule)
    return rule, {
        "filename": f"{rule['rule_id']}.v{rule['version']}.json",
        "incident_source": incident_source,
        "issues": problems,
        "reused": bool(reusable),
        "ready_for_review": not problems,
        "next_step": (
            "Review the allocation and evidence, then adopt: POST /api/guardrails/rules/adopt. "
            "The rule only becomes CI authority once the file is merged to the base branch."
        ),
    }


@router.post("/rules/draft", summary="Create a draft rule from recorded incident evidence")
async def draft_rule(payload: DraftRequest):
    rule, meta = await _make_draft(payload)
    return {"rule": rule, **meta}


@router.post("/rules/drafts", summary="Save a draft rule for review (survives refresh)")
async def save_draft_rule(payload: DraftRequest):
    rule, meta = await _make_draft(payload)
    problems = validate_rule(rule)
    if problems:
        rule["review"]["blocked_by"] = [p["code"] for p in problems]
    path = save_rule(
        rule, default_draft_dir(), allow_overwrite=bool(meta.get("reused")),
        allow_incomplete_draft=True,
    )
    return {
        "rule": rule,
        "saved_at": str(path),
        **meta,
        "ready_for_review": not problems,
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

    # The reviewed draft has become the adopted rule; keep one copy in the repo.
    draft_path = default_draft_dir() / Path(path).name
    if draft_path.exists():
        try:
            draft_path.unlink()
        except OSError as exc:
            logger.warning("Could not remove reviewed draft %s: %s", draft_path, exc)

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


@router.get("/incidents/{incident_id}", summary="Read one incident (fixture or incident store) with its evidence")
async def read_incident(incident_id: str):
    incident, source = await _load_incident(incident_id)
    return {**incident, "available": True, "incident_source": source}


# ── GitHub enforcement status (real data, never fabricated) ────────────────

_GITHUB_REMOTE = re.compile(r"github\.com[:/](?P<repo>[^/\s]+/[^/\s]+?)(?:\.git)?/?$")
_CHECK_NAME = "capacity guardrail"


def _git(*args: str) -> str | None:
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=projects_root(),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


@router.get("/integration", summary="GitHub workflow and check status for this repository")
async def integration_status():
    """Reports only what can be established locally or from the GitHub API."""
    remote = _git("remote", "get-url", "origin") or ""
    match = _GITHUB_REMOTE.search(remote)
    repository = match.group("repo") if match else None
    head_sha = _git("rev-parse", "HEAD")
    workflow_present = (projects_root() / ".github" / "workflows" / "guardrail.yml").exists()
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")

    payload = {
        "repository": repository,
        "remote": remote or None,
        "head_sha": head_sha,
        "workflow_present": workflow_present,
        "workflow_path": ".github/workflows/guardrail.yml",
        "token_configured": bool(token),
        "check_name": _CHECK_NAME,
        "status": "unconfigured",
        "check": None,
        "message": "",
    }

    if not workflow_present:
        payload["status"] = "unavailable"
        payload["message"] = "The guardrail workflow is not present in this checkout."
        return payload

    if not repository:
        payload["status"] = "unavailable"
        payload["message"] = "No GitHub origin remote is configured, so check status cannot be read."
        return payload

    if not token:
        payload["status"] = "unconfigured"
        payload["message"] = (
            "Set GITHUB_TOKEN with checks:read to display live check status; "
            "the workflow itself runs without a token."
        )
        return payload

    if not head_sha:
        payload["status"] = "unavailable"
        payload["message"] = "Could not resolve HEAD, so there is no revision to query."
        return payload

    import httpx

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.get(
                f"https://api.github.com/repos/{repository}/commits/{head_sha}/check-runs",
                params={"per_page": 50},
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
            )
        if response.status_code == 404:
            payload["status"] = "unavailable"
            payload["message"] = f"GitHub returned 404 for {repository}@{head_sha[:12]} (repository or commit not visible to this token)."
            return payload
        response.raise_for_status()
        runs = response.json().get("check_runs", [])
    except Exception as exc:  # network, auth, rate limit — all reported, never guessed
        payload["status"] = "unavailable"
        payload["message"] = f"GitHub check status could not be read: {exc.__class__.__name__}"
        return payload

    matching = [run for run in runs if run.get("name") == _CHECK_NAME]
    if not matching:
        payload["status"] = "pending"
        payload["message"] = f"No '{_CHECK_NAME}' check run exists for {head_sha[:12]} yet."
        return payload

    latest = max(matching, key=lambda run: run.get("started_at") or "")
    payload["status"] = "connected"
    payload["check"] = {
        "conclusion": latest.get("conclusion"),
        "state": latest.get("status"),
        "started_at": latest.get("started_at"),
        "html_url": latest.get("html_url"),
    }
    return payload


# ── notification routes ─────────────────────────────────────────────────────────

# Module-level shared stores (survive refresh within the same process).
# Uses Supabase when configured, in-memory otherwise.
_notification_prefs_store, _notification_event_store, _notification_delivery_store, _notification_pr_revision_store = _build_supabase_stores()


def _notification_dispatcher() -> NotificationDispatcher:
    return NotificationDispatcher(
        _notification_prefs_store,
        _notification_delivery_store,
        _notification_event_store,
    )


# Incoming event model for the ingest endpoint (what the workflow actually sends).
# The server adds id, event_id, and timestamp internally.
class IngestCheckEvent(BaseModel):
    service: str
    environment: str
    pull_request: Optional[str] = None
    commit_sha: str
    workflow_run_id: Optional[str] = None
    workflow_run_attempt: Optional[int] = None
    rule_id: str
    rule_version: int = 1
    check_state: str
    conclusion: Optional[str] = None
    summary: str = ""
    offending_file: Optional[str] = None
    offending_line: Optional[int] = None
    offending_text: Optional[str] = None
    calculation: Optional[str] = None
    suggested_math: Optional[str] = None
    suggested_setting: Optional[str] = None
    allocation: Optional[int] = None
    peak_pods: Optional[int] = None
    incident_id: Optional[str] = None
    evidence_quote: Optional[str] = None
    local_command: Optional[str] = None


def _constant_time_compare(a: str, b: str) -> bool:
    """Constant-time string comparison to avoid timing leaks."""
    if not a or not b:
        return False
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


@router.post("/notifications/preferences", response_model=NotificationPreferences)
async def save_notification_preferences(payload: NotificationPreferences):
    if not settings.NOTIFICATION_SECRET:
        raise HTTPException(
            status_code=503,
            detail="Notifications are unavailable: NOTIFICATION_SECRET is not configured.",
        )
    _notification_prefs_store.save(payload)
    return payload


@router.post("/notifications/preferences/test", response_model=dict)
async def test_notification_preferences(payload: NotificationPreferences):
    if not settings.NOTIFICATION_SECRET:
        raise HTTPException(
            status_code=503,
            detail="Notifications are unavailable: NOTIFICATION_SECRET is not configured.",
        )
    if not settings.SLACK_BOT_TOKEN:
        raise HTTPException(
            status_code=503,
            detail="Notifications are unavailable: SLACK_BOT_TOKEN is not configured.",
        )
    _notification_prefs_store.save(payload)
    result = await _test_delivery(payload)
    if not result.get("ok"):
        raise HTTPException(status_code=502, detail=result.get("error", "test notification failed"))
    return result


@router.get("/notifications/preferences", response_model=NotificationPreferences)
async def get_notification_preferences():
    return _notification_prefs_store.load()


@router.post("/notifications/ingest", response_model=dict)
async def ingest_notification_event(
    payload: IngestCheckEvent,
    x_notification_secret: Optional[str] = Header(None, alias="X-Notification-Secret"),
):
    """Accept an authenticated check event from GitHub Actions.

    The caller must present `X-Notification-Secret` matching `NOTIFICATION_SECRET`.
    Duplicate events are ignored idempotently via the event_id hash.
    """
    if not settings.NOTIFICATION_SECRET:
        raise HTTPException(
            status_code=503,
            detail="Notifications are unavailable: NOTIFICATION_SECRET is not configured.",
        )

    # Validate authentication using constant-time comparison.
    header_secret = x_notification_secret or ""
    if not _constant_time_compare(header_secret, settings.NOTIFICATION_SECRET):
        raise HTTPException(status_code=401, detail="Missing or invalid notification secret.")

    if not settings.SLACK_BOT_TOKEN:
        _notification_event_store.save(
            CheckEvent(
                id="",
                event_id="",
                service=payload.service,
                environment=payload.environment,
                pull_request=payload.pull_request,
                commit_sha=payload.commit_sha,
                workflow_run_id=payload.workflow_run_id,
                workflow_run_attempt=payload.workflow_run_attempt,
                rule_id=payload.rule_id,
                rule_version=payload.rule_version,
                check_state=payload.check_state,
                conclusion=payload.conclusion,
                summary=payload.summary,
                offending_file=payload.offending_file,
                offending_line=payload.offending_line,
                offending_text=payload.offending_text,
                calculation=payload.calculation,
                suggested_math=payload.suggested_math,
                suggested_setting=payload.suggested_setting,
                allocation=payload.allocation,
                peak_pods=payload.peak_pods,
                incident_id=payload.incident_id,
                evidence_quote=payload.evidence_quote,
                local_command=payload.local_command,
                timestamp="",
            )
        )
        return {"accepted": True, "status": "queued", "note": "SLACK_BOT_TOKEN not configured; delivery will be unavailable."}

    dispatcher = _notification_dispatcher()
    delivery = await dispatcher.store_event(
        service=payload.service,
        environment=payload.environment,
        pull_request=payload.pull_request,
        commit_sha=payload.commit_sha,
        workflow_run_id=payload.workflow_run_id,
        workflow_run_attempt=payload.workflow_run_attempt,
        rule_id=payload.rule_id,
        rule_version=payload.rule_version,
        check_state=payload.check_state,
        conclusion=payload.conclusion,
        summary=payload.summary,
        offending_file=payload.offending_file,
        offending_line=payload.offending_line,
        offending_text=payload.offending_text,
        calculation=payload.calculation,
        suggested_math=payload.suggested_math,
        suggested_setting=payload.suggested_setting,
        allocation=payload.allocation,
        peak_pods=payload.peak_pods,
        incident_id=payload.incident_id,
        evidence_quote=payload.evidence_quote,
        local_command=payload.local_command,
    )

    # Update PR revision tracker when delivery is sent
    if delivery.state == DeliveryState.SENT and _notification_pr_revision_store is not None:
        if payload.pull_request:
            await _notification_pr_revision_store.record(
                payload.service,
                payload.environment,
                payload.pull_request,
                payload.commit_sha,
                payload.rule_id,
                payload.rule_version,
                delivery.state,
            )

    return {
        "accepted": True,
        "status": delivery.state,
        "delivery_id": delivery.id,
        "event_id": delivery.event_id,
        "message_ts": delivery.message_ts,
    }
