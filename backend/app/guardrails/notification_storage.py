# backend/app/guardrails/notification_storage.py

"""Durable Supabase-backed storage for notification preferences, events, and deliveries.

Provides SupabaseNotificationPreferencesStore, SupabaseNotificationEventStore,
and SupabaseNotificationDeliveryStore. Falls back to in-memory stores when
Supabase is not configured.
"""

from __future__ import annotations

import datetime as dt
import logging
from datetime import timezone
from typing import Any, Dict, List, Optional

from pydantic import BaseModel

from app.config import settings
from app.guardrails.notifications import (
    CheckEvent,
    DeliveryState,
    MemoryDeliveryStore,
    MemoryEventStore,
    MemoryPreferencesStore,
    NotificationDelivery,
    NotificationPreferences,
)

logger = logging.getLogger(__name__)


# ── Supabase table helpers ─────────────────────────────────────────────────


def _now_iso() -> str:
    return dt.datetime.now(timezone.utc).isoformat()


def _ensure_tables() -> None:
    """Create notification tables if they do not exist.

    This is called once at app startup. It is safe to call repeatedly.
    """
    if not settings.SUPABASE_URL or not settings.SUPABASE_KEY:
        logger.info("Supabase not configured; notification tables will not be created.")
        return

    try:
        from supabase import create_client

        client = create_client(settings.SUPABASE_URL, settings.SUPABASE_KEY)

        # Notification preferences
        client.table("notification_preferences").create(
            {
                "id": "singleton",
                "enabled": False,
                "service": "checkout-api",
                "environment": "prod",
                "slack_channel": "guardrail",
                "events": ["blocked", "review_required", "unavailable", "passed_after_correction"],
                "test_destination": "guardrail",
                "slack_configured": False,
                "updated_at": _now_iso(),
            }
        ).execute()

        # Check events
        client.table("notification_events").create(
            {
                "id": "init",
                "event_id": "init",
                "service": "init",
                "environment": "init",
                "pull_request": None,
                "commit_sha": "init",
                "workflow_run_id": None,
                "workflow_run_attempt": None,
                "rule_id": "init",
                "rule_version": 0,
                "check_state": "init",
                "conclusion": None,
                "summary": "",
                "offending_file": None,
                "offending_line": None,
                "offending_text": None,
                "calculation": None,
                "suggested_math": None,
                "suggested_setting": None,
                "allocation": None,
                "peak_pods": None,
                "incident_id": None,
                "evidence_quote": None,
                "local_command": None,
                "timestamp": _now_iso(),
            }
        ).execute()
        # Remove the placeholder row
        client.table("notification_events").delete().eq("id", "init").execute()

        # Notification deliveries
        client.table("notification_deliveries").create(
            {
                "id": "init",
                "event_id": "init",
                "service": "init",
                "environment": "init",
                "pull_request": None,
                "commit_sha": None,
                "channel": "init",
                "state": "pending",
                "attempts": 0,
                "last_attempt_at": None,
                "last_error": None,
                "message_ts": None,
                "next_retry_at": None,
                "created_at": _now_iso(),
                "updated_at": _now_iso(),
            }
        ).execute()
        client.table("notification_deliveries").delete().eq("id", "init").execute()

        # Latest processed revision per PR (for older-commit-precedence)
        client.table("notification_pr_revisions").create(
            {
                "id": "init",
                "service": "init",
                "environment": "init",
                "pull_request": "init",
                "commit_sha": "init",
                "rule_id": "init",
                "rule_version": 0,
                "check_state": "init",
                "updated_at": _now_iso(),
            }
        ).execute()
        client.table("notification_pr_revisions").delete().eq("id", "init").execute()

        logger.info("Notification tables created/verified in Supabase.")
    except Exception as exc:
        logger.warning("Could not create notification tables in Supabase: %s", exc)


# ── Supabase-backed preference store ───────────────────────────────────────


