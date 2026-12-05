# backend/app/guardrails/notifications.py

import asyncio
import datetime as dt
import hashlib
import logging
import re
from datetime import timezone
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel
from slack_sdk import WebClient

from app.config import settings

logger = logging.getLogger(__name__)

_SANITIZER = None

# ── stored model ─────────────────────────────────────────────────────────────

def _now_iso() -> str:
    return dt.datetime.now(timezone.utc).isoformat()

class NotificationPreferences(BaseModel):
    enabled: bool = False
    service: str = "checkout-api"
    environment: str = "prod"
    slack_channel: str = "guardrail"
    events: List[str] = ["blocked", "review_required", "unavailable", "passed_after_correction"]
    test_destination: str = "guardrail"
    slack_configured: bool = False

class PreferencesStore:
    def load(self) -> NotificationPreferences:
        raise NotImplementedError

    def save(self, prefs: NotificationPreferences) -> None:
        raise NotImplementedError

class MemoryPreferencesStore(PreferencesStore):
    def __init__(self) -> None:
        self._store: Dict[str, NotificationPreferences] = {}

    def load(self) -> NotificationPreferences:
        return self._store.get("preferences", NotificationPreferences())

    def save(self, prefs: NotificationPreferences) -> None:
        self._store["preferences"] = prefs

# ── notification pipeline ────────────────────────────────────────────────────

class DeliveryState(str, Enum):
    PENDING = "pending"
    SENT = "sent"
    RETRYING = "retrying"
    FAILED = "failed"

class NotificationDelivery(BaseModel):
    id: str
    event_id: str
    service: str
    environment: str
    pull_request: Optional[str] = None
    commit_sha: Optional[str] = None
    channel: str
    state: str
    attempts: int = 0
    last_attempt_at: Optional[str] = None
    last_error: Optional[str] = None
    message_ts: Optional[str] = None
    next_retry_at: Optional[str] = None
    created_at: str
    updated_at: str

class DeliveryStore:
    def list_pending(self, before: Optional[str] = None) -> List[NotificationDelivery]:
        raise NotImplementedError

    def get(self, delivery_id: str) -> Optional[NotificationDelivery]:
        raise NotImplementedError

    def upsert(self, delivery: NotificationDelivery) -> NotificationDelivery:
        raise NotImplementedError

    def claim_pending(self, delivery_id: str) -> bool:
        """Atomically claim a pending delivery for dispatch.

        Returns True if the delivery was PENDING and is now being processed.
        Returns False if the delivery was already claimed or is in another state.
        """
        raise NotImplementedError

class MemoryEventStore:
    def __init__(self) -> None:
        self._events: Dict[str, Any] = {}

    def save(self, event: Any) -> Any:
        if not event.id:
            event.id = event.event_id
        self._events[event.event_id] = event
        return event

    def get(self, event_id: str) -> Optional[Any]:
        return self._events.get(event_id)

class MemoryDeliveryStore(DeliveryStore):
    def __init__(self) -> None:
        self._deliveries: Dict[str, NotificationDelivery] = {}

    def list_pending(self, before: Optional[str] = None) -> List[NotificationDelivery]:
        """Return pending and retrying deliveries.

        - Pending: always ready.
        - Retrying: returned if before is None (process all) or if
          next_retry_at <= before (process due ones only).
        """
        now = _now_iso()
        cutoff = before or now
        out = []
        for d in self._deliveries.values():
            if d.state not in (DeliveryState.PENDING, DeliveryState.RETRYING):
                continue
            # Pending deliveries are always ready.
            if d.state == DeliveryState.PENDING:
                out.append(d)
            # Retrying deliveries: return all if before is None, else filter by next_retry_at.
            elif before is None:
                out.append(d)
            elif d.next_retry_at is not None and d.next_retry_at <= cutoff:
                out.append(d)
        return sorted(out, key=lambda d: d.next_retry_at or "")

    def get(self, delivery_id: str) -> Optional[NotificationDelivery]:
        return self._deliveries.get(delivery_id)

    def upsert(self, delivery: NotificationDelivery) -> NotificationDelivery:
        self._deliveries[delivery.id] = delivery
        return delivery

    def claim_pending(self, delivery_id: str) -> bool:
        """Atomically claim a pending delivery.

        Returns True if the delivery was PENDING and is now claimed.
        Uses a compare-and-swap pattern for atomicity.
        """
        delivery = self._deliveries.get(delivery_id)
        if delivery is None:
            return False
        if delivery.state != DeliveryState.PENDING:
            return False
        # Atomically transition to RETRYING (claimed state).
        delivery.state = DeliveryState.RETRYING
        return True

