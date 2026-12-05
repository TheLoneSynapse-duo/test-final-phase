"""Deterministic deploy guardrail: structured manifests, versioned rules, one verdict."""

from .capacity import ASSUMPTIONS, DEFAULT_POOL_ENV_VAR, ReviewRequired, math_sentence
from .evaluator import (
    VERDICT_FAIL,
    VERDICT_PASS,
    VERDICT_REVIEW,
    annotate,
    cross_file_issues,
    evaluate,
    local_command,
    missing_manifest_verdict,
)
from .manifest import (
    DeploymentDocument,
    DuplicateKeyError,
    HpaDocument,
    ManifestError,
    parse_documents,
    parse_resources,
)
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
    "HpaDocument",
    "ManifestError",
    "ReviewRequired",
    "RuleError",
    "SUPPORTED_CLASS",
    "VERDICT_FAIL",
    "VERDICT_PASS",
    "VERDICT_REVIEW",
    "annotate",
    "build_draft",
    "cross_file_issues",
    "default_rule_dir",
    "evaluate",
    "find_rule",
    "load_rules",
    "local_command",
    "math_sentence",
    "missing_manifest_verdict",
    "next_version",
    "parse_documents",
    "parse_resources",
    "save_rule",
    "summarise",
    "validate_rule",
]
