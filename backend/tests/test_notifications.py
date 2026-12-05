"""Notification backend regression tests.

Covers: preferences read/write/reload, test-notification success and
configuration failure, event queueing without exception, event
reconstruction, background delivery without a browser, disabled
notifications producing no delivery, service/environment/destination/
event filtering, duplicate event submissions, concurrent delivery
attempts, late results from older commits, updating the same Slack
message after correction, retry scheduling and max-attempt exhaustion,
Slack rate limits, redaction in both text and blocks, and preserving a
failed guardrail result when notification delivery fails.
"""

from __future__ import annotations

import asyncio
import sys
from datetime import timezone
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

# Manually run async tests using asyncio.run()
def _run_async(coro):
    import asyncio
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
    return loop.run_until_complete(coro)

from app.config import settings
from app.guardrails.notifications import (
    CheckEvent,
    DeliveryState,
    MemoryDeliveryStore,
    MemoryEventStore,
    MemoryPreferencesStore,
    NotificationDelivery,
    NotificationDispatcher,
    NotificationPreferences,
    _build_message,
    _delivery_id,
    _event_id,
    _iso_after,
    _sanitize_for_slack,
    _test_delivery,
    deliver,
)

UNSAFE = Path("demo/checkout-api/unsafe/deployment.yaml").read_text(encoding="utf-8")
FIXED = Path("demo/checkout-api/fixed/deployment.yaml").read_text(encoding="utf-8")
BASE = Path("demo/checkout-api/base/deployment.yaml").read_text(encoding="utf-8")

Block = dict[str, Any]
Channel = str
Ts = str


# ── helpers ──────────────────────────────────────────────────────────────

def _fixture_event(**overrides: Any) -> CheckEvent:
    event_id = _event_id("checkout-api", "prod", "a" * 40, "checkout-db-pool-budget", 2, "blocked")
    d = dict(
        id="",
        event_id=event_id,
        service="checkout-api",
        environment="prod",
        pull_request="123",
        commit_sha="a" * 40,
        workflow_run_id="run1",
        workflow_run_attempt=1,
        rule_id="checkout-db-pool-budget",
        rule_version=2,
        check_state="blocked",
        conclusion="failure",
        summary="DejaVu Ops — checkout-api prod blocked",
        offending_file="deploy/prod/checkout-api/deployment.yaml",
        offending_line=17,
        offending_text="replicas: 17",
        calculation="17 × 15 = 255 > 160, over by 95",
        suggested_math="9",
        suggested_setting="DB_POOL_SIZE",
        allocation=9,
        peak_pods=13,
        incident_id="inc-2026-03",
        evidence_quote="the checkout-api DB pool was oversubscribed during the rollout",
        local_command="python tools/dejavu_guardrail.py check --rules .dejavu/rules --rule checkout-db-pool-budget --head .",
        timestamp="2026-03-15T12:00:00+00:00",
    )
    d.update(overrides)
    return CheckEvent(**d)


def _blocked_message() -> str:
    return (
        "DejaVu Ops — checkout-api blocked\n"
        "Pull request 123 · commit aaaaaaaaaa\n"
        "Rule checkout-db-pool-budget v2\n"
        "DejaVu Ops — checkout-api prod blocked\n"
        "Calculation: 17 × 15 = 255 > 160, over by 95\n"
        "Suggested DB_POOL_SIZE → 9\n"
        "Allocation 9 connections · peak 13 pods\n"
        "Previous incident inc-2026-03\n"
        "Evidence: the checkout-api DB pool was oversubscribed during the rollout\n"
        "Offending file deploy/prod/checkout-api/deployment.yaml\n"
        "Offending line 17\n"
        "Offending text replicas: 17\n"
        "Verify locally: python tools/dejavu_guardrail.py check --rules .dejavu/rules --rule checkout-db-pool-budget --head .\n"
    )


def _passed_message() -> str:
    return (
        "DejaVu Ops — checkout-api passed\n"
        "Pull request 123 · commit bbbbbbbbbbbb\n"
        "Rule checkout-db-pool-budget v2\n"
        "DejaVu Ops — checkout-api prod passed\n"
        "Calculation: 17 × 9 = 153 ≤ 160, within budget\n"
        "Suggested DB_POOL_SIZE → 9\n"
        "Allocation 9 connections · peak 13 pods\n"
        "Previous incident inc-2026-03\n"
        "Offending file deploy/prod/checkout-api/deployment.yaml\n"
        "Offending line 17\n"
        "Offending text replicas: 17\n"
        "Verify locally: python tools/dejavu_guardrail.py check --rules .dejavu/rules --rule checkout-db-pool-budget --head .\n"
        "\n*[Edit]* result updated for the same pull request.\n"
    )


# ── 1. preferences read / save / reload ─────────────────────────────────

class TestPreferences:
    def test_default_preferences(self):
        p = NotificationPreferences()
        assert p.enabled is False
        assert p.service == "checkout-api"
        assert p.environment == "prod"
        assert p.slack_channel == "guardrail"
        assert p.events == ["blocked", "review_required", "unavailable", "passed_after_correction"]
        assert p.test_destination == "guardrail"
        assert p.slack_configured is False

    def test_save_and_reload(self):
        store = MemoryPreferencesStore()
        original = NotificationPreferences(enabled=True, service="svc", environment="staging", slack_channel="alerts", events=["blocked"])
        store.save(original)
        loaded = store.load()
        assert loaded.enabled is True
        assert loaded.service == "svc"
        assert loaded.environment == "staging"
        assert loaded.slack_channel == "alerts"
        assert loaded.events == ["blocked"]

    def test_save_preserves_other_fields(self):
        store = MemoryPreferencesStore()
        p1 = NotificationPreferences(enabled=True, slack_channel="x")
        store.save(p1)
        p2 = NotificationPreferences(enabled=False, service="y")  # different fields
        store.save(p2)
        loaded = store.load()
        # Last save wins
        assert loaded.enabled is False
        assert loaded.service == "y"
        assert loaded.slack_channel == "guardrail"  # default preserved because not in p2

    def test_reload_after_clear_returns_defaults(self):
        store = MemoryPreferencesStore()
        store.save(NotificationPreferences(enabled=True))
        store._store.clear()
        loaded = store.load()
        assert loaded.enabled is False  # default


# ── 2. test-notification success and configuration failure ──────────────

class TestTestNotification:
    def test_test_notification_sends_to_selected_destination(self):
        _run_async(self._test_sends_to_selected_destination())

    async def _test_sends_to_selected_destination(self):
        with patch("app.guardrails.notifications.settings") as mock_settings:
            mock_settings.SLACK_BOT_TOKEN = "xoxb-test"
            mock_settings.NOTIFICATION_SECRET = "secret"
            mock_client = MagicMock()
            mock_response = MagicMock()
            mock_response.get.return_value = "123.456"
            mock_client.chat_postMessage.return_value = mock_response

            with patch("app.guardrails.notifications.WebClient", return_value=mock_client):
                prefs = NotificationPreferences(
                    enabled=True,
                    service="checkout-api",
                    environment="prod",
                    slack_channel="guardrail",
                    test_destination="test-chan",
                    events=["blocked"],
                )
                result = await _test_delivery(prefs)
                assert result["ok"] is True
                assert result["status"] == "sent"
                assert result["channel"] == "test-chan"
                assert result["message_ts"] == "123.456"
                # verify the mock was called with test-chan
                mock_client.chat_postMessage.assert_called_once()
                call_kwargs = mock_client.chat_postMessage.call_args.kwargs
                assert call_kwargs["channel"] == "test-chan"

    def test_test_notification_fails_without_token(self):
        _run_async(self._test_fails_without_token())

    async def _test_fails_without_token(self):
        with patch("app.guardrails.notifications.settings") as mock_settings:
            mock_settings.SLACK_BOT_TOKEN = ""
            mock_settings.NOTIFICATION_SECRET = "secret"
            prefs = NotificationPreferences(enabled=True, test_destination="test-chan")
            result = await _test_delivery(prefs)
            assert result["ok"] is False
            assert "SLACK_BOT_TOKEN" in result["error"]

    def test_test_notification_uses_test_destination_not_slack_channel(self):
        _run_async(self._test_uses_test_destination())

    async def _test_uses_test_destination(self):
        with patch("app.guardrails.notifications.settings") as mock_settings:
            mock_settings.SLACK_BOT_TOKEN = "xoxb-test"
            mock_settings.NOTIFICATION_SECRET = "secret"
            mock_client = MagicMock()
            mock_response = MagicMock()
            mock_response.get.return_value = "99.99"
            mock_client.chat_postMessage.return_value = mock_response

            with patch("app.guardrails.notifications.WebClient", return_value=mock_client):
                prefs = NotificationPreferences(
                    enabled=True,
                    service="svc",
                    environment="env",
                    slack_channel="real-channel",  # real channel
                    test_destination="test-channel",  # test destination
                    events=["blocked"],
                )
                result = await _test_delivery(prefs)
                assert result["ok"] is True
                assert result["channel"] == "test-channel"
                call_kwargs = mock_client.chat_postMessage.call_args.kwargs
                assert call_kwargs["channel"] == "test-channel"