# ── event model ───────────────────────────────────────────────────────────────

class CheckEvent(BaseModel):
    id: str
    event_id: str
    service: str
    environment: str
    pull_request: Optional[str] = None
    commit_sha: str
    workflow_run_id: Optional[str] = None
    workflow_run_attempt: Optional[int] = None
    rule_id: str
    rule_version: int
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
    timestamp: str

# ── dispatcher ────────────────────────────────────────────────────────────────

class NotificationDispatcher:
    def __init__(
        self,
        prefs_store: PreferencesStore,
        delivery_store: DeliveryStore,
        event_store: MemoryEventStore,
        slack_webhook: Optional[WebClient] = None,
    ) -> None:
        self.prefs_store = prefs_store
        self.delivery_store = delivery_store
        self.event_store = event_store
        self._webhook = slack_webhook

    async def store_event(
        self,
        service: str,
        environment: str,
        pull_request: Optional[str],
        commit_sha: str,
        workflow_run_id: Optional[str],
        workflow_run_attempt: Optional[int],
        rule_id: str,
        rule_version: int,
        check_state: str,
        conclusion: Optional[str],
        summary: str,
        offending_file: Optional[str] = None,
        offending_line: Optional[int] = None,
        offending_text: Optional[str] = None,
        calculation: Optional[str] = None,
        suggested_math: Optional[str] = None,
        suggested_setting: Optional[str] = None,
        allocation: Optional[int] = None,
        peak_pods: Optional[int] = None,
        incident_id: Optional[str] = None,
        evidence_quote: Optional[str] = None,
        local_command: Optional[str] = None,
    ) -> NotificationDelivery:
        event_id = _event_id(service, environment, commit_sha, rule_id, rule_version, check_state)
        event = CheckEvent(
            id="",
            event_id=event_id,
            service=service,
            environment=environment,
            pull_request=pull_request,
            commit_sha=commit_sha,
            workflow_run_id=workflow_run_id,
            workflow_run_attempt=workflow_run_attempt,
            rule_id=rule_id,
            rule_version=rule_version,
            check_state=check_state,
            conclusion=conclusion,
            summary=summary,
            offending_file=offending_file,
            offending_line=offending_line,
            offending_text=offending_text,
            calculation=calculation,
            suggested_math=suggested_math,
            suggested_setting=suggested_setting,
            allocation=allocation,
            peak_pods=peak_pods,
            incident_id=incident_id,
            evidence_quote=evidence_quote,
            local_command=local_command,
            timestamp=_now_iso(),
        )
        event = self.event_store.save(event)
        delivery = await self._enqueue(event)
        return delivery

    async def _enqueue(self, event: CheckEvent) -> NotificationDelivery:
        pending = self.delivery_store.list_pending()
        for p in pending:
            if p.event_id == event.event_id and p.state in (DeliveryState.PENDING, DeliveryState.RETRYING):
                return p

        existing_sent = self._existing_sent_for(event)
        if existing_sent and existing_sent.commit_sha != event.commit_sha:
            logger.info(
                "Skipping delivery for commit %s when newer commit %s already sent: %s",
                (event.commit_sha[:12] if event.commit_sha else "unknown"),
                (existing_sent.commit_sha[:12] if existing_sent.commit_sha else "unknown"),
                existing_sent.id,
            )
            return existing_sent

        delivery_id = _delivery_id(event.event_id, _now_iso())
        delivery = NotificationDelivery(
            id=delivery_id,
            event_id=event.event_id,
            service=event.service,
            environment=event.environment,
            pull_request=event.pull_request,
            commit_sha=event.commit_sha,
            channel=self._channel_for(event),
            state=DeliveryState.PENDING,
            attempts=0,
            last_attempt_at=None,
            last_error=None,
            message_ts=None,
            # Pending deliveries are ready immediately (no scheduled retry time).
            next_retry_at=_now_iso(),
            created_at=_now_iso(),
            updated_at=_now_iso(),
        )
        return self.delivery_store.upsert(delivery)

    def _existing_sent_for(self, event: CheckEvent) -> Optional[NotificationDelivery]:
        for d in self.delivery_store._deliveries.values():
            if d.state != DeliveryState.SENT:
                continue
            if d.service != event.service or d.environment != event.environment:
                continue
            if event.pull_request and d.pull_request != event.pull_request:
                continue
            if d.commit_sha != event.commit_sha:
                return d
        return None

    def _channel_for(self, event: CheckEvent) -> str:
        prefs = self.prefs_store.load()
        if prefs.enabled:
            return prefs.slack_channel or "guardrail"
        return "guardrail"

    async def dispatch_pending(self, until: Optional[str] = None) -> List[NotificationDelivery]:
        """Process pending and due retrying deliveries.

        Each delivery is claimed atomically before sending to prevent
        duplicate sends from concurrent workers.
        """
        pending = self.delivery_store.list_pending(before=until)
        results: List[NotificationDelivery] = []
        for delivery in pending:
            # Atomically claim this delivery by setting state to RETRYING
            # only if it's still PENDING (prevents duplicate claims).
            if delivery.state == DeliveryState.PENDING:
                claimed = self.delivery_store.claim_pending(delivery.id)
                if not claimed:
                    # Another worker claimed it; skip.
                    continue
                delivery.state = DeliveryState.RETRYING
            elif delivery.state != DeliveryState.RETRYING:
                # Not in a dispatchable state; skip.
                continue

            event = self._lookup_event(delivery)
            if event is None:
                # Event not found; mark as failed.
                delivery.state = DeliveryState.FAILED
                delivery.last_error = "Event not found"
                delivery.updated_at = _now_iso()
                self.delivery_store.upsert(delivery)
                results.append(delivery)
                continue

            try:
                result = await self._send(event, delivery)
                results.append(result)
            except Exception as exc:
                logger.warning("Dispatch failed for %s: %s", delivery.id, exc)
                delivery.state = DeliveryState.FAILED
                delivery.last_error = f"{exc.__class__.__name__}: {exc}"
                delivery.updated_at = _now_iso()
                self.delivery_store.upsert(delivery)
                results.append(delivery)
        return results

    def _lookup_event(self, delivery: NotificationDelivery) -> Optional[CheckEvent]:
        event = self.event_store.get(delivery.event_id)
        if event is None:
            return None
        return event

    async def _send(self, event: CheckEvent, delivery: NotificationDelivery) -> NotificationDelivery:
        if not settings.SLACK_BOT_TOKEN:
            delivery.state = DeliveryState.FAILED
            delivery.last_error = "SLACK_BOT_TOKEN not configured"
            delivery.updated_at = _now_iso()
            self.delivery_store.upsert(delivery)
            return delivery
        try:
            text, blocks = _build_message(event)
            client = self._webhook or WebClient(token=settings.SLACK_BOT_TOKEN)
            try:
                response = await asyncio.to_thread(
                    client.chat_postMessage,
                    channel=delivery.channel,
                    text=text,
                    blocks=blocks,
                )
            except Exception as http_err:
                raise http_err
            ts = response.get("ts")
            delivery.state = DeliveryState.SENT
            delivery.message_ts = ts
            delivery.last_attempt_at = _now_iso()
            delivery.last_error = None
            delivery.attempts += 1
            delivery.next_retry_at = None
            delivery.updated_at = _now_iso()
            self.delivery_store.upsert(delivery)
            return delivery
        except Exception as exc:
            logger.warning("Slack send failed for %s: %s", delivery.id, exc)
            delivery.last_error = f"{exc.__class__.__name__}: {exc}"
            delivery.last_attempt_at = _now_iso()

            delivery.attempts += 1

            # Check if max retries exhausted; if so, mark failed instead of retrying.
            if delivery.attempts >= settings.NOTIFICATION_MAX_RETRIES:
                delivery.state = DeliveryState.FAILED
                delivery.next_retry_at = None
            else:
                delivery.state = DeliveryState.RETRYING
                backoff = min(
                    settings.NOTIFICATION_RETRY_BASE_SECONDS * (2 ** (delivery.attempts - 1)),
                    300,
                )
                delivery.next_retry_at = _iso_after(backoff)

            delivery.updated_at = _now_iso()
            self.delivery_store.upsert(delivery)
            return delivery

    async def update_delivery(self, delivery_id: str, event: CheckEvent) -> Optional[NotificationDelivery]:
        delivery = self.delivery_store.get(delivery_id)
        if delivery is None or delivery.state != DeliveryState.SENT:
            return None
        if not settings.SLACK_BOT_TOKEN:
            return None
        try:
            text, blocks = _build_message(event, edit=True)
            client = self._webhook or WebClient(token=settings.SLACK_BOT_TOKEN)
            response = await asyncio.to_thread(
                client.chat_update,
                channel=delivery.channel,
                ts=delivery.message_ts,
                text=text,
                blocks=blocks,
            )
            delivery.message_ts = response.get("ts") or delivery.message_ts
            delivery.updated_at = _now_iso()
            self.delivery_store.upsert(delivery)
            return delivery
        except Exception as exc:
            logger.warning("Slack update failed for %s: %s", delivery.id, exc)
            delivery.state = DeliveryState.RETRYING
            delivery.last_error = f"{exc.__class__.__name__}: {exc}"
            delivery.last_attempt_at = _now_iso()
            backoff = min(
                settings.NOTIFICATION_RETRY_BASE_SECONDS * (2 ** delivery.attempts),
                300,
            )
            delivery.next_retry_at = _iso_after(backoff)
            delivery.updated_at = _now_iso()
            self.delivery_store.upsert(delivery)
            return delivery

