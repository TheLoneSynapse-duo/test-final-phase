# backend/app/guardrails/notifications.py

import asyncio
import datetime as dt
import hashlib
import logging
import re
import secrets
import time
from datetime import timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from pydantic import BaseModel

from slack_sdk import WebClient

from app.config import settings
from app.guardrails import parse_resources

logger = logging.getLogger(__name__)

_CHANNEL_LINK_RE = re.compile(r"<(?P<kind>#|@)(?P<id>[A-Z0-9]+)>")
def _plain_text(text: str) -> str:
    return _CHANNEL_LINK_RE.sub(r"\g<kind>\g<id>", text)

# ── stored model ─────────────────────────────────────────────────────────────

def _now_iso() -> str:
    return dt.datetime.now(timezone.utc).isoformat()

def _preferences_store() -> "PreferencesStore":
    return PreferencesStore()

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

    async def save(self, prefs: NotificationPreferences) -> None:
        raise NotImplementedError

class MemoryPreferencesStore(PreferencesStore):
    _store: Dict[str, NotificationPreferences] = {}

    def load(self) -> NotificationPreferences:
        return self._store.get("preferences", NotificationPreferences())

    async def save(self, prefs: NotificationPreferences) -> None:
        self._store["preferences"] = prefs

# ── notification pipeline ────────────────────────────────────────────────────

class NotificationDelivery:
    id: str
    event_id: str
    service: str
    environment: str
    channel: str
    state: str
    attempts: int
    last_attempt_at: Optional[str]
    last_error: Optional[str]
    message_ts: Optional[str]
    next_retry_at: Optional[str]
    created_at: str
    updated_at: str

    def __init__(self, **kwargs: Any) -> None:
        for k, v in kwargs.items():
            if hasattr(self, k):
                setattr(self, k, v)
            else:
                object.__setattr__(self, k, v)

class DeliveryStore:
    def list_pending(self, before: Optional[str] = None) -> List[NotificationDelivery]:
        raise NotImplementedError

    def get(self, delivery_id: str) -> Optional[NotificationDelivery]:
        raise NotImplementedError

    def upsert(self, delivery: NotificationDelivery) -> NotificationDelivery:
        raise NotImplementedError

class MemoryDeliveryStore(DeliveryStore):
    _deliveries: Dict[str, NotificationDelivery] = {}
    _sequence = 0

    def list_pending(self, before: Optional[str] = None) -> List[NotificationDelivery]:
        out = [d for d in self._deliveries.values() if d.state in ("pending", "retrying")]
        if before:
            out = [d for d in out if d.next_retry_at and d.next_retry_at <= before]
        return sorted(out, key=lambda d: d.next_retry_at or "")

    def get(self, delivery_id: str) -> Optional[NotificationDelivery]:
        return self._deliveries.get(delivery_id)

    def upsert(self, delivery: NotificationDelivery) -> NotificationDelivery:
        self._deliveries[delivery.id] = delivery
        return delivery

# ── event model ───────────────────────────────────────────────────────────────

class CheckEvent:
    service: str
    environment: str
    pull_request: Optional[str]
    commit_sha: str
    workflow_run_id: Optional[str]
    workflow_run_attempt: Optional[int]
    rule_id: str
    rule_version: int
    check_state: str
    conclusion: Optional[str]
    summary: str
    offending_file: Optional[str]
    offending_line: Optional[int]
    offending_text: Optional[str]
    calculation: Optional[str]
    suggested_math: Optional[str]
    suggested_setting: Optional[str]
    allocation: Optional[int]
    peak_pods: Optional[int]
    incident_id: Optional[str]
    evidence_quote: Optional[str]
    local_command: Optional[str]
    timestamp: str

    def __init__(self, **kwargs: Any) -> None:
        for k, v in kwargs.items():
            if hasattr(self, k):
                setattr(self, k, v)
            else:
                object.__setattr__(self, k, v)

# ── dispatcher ────────────────────────────────────────────────────────────────