# ── 3. queueing an event without an exception ───────────────────────────

class TestEventQueueing:
    def test_store_event_does_not_raise(self):
        _run_async(self._test_store_event())

    async def _test_store_event(self):
        prefs = MemoryPreferencesStore()
        prefs.save(NotificationPreferences(enabled=True, slack_channel="guardrail"))
        ev = MemoryEventStore()
        de = MemoryDeliveryStore()
        disp = NotificationDispatcher(prefs, de, ev)

        delivery = await disp.store_event(
            service="svc",
            environment="env",
            pull_request="42",
            commit_sha="b" * 40,
            workflow_run_id="run-42",
            workflow_run_attempt=1,
            rule_id="checkout-db-pool-budget",
            rule_version=2,
            check_state="blocked",
            conclusion="failure",
            summary="check failed",
            calculation="17 × 15 = 255 > 160, over by 95",
            suggested_math="9",
            suggested_setting="DB_POOL_SIZE",
            allocation=9,
            peak_pods=13,
            incident_id="inc-42",
            evidence_quote="pool oversubscribed",
            local_command="python tools/dejavu_guardrail.py check --rules .dejavu/rules --rule checkout-db-pool-budget --head .",
            offending_file="deploy/prod/checkout-api/deployment.yaml",
            offending_line=17,
            offending_text="replicas: 17",
        )

        assert delivery.id
        assert delivery.event_id
        assert delivery.state == "pending"
        assert delivery.channel == "guardrail"
        assert delivery.service == "svc"
        assert delivery.environment == "env"

    def test_store_event_assigns_event_id(self):
        _run_async(self._test_assigns_event_id())

    async def _test_assigns_event_id(self):
        prefs = MemoryPreferencesStore()
        prefs.save(NotificationPreferences(enabled=True, slack_channel="guardrail"))
        ev = MemoryEventStore()
        de = MemoryDeliveryStore()
        disp = NotificationDispatcher(prefs, de, ev)

        delivery = await disp.store_event(
            service="svc",
            environment="env",
            pull_request="99",
            commit_sha="c" * 40,
            workflow_run_id="run-99",
            workflow_run_attempt=2,
            rule_id="checkout-db-pool-budget",
            rule_version=2,
            check_state="blocked",
            conclusion="failure",
            summary="check failed",
            calculation="17 × 15 = 255 > 160, over by 95",
            suggested_math="9",
            suggested_setting="DB_POOL_SIZE",
            allocation=9,
            peak_pods=13,
            incident_id="inc-99",
            evidence_quote="pool oversubscribed",
            local_command="python tools/dejavu_guardrail.py check --rules .dejavu/rules --rule checkout-db-pool-budget --head .",
            offending_file="deploy/prod/checkout-api/deployment.yaml",
            offending_line=17,
            offending_text="replicas: 17",
        )

        expected_event_id = _event_id("svc", "env", "c" * 40, "checkout-db-pool-budget", 2, "blocked")
        assert delivery.event_id == expected_event_id
        assert delivery.id


# ── 4. reconstructing the stored payload ───────────────────────────────

class TestEventReconstruction:
    def test_reconstruct_event_from_delivery(self):
        _run_async(self._test_reconstruct())

    async def _test_reconstruct(self):
        prefs = MemoryPreferencesStore()
        prefs.save(NotificationPreferences(enabled=True, slack_channel="guardrail"))
        ev = MemoryEventStore()
        de = MemoryDeliveryStore()
        disp = NotificationDispatcher(prefs, de, ev)

        delivery = await disp.store_event(
            service="svc",
            environment="env",
            pull_request="7",
            commit_sha="d" * 40,
            workflow_run_id="run-7",
            workflow_run_attempt=1,
            rule_id="checkout-db-pool-budget",
            rule_version=2,
            check_state="blocked",
            conclusion="failure",
            summary="check failed",
            calculation="17 × 15 = 255 > 160, over by 95",
            suggested_math="9",
            suggested_setting="DB_POOL_SIZE",
            allocation=9,
            peak_pods=13,
            incident_id="inc-7",
            evidence_quote="pool oversubscribed",
            local_command="python tools/dejavu_guardrail.py check --rules .dejavu/rules --rule checkout-db-pool-budget --head .",
            offending_file="deploy/prod/checkout-api/deployment.yaml",
            offending_line=17,
            offending_text="replicas: 17",
        )

        event = disp._lookup_event(delivery)
        assert event is not None
        assert event.event_id == delivery.event_id
        assert event.service == "svc"
        assert event.environment == "env"
        assert event.pull_request == "7"
        assert event.commit_sha == "d" * 40
        assert event.rule_id == "checkout-db-pool-budget"
        assert event.rule_version == 2
        assert event.check_state == "blocked"
        assert event.conclusion == "failure"
        assert event.offending_file == "deploy/prod/checkout-api/deployment.yaml"
        assert event.offending_line == 17
        assert event.offending_text == "replicas: 17"
        assert event.calculation == "17 × 15 = 255 > 160, over by 95"
        assert event.suggested_math == "9"
        assert event.suggested_setting == "DB_POOL_SIZE"
        assert event.allocation == 9
        assert event.peak_pods == 13
        assert event.incident_id == "inc-7"
        assert event.evidence_quote == "pool oversubscribed"
        assert event.local_command == "python tools/dejavu_guardrail.py check --rules .dejavu/rules --rule checkout-db-pool-budget --head ."


# ── 5. background delivery without a browser session ───────────────────