# ── helpers ───────────────────────────────────────────────────────────────────

def _event_id(service: str, environment: str, commit_sha: str, rule_id: str, rule_version: int, check_state: str) -> str:
    payload = f"{service}/{environment}/{commit_sha[:12]}/{rule_id}/v{rule_version}/{check_state}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]

def _delivery_id(event_id: str, at: str) -> str:
    ts = at[:19].replace("-", "").replace(":", "")
    return hashlib.sha256(f"{event_id}/{ts}".encode("utf-8")).hexdigest()[:24]

def _iso_after(seconds: int) -> str:
    return (dt.datetime.now(timezone.utc) + dt.timedelta(seconds=seconds)).isoformat()

def _sanitize_for_slack(text: str, event: CheckEvent) -> str:
    """Reuse the project PrivacyPipeline for every externally delivered field."""
    global _SANITIZER
    if _SANITIZER is None:
        try:
            from app.services.privacy_pipeline import PrivacyPipeline
            _SANITIZER = PrivacyPipeline()
        except Exception:
            _SANITIZER = False

    if _SANITIZER:
        try:
            redacted, _ = _SANITIZER.redact_text(text)
            return redacted
        except Exception:
            pass

    s = text
    s = re.sub(r"password\s*[=:]\\s*[^\\s,;]+", "password=[PASSWORD]", s, flags=re.IGNORECASE)
    s = re.sub(r"bearer\\s+[A-Za-z0-9\\-._~+/]{8,}=*", "bearer [TOKEN]", s, flags=re.IGNORECASE)
    s = re.sub(r"\\bAKIA[0-9A-Z]{16}\\b", "[AWS_KEY]", s)
    s = re.sub(r"\\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\\.[A-Za-z]{2,}\\b", "[EMAIL]", s)
    s = re.sub(r"\\b\\d{1,3}(?:\\.\\d{1,3}){3}\\b", "[IP]", s)
    return s

