"""Deterministic deploy guardrail: structured manifests, versioned rules, one verdict."""

from .capacity import ASSUMPTIONS, DEFAULT_POOL_ENV_VAR, ReviewRequired, math_sentence
from .evaluator import VERDICT_FAIL, VERDICT_PASS, VERDICT_REVIEW, annotate, evaluate, local_command
from .manifest import DeploymentDocument, DuplicateKeyError, ManifestError, parse_documents
from .rules import (
    SUPPORTED_CLASS,
    RuleError,
    build_draft,
    default_rule_dir,
    find_rule,
    load_rules,
    next_version,
    save_rule,
    summarise,
    validate_rule,
)

__all__ = [
    "ASSUMPTIONS",
    "DEFAULT_POOL_ENV_VAR",
    "DeploymentDocument",
    "DuplicateKeyError",
    "ManifestError",
    "ReviewRequired",
    "RuleError",
    "SUPPORTED_CLASS",
    "VERDICT_FAIL",
    "VERDICT_PASS",
    "VERDICT_REVIEW",
    "annotate",
    "build_draft",
    "default_rule_dir",
    "evaluate",
    "find_rule",
    "load_rules",
    "local_command",
    "math_sentence",
    "next_version",
    "parse_documents",
    "save_rule",
    "summarise",
    "validate_rule",
]