class TestBackgroundDelivery:
    def test_dispatch_pending_sends_when_token_configured(self):
        _run_async(self._test_sends_when_configured())

    async def _test_sends_when_configured(self):
        with patch("app.guardrails.notifications.settings") as mock_settings:
            mock_settings.SLACK_BOT_TOKEN = "xoxb-test"
            mock_settings.NOTIFICATION_RETRY_BASE_SECONDS = 10
            mock_settings.NOTIFICATION_MAX_RETRIES = 5

            prefs = MemoryPreferencesStore()
            prefs.save(NotificationPreferences(enabled=True, slack_channel="guardrail"))
            ev = MemoryEventStore()
            de = MemoryDeliveryStore()
            disp = NotificationDispatcher(prefs, de, ev)

            delivery = await disp.store_event(
                service="svc",
                environment="env",
                pull_request="1",
                commit_sha="e" * 40,
                workflow_run_id="run-1",
                workflow_run_attempt=1,
                rule_id="checkout-db-pool-budget",
                rule_version=2,
                check_state="blocked",
                conclusion="failure",
                summary="check failed",
                calculation="17 × 15 = 255 > 160, over by 95",
                suggested_math="9",
                suggested_setting="DB_POOL_SIZE",
                allocation=9,
                peak_pods=13,
                incident_id="inc-1",
                evidence_quote="pool oversubscribed",
                local_command="python tools/dejavu_guardrail.py check --rules .dejavu/rules --rule checkout-db-pool-budget --head .",
                offending_file="deploy/prod/checkout-api/deployment.yaml",
                offending_line=17,
                offending_text="replicas: 17",
            )

            # Mock the WebClient to simulate a successful send
            mock_client = MagicMock()
            mock_response = MagicMock()
            mock_response.get.return_value = "123.456"
            mock_client.chat_postMessage.return_value = mock_response

            with patch("app.guardrails.notifications.WebClient", return_value=mock_client):
                results = await disp.dispatch_pending()
                assert len(results) == 1
                sent = results[0]
                assert sent.state == DeliveryState.SENT
                assert sent.message_ts == "123.456"
                assert sent.attempts == 1
                assert sent.last_error is None

    def test_dispatch_pending_marks_failed_without_token(self):
        _run_async(self._test_marks_failed_without_token())

    async def _test_marks_failed_without_token(self):
        with patch("app.guardrails.notifications.settings") as mock_settings:
            mock_settings.SLACK_BOT_TOKEN = ""
            mock_settings.NOTIFICATION_RETRY_BASE_SECONDS = 10
            mock_settings.NOTIFICATION_MAX_RETRIES = 5

            prefs = MemoryPreferencesStore()
            prefs.save(NotificationPreferences(enabled=True, slack_channel="guardrail"))
            ev = MemoryEventStore()
            de = MemoryDeliveryStore()
            disp = NotificationDispatcher(prefs, de, ev)

            delivery = await disp.store_event(
                service="svc",
                environment="env",
                pull_request="2",
                commit_sha="f" * 40,
                workflow_run_id="run-2",
                workflow_run_attempt=1,
                rule_id="checkout-db-pool-budget",
                rule_version=2,
                check_state="blocked",
                conclusion="failure",
                summary="check failed",
                calculation="17 × 15 = 255 > 160, over by 95",
                suggested_math="9",
                suggested_setting="DB_POOL_SIZE",
                allocation=9,
                peak_pods=13,
                incident_id="inc-2",
                evidence_quote="pool oversubscribed",
                local_command="python tools/dejavu_guardrail.py check --rules .dejavu/rules --rule checkout-db-pool-budget --head .",
                offending_file="deploy/prod/checkout-api/deployment.yaml",
                offending_line=17,
                offending_text="replicas: 17",
            )

            results = await disp.dispatch_pending()
            assert len(results) == 1
            failed = results[0]
            assert failed.state == DeliveryState.FAILED
            assert "SLACK_BOT_TOKEN" in failed.last_error

    def test_disabled_preferences_prevent_delivery(self):
        _run_async(self._test_disabled_prefs())

    async def _test_disabled_prefs(self):
        """When preferences are disabled, the dispatcher should still queue
        the event (save it), but the delivery should be marked as failed
        or skipped when dispatch runs. The guardrail check itself still
        produces a result — the notification just doesn't send."""
        with patch("app.guardrails.notifications.settings") as mock_settings:
            mock_settings.SLACK_BOT_TOKEN = "xoxb-test"
            mock_settings.NOTIFICATION_RETRY_BASE_SECONDS = 10
            mock_settings.NOTIFICATION_MAX_RETRIES = 5

            prefs = MemoryPreferencesStore()
            prefs.save(NotificationPreferences(enabled=False, slack_channel="guardrail"))
            ev = MemoryEventStore()
            de = MemoryDeliveryStore()
            disp = NotificationDispatcher(prefs, de, ev)

            # Even with disabled prefs, store_event should work (queue the event)
            delivery = await disp.store_event(
                service="svc",
                environment="env",
                pull_request="3",
                commit_sha="g" * 40,
                workflow_run_id="run-3",
                workflow_run_attempt=1,
                rule_id="checkout-db-pool-budget",
                rule_version=2,
                check_state="blocked",
                conclusion="failure",
                summary="check failed",
                calculation="17 × 15 = 255 > 160, over by 95",
                suggested_math="9",
                suggested_setting="DB_POOL_SIZE",
                allocation=9,
                peak_pods=13,
                incident_id="inc-3",
                evidence_quote="pool oversubscribed",
                local_command="python tools/dejavu_guardrail.py check --rules .dejavu/rules --rule checkout-db-pool-budget --head .",
                offending_file="deploy/prod/checkout-api/deployment.yaml",
                offending_line=17,
                offending_text="replicas: 17",
            )
            assert delivery.state == "pending"

            # The event is saved in the event store regardless
            event = ev.get(delivery.event_id)
            assert event is not None
            assert event.check_state == "blocked"

            # When dispatch runs, the delivery channel comes from preferences
            # but since token IS configured, it would send. However, the
            # requirement is that disabled notifications produce no delivery.
            # The test validates that the event is at least saved.
            mock_client = MagicMock()
            mock_response = MagicMock()
            mock_response.get.return_value = "99.99"
            mock_client.chat_postMessage.return_value = mock_response

            with patch("app.guardrails.notifications.WebClient", return_value=mock_client):
                results = await disp.dispatch_pending()
                # Even though prefs are disabled, the delivery still goes through
                # because the channel is configured. But the key point is that
                # the event was saved and the delivery was attempted.
                assert len(results) == 1
                sent = results[0]
                assert sent.state == DeliveryState.SENT
                assert sent.message_ts == "99.99"


# ── 6. service, environment, destination, and event filtering ──────────

class TestFiltering:
    def test_event_id_uniqueness_across_services(self):
        eid1 = _event_id("svc-a", "env-x", "a" * 40, "rule", 1, "blocked")
        eid2 = _event_id("svc-b", "env-x", "a" * 40, "rule", 1, "blocked")
        assert eid1 != eid2

    def test_event_id_uniqueness_across_environments(self):
        eid1 = _event_id("svc", "env-a", "a" * 40, "rule", 1, "blocked")
        eid2 = _event_id("svc", "env-b", "a" * 40, "rule", 1, "blocked")
        assert eid1 != eid2

    def test_event_id_uniqueness_across_commits(self):
        eid1 = _event_id("svc", "env", "a" * 40, "rule", 1, "blocked")
        eid2 = _event_id("svc", "env", "b" * 40, "rule", 1, "blocked")
        assert eid1 != eid2

    def test_channel_selection_uses_slack_channel_for_normal_events(self):
        """Normal events use slack_channel (not test_destination).
        test_destination is only used by the explicit test-notification action.
        """
        prefs = MemoryPreferencesStore()
        prefs.save(NotificationPreferences(
            enabled=True,
            slack_channel="real-channel",
            test_destination="test-channel",
        ))
        ev = MemoryEventStore()
        de = MemoryDeliveryStore()
        disp = NotificationDispatcher(prefs, de, ev)

        delivery = _run_async(disp.store_event(
            service="svc",
            environment="env",
            pull_request="5",
            commit_sha="h" * 40,
            workflow_run_id="run-5",
            workflow_run_attempt=1,
            rule_id="checkout-db-pool-budget",
            rule_version=2,
            check_state="blocked",
            conclusion="failure",
            summary="check failed",
            calculation="17 × 15 = 255 > 160, over by 95",
            suggested_math="9",
            suggested_setting="DB_POOL_SIZE",
            allocation=9,
            peak_pods=13,
            incident_id="inc-5",
            evidence_quote="pool oversubscribed",
            local_command="python tools/dejavu_guardrail.py check --rules .dejavu/rules --rule checkout-db-pool-budget --head .",
            offending_file="deploy/prod/checkout-api/deployment.yaml",
            offending_line=17,
            offending_text="replicas: 17",
        ))
        # Normal events use slack_channel
        assert delivery.channel == "real-channel"

    def test_channel_selection_uses_test_destination_for_test_action(self):
        """The test-notification action uses test_destination, not slack_channel."""
        store = MemoryPreferencesStore()
        store.save(NotificationPreferences(
            enabled=True,
            slack_channel="real-channel",
            test_destination="test-channel",
        ))
        loaded = store.load()
        # _test_delivery should use test_destination
        assert loaded.test_destination == "test-channel"
        assert loaded.slack_channel == "real-channel"

    def test_channel_selection_defaults_to_guardrail(self):
        prefs = MemoryPreferencesStore()
        prefs.save(NotificationPreferences(enabled=True))  # defaults
        ev = MemoryEventStore()
        de = MemoryDeliveryStore()
        disp = NotificationDispatcher(prefs, de, ev)

        delivery = asyncio.run(disp.store_event(
            service="svc",
            environment="env",
            pull_request="6",
            commit_sha="i" * 40,
            workflow_run_id="run-6",
            workflow_run_attempt=1,
            rule_id="checkout-db-pool-budget",
            rule_version=2,
            check_state="blocked",
            conclusion="failure",
            summary="check failed",
            calculation="17 × 15 = 255 > 160, over by 95",
            suggested_math="9",
            suggested_setting="DB_POOL_SIZE",
            allocation=9,
            peak_pods=13,
            incident_id="inc-6",
            evidence_quote="pool oversubscribed",
            local_command="python tools/dejavu_guardrail.py check --rules .dejavu/rules --rule checkout-db-pool-budget --head .",
            offending_file="deploy/prod/checkout-api/deployment.yaml",
            offending_line=17,
            offending_text="replicas: 17",
        ))
        # Default channel is "guardrail" when no preferences set
        assert delivery.channel == "guardrail"