class SupabaseNotificationPreferencesStore(MemoryPreferencesStore):
    """Loads/saves notification preferences from Supabase.

    Uses a singleton row (id='singleton') in the notification_preferences table.
    Falls back to in-memory storage on read if Supabase is unavailable.
    """

    def load(self) -> NotificationPreferences:
        if not _supabase_available():
            return super().load()

        try:
            from supabase import create_client
            client = create_client(settings.SUPABASE_URL, settings.SUPABASE_KEY)
            result = (
                client.table("notification_preferences")
                .select("*")
                .eq("id", "singleton")
                .execute()
            )
            if result.data and len(result.data) > 0:
                row = result.data[0]
                return NotificationPreferences(
                    enabled=row.get("enabled", False),
                    service=row.get("service", "checkout-api"),
                    environment=row.get("environment", "prod"),
                    slack_channel=row.get("slack_channel", "guardrail"),
                    events=row.get("events", ["blocked", "review_required", "unavailable", "passed_after_correction"]),
                    test_destination=row.get("test_destination", "guardrail"),
                    slack_configured=row.get("slack_configured", False),
                )
        except Exception as exc:
            logger.warning("Supabase preferences load failed, using in-memory: %s", exc)

        return super().load()

    def save(self, prefs: NotificationPreferences) -> None:
        # Always save to in-memory first (fast path, survives restart within process)
        super().save(prefs)

        if not _supabase_available():
            return

        try:
            from supabase import create_client
            client = create_client(settings.SUPABASE_URL, settings.SUPABASE_KEY)
            data = {
                "id": "singleton",
                "enabled": prefs.enabled,
                "service": prefs.service,
                "environment": prefs.environment,
                "slack_channel": prefs.slack_channel,
                "events": prefs.events,
                "test_destination": prefs.test_destination,
                "slack_configured": prefs.slack_configured,
                "updated_at": _now_iso(),
            }
            client.table("notification_preferences").upsert(data).execute()
        except Exception as exc:
            logger.warning("Supabase preferences save failed: %s", exc)


# ── Supabase-backed event store ────────────────────────────────────────────