def _build_message(event: CheckEvent, edit: bool = False) -> tuple[str, list]:
    lines: List[str] = []
    lines.append(f"DejaVu Ops — {event.service} {event.check_state}")
    if event.pull_request:
        lines.append(f"Pull request {event.pull_request} · commit {event.commit_sha[:12]}")
    else:
        lines.append(f"commit {event.commit_sha[:12]}")
    lines.append(f"Rule {event.rule_id} v{event.rule_version}")
    if event.summary:
        lines.append(event.summary)
    if event.calculation:
        lines.append(f"Calculation: {event.calculation}")
    if event.suggested_setting and event.suggested_math:
        lines.append(f"Suggested {event.suggested_setting} → {event.suggested_math}")
    if event.allocation is not None:
        lines.append(f"Allocation {event.allocation} connections · peak {event.peak_pods or 0} pods")
    if event.incident_id:
        lines.append(f"Previous incident {event.incident_id}")
    if event.evidence_quote:
        lines.append(f"Evidence: {event.evidence_quote.strip()}")
    if event.offending_file:
        lines.append(f"Offending file {event.offending_file}")
        if event.offending_line:
            lines.append(f"Offending line {event.offending_line}")
        if event.offending_text:
            lines.append(f"Offending text {event.offending_text}")
    if event.local_command:
        lines.append(f"Verify locally: {event.local_command}")

    if edit:
        lines.append("\n*[Edit]* result updated for the same pull request.")

    lines = [_sanitize_for_slack(line, event) for line in lines]
    text = "\n".join(lines)
    text = _sanitize_for_slack(text, event)
    context_text = _sanitize_for_slack(
        f"DejaVu Ops notifications · {event.service}/{event.environment} · "
        f"commit {event.commit_sha[:12]} · rule {event.rule_id} v{event.rule_version} · "
        f"state {event.check_state}",
        event,
    )
    blocks: list = [
        {"type": "section", "text": {"type": "mrkdwn", "text": _sanitize_for_slack(text, event)}},
        {
            "type": "context",
            "elements": [
                {"type": "mrkdwn", "text": context_text}
            ]
        }
    ]
    return text, blocks