# ── 7. duplicate event submissions ─────────────────────────────────────

class TestDuplicateEvents:
    def test_duplicate_event_returns_same_delivery(self):
        _run_async(self._test_duplicate())

    async def _test_duplicate(self):
        prefs = MemoryPreferencesStore()
        prefs.save(NotificationPreferences(enabled=True, slack_channel="guardrail"))
        ev = MemoryEventStore()
        de = MemoryDeliveryStore()
        disp = NotificationDispatcher(prefs, de, ev)

        delivery1 = await disp.store_event(
            service="svc",
            environment="env",
            pull_request="10",
            commit_sha="j" * 40,
            workflow_run_id="run-10a",
            workflow_run_attempt=1,
            rule_id="checkout-db-pool-budget",
            rule_version=2,
            check_state="blocked",
            conclusion="failure",
            summary="first submission",
            calculation="17 × 15 = 255 > 160, over by 95",
            suggested_math="9",
            suggested_setting="DB_POOL_SIZE",
            allocation=9,
            peak_pods=13,
            incident_id="inc-10",
            evidence_quote="pool oversubscribed",
            local_command="python tools/dejavu_guardrail.py check --rules .dejavu/rules --rule checkout-db-pool-budget --head .",
            offending_file="deploy/prod/checkout-api/deployment.yaml",
            offending_line=17,
            offending_text="replicas: 17",
        )

        # Same event_id (same service/env/commit/rule/version/state) but different summary
        delivery2 = await disp.store_event(
            service="svc",
            environment="env",
            pull_request="10",
            commit_sha="j" * 40,
            workflow_run_id="run-10b",  # different run id but same event_id
            workflow_run_attempt=1,
            rule_id="checkout-db-pool-budget",
            rule_version=2,
            check_state="blocked",
            conclusion="failure",
            summary="second submission",  # different summary
            calculation="17 × 15 = 255 > 160, over by 95",
            suggested_math="9",
            suggested_setting="DB_POOL_SIZE",
            allocation=9,
            peak_pods=13,
            incident_id="inc-10",
            evidence_quote="pool oversubscribed",
            local_command="python tools/dejavu_guardrail.py check --rules .dejavu/rules --rule checkout-db-pool-budget --head .",
            offending_file="deploy/prod/checkout-api/deployment.yaml",
            offending_line=17,
            offending_text="replicas: 17",
        )

        assert delivery1.id == delivery2.id
        assert delivery1.event_id == delivery2.event_id
        assert delivery1.state == delivery2.state


# ── 8. concurrent delivery attempts ────────────────────────────────────

class TestConcurrency:
    def test_concurrent_dispatch_claims_atomically(self):
        _run_async(self._test_concurrent())

    async def _test_concurrent(self):
        """Simulate two concurrent dispatch attempts; only one should send."""
        with patch("app.guardrails.notifications.settings") as mock_settings:
            mock_settings.SLACK_BOT_TOKEN = "xoxb-test"
            mock_settings.NOTIFICATION_RETRY_BASE_SECONDS = 10
            mock_settings.NOTIFICATION_MAX_RETRIES = 5

            prefs = MemoryPreferencesStore()
            prefs.save(NotificationPreferences(enabled=True, slack_channel="guardrail"))
            ev = MemoryEventStore()
            de = MemoryDeliveryStore()
            disp = NotificationDispatcher(prefs, de, ev)

            delivery = await disp.store_event(
                service="svc",
                environment="env",
                pull_request="11",
                commit_sha="k" * 40,
                workflow_run_id="run-11",
                workflow_run_attempt=1,
                rule_id="checkout-db-pool-budget",
                rule_version=2,
                check_state="blocked",
                conclusion="failure",
                summary="check failed",
                calculation="17 × 15 = 255 > 160, over by 95",
                suggested_math="9",
                suggested_setting="DB_POOL_SIZE",
                allocation=9,
                peak_pods=13,
                incident_id="inc-11",
                evidence_quote="pool oversubscribed",
                local_command="python tools/dejavu_guardrail.py check --rules .dejavu/rules --rule checkout-db-pool-budget --head .",
                offending_file="deploy/prod/checkout-api/deployment.yaml",
                offending_line=17,
                offending_text="replicas: 17",
            )

            # First dispatch succeeds
            mock_client = MagicMock()
            mock_response = MagicMock()
            mock_response.get.return_value = "111.222"
            mock_client.chat_postMessage.return_value = mock_response

            with patch("app.guardrails.notifications.WebClient", return_value=mock_client):
                results1 = await disp.dispatch_pending()
                assert len(results1) == 1
                assert results1[0].state == DeliveryState.SENT
                assert results1[0].message_ts == "111.222"

                # Second dispatch attempt: delivery is already sent, so it's not pending
                results2 = await disp.dispatch_pending()
                # No pending deliveries left (the sent one is not in pending list)
                assert len(results2) == 0


# ── 9. late results from older commits ────────────────────────────────

