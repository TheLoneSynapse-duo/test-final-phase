"""Shared outcome classification for incident memory and warning generation.

Recovery wording is checked first, but a recovery phrase must not outrank a
negation ("has not recovered") or a failure that arrives later in the same
outcome ("recovered at 14:48, but the pool exhausted again at 15:10"). Prose
that claims neither is reported as ambiguous, which the callers treat as
"verify before trusting it".
"""

import re
from dataclasses import dataclass, field
from typing import List

NEGATIVE_OUTCOME_PHRASES: List[str] = [
    "failed", "failure", "error", "rolled back", "rollback",
    "no effect", "no change", "worsened", "degraded", "crashed",
    "timeout", "rejected", "unsuccessful", "broken", "didn't work",
    "still down", "still failing", "made it worse", "didn't fix",
    "no improvement", "same issue", "still broken", "not working",
    "unresponsive", "hung", "stuck", "leaking", "outage", "retry storm",
]

# The system getting better. Matched per sentence, never across sentences.
RECOVERY_PATTERNS: List[str] = [
    r"\b(?:errors?|error rate|failures?|failure rate|latency|p9\d|5\d\d)\b"
    r"[^.\n]{0,60}?"
    r"\b(?:returned|returning|returns|return|dropped|dropping|drop|fell|falling|"
    r"falls|decreased|decreasing|reduced|reducing|came back|back|down)\b"
    r"[^.\n]{0,30}?"
    r"\b(?:zero|0|baseline|normal|nominal)\b",
    r"\b(?:zero|0)\s+(?:errors?|failures?|5\d\d)\b",
    r"\bno (?:more |further )?(?:errors?|failures?)\b",
    r"\b(?:error rate|failure rate|errors?)\s+(?:is|are|now)\s+(?:at\s+)?(?:zero|0)\b",
    r"\bconnections?\b[^.\n]{0,40}?"
    r"\b(?:back to normal|normal levels?|dropped back|released|"
    r"stabilized|stabilised|drained)\b",
    r"\bpool\b[^.\n]{0,40}?\b(?:recovered|stabilized|stabilised|back to normal|healthy)\b",
    # a completed rollback is a resolution action, not a failure
    r"\brollback (?:completed|complete|succeeded|successful)\b",
    r"\brolled back\b[^.\n]{0,40}\b(?:stopped|resolved|cleared|recovered|released)\b",
    r"\b(?:errors?|failures?)\s+(?:stopped|ceased)\b",
    # unambiguous resolution statements
    r"\b(?:fully )?recovered\b",
    r"\ball systems nominal\b",
    r"\bback to normal\b",
    r"\bincident resolved\b",
    r"\bstabliz(?:ed|ing)\b",
]

# Recovery words that are actually denied.
NEGATED_RECOVERY_PATTERNS: List[str] = [
    r"\b(?:has|have|had)\s+not\s+(?:yet\s+)?(?:really\s+)?"
    r"(?:recovered|stabilized|stabilised|stabilised|improved|resolved|returned)\b",
    r"\b(?:is|are|was|were)\s+not\s+(?:yet\s+)?(?:recovering|stabilizing|stabilising|improving)\b",
    r"\bnot\s+(?:yet\s+)?back to (?:normal|baseline)\b",
    r"\bnever\s+(?:recovered|stabilized|stabilised|returned to normal)\b",
    r"\bno (?:real )?(?:recovery|improvement)\b",
    r"\bwithout (?:recovery|improvement)\b",
    r"\bstill\s+(?:down|failing|broken|degraded|leaking|erroring)\b",
]

# A failure that arrives after (or alongside) the recovery claim.
LATER_FAILURE_PATTERNS: List[str] = [
    r"\b(?:but then|then|but|however|afterwards|later|though|yet)\b[^.\n]{0,120}?"
    r"\b(?:failed|failure|errors?|outage|exhausted|crashed|degraded|spiked|rejected|timeout)\b",
    r"\b(?:again|resumed|returned)\b[^.\n]{0,60}?"
    r"\b(?:failures?|outage|500s|exhaustion|degraded)\b",
    r"\b(?:failed|failure|outage|exhausted|crashed|degraded|spiked)\b[^.\n]{0,80}?\b(?:again|resumed)\b",
]

