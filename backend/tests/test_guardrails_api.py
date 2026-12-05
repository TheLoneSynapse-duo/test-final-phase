"""Guardrail HTTP handlers: rule authority, drafts, adoption and verdicts.

The handlers are called directly (no TestClient) so the suite stays fast and
independent of a running server or a configured database.
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.guardrails import find_rule, load_rules
from app.routes import guardrails as routes

UNSAFE = Path("demo/checkout-api/unsafe/deployment.yaml").read_text(encoding="utf-8")
FIXED = Path("demo/checkout-api/fixed/deployment.yaml").read_text(encoding="utf-8")
BASE = Path("demo/checkout-api/base/deployment.yaml").read_text(encoding="utf-8")


def test_adopted_rule_is_listed_with_its_allocation():
    listing = asyncio.run(routes.list_rules())
    rule = next(r for r in listing["rules"] if r["rule_id"] == "checkout-db-pool-budget")
    assert rule["allocation"] == 160
    assert rule["status"] == "active"
    assert rule["review"]["status"] == "reviewed"
    assert rule["problems"] == []
    assert listing["issues"] == []


def test_evaluate_fails_the_unsafe_rollout_with_evidence():
    verdict = asyncio.run(routes.evaluate_change(routes.EvaluateRequest(
        rule_id="checkout-db-pool-budget",
        path="demo/checkout-api/unsafe/deployment.yaml",
        content=UNSAFE,
        base_content=BASE,
    )))
    assert verdict["verdict"] == "FAIL"
    assert verdict["calculation"]["math"] == "17 × 15 = 255 > 160, over by 95"
    assert verdict["calculation"]["suggested_pool_size"] == 9
    assert verdict["evidence"]["incident_id"] == "INC-2026-03-14-CHECKOUT-POOL"
    assert verdict["flagged"]["line_number"] == 28
    assert verdict["change"]["base"]["required"] == 30


def test_evaluate_passes_the_corrected_rollout():
    verdict = asyncio.run(routes.evaluate_change(routes.EvaluateRequest(
        rule_id="checkout-db-pool-budget",
        path="demo/checkout-api/fixed/deployment.yaml",
        content=FIXED,
        base_content=BASE,
    )))
    assert verdict["verdict"] == "PASS"
    assert verdict["calculation"]["math"] == "17 × 9 = 153 <= 160, passes with 7 spare"


def test_missing_rule_is_review_required_not_a_default_limit():
    verdict = asyncio.run(routes.evaluate_change(routes.EvaluateRequest(
        rule_id="rule-that-does-not-exist",
        content=UNSAFE,
    )))
    assert verdict["verdict"] == "NEEDS_REVIEW"
    assert verdict["checks"][0]["code"] == "rule-missing"
    assert "adopted" in verdict["message"].lower() or "no rule" in verdict["message"].lower()


def test_draft_comes_from_recorded_incident_evidence():
    result = asyncio.run(routes.draft_rule(routes.DraftRequest(
        incident_id="INC-2026-03-14-CHECKOUT-POOL",
        event_id="event-checkout-pool-rollout",
        allocation=160,
        allocation_source="160 reserved for checkout",
    )))
    rule = result["rule"]
    assert result["incident_source"] == "fixture"
    assert rule["status"] == "draft"
    assert rule["review"]["status"] == "pending"
    assert rule["target"] == {"namespace": "prod", "deployment": "checkout-api", "container": "checkout-api"}
    assert "255 connections" in rule["evidence"]["quote"]
    assert result["ready_for_review"] is True


def test_draft_without_an_allocation_is_not_ready_and_cannot_be_adopted():
    draft = asyncio.run(routes.draft_rule(routes.DraftRequest(allocation=None)))
    assert draft["ready_for_review"] is False
    assert any(issue["code"] == "allocation" for issue in draft["issues"])

    import pytest

    with pytest.raises(Exception):
        asyncio.run(routes.adopt_rule(routes.AdoptRequest(rule=draft["rule"], reviewed_by=["@sre"])))


def test_adopting_writes_a_versioned_rule_file(tmp_path, monkeypatch):
    from app.routes import guardrails as guardrail_routes

    monkeypatch.setenv("DEJAVU_RULE_DIR", str(tmp_path))
    draft = asyncio.run(guardrail_routes.draft_rule(guardrail_routes.DraftRequest(allocation=160)))

    adopted = asyncio.run(guardrail_routes.adopt_rule(
        guardrail_routes.AdoptRequest(rule=draft["rule"], reviewed_by=["@sre"], pull_request="#12")
    ))

    assert adopted["rule"]["status"] == "active"
    assert adopted["rule"]["review"]["status"] == "reviewed"
    saved = Path(adopted["saved_at"])
    assert saved.exists()
    assert saved.name == "checkout-api-db-pool-budget.v1.json"

    loaded = find_rule("checkout-api-db-pool-budget", None, tmp_path)
    assert loaded.rule["allocation"]["connections"] == 160

    # A second draft of the same rule is a new version, never an overwrite.
    again = asyncio.run(guardrail_routes.draft_rule(guardrail_routes.DraftRequest(allocation=160)))
    assert again["rule"]["version"] == 2
    assert [r.rule["version"] for r in load_rules(tmp_path)[0]] == [1]


def test_saving_the_same_draft_twice_reuses_the_pending_version(tmp_path, monkeypatch):
    from app.routes import guardrails as guardrail_routes

    monkeypatch.setenv("DEJAVU_RULE_DIR", str(tmp_path / "rules"))
    monkeypatch.setenv("DEJAVU_DRAFT_DIR", str(tmp_path / "drafts"))

    payload = guardrail_routes.DraftRequest(
        incident_id="INC-2026-03-14-CHECKOUT-POOL",
        allocation=160,
        allocation_source="160 reserved for checkout",
    )
    first = asyncio.run(guardrail_routes.save_draft_rule(payload))
    second = asyncio.run(guardrail_routes.save_draft_rule(payload))

    assert first["rule"]["version"] == 1
    assert second["reused"] is True
    assert second["rule"]["version"] == 1
    assert [p.name for p in (tmp_path / "drafts").glob("*.json")] == ["checkout-api-db-pool-budget.v1.json"]

    # Changing the recorded allocation is a genuinely new draft, not a reuse.
    changed = asyncio.run(guardrail_routes.save_draft_rule(
        guardrail_routes.DraftRequest(
            incident_id="INC-2026-03-14-CHECKOUT-POOL",
            allocation=200,
            allocation_source="200 reserved for checkout after the capacity review",
        )
    ))
    assert changed["reused"] is False
    assert changed["rule"]["version"] == 2


def test_draft_evidence_prefers_the_rollout_note_over_the_alert():
    result = asyncio.run(routes.draft_rule(routes.DraftRequest(allocation=160)))
    quote = result["rule"]["evidence"]["quote"]
    assert "255 connections" in quote
    assert result["rule"]["evidence"]["reference"].endswith("event-checkout-pool-rollout")


def test_extract_reports_the_allocation_without_inventing_one():
    with_allocation = asyncio.run(routes.extract_evidence(routes.ExtractRequest(
        report="The primary database allows max_connections = 160. Contact oncall@example.com."
    )))
    assert with_allocation["allocation_candidate"] == 160
    assert "oncall@example.com" not in with_allocation["sanitized_report"]
    assert with_allocation["needs_allocation"] is False

    without = asyncio.run(routes.extract_evidence(routes.ExtractRequest(
        report="Checkout connections exhausted during the rollout. No budget was written down."
    )))
    assert without["allocation_candidate"] is None
    assert without["needs_allocation"] is True