class SupabaseNotificationEventStore(MemoryEventStore):
    """Saves/retrieves check events from Supabase notification_events table."""

    def save(self, event: CheckEvent) -> CheckEvent:
        # Always save to in-memory first
        result = super().save(event)

        if not _supabase_available():
            return result

        try:
            from supabase import create_client
            client = create_client(settings.SUPABASE_URL, settings.SUPABASE_KEY)

            # Check if event already exists
            existing = (
                client.table("notification_events")
                .select("id")
                .eq("event_id", event.event_id)
                .execute()
            )

            if existing.data and len(existing.data) > 0:
                # Update existing event
                client.table("notification_events").update({
                    "service": event.service,
                    "environment": event.environment,
                    "pull_request": event.pull_request,
                    "commit_sha": event.commit_sha,
                    "workflow_run_id": event.workflow_run_id,
                    "workflow_run_attempt": event.workflow_run_attempt,
                    "rule_id": event.rule_id,
                    "rule_version": event.rule_version,
                    "check_state": event.check_state,
                    "conclusion": event.conclusion,
                    "summary": event.summary,
                    "offending_file": event.offending_file,
                    "offending_line": event.offending_line,
                    "offending_text": event.offending_text,
                    "calculation": event.calculation,
                    "suggested_math": event.suggested_math,
                    "suggested_setting": event.suggested_setting,
                    "allocation": event.allocation,
                    "peak_pods": event.peak_pods,
                    "incident_id": event.incident_id,
                    "evidence_quote": event.evidence_quote,
                    "local_command": event.local_command,
                    "timestamp": event.timestamp,
                }).eq("event_id", event.event_id).execute()
            else:
                # Insert new event
                client.table("notification_events").insert({
                    "event_id": event.event_id,
                    "service": event.service,
                    "environment": event.environment,
                    "pull_request": event.pull_request,
                    "commit_sha": event.commit_sha,
                    "workflow_run_id": event.workflow_run_id,
                    "workflow_run_attempt": event.workflow_run_attempt,
                    "rule_id": event.rule_id,
                    "rule_version": event.rule_version,
                    "check_state": event.check_state,
                    "conclusion": event.conclusion,
                    "summary": event.summary,
                    "offending_file": event.offending_file,
                    "offending_line": event.offending_line,
                    "offending_text": event.offending_text,
                    "calculation": event.calculation,
                    "suggested_math": event.suggested_math,
                    "suggested_setting": event.suggested_setting,
                    "allocation": event.allocation,
                    "peak_pods": event.peak_pods,
                    "incident_id": event.incident_id,
                    "evidence_quote": event.evidence_quote,
                    "local_command": event.local_command,
                    "timestamp": event.timestamp,
                }).execute()

            # Update in-memory with the saved event (ensure id is set)
            if not event.id:
                event.id = event.event_id
            self._events[event.event_id] = event

        except Exception as exc:
            logger.warning("Supabase event save failed: %s", exc)

        return result

    def get(self, event_id: str) -> Optional[CheckEvent]:
        # Try in-memory first (fast path)
        event = super().get(event_id)
        if event is not None:
            return event

        if not _supabase_available():
            return None

        try:
            from supabase import create_client
            client = create_client(settings.SUPABASE_URL, settings.SUPABASE_KEY)
            result = (
                client.table("notification_events")
                .select("*")
                .eq("event_id", event_id)
                .execute()
            )
            if result.data and len(result.data) > 0:
                row = result.data[0]
                event = CheckEvent(
                    id=row.get("id", ""),
                    event_id=row["event_id"],
                    service=row["service"],
                    environment=row["environment"],
                    pull_request=row.get("pull_request"),
                    commit_sha=row["commit_sha"],
                    workflow_run_id=row.get("workflow_run_id"),
                    workflow_run_attempt=row.get("workflow_run_attempt"),
                    rule_id=row["rule_id"],
                    rule_version=row["rule_version"],
                    check_state=row["check_state"],
                    conclusion=row.get("conclusion"),
                    summary=row.get("summary", ""),
                    offending_file=row.get("offending_file"),
                    offending_line=row.get("offending_line"),
                    offending_text=row.get("offending_text"),
                    calculation=row.get("calculation"),
                    suggested_math=row.get("suggested_math"),
                    suggested_setting=row.get("suggested_setting"),
                    allocation=row.get("allocation"),
                    peak_pods=row.get("peak_pods"),
                    incident_id=row.get("incident_id"),
                    evidence_quote=row.get("evidence_quote"),
                    local_command=row.get("local_command"),
                    timestamp=row.get("timestamp", _now_iso()),
                )
                self._events[event_id] = event
                return event
        except Exception as exc:
            logger.warning("Supabase event get failed: %s", exc)

        return None


# ── Supabase-backed delivery store ─────────────────────────────────────────