# Harm vocabulary used only to test sentences that follow a recovery claim.
HARM_MARKERS: List[str] = [
    "failed", "failure", "outage", "exhausted", "crashed", "degraded", "rejected",
    "timeout", "spiked", "worsened", "leaking", "unresponsive", "still down",
    "still failing", "still broken", "resumed", "again",
]

_RECOVERY = [re.compile(p, re.IGNORECASE) for p in RECOVERY_PATTERNS]
_NEGATED = [re.compile(p, re.IGNORECASE) for p in NEGATED_RECOVERY_PATTERNS]
_LATER_FAILURE = [re.compile(p, re.IGNORECASE) for p in LATER_FAILURE_PATTERNS]

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")


@dataclass
class OutcomeAssessment:
    resolved: bool = False
    negative: bool = False
    ambiguous: bool = False
    requires_verification: bool = False
    reasons: List[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "resolved": self.resolved,
            "negative": self.negative,
            "ambiguous": self.ambiguous,
            "requires_verification": self.requires_verification,
            "reasons": self.reasons,
        }


def _any(patterns: List[re.Pattern], text: str) -> bool:
    return any(pattern.search(text) for pattern in patterns)


def classify_outcome(outcome: str) -> OutcomeAssessment:
    """Classify one outcome string, honouring negation and ordering."""
    text = (outcome or "").strip()
    assessment = OutcomeAssessment()
    if not text:
        assessment.ambiguous = True
        assessment.requires_verification = True
        assessment.reasons.append("empty outcome")
        return assessment

    sentences = [s.strip() for s in _SENTENCE_SPLIT.split(text) if s.strip()]

    # Negated recovery stands on its own: "not back to normal" names no
    # recovery phrase, but it is still an explicit denial of recovery.
    negated = False
    for sentence in sentences:
        if _any(_NEGATED, sentence):
            negated = True
            assessment.reasons.append(f"recovery is negated: {sentence[:120]!r}")

    recovery_index = None
    for index, sentence in enumerate(sentences):
        if _any(_NEGATED, sentence) or not _any(_RECOVERY, sentence):
            continue
        if recovery_index is None:
            recovery_index = index

    if recovery_index is None:
        if negated:
            assessment.negative = True
            return assessment
        negative = any(phrase in text.lower() for phrase in NEGATIVE_OUTCOME_PHRASES)
        if negative:
            assessment.negative = True
            assessment.reasons.append("failure language with no recovery claim")
        else:
            assessment.ambiguous = True
            assessment.requires_verification = True
            assessment.reasons.append("no recovery or failure evidence")
        return assessment

    if negated:
        assessment.negative = True
        return assessment

    # A recovery that is followed by another failure is not a resolution.
    tail = sentences[recovery_index + 1:]
    for sentence in tail:
        if _any(_LATER_FAILURE, sentence) or any(p in sentence.lower() for p in HARM_MARKERS):
            assessment.negative = True
            assessment.reasons.append(f"failure after recovery: {sentence[:120]!r}")
            return assessment

    recovery_sentence = sentences[recovery_index]
    if _any(_LATER_FAILURE, recovery_sentence):
        assessment.negative = True
        assessment.reasons.append(f"recovery sentence also reports a later failure: {recovery_sentence[:120]!r}")
        return assessment

    assessment.resolved = True
    assessment.reasons.append(f"recovery: {recovery_sentence[:120]!r}")
    return assessment


def is_positive_resolution(outcome: str) -> bool:
    """True only when the outcome reports a recovery that survives negation and later failures."""
    assessment = classify_outcome(outcome)
    return assessment.resolved and not assessment.negative


def is_negative_outcome(outcome: str) -> bool:
    """True only for outcomes that report harm; recovery never masks a later failure."""
    return classify_outcome(outcome).negative