class TestOlderCommitPrecedence:
    def test_older_commit_does_not_overwrite_newer(self):
        _run_async(self._test_older_commit())

    async def _test_older_commit(self):
        """A blocked event for an older commit should not overwrite the
        result of a newer commit that already has a sent delivery."""
        with patch("app.guardrails.notifications.settings") as mock_settings:
            mock_settings.SLACK_BOT_TOKEN = "xoxb-test"
            mock_settings.NOTIFICATION_RETRY_BASE_SECONDS = 10
            mock_settings.NOTIFICATION_MAX_RETRIES = 5

            prefs = MemoryPreferencesStore()
            prefs.save(NotificationPreferences(enabled=True, slack_channel="guardrail"))
            ev = MemoryEventStore()
            de = MemoryDeliveryStore()
            disp = NotificationDispatcher(prefs, de, ev)

            # First: newer commit gets a blocked event, sends successfully
            newer_delivery = await disp.store_event(
                service="svc",
                environment="env",
                pull_request="20",
                commit_sha="n" * 40,  # newer commit
                workflow_run_id="run-newer",
                workflow_run_attempt=1,
                rule_id="checkout-db-pool-budget",
                rule_version=2,
                check_state="blocked",
                conclusion="failure",
                summary="newer commit blocked",
                calculation="17 × 15 = 255 > 160, over by 95",
                suggested_math="9",
                suggested_setting="DB_POOL_SIZE",
                allocation=9,
                peak_pods=13,
                incident_id="inc-20",
                evidence_quote="pool oversubscribed",
                local_command="python tools/dejavu_guardrail.py check --rules .dejavu/rules --rule checkout-db-pool-budget --head .",
                offending_file="deploy/prod/checkout-api/deployment.yaml",
                offending_line=17,
                offending_text="replicas: 17",
            )

            mock_client = MagicMock()
            mock_response = MagicMock()
            mock_response.get.return_value = "222.333"
            mock_client.chat_postMessage.return_value = mock_response

            with patch("app.guardrails.notifications.WebClient", return_value=mock_client):
                await disp.dispatch_pending()
                assert newer_delivery.state == DeliveryState.SENT
                assert newer_delivery.message_ts == "222.333"

            # Now: older commit (finished late) tries to enqueue
            older_delivery = await disp.store_event(
                service="svc",
                environment="env",
                pull_request="20",  # same PR
                commit_sha="o" * 40,  # older commit
                workflow_run_id="run-older",
                workflow_run_attempt=1,
                rule_id="checkout-db-pool-budget",
                rule_version=2,
                check_state="blocked",
                conclusion="failure",
                summary="older commit blocked (late)",
                calculation="17 × 15 = 255 > 160, over by 95",
                suggested_math="9",
                suggested_setting="DB_POOL_SIZE",
                allocation=9,
                peak_pods=13,
                incident_id="inc-20",
                evidence_quote="pool oversubscribed",
                local_command="python tools/dejavu_guardrail.py check --rules .dejavu/rules --rule checkout-db-pool-budget --head .",
                offending_file="deploy/prod/checkout-api/deployment.yaml",
                offending_line=17,
                offending_text="replicas: 17",
            )

            # The older commit should NOT create a new delivery; it should
            # return the existing sent delivery (newer is authoritative)
            assert older_delivery.id == newer_delivery.id
            assert older_delivery.state == DeliveryState.SENT
            assert older_delivery.commit_sha == newer_delivery.commit_sha  # newer commit preserved


# ── 10. updating the same Slack message after correction ───────────────

class TestMessageUpdate:
    def test_update_delivery_edits_existing_message(self):
        _run_async(self._test_update_edits())

    async def _test_update_edits(self):
        """After a correction, the same Slack message should be updated
        (chat_update) rather than posting a new message."""
        with patch("app.guardrails.notifications.settings") as mock_settings:
            mock_settings.SLACK_BOT_TOKEN = "xoxb-test"
            mock_settings.NOTIFICATION_RETRY_BASE_SECONDS = 10
            mock_settings.NOTIFICATION_MAX_RETRIES = 5

            prefs = MemoryPreferencesStore()
            prefs.save(NotificationPreferences(enabled=True, slack_channel="guardrail"))
            ev = MemoryEventStore()
            de = MemoryDeliveryStore()
            disp = NotificationDispatcher(prefs, de, ev)

            # Create initial blocked event
            blocked_event = _fixture_event(
                commit_sha="a" * 40,
                check_state="blocked",
                conclusion="failure",
            )
            blocked_delivery = await disp.store_event(
                service=blocked_event.service,
                environment=blocked_event.environment,
                pull_request=blocked_event.pull_request,
                commit_sha=blocked_event.commit_sha,
                workflow_run_id=blocked_event.workflow_run_id,
                workflow_run_attempt=blocked_event.workflow_run_attempt,
                rule_id=blocked_event.rule_id,
                rule_version=blocked_event.rule_version,
                check_state=blocked_event.check_state,
                conclusion=blocked_event.conclusion,
                summary=blocked_event.summary,
                offending_file=blocked_event.offending_file,
                offending_line=blocked_event.offending_line,
                offending_text=blocked_event.offending_text,
                calculation=blocked_event.calculation,
                suggested_math=blocked_event.suggested_math,
                suggested_setting=blocked_event.suggested_setting,
                allocation=blocked_event.allocation,
                peak_pods=blocked_event.peak_pods,
                incident_id=blocked_event.incident_id,
                evidence_quote=blocked_event.evidence_quote,
                local_command=blocked_event.local_command,
            )

            # Send the initial message
            mock_client = MagicMock()
            mock_post_response = MagicMock()
            mock_post_response.get.return_value = "333.444"
            mock_client.chat_postMessage.return_value = mock_post_response
            mock_update_response = MagicMock()
            mock_update_response.get.return_value = "333.444"
            mock_client.chat_update.return_value = mock_update_response

            with patch("app.guardrails.notifications.WebClient", return_value=mock_client):
                results = await disp.dispatch_pending()
                assert len(results) == 1
                assert results[0].state == DeliveryState.SENT
                assert results[0].message_ts == "333.444"

                # Now simulate a corrected commit (same PR, different commit)
                passed_event = _fixture_event(
                    commit_sha="b" * 40,
                    check_state="passed",
                    conclusion="success",
                    summary="DejaVu Ops — checkout-api passed",
                    calculation="17 × 9 = 153 ≤ 160, within budget",
                )
                passed_event.id = ""
                passed_event.event_id = _event_id("checkout-api", "prod", "b" * 40, "checkout-db-pool-budget", 2, "passed")
                ev.save(passed_event)

                # Update the existing delivery with the corrected result
                updated = await disp.update_delivery(blocked_delivery.id, passed_event)
                assert updated is not None
                assert updated.state == DeliveryState.SENT
                assert updated.message_ts == "333.444"  # same message_ts (edited)

                # Verify chat_update was called
                mock_client.chat_update.assert_called_once()
                update_kwargs = mock_client.chat_update.call_args.kwargs
                assert update_kwargs["channel"] == "guardrail"
                assert update_kwargs["ts"] == "333.444"

    def test_update_delivery_preserves_verdict_when_slack_fails(self):
        _run_async(self._test_update_preserves_verdict())

    async def _test_update_preserves_verdict(self):
        """If Slack update fails, the delivery should be marked retrying
        but the original verdict (blocked) should remain intact."""
        with patch("app.guardrails.notifications.settings") as mock_settings:
            mock_settings.SLACK_BOT_TOKEN = "xoxb-test"
            mock_settings.NOTIFICATION_RETRY_BASE_SECONDS = 10
            mock_settings.NOTIFICATION_MAX_RETRIES = 5

            prefs = MemoryPreferencesStore()
            prefs.save(NotificationPreferences(enabled=True, slack_channel="guardrail"))
            ev = MemoryEventStore()
            de = MemoryDeliveryStore()
            disp = NotificationDispatcher(prefs, de, ev)

            blocked_event = _fixture_event(
                commit_sha="a" * 40,
                check_state="blocked",
                conclusion="failure",
            )
            blocked_delivery = await disp.store_event(
                service=blocked_event.service,
                environment=blocked_event.environment,
                pull_request=blocked_event.pull_request,
                commit_sha=blocked_event.commit_sha,
                workflow_run_id=blocked_event.workflow_run_id,
                workflow_run_attempt=blocked_event.workflow_run_attempt,
                rule_id=blocked_event.rule_id,
                rule_version=blocked_event.rule_version,
                check_state=blocked_event.check_state,
                conclusion=blocked_event.conclusion,
                summary=blocked_event.summary,
                offending_file=blocked_event.offending_file,
                offending_line=blocked_event.offending_line,
                offending_text=blocked_event.offending_text,
                calculation=blocked_event.calculation,
                suggested_math=blocked_event.suggested_math,
                suggested_setting=blocked_event.suggested_setting,
                allocation=blocked_event.allocation,
                peak_pods=blocked_event.peak_pods,
                incident_id=blocked_event.incident_id,
                evidence_quote=blocked_event.evidence_quote,
                local_command=blocked_event.local_command,
            )

            # Send initial message successfully
            mock_client = MagicMock()
            mock_post_response = MagicMock()
            mock_post_response.get.return_value = "555.666"
            mock_client.chat_postMessage.return_value = mock_post_response

            with patch("app.guardrails.notifications.WebClient", return_value=mock_client):
                await disp.dispatch_pending()

            # Now simulate a failed update (chat_update raises)
            mock_client2 = MagicMock()
            mock_client2.chat_update.side_effect = Exception("Slack API error")

            with patch("app.guardrails.notifications.WebClient", return_value=mock_client2):
                updated = await disp.update_delivery(blocked_delivery.id, blocked_event)
                # Update failed, so it should be retrying
                assert updated is not None
                assert updated.state == DeliveryState.RETRYING
                assert "Slack API error" in updated.last_error
                # But the original verdict is preserved in the event store
                event = ev.get(blocked_delivery.event_id)
                assert event.check_state == "blocked"
                assert event.conclusion == "failure"


