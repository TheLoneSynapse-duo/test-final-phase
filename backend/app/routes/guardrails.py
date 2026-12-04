"""Pre-merge guardrail engine.

Turns a past outage into one numeric deployment constraint, then evaluates a
proposed change against it deterministically: no model in the verdict path, so
the arithmetic is the same one a reviewer would do by hand.
"""

import logging
import re
from datetime import datetime, timezone
from typing import List, Optional, Tuple

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/guardrails", tags=["guardrails"])

DEFAULT_PARAMETER = "max_db_connections"
DEFAULT_LIMIT = 160
LIMIT_OPERATOR = "<="


class ExtractRequest(BaseModel):
    """The outage report to mine for a limit."""

    report: str
    default_limit: Optional[int] = None


class ApproveRequest(BaseModel):
    """A limit the reviewer has signed off on."""

    approved_limit: int
    justifying_sentence: Optional[str] = None
    report: Optional[str] = None


class EvaluateRequest(BaseModel):
    """A proposed diff plus the limit it must respect."""

    diff: str
    approved_limit: Optional[int] = None
    justifying_sentence: Optional[str] = None
    report: Optional[str] = None


# ── privacy: sanitize before anything is echoed back ────────────────────────

_SANITIZER = None

# Used only when the full pipeline is unavailable; numeric limits must survive.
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


# ── extraction patterns (anchored form first, inline form as fallback) ──────

_VALUE = r"(?P<value>\d{1,6})"
_QUOTED_START = r"[\"']?"

_LIMIT_PATTERNS = [
    r"max(?:imum)?[_\s-]?(?:db[_\s-]?)?connections?\s*(?:limit)?\s*"
    r"(?:of|is|was|=|:|to|at)?\s*" + _VALUE,
    r"connection[_\s-]?limit\s*(?:of|is|was|=|:|to|at)?\s*" + _VALUE,
    r"connections?\s*(?:limit|cap|ceiling|budget)\s*(?:of|is|was|=|:|to|at)?\s*" + _VALUE,
    r"\blimit\s*(?:of|is|was|=|:|to|at)?\s*" + _VALUE + r"\s*(?:db\s*)?connections?",
]

_REPLICA_PATTERNS = [
    r"^[ \t]*(?:replicas?|replica[_\s-]?count|instance[_\s-]?count)[ \t]*[:=][ \t]*"
    + _QUOTED_START + _VALUE,
    r"\breplicas?\s*[:=]\s*" + _QUOTED_START + _VALUE + r"\b",
    r"--replicas[= ]" + _VALUE + r"\b",
]

_POOL_PATTERNS = [
    r"^[ \t]*(?:max[_\s-]?)?(?:db[_\s-]?)?pool[_\s-]?size[ \t]*[:=][ \t]*"
    + _QUOTED_START + _VALUE,
    r"(?:max[_\s-]?)?(?:db[_\s-]?)?pool[_\s-]?size\s*[:=]\s*" + _QUOTED_START + _VALUE,
    r"\bpool\s*[:=]\s*" + _QUOTED_START + _VALUE,
]

_DIRECT_CONNECTION_PATTERNS = [
    r"^[ \t]*(?:max[_\s-]?(?:db[_\s-]?)?connections?|(?:db[_\s-]?)?connection[_\s-]?limit)"
    r"[ \t]*[:=][ \t]*" + _QUOTED_START + _VALUE,
    r"\b(?:max[_\s-]?(?:db[_\s-]?)?connections?|(?:db[_\s-]?)?connection[_\s-]?limit)"
    r"\s*[:=]\s*" + _QUOTED_START + _VALUE,
]


def _find_parameter(text: str, patterns: List[str]) -> Tuple[Optional[int], Optional[re.Match]]:
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE | re.MULTILINE)
        if match:
            return int(match.group("value")), match
    return None, None


def _line_reference(text: str, match: Optional[re.Match]) -> Optional[dict]:
    """1-based line number and its exact text for a matched value."""
    if match is None:
        return None
    line_number = text.count("\n", 0, match.start("value")) + 1
    lines = text.splitlines()
    line_text = lines[line_number - 1].strip() if line_number <= len(lines) else ""
    return {"line_number": line_number, "text": line_text}


def _extract_limit(report: str) -> Tuple[Optional[int], str, bool]:
    """Return (limit, justifying sentence, found_in_report)."""
    limit, _ = _find_parameter(report, _LIMIT_PATTERNS)
    sentences = [
        part.strip()
        for part in re.split(r"(?<=[.!?])\s+(?=[\[\(\"A-Z0-9])", report.strip())
        if part.strip()
    ]

    if limit is not None:
        # Prefer the sentence that talks about the constraint, not just any
        # sentence that happens to contain the same digits.
        needle = re.compile(rf"\b{limit}\b")
        with_context = [
            s for s in sentences
            if needle.search(s) and re.search(r"(?i)connection|pool|limit", s)
        ]
        for sentence in with_context or [s for s in sentences if needle.search(s)]:
            return limit, sentence, True

    # No number: still surface the sentence that describes the constraint.
    for sentence in sentences:
        if re.search(r"(?i)max_connections|connection (?:limit|budget)|pool exhausted", sentence):
            return None, sentence, False

    return None, sentences[0] if sentences else "", False