class NotificationDispatcher:
    def __init__(
        self,
        prefs_store: PreferencesStore,
        delivery_store: DeliveryStore,
        slack_webhook: Optional[WebClient] = None,
    ) -> None:
        self.prefs_store = prefs_store
        self.delivery_store = delivery_store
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
        delivery = await self._enqueue(event)
        return delivery

    async def _enqueue(self, event: CheckEvent) -> NotificationDelivery:
        pending = self.delivery_store.list_pending()
        for p in pending:
            if (p.event_id == event.event_id and p.state in ("pending", "retrying")):
                p.next_retry_at = _now_iso()
                return self.delivery_store.upsert(p)
        delivery_id = _delivery_id(event.event_id, _now_iso())
        delivery = NotificationDelivery(
            id=delivery_id,
            event_id=event.event_id,
            service=event.service,
            environment=event.environment,
            channel=self._channel_for(event),
            state="pending",
            attempts=0,
            last_attempt_at=None,
            last_error=None,
            message_ts=None,
            next_retry_at=None,
            created_at=_now_iso(),
            updated_at=_now_iso(),
        )
        return self.delivery_store.upsert(delivery)

    def _channel_for(self, event: CheckEvent) -> str:
        prefs = self.prefs_store.load()
        return prefs.test_destination or prefs.slack_channel or "guardrail"

    async def dispatch_pending(self, until: Optional[str] = None) -> List[NotificationDelivery]:
        pending = self.delivery_store.list_pending(before=until)
        results: List[NotificationDelivery] = []
        for delivery in pending:
            event = await self._lookup_event(delivery)
            if event is None:
                continue
            try:
                result = await self._send(event, delivery)
                results.append(result)
            except Exception as exc:
                logger.warning("Dispatch failed for %s: %s", delivery.id, exc)
                delivery.state = "failed"
                delivery.last_error = f"{exc.__class__.__name__}: {exc}"
                delivery.updated_at = _now_iso()
                self.delivery_store.upsert(delivery)
                results.append(delivery)
        return results

    async def _lookup_event(self, delivery: NotificationDelivery) -> Optional[CheckEvent]:
        return _reconstruct_event(delivery)

    async def _send(self, event: CheckEvent, delivery: NotificationDelivery) -> NotificationDelivery:
        if not settings.SLACK_BOT_TOKEN:
            delivery.state = "failed"
            delivery.last_error = "SLACK_BOT_TOKEN not configured"
            delivery.updated_at = _now_iso()
            self.delivery_store.upsert(delivery)
            return delivery
        try:
            message = _build_message(event)
            client = self._webhook or WebClient(token=settings.SLACK_BOT_TOKEN)
            response = await asyncio.to_thread(
                client.chat_postMessage,
                channel=delivery.channel,
                text=message["text"],
                blocks=message["blocks"],
            )
            ts = response.get("ts")
            delivery.state = "sent"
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
            delivery.state = "retrying"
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

def _reconstruct_event(delivery: NotificationDelivery) -> Optional[CheckEvent]:
    return None

def _build_message(event: CheckEvent) -> Dict[str, Any]:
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
    if event.allocation:
        lines.append(f"Allocation {event.allocation} connections · peak {event.peak_pods} pods")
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
    text = "\n".join(lines)
    blocks = [
        {"type": "section", "text": {"type": "mrkdwn", "text": text}},
        {
            "type": "context",
            "elements": [
                {"type": "mrkdwn", "text": f"DejaVu Ops notifications · {event.service}/{event.environment} · "
                                           f"commit {event.commit_sha[:12]} · rule {event.rule_id} v{event.rule_version} · "
                                           f"state {event.check_state}"}
            ]
        }
    ]
    return {"text": text, "blocks": blocks}

def _send_slack(channel: str, message: Dict[str, Any]) -> str:
    if not settings.SLACK_BOT_TOKEN:
        raise RuntimeError("SLACK_BOT_TOKEN not configured")
    client = WebClient(token=settings.SLACK_BOT_TOKEN)
    response = client.chat_postMessage(
        channel=channel,
        text=message["text"],
        blocks=message["blocks"],
    )
    return response.get("ts") or ""

def deliver(event: CheckEvent, channel: str, webhook: Optional[WebClient] = None) -> str:
    message = _build_message(event)
    if webhook is not None:
        return _send_slack(channel, message)
    return _send_slack(channel, message)

def _sanitize_for_slack(text: str, event: CheckEvent) -> str:
    s = text
    s = re.sub(r"password[=:]\s*[^\s,;]+", "password=[REDACTED]", s, flags=re.IGNORECASE)
    s = re.sub(r"DB_POOL_SIZE[=:]\s*\"[^\"]*\"", 'DB_POOL_SIZE="[REDACTED]"', s, flags=re.IGNORECASE)
    s = re.sub(r"Bearer\s+[A-Za-z0-9\-._~+/]{8,}=*", "Bearer [TOKEN]", s, flags=re.IGNORECASE)
    s = re.sub(r"\bAKIA[0-9A-Z]{16}\b", "[AWS_KEY]", s)
    s = re.sub(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", "[EMAIL]", s)
    s = re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", "[IP]", s)
    return s