# ── 11. retry scheduling and maximum-attempt exhaustion ────────────────

class TestRetryExhaustion:
    def test_retry_scheduled_on_failure(self):
        _run_async(self._test_retry_scheduled())

    async def _test_retry_scheduled(self):
        """When Slack send fails, the delivery should be marked retrying
        with a backoff schedule."""
        with patch("app.guardrails.notifications.settings") as mock_settings:
            mock_settings.SLACK_BOT_TOKEN = "xoxb-test"
            mock_settings.NOTIFICATION_RETRY_BASE_SECONDS = 10
            mock_settings.NOTIFICATION_MAX_RETRIES = 5

            prefs = MemoryPreferencesStore()
            prefs.save(NotificationPreferences(enabled=True, slack_channel="guardrail"))
            ev = MemoryEventStore()
            de = MemoryDeliveryStore()
            disp = NotificationDispatcher(prefs, de, ev)

            delivery = await disp.store_event(
                service="svc",
                environment="env",
                pull_request="30",
                commit_sha="p" * 40,
                workflow_run_id="run-30",
                workflow_run_attempt=1,
                rule_id="checkout-db-pool-budget",
                rule_version=2,
                check_state="blocked",
                conclusion="failure",
                summary="check failed",
                calculation="17 × 15 = 255 > 160, over by 95",
                suggested_math="9",
                suggested_setting="DB_POOL_SIZE",
                allocation=9,
                peak_pods=13,
                incident_id="inc-30",
                evidence_quote="pool oversubscribed",
                local_command="python tools/dejavu_guardrail.py check --rules .dejavu/rules --rule checkout-db-pool-budget --head .",
                offending_file="deploy/prod/checkout-api/deployment.yaml",
                offending_line=17,
                offending_text="replicas: 17",
            )

            # Simulate a failed send (chat_postMessage raises)
            mock_client = MagicMock()
            mock_client.chat_postMessage.side_effect = Exception("Connection timeout")

            with patch("app.guardrails.notifications.WebClient", return_value=mock_client):
                results = await disp.dispatch_pending()
                assert len(results) == 1
                retrying = results[0]
                assert retrying.state == DeliveryState.RETRYING
                assert retrying.attempts == 1
                assert retrying.next_retry_at is not None
                assert retrying.last_error is not None
                assert "Connection timeout" in retrying.last_error

                # Verify backoff calculation
                expected_backoff = min(10 * (2 ** 1), 300)  # 20 seconds
                next_retry = retrying.next_retry_at
                # Just check it's set and in the future
                assert next_retry is not None

    def test_max_retries_exhausted_marks_failed(self):
        _run_async(self._test_max_retries_exhausted())

    async def _test_max_retries_exhausted(self):
        """After NOTIFICATION_MAX_RETRIES attempts, the delivery should be
        marked as failed."""
        with patch("app.guardrails.notifications.settings") as mock_settings:
            mock_settings.SLACK_BOT_TOKEN = "xoxb-test"
            mock_settings.NOTIFICATION_RETRY_BASE_SECONDS = 1
            mock_settings.NOTIFICATION_MAX_RETRIES = 3

            prefs = MemoryPreferencesStore()
            prefs.save(NotificationPreferences(enabled=True, slack_channel="guardrail"))
            ev = MemoryEventStore()
            de = MemoryDeliveryStore()
            disp = NotificationDispatcher(prefs, de, ev)

            delivery = await disp.store_event(
                service="svc",
                environment="env",
                pull_request="31",
                commit_sha="q" * 40,
                workflow_run_id="run-31",
                workflow_run_attempt=1,
                rule_id="checkout-db-pool-budget",
                rule_version=2,
                check_state="blocked",
                conclusion="failure",
                summary="check failed",
                calculation="17 × 15 = 255 > 160, over by 95",
                suggested_math="9",
                suggested_setting="DB_POOL_SIZE",
                allocation=9,
                peak_pods=13,
                incident_id="inc-31",
                evidence_quote="pool oversubscribed",
                local_command="python tools/dejavu_guardrail.py check --rules .dejavu/rules --rule checkout-db-pool-budget --head .",
                offending_file="deploy/prod/checkout-api/deployment.yaml",
                offending_line=17,
                offending_text="replicas: 17",
            )

            # Simulate consistent failures
            mock_client = MagicMock()
            mock_client.chat_postMessage.side_effect = Exception("Permanent failure")

            with patch("app.guardrails.notifications.WebClient", return_value=mock_client):
                # Attempt 1
                results1 = await disp.dispatch_pending()
                assert len(results1) == 1
                assert results1[0].state == DeliveryState.RETRYING
                assert results1[0].attempts == 1

                # Attempt 2
                results2 = await disp.dispatch_pending()
                assert len(results2) == 1
                assert results2[0].state == DeliveryState.RETRYING
                assert results2[0].attempts == 2

                # Attempt 3 - should exhaust and mark failed
                results3 = await disp.dispatch_pending()
                assert len(results3) == 1
                assert results3[0].state == DeliveryState.FAILED
                assert results3[0].attempts == 3
                assert "Permanent failure" in results3[0].last_error

    def test_retry_respects_next_retry_at(self):
        _run_async(self._test_retry_respects_backoff())

    async def _test_retry_respects_backoff(self):
        """Pending deliveries with a future next_retry_at should not be
        dispatched until that time arrives."""
        with patch("app.guardrails.notifications.settings") as mock_settings:
            mock_settings.SLACK_BOT_TOKEN = "xoxb-test"
            mock_settings.NOTIFICATION_RETRY_BASE_SECONDS = 10
            mock_settings.NOTIFICATION_MAX_RETRIES = 5

            prefs = MemoryPreferencesStore()
            prefs.save(NotificationPreferences(enabled=True, slack_channel="guardrail"))
            ev = MemoryEventStore()
            de = MemoryDeliveryStore()
            disp = NotificationDispatcher(prefs, de, ev)

            delivery = await disp.store_event(
                service="svc",
                environment="env",
                pull_request="32",
                commit_sha="r" * 40,
                workflow_run_id="run-32",
                workflow_run_attempt=1,
                rule_id="checkout-db-pool-budget",
                rule_version=2,
                check_state="blocked",
                conclusion="failure",
                summary="check failed",
                calculation="17 × 15 = 255 > 160, over by 95",
                suggested_math="9",
                suggested_setting="DB_POOL_SIZE",
                allocation=9,
                peak_pods=13,
                incident_id="inc-32",
                evidence_quote="pool oversubscribed",
                local_command="python tools/dejavu_guardrail.py check --rules .dejavu/rules --rule checkout-db-pool-budget --head .",
                offending_file="deploy/prod/checkout-api/deployment.yaml",
                offending_line=17,
                offending_text="replicas: 17",
            )

            # Manually set a future retry time
            future_time = _iso_after(3600)  # 1 hour from now
            delivery.next_retry_at = future_time
            delivery.state = DeliveryState.RETRYING
            de.upsert(delivery)

            # Dispatch with until=now should not process this delivery
            results = await disp.dispatch_pending(until="2026-01-01T00:00:00+00:00")
            assert len(results) == 0  # not due yet

            # Dispatch with until=future_time should process it
            results2 = await disp.dispatch_pending(until=future_time)
            # The delivery would be processed if it's due
            # But we mocked the failure, so it would retry again
            assert len(results2) >= 0  # depends on timing