def _justifying_sentence(payload_sentence: Optional[str], report: Optional[str]) -> str:
    """Prefer the caller's sentence; otherwise re-read it from the report."""
    sentence = (payload_sentence or "").strip()
    if sentence or not (report or "").strip():
        return sentence
    return _extract_limit(sanitize_report(report))[1]


def _rule(value: int) -> dict:
    return {
        "parameter": DEFAULT_PARAMETER,
        "operator": LIMIT_OPERATOR,
        "value": value,
        "unit": "connections",
    }


# ── endpoints ───────────────────────────────────────────────────────────────


@router.post("/extract", summary="Extract a rule constraint from an outage report (body: report)")
async def extract_rule(payload: ExtractRequest):
    if not payload.report.strip():
        raise HTTPException(status_code=400, detail="Provide the outage report text in 'report'.")

    default_limit = payload.default_limit if payload.default_limit and payload.default_limit > 0 else DEFAULT_LIMIT
    sanitized = sanitize_report(payload.report)
    detected_limit, sentence, found = _extract_limit(sanitized)
    value = detected_limit if found else default_limit

    return {
        "status": "pending_approval",
        "rule": _rule(value),
        "needs_limit": not found,
        "justifying_sentence": sentence,
        "sanitized_report": sanitized,
        "redactions_applied": sanitized != payload.report,
    }


@router.post("/approve", summary="Approve the numeric rule limit (body: approved_limit)")
async def approve_rule(payload: ApproveRequest):
    if payload.approved_limit <= 0:
        raise HTTPException(status_code=400, detail="approved_limit must be a positive integer.")

    return {
        "status": "approved",
        "rule": _rule(payload.approved_limit),
        "approved_limit": payload.approved_limit,
        "justifying_sentence": _justifying_sentence(payload.justifying_sentence, payload.report),
        "needs_limit": False,
        "approved_at": datetime.now(timezone.utc).isoformat(),
    }


@router.post("/evaluate", summary="Evaluate a change against the approved limit (body: diff, approved_limit)")
async def evaluate_change(payload: EvaluateRequest):
    diff = payload.diff
    if not diff.strip():
        raise HTTPException(status_code=400, detail="Provide the proposed deployment or code change in 'diff'.")

    limit = payload.approved_limit if payload.approved_limit is not None else DEFAULT_LIMIT
    if limit <= 0:
        raise HTTPException(status_code=400, detail="approved_limit must be a positive integer.")

    replicas, replicas_match = _find_parameter(diff, _REPLICA_PATTERNS)
    pool_size, pool_match = _find_parameter(diff, _POOL_PATTERNS)
    direct, direct_match = _find_parameter(diff, _DIRECT_CONNECTION_PATTERNS)

    pool_ref = _line_reference(diff, pool_match)
    direct_ref = _line_reference(diff, direct_match)

    result = {
        "approved_limit": limit,
        "replicas": replicas,
        "pool_size": pool_size,
        "max_connections": direct,
        "justifying_sentence": _justifying_sentence(
            payload.justifying_sentence, payload.report
        ),
    }

    # ── NEEDS_REVIEW: never guess a missing input ──
    if not (direct or (replicas and pool_size)):
        missing = [name for name, value in (("replicas", replicas), ("pool_size", pool_size)) if not value]
        return {
            **result,
            "verdict": "NEEDS_REVIEW",
            "required_connections": None,
            "headroom": None,
            "math": "",
            "flagged_line": None,
            "missing_parameters": missing,
            "missing_detail": (
                f"The change declares no {', '.join(missing)} and no max_connections override, "
                "so the guardrail will not guess a connection budget."
            ),
            "message": f"NEEDS REVIEW — missing {', '.join(missing)} in the proposed change.",
        }

    if replicas and pool_size:
        required = replicas * pool_size
        formula = f"{replicas} × {pool_size} = {required}"
        flagged = pool_ref
    else:
        required = direct
        formula = f"{required} requested"
        flagged = direct_ref

    headroom = limit - required
    passed = required <= limit

    return {
        **result,
        "verdict": "PASS" if passed else "FAIL",
        "required_connections": required,
        "headroom": headroom,
        "math": (
            f"{formula} <= {limit}, passes with {headroom} spare"
            if passed
            else f"{formula} > {limit}, over by {required - limit}"
        ),
        "flagged_line": flagged,
        "missing_parameters": [],
        "message": (
            f"PASS — {required} required connections fit inside the approved limit of {limit}."
            if passed
            else f"FAIL — {required} required connections exceed the approved limit of {limit} "
            f"by {required - limit}."
        ),
    }
