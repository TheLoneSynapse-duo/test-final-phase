"""Deterministic guardrail math: FAIL, PASS and NEEDS_REVIEW."""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.routes.guardrails import EvaluateRequest, evaluate_change

PRESET_1 = """# charts/checkout/values.yaml
replicaCount: 13

env:
  DB_POOL_SIZE: 15
"""

PRESET_3 = """# pr-1904
replicaCount: 18

env:
  DB_CONNECT_TIMEOUT: 5
"""


def evaluate(diff, limit):
    return asyncio.run(evaluate_change(EvaluateRequest(diff=diff, approved_limit=limit)))


def test_over_limit_fails_with_the_arithmetic_and_flagged_line():
    result = evaluate(PRESET_1, 160)
    assert result["verdict"] == "FAIL"
    assert result["required_connections"] == 195
    assert result["math"] == "13 × 15 = 195 > 160, over by 35"
    assert result["headroom"] == -35
    assert result["flagged_line"] == {"line_number": 5, "text": "DB_POOL_SIZE: 15"}


def test_within_limit_passes_with_spare_capacity():
    result = evaluate(PRESET_1, 210)
    assert result["verdict"] == "PASS"
    assert result["required_connections"] == 195
    assert result["math"] == "13 × 15 = 195 <= 210, passes with 15 spare"
    assert result["headroom"] == 15


def test_exact_limit_passes_with_zero_spare():
    result = evaluate(PRESET_1, 195)
    assert result["verdict"] == "PASS"
    assert result["math"] == "13 × 15 = 195 <= 195, passes with 0 spare"


def test_missing_pool_size_needs_review_instead_of_guessing():
    result = evaluate(PRESET_3, 210)
    assert result["verdict"] == "NEEDS_REVIEW"
    assert result["missing_parameters"] == ["pool_size"]
    assert result["required_connections"] is None
    assert result["math"] == ""
    assert result["flagged_line"] is None