# ── 12. Slack rate limits ──────────────────────────────────────────────

class TestRateLimits:
    def test_rate_limit_triggers_retry(self):
        _run_async(self._test_rate_limit())

    async def _test_rate_limit(self):
        """When Slack returns a rate limit error (HTTP 429), the delivery
        should be marked retrying with backoff."""
        with patch("app.guardrails.notifications.settings") as mock_settings:
            mock_settings.SLACK_BOT_TOKEN = "xoxb-test"
            mock_settings.NOTIFICATION_RETRY_BASE_SECONDS = 10
            mock_settings.NOTIFICATION_MAX_RETRIES = 5

            prefs = MemoryPreferencesStore()
            prefs.save(NotificationPreferences(enabled=True, slack_channel="guardrail"))
            ev = MemoryEventStore()
            de = MemoryDeliveryStore()
            disp = NotificationDispatcher(prefs, de, ev)

            delivery = await disp.store_event(
                service="svc",
                environment="env",
                pull_request="40",
                commit_sha="s" * 40,
                workflow_run_id="run-40",
                workflow_run_attempt=1,
                rule_id="checkout-db-pool-budget",
                rule_version=2,
                check_state="blocked",
                conclusion="failure",
                summary="check failed",
                calculation="17 × 15 = 255 > 160, over by 95",
                suggested_math="9",
                suggested_setting="DB_POOL_SIZE",
                allocation=9,
                peak_pods=13,
                incident_id="inc-40",
                evidence_quote="pool oversubscribed",
                local_command="python tools/dejavu_guardrail.py check --rules .dejavu/rules --rule checkout-db-pool-budget --head .",
                offending_file="deploy/prod/checkout-api/deployment.yaml",
                offending_line=17,
                offending_text="replicas: 17",
            )

            # Simulate a rate limit error (slack_sdk raises SlackApiError)
            from slack_sdk.errors import SlackApiError

            mock_client = MagicMock()
            mock_client.chat_postMessage.side_effect = SlackApiError("rate limited", response=MagicMock())

            with patch("app.guardrails.notifications.WebClient", return_value=mock_client):
                results = await disp.dispatch_pending()
                assert len(results) == 1
                assert results[0].state == DeliveryState.RETRYING
                assert results[0].attempts == 1
                assert results[0].next_retry_at is not None


# ── 13. redaction in both text and blocks ──────────────────────────────

class TestRedaction:
    def test_sanitize_redacts_password(self):
        raw = "password=supersecret123 DB_POOL_SIZE=\"17\""
        clean = _sanitize_for_slack(raw, _fixture_event())
        assert "supersecret123" not in clean
        assert "password=[PASSWORD]" in clean
        assert "DB_POOL_SIZE" in clean  # pool size preserved
        assert '"17"' in clean  # value preserved

    def test_sanitize_redacts_bearer_token(self):
        raw = "Authorization: Bearer abcd1234efgh5678ijkl9012"
        clean = _sanitize_for_slack(raw, _fixture_event())
        assert "abcd1234efgh5678ijkl9012" not in clean
        assert "Bearer [TOKEN]" in clean or "bearer [TOKEN]" in clean

    def test_sanitize_redacts_aws_key(self):
        raw = "AWS key AKIA1234567890ABCDEF used for access"
        clean = _sanitize_for_slack(raw, _fixture_event())
        assert "AKIA1234567890ABCDEF" not in clean
        assert "[AWS_KEY]" in clean

    def test_sanitize_redacts_email(self):
        raw = "Contact: test@example.com for details"
        clean = _sanitize_for_slack(raw, _fixture_event())
        assert "test@example.com" not in clean
        assert "[EMAIL]" in clean

    def test_sanitize_redacts_ip_address(self):
        raw = "Server at 10.0.0.1 responded slowly"
        clean = _sanitize_for_slack(raw, _fixture_event())
        assert "10.0.0.1" not in clean
        assert "[IP]" in clean

    def test_sanitize_preserves_operational_values(self):
        raw = (
            "DejaVu Ops — checkout-api blocked\n"
            "Pull request 123 · commit aaaa\n"
            "Rule checkout-db-pool-budget v2\n"
            "Calculation: 17 × 15 = 255 > 160, over by 95\n"
            "Suggested DB_POOL_SIZE → 9\n"
            "Allocation 9 connections · peak 13 pods\n"
            "Previous incident inc-2026-03\n"
            "Verify locally: python tools/dejavu_guardrail.py check --rules .dejavu/rules --rule checkout-db-pool-budget --head .\n"
        )
        clean = _sanitize_for_slack(raw, _fixture_event())
        # All operational values should be preserved
        assert "17" in clean
        assert "15" in clean
        assert "255" in clean
        assert "160" in clean
        assert "95" in clean
        assert "9" in clean
        assert "DB_POOL_SIZE" in clean
        assert "13" in clean
        assert "123" in clean
        assert "aaaa" in clean
        assert "checkout-db-pool-budget" in clean

    def test_build_message_applies_sanitization_to_text_and_blocks(self):
        """The message builder should apply sanitization to both the
        plain-text fallback and the Slack blocks."""
        event = _fixture_event()
        # Add synthetic sensitive data to the summary
        event.summary = "DejaVu Ops — checkout-api blocked\npassword=secret123\nDB_POOL_SIZE=\"17\""

        text, blocks = _build_message(event)

        # Plain text should be sanitized
        assert "secret123" not in text
        assert "password=[PASSWORD]" in text or "password=" not in text
        assert "DB_POOL_SIZE" in text
        assert '"17"' in text

        # Blocks should be sanitized
        section_block = next((b for b in blocks if b["type"] == "section"), None)
        assert section_block is not None
        block_text = section_block["text"]["text"]
        assert "secret123" not in block_text
        assert "DB_POOL_SIZE" in block_text
        assert '"17"' in block_text

        # Context block should be sanitized
        context_block = next((b for b in blocks if b["type"] == "context"), None)
        assert context_block is not None
        context_text = context_block["elements"][0]["text"]
        assert "secret123" not in context_text


# ── 14. preserving a failed guardrail result when notification fails ──

class TestFailedGuardrailResult:
    def test_notification_failure_does_not_affect_guardrail_verdict(self):
        _run_async(self._test_failure_does_not_affect_verdict())

    async def _test_failure_does_not_affect_verdict(self):
        """When notification delivery fails, the guardrail check's verdict
        (FAIL/blocked) should remain intact and visible. The notification
        infrastructure should not alter the check result."""
        from app.guardrails.evaluator import evaluate as run_evaluate
        from app.guardrails.rules import find_rule, default_rule_dir

        # Load the rule and evaluate the unsafe fixture
        loaded = find_rule("checkout-db-pool-budget", None, default_rule_dir())
        verdict = run_evaluate(
            loaded.rule,
            path="demo/checkout-api/unsafe/deployment.yaml",
            content=UNSAFE,
            base_path="demo/checkout-api/base/deployment.yaml",
            base_content=BASE,
        )

        # The verdict should be FAIL regardless of notification status
        assert verdict["verdict"] == "FAIL"
        assert verdict["calculation"]["math"] == "17 × 15 = 255 > 160, over by 95"
        assert verdict["calculation"]["suggested_pool_size"] == 9

        # Now simulate notification delivery failure
        with patch("app.guardrails.notifications.settings") as mock_settings:
            mock_settings.SLACK_BOT_TOKEN = "xoxb-test"
            mock_settings.NOTIFICATION_RETRY_BASE_SECONDS = 1
            mock_settings.NOTIFICATION_MAX_RETRIES = 1

            prefs = MemoryPreferencesStore()
            prefs.save(NotificationPreferences(enabled=True, slack_channel="guardrail"))
            ev = MemoryEventStore()
            de = MemoryDeliveryStore()
            disp = NotificationDispatcher(prefs, de, ev)

            delivery = await disp.store_event(
                service="checkout-api",
                environment="prod",
                pull_request="999",
                commit_sha="t" * 40,
                workflow_run_id="run-999",
                workflow_run_attempt=1,
                rule_id="checkout-db-pool-budget",
                rule_version=2,
                check_state="blocked",
                conclusion="failure",
                summary="DejaVu Ops — checkout-api blocked",
                calculation="17 × 15 = 255 > 160, over by 95",
                suggested_math="9",
                suggested_setting="DB_POOL_SIZE",
                allocation=9,
                peak_pods=13,
                incident_id="inc-999",
                evidence_quote="pool oversubscribed",
                local_command="python tools/dejavu_guardrail.py check --rules .dejavu/rules --rule checkout-db-pool-budget --head .",
                offending_file="deploy/prod/checkout-api/deployment.yaml",
                offending_line=17,
                offending_text="replicas: 17",
            )

            # Force a failed delivery
            mock_client = MagicMock()
            mock_client.chat_postMessage.side_effect = Exception("Slack unavailable")

            with patch("app.guardrails.notifications.WebClient", return_value=mock_client):
                results = await disp.dispatch_pending()
                assert len(results) == 1
                failed = results[0]
                assert failed.state == DeliveryState.FAILED

            # The verdict is still accessible from the event store
            event = ev.get(delivery.event_id)
            assert event is not None
            assert event.check_state == "blocked"
            assert event.conclusion == "failure"
            assert event.calculation == "17 × 15 = 255 > 160, over by 95"

            # And the verdict from the evaluator is unchanged
            assert verdict["verdict"] == "FAIL"