class SupabaseNotificationDeliveryStore(MemoryDeliveryStore):
    """Saves/retrieves notification deliveries from Supabase."""

    def list_pending(self, before: Optional[str] = None) -> List[NotificationDelivery]:
        # Try in-memory first
        pending = super().list_pending(before=before)
        if pending:
            return pending

        if not _supabase_available():
            return pending

        try:
            from supabase import create_client
            client = create_client(settings.SUPABASE_URL, settings.SUPABASE_KEY)

            query = (
                client.table("notification_deliveries")
                .select("*")
                .in_("state", ["pending", "retrying"])
            )

            if before:
                query = query.lte("next_retry_at", before)

            query = query.order("next_retry_at", desc=False)
            result = query.execute()

            deliveries = []
            for row in result.data:
                d = NotificationDelivery(
                    id=row["id"],
                    event_id=row["event_id"],
                    service=row["service"],
                    environment=row["environment"],
                    pull_request=row.get("pull_request"),
                    commit_sha=row.get("commit_sha"),
                    channel=row["channel"],
                    state=row["state"],
                    attempts=row.get("attempts", 0),
                    last_attempt_at=row.get("last_attempt_at"),
                    last_error=row.get("last_error"),
                    message_ts=row.get("message_ts"),
                    next_retry_at=row.get("next_retry_at"),
                    created_at=row.get("created_at", _now_iso()),
                    updated_at=row.get("updated_at", _now_iso()),
                )
                self._deliveries[d["id"]] = d
                deliveries.append(d)

            return sorted(deliveries, key=lambda d: d.next_retry_at or "")

        except Exception as exc:
            logger.warning("Supabase delivery list_pending failed: %s", exc)

        return pending

    def get(self, delivery_id: str) -> Optional[NotificationDelivery]:
        # Try in-memory first
        delivery = super().get(delivery_id)
        if delivery is not None:
            return delivery

        if not _supabase_available():
            return None

        try:
            from supabase import create_client
            client = create_client(settings.SUPABASE_URL, settings.SUPABASE_KEY)
            result = (
                client.table("notification_deliveries")
                .select("*")
                .eq("id", delivery_id)
                .execute()
            )
            if result.data and len(result.data) > 0:
                row = result.data[0]
                delivery = NotificationDelivery(
                    id=row["id"],
                    event_id=row["event_id"],
                    service=row["service"],
                    environment=row["environment"],
                    pull_request=row.get("pull_request"),
                    commit_sha=row.get("commit_sha"),
                    channel=row["channel"],
                    state=row["state"],
                    attempts=row.get("attempts", 0),
                    last_attempt_at=row.get("last_attempt_at"),
                    last_error=row.get("last_error"),
                    message_ts=row.get("message_ts"),
                    next_retry_at=row.get("next_retry_at"),
                    created_at=row.get("created_at", _now_iso()),
                    updated_at=row.get("updated_at", _now_iso()),
                )
                self._deliveries[delivery_id] = delivery
                return delivery
        except Exception as exc:
            logger.warning("Supabase delivery get failed: %s", exc)

        return None

    def upsert(self, delivery: NotificationDelivery) -> NotificationDelivery:
        # Always save to in-memory first
        result = super().upsert(delivery)

        if not _supabase_available():
            return result

        try:
            from supabase import create_client
            client = create_client(settings.SUPABASE_URL, settings.SUPABASE_KEY)

            data = {
                "id": delivery.id,
                "event_id": delivery.event_id,
                "service": delivery.service,
                "environment": delivery.environment,
                "pull_request": delivery.pull_request,
                "commit_sha": delivery.commit_sha,
                "channel": delivery.channel,
                "state": delivery.state,
                "attempts": delivery.attempts,
                "last_attempt_at": delivery.last_attempt_at,
                "last_error": delivery.last_error,
                "message_ts": delivery.message_ts,
                "next_retry_at": delivery.next_retry_at,
                "created_at": delivery.created_at,
                "updated_at": _now_iso(),
            }

            client.table("notification_deliveries").upsert(data).execute()
        except Exception as exc:
            logger.warning("Supabase delivery upsert failed: %s", exc)

        return result

    def claim_pending(self, delivery_id: str) -> bool:
        """Atomically claim a pending delivery (set state to 'retrying').

        Uses Supabase's update with state filter for atomicity.
        Returns True if claimed, False if already claimed or not pending.
        """
        if not _supabase_available():
            # Fall back to in-memory claim.
            return super().claim_pending(delivery_id)

        try:
            from supabase import create_client
            client = create_client(settings.SUPABASE_URL, settings.SUPABASE_KEY)

            # Atomic update: only update if state is 'pending'
            result = (
                client.table("notification_deliveries")
                .update({"state": "retrying", "updated_at": _now_iso()})
                .eq("id", delivery_id)
                .eq("state", "pending")
                .execute()
            )

            if result.data and len(result.data) > 0:
                # Update in-memory cache
                delivery = self._deliveries.get(delivery_id)
                if delivery:
                    delivery.state = DeliveryState.RETRYING
                return True

            return False
        except Exception as exc:
            logger.warning("Supabase delivery claim_pending failed: %s", exc)
            return False