async def _test_delivery(prefs: NotificationPreferences) -> dict:
    """Send a test notification to the explicitly selected destination."""
    if not settings.SLACK_BOT_TOKEN:
        return {"ok": False, "error": "SLACK_BOT_TOKEN not configured", "status": "unavailable"}

    channel = prefs.test_destination or prefs.slack_channel or "guardrail"
    text, blocks = _build_message(_test_event(prefs))

    try:
        client = WebClient(token=settings.SLACK_BOT_TOKEN)
        response = await asyncio.to_thread(
            client.chat_postMessage,
            channel=channel,
            text=text,
            blocks=blocks,
        )
        ts = response.get("ts") or ""
        return {"ok": True, "status": "sent", "channel": channel, "message_ts": ts, "text": text}
    except Exception as exc:
        return {"ok": False, "status": "failed", "error": f"{exc.__class__.__name__}: {exc}", "channel": channel}


def _test_event(prefs: NotificationPreferences) -> CheckEvent:
    event_id = _event_id(prefs.service, prefs.environment, "0" * 40, "test-notification", 1, "test")
    return CheckEvent(
        id="",
        event_id=event_id,
        service=prefs.service,
        environment=prefs.environment,
        commit_sha="0" * 40,
        rule_id="test-notification",
        rule_version=1,
        check_state="test",
        summary="This is a test notification from DejaVu Ops.",
        calculation="N/A",
        suggested_setting="N/A",
        suggested_math="N/A",
        allocation=None,
        peak_pods=None,
        incident_id=None,
        evidence_quote=None,
        offending_file=None,
        offending_line=None,
        offending_text=None,
        local_command=None,
        timestamp=_now_iso(),
    )


def deliver(event: CheckEvent, channel: str, webhook: Optional[WebClient] = None) -> str:
    text, blocks = _build_message(event)
    client = webhook or WebClient(token=settings.SLACK_BOT_TOKEN)
    response = client.chat_postMessage(
        channel=channel,
        text=text,
        blocks=blocks,
    )
    return response.get("ts") or ""
