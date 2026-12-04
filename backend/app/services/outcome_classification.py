"""Shared outcome classification for incident memory and warning generation.

On-call prose is messy. A naive keyword scan for "error" marks
"error rate returned to zero" as a *negative* outcome, which hides real
warnings and rewrites resolution history as failure. Positive resolution
evidence is therefore checked first and always wins.
"""

import re
from typing import List

NEGATIVE_OUTCOME_PHRASES: List[str] = [
    "failed", "failure", "error", "rolled back", "rollback",
    "no effect", "no change", "worsened", "degraded", "crashed",
    "timeout", "rejected", "unsuccessful", "broken", "didn't work",
    "still down", "still failing", "made it worse", "didn't fix",
    "no improvement", "same issue", "still broken", "not working",
    "unresponsive", "hung", "stuck", "leaking", "outage", "retry storm",
]

# Phrases that report the system getting *better*. Matched case-insensitively
# against the whole outcome string before any negative keyword is considered.
POSITIVE_RESOLUTION_PATTERNS: List[str] = [
    # "error rate returned to zero", "errors dropped to zero",
    # "latency fell back to normal", "5xx came down to baseline"
    r"\b(?:errors?|error rate|failures?|failure rate|latency|p9\d|5\d\d)\b"
    r"[^.\n]{0,60}?"
    r"\b(?:returned|returning|returns|return|dropped|dropping|drop|fell|falling|"
    r"falls|decreased|decreasing|reduced|reducing|came back|back|down)\b"
    r"[^.\n]{0,30}?"
    r"\b(?:zero|0|baseline|normal|nominal)\b",
    # "zero errors", "0 500s"
    r"\b(?:zero|0)\s+(?:errors?|failures?|5\d\d)\b",
    # "no errors", "no more failures"
    r"\bno (?:more |further )?(?:errors?|failures?)\b",
    # "error rate is now zero"
    r"\b(?:error rate|failure rate|errors?)\s+(?:is|are|now)\s+(?:at\s+)?(?:zero|0)\b",
    # connection pool draining back to health
    r"\bconnections?\b[^.\n]{0,40}?"
    r"\b(?:back to normal|normal levels?|dropped back|released|"
    r"stabilized|stabilised|drained)\b",
    r"\bpool\b[^.\n]{0,40}?\b(?:recovered|stabilized|stabilised|back to normal|healthy)\b",
    # unambiguous resolution statements
    r"\b(?:fully )?recovered\b",
    r"\ball systems nominal\b",
    r"\bback to normal\b",
    r"\bincident resolved\b",
    r"\bstabiliz(?:ed|ing)\b",
]

_POSITIVE_REGEXES = [re.compile(pattern, re.IGNORECASE) for pattern in POSITIVE_RESOLUTION_PATTERNS]


def is_positive_resolution(outcome: str) -> bool:
    """True when the text reports recovery, even if it mentions errors."""
    text = (outcome or "").strip()
    if not text:
        return False
    return any(regex.search(text) for regex in _POSITIVE_REGEXES)


def is_negative_outcome(outcome: str) -> bool:
    """True only for outcomes that report harm; recovery always wins."""
    text = (outcome or "").strip().lower()
    if not text:
        return False
    if is_positive_resolution(text):
        return False
    return any(phrase in text for phrase in NEGATIVE_OUTCOME_PHRASES)