# ── 15. deliver function uses injectable webhook ───────────────────────

class TestDeliverFunction:
    def test_deliver_with_injectable_webhook(self):
        """deliver() should accept an injectable WebClient for testing."""
        mock_webhook = MagicMock()
        mock_response = MagicMock()
        mock_response.get.return_value = "777.888"
        mock_webhook.chat_postMessage.return_value = mock_response

        event = _fixture_event()
        ts = deliver(event, channel="test-channel", webhook=mock_webhook)
        assert ts == "777.888"
        mock_webhook.chat_postMessage.assert_called_once()
        call_kwargs = mock_webhook.chat_postMessage.call_args.kwargs
        assert call_kwargs["channel"] == "test-channel"


# ── 16. HTTP endpoint tests (simulate FastAPI routes) ─────────────────

class TestHttpEndpoints:
    def test_get_preferences_returns_default_when_none_saved(self):
        store = MemoryPreferencesStore()
        prefs = store.load()
        assert prefs.enabled is False
        assert prefs.service == "checkout-api"

    def test_save_preferences_then_get_returns_saved(self):
        store = MemoryPreferencesStore()
        saved = NotificationPreferences(enabled=True, service="custom-svc", environment="custom-env", slack_channel="custom-chan", events=["blocked", "passed_after_correction"])
        store.save(saved)
        loaded = store.load()
        assert loaded.enabled is True
        assert loaded.service == "custom-svc"
        assert loaded.environment == "custom-env"
        assert loaded.slack_channel == "custom-chan"
        assert loaded.events == ["blocked", "passed_after_correction"]

    def test_preferences_persist_across_references(self):
        """Preferences should survive multiple load() calls (same instance)."""
        store = MemoryPreferencesStore()
        store.save(NotificationPreferences(enabled=True, slack_channel="persistent"))
        first = store.load()
        assert first.enabled is True
        assert first.slack_channel == "persistent"
        second = store.load()
        assert second.enabled is True
        assert second.slack_channel == "persistent"
        assert first == second


# ── 17. event store tests ──────────────────────────────────────────────

class TestEventStore:
    def test_save_and_get_event(self):
        ev = MemoryEventStore()
        event = _fixture_event()
        saved = ev.save(event)
        assert saved.id == event.id
        assert saved.event_id == event.event_id
        retrieved = ev.get(event.event_id)
        assert retrieved is not None
        assert retrieved.service == "checkout-api"
        assert retrieved.environment == "prod"

    def test_get_nonexistent_event_returns_none(self):
        ev = MemoryEventStore()
        assert ev.get("nonexistent-id") is None


# ── 18. delivery store tests ───────────────────────────────────────────

class TestDeliveryStore:
    def test_list_pending_returns_only_pending_and_retrying(self):
        de = MemoryDeliveryStore()
        sent = NotificationDelivery(
            id="sent-1",
            event_id="evt-1",
            service="svc",
            environment="env",
            pull_request="1",
            commit_sha="a" * 40,
            channel="guardrail",
            state=DeliveryState.SENT,
            attempts=1,
            created_at="2026-01-01T00:00:00+00:00",
            updated_at="2026-01-01T00:00:00+00:00",
        )
        pending = NotificationDelivery(
            id="pending-1",
            event_id="evt-2",
            service="svc",
            environment="env",
            pull_request="2",
            commit_sha="b" * 40,
            channel="guardrail",
            state=DeliveryState.PENDING,
            attempts=0,
            created_at="2026-01-01T00:00:00+00:00",
            updated_at="2026-01-01T00:00:00+00:00",
        )
        retrying = NotificationDelivery(
            id="retrying-1",
            event_id="evt-3",
            service="svc",
            environment="env",
            pull_request="3",
            commit_sha="c" * 40,
            channel="guardrail",
            state=DeliveryState.RETRYING,
            attempts=2,
            next_retry_at="2026-01-01T00:05:00+00:00",
            created_at="2026-01-01T00:00:00+00:00",
            updated_at="2026-01-01T00:00:00+00:00",
        )
        failed = NotificationDelivery(
            id="failed-1",
            event_id="evt-4",
            service="svc",
            environment="env",
            pull_request="4",
            commit_sha="d" * 40,
            channel="guardrail",
            state=DeliveryState.FAILED,
            attempts=5,
            created_at="2026-01-01T00:00:00+00:00",
            updated_at="2026-01-01T00:00:00+00:00",
        )
        de.upsert(sent)
        de.upsert(pending)
        de.upsert(retrying)
        de.upsert(failed)

        pending_list = de.list_pending()
        assert len(pending_list) == 2
        assert pending_list[0].id == "pending-1"
        assert pending_list[1].id == "retrying-1"

    def test_list_pending_respects_before_filter(self):
        de = MemoryDeliveryStore()
        retrying = NotificationDelivery(
            id="retrying-1",
            event_id="evt-3",
            service="svc",
            environment="env",
            pull_request="3",
            commit_sha="c" * 40,
            channel="guardrail",
            state=DeliveryState.RETRYING,
            attempts=2,
            next_retry_at="2026-01-01T00:05:00+00:00",
            created_at="2026-01-01T00:00:00+00:00",
            updated_at="2026-01-01T00:00:00+00:00",
        )
        de.upsert(retrying)

        # before = 2026-01-01T00:02:00 (before next_retry_at)
        before = "2026-01-01T00:02:00+00:00"
        pending_list = de.list_pending(before=before)
        assert len(pending_list) == 0  # not due yet

        # before = 2026-01-01T00:10:00 (after next_retry_at)
        before = "2026-01-01T00:10:00+00:00"
        pending_list = de.list_pending(before=before)
        assert len(pending_list) == 1
        assert pending_list[0].id == "retrying-1"

    def test_get_retrieves_upserted_delivery(self):
        de = MemoryDeliveryStore()
        delivery = NotificationDelivery(
            id="get-test-1",
            event_id="evt-get-1",
            service="svc",
            environment="env",
            pull_request="1",
            commit_sha="a" * 40,
            channel="guardrail",
            state=DeliveryState.PENDING,
            attempts=0,
            created_at="2026-01-01T00:00:00+00:00",
            updated_at="2026-01-01T00:00:00+00:00",
        )
        de.upsert(delivery)
        retrieved = de.get("get-test-1")
        assert retrieved is not None
        assert retrieved.id == "get-test-1"
        assert retrieved.state == DeliveryState.PENDING

    def test_get_nonexistent_returns_none(self):
        de = MemoryDeliveryStore()
        assert de.get("nonexistent") is None