# ── PR revision tracker ────────────────────────────────────────────────────


class SupabaseNotificationPRRevisionStore:
    """Tracks the latest processed commit SHA per (service, environment, PR).

    Used by the dispatcher to ensure older commits finishing late do not
    overwrite results for newer commits.
    """

    def __init__(self):
        self._cache: Dict[str, str] = {}

    def get_latest(self, service: str, environment: str, pull_request: str) -> Optional[str]:
        key = f"{service}/{environment}/{pull_request}"
        if key in self._cache:
            return self._cache[key]

        if not _supabase_available():
            return None

        try:
            from supabase import create_client
            client = create_client(settings.SUPABASE_URL, settings.SUPABASE_KEY)
            result = (
                client.table("notification_pr_revisions")
                .select("commit_sha")
                .eq("service", service)
                .eq("environment", environment)
                .eq("pull_request", pull_request)
                .eq("check_state", "sent")
                .order("updated_at", desc=True)
                .limit(1)
                .execute()
            )
            if result.data and len(result.data) > 0:
                sha = result.data[0]["commit_sha"]
                self._cache[key] = sha
                return sha
        except Exception as exc:
            logger.warning("Supabase PR revision get failed: %s", exc)

        return None

    def record(self, service: str, environment: str, pull_request: str, commit_sha: str, rule_id: str, rule_version: int, check_state: str) -> None:
        key = f"{service}/{environment}/{pull_request}"
        self._cache[key] = commit_sha

        if not _supabase_available():
            return

        try:
            from supabase import create_client
            client = create_client(settings.SUPABASE_URL, settings.SUPABASE_KEY)

            existing = (
                client.table("notification_pr_revisions")
                .select("id")
                .eq("service", service)
                .eq("environment", environment)
                .eq("pull_request", pull_request)
                .eq("check_state", "sent")
                .execute()
            )

            if existing.data and len(existing.data) > 0:
                client.table("notification_pr_revisions").update({
                    "commit_sha": commit_sha,
                    "rule_id": rule_id,
                    "rule_version": rule_version,
                    "check_state": check_state,
                    "updated_at": _now_iso(),
                }).eq("service", service).eq("environment", environment).eq("pull_request", pull_request).eq("check_state", "sent").execute()
            else:
                client.table("notification_pr_revisions").insert({
                    "service": service,
                    "environment": environment,
                    "pull_request": pull_request,
                    "commit_sha": commit_sha,
                    "rule_id": rule_id,
                    "rule_version": rule_version,
                    "check_state": check_state,
                    "updated_at": _now_iso(),
                }).execute()
        except Exception as exc:
            logger.warning("Supabase PR revision record failed: %s", exc)


# ── helpers ────────────────────────────────────────────────────────────────


def _supabase_available() -> bool:
    return bool(settings.SUPABASE_URL and settings.SUPABASE_KEY)


def _build_supabase_stores() -> tuple:
    """Build Supabase-backed stores when Supabase is configured, else in-memory.

    Returns (preferences_store, event_store, delivery_store, pr_revision_store).
    """
    if _supabase_available():
        logger.info("Using Supabase-backed notification stores.")
        return (
            SupabaseNotificationPreferencesStore(),
            SupabaseNotificationEventStore(),
            SupabaseNotificationDeliveryStore(),
            SupabaseNotificationPRRevisionStore(),
        )
    else:
        logger.info("Supabase not configured; using in-memory notification stores.")
        return (
            MemoryPreferencesStore(),
            MemoryEventStore(),
            MemoryDeliveryStore(),
            None,  # No PR revision tracking without Supabase
        )
