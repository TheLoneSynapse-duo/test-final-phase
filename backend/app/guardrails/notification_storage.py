"""Notification storage. Configured databases are authoritative; failures are explicit."""
from __future__ import annotations

import datetime as dt
from typing import List, Optional

from app.config import settings
from app.guardrails.notifications import (
    CheckEvent, MemoryDeliveryStore, MemoryEventStore, MemoryPreferencesStore,
    NotificationDelivery, NotificationPreferences, _now_iso,
)


class NotificationStorageError(RuntimeError):
    """A configured notification store could not complete an operation."""


def _supabase_available() -> bool:
    return bool(settings.SUPABASE_URL)


def _client():
    try:
        from supabase import create_client
        return create_client(settings.SUPABASE_URL, settings.SUPABASE_SERVICE_KEY or settings.SUPABASE_KEY)
    except Exception as exc:
        raise NotificationStorageError("Could not connect to configured notification storage") from exc


def _execute(query):
    try:
        return query.execute()
    except Exception as exc:
        raise NotificationStorageError("Notification storage unavailable; apply migrations 005 and 008 and check database access") from exc


class SupabaseNotificationPreferencesStore(MemoryPreferencesStore):
    def load(self) -> NotificationPreferences:
        if not _supabase_available():
            return super().load()
        rows = _execute(_client().table('notification_preferences').select('*').eq('id', 'singleton')).data
        return NotificationPreferences(**rows[0]) if rows else NotificationPreferences()

    def save(self, prefs: NotificationPreferences) -> None:
        if not _supabase_available():
            return super().save(prefs)
        _execute(_client().table('notification_preferences').upsert({
            **prefs.model_dump(mode='json'), 'id': 'singleton', 'updated_at': _now_iso(),
        }))


class SupabaseNotificationEventStore(MemoryEventStore):
    def save(self, event: CheckEvent) -> CheckEvent:
        if not _supabase_available():
            return super().save(event)
        # The database assigns its UUID primary key; event_id is the idempotency key.
        data = event.model_dump(mode='json', exclude={'id'})
        rows = _execute(_client().table('notification_events').upsert(data, on_conflict='event_id')).data
        if not rows:
            raise NotificationStorageError('Database did not confirm the event save')
        return CheckEvent(**rows[0])

    def get(self, event_id: str) -> Optional[CheckEvent]:
        if not _supabase_available():
            return super().get(event_id)
        rows = _execute(_client().table('notification_events').select('*').eq('event_id', event_id)).data
        return CheckEvent(**rows[0]) if rows else None


class SupabaseNotificationDeliveryStore(MemoryDeliveryStore):
    def list_pending(self, before: Optional[str] = None) -> List[NotificationDelivery]:
        if not _supabase_available():
            return super().list_pending(before)
        query = _client().table('notification_deliveries').select('*').in_('state', ['pending', 'retrying'])
        if before:
            query = query.or_(f'next_retry_at.is.null,next_retry_at.lte.{before}')
        rows = _execute(query.order('next_retry_at', desc=False)).data
        return [NotificationDelivery(**row) for row in rows]

    def get(self, delivery_id: str) -> Optional[NotificationDelivery]:
        if not _supabase_available():
            return super().get(delivery_id)
        rows = _execute(_client().table('notification_deliveries').select('*').eq('id', delivery_id)).data
        return NotificationDelivery(**rows[0]) if rows else None

    def find_for_event(self, event_id: str) -> Optional[NotificationDelivery]:
        if not _supabase_available():
            return super().find_for_event(event_id)
        rows = _execute(_client().table('notification_deliveries').select('*').eq('event_id', event_id).order('created_at', desc=True).limit(1)).data
        return NotificationDelivery(**rows[0]) if rows else None

    def list_sent(self, service: str, environment: str, pull_request: Optional[str]) -> List[NotificationDelivery]:
        if not _supabase_available():
            return super().list_sent(service, environment, pull_request)
        query = _client().table('notification_deliveries').select('*').eq('state', 'sent').eq('service', service).eq('environment', environment)
        query = query.eq('pull_request', pull_request) if pull_request else query.is_('pull_request', 'null')
        return [NotificationDelivery(**row) for row in _execute(query).data]

    def enqueue(self, delivery: NotificationDelivery) -> NotificationDelivery:
        if not _supabase_available():
            return super().enqueue(delivery)
        # Ignore duplicate UUIDs atomically; never reset an already-sent delivery.
        rows = _execute(_client().table('notification_deliveries').upsert(
            delivery.model_dump(mode='json'), on_conflict='id', ignore_duplicates=True,
        )).data
        saved = NotificationDelivery(**rows[0]) if rows else self.get(delivery.id)
        if saved is None:
            raise NotificationStorageError('Database did not confirm enqueue')
        return saved

    def upsert(self, delivery: NotificationDelivery) -> NotificationDelivery:
        if not _supabase_available():
            return super().upsert(delivery)
        delivery.updated_at = _now_iso()
        rows = _execute(_client().table('notification_deliveries').upsert(delivery.model_dump(mode='json'))).data
        if not rows:
            raise NotificationStorageError('Database did not confirm delivery update')
        return NotificationDelivery(**rows[0])

    def claim_pending(self, delivery_id: str, before: Optional[str] = None) -> bool:
        if not _supabase_available():
            return super().claim_pending(delivery_id, before)
        now = _now_iso()
        lease = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=60)).isoformat()
        query = (_client().table('notification_deliveries')
                 .update({'state': 'retrying', 'claimed_until': lease, 'updated_at': now})
                 .eq('id', delivery_id).in_('state', ['pending', 'retrying'])
                 .or_(f'claimed_until.is.null,claimed_until.lte.{now}'))
        if before:
            query = query.or_(f'next_retry_at.is.null,next_retry_at.lte.{before}')
        return bool(_execute(query).data)


class SupabaseNotificationPRRevisionStore:
    """Compatibility tracker; delivery/event records provide durable run ordering."""
    def __init__(self):
        self._cache = {}

    def get_latest(self, service, environment, pull_request):
        key = f'{service}/{environment}/{pull_request}'
        if not _supabase_available():
            return self._cache.get(key)
        rows = _execute(_client().table('notification_pr_revisions').select('commit_sha')
                        .eq('service', service).eq('environment', environment)
                        .eq('pull_request', pull_request).eq('check_state', 'sent')
                        .order('updated_at', desc=True).limit(1)).data
        return rows[0]['commit_sha'] if rows else None

    def record(self, service, environment, pull_request, commit_sha, rule_id, rule_version, check_state):
        key = f'{service}/{environment}/{pull_request}'
        if not _supabase_available():
            self._cache[key] = commit_sha
            return
        _execute(_client().table('notification_pr_revisions').upsert({
            'service': service, 'environment': environment, 'pull_request': pull_request,
            'commit_sha': commit_sha, 'rule_id': rule_id, 'rule_version': rule_version,
            'check_state': check_state, 'updated_at': _now_iso(),
        }, on_conflict='service,environment,pull_request,check_state'))


def _build_supabase_stores() -> tuple:
    if _supabase_available():
        return (SupabaseNotificationPreferencesStore(), SupabaseNotificationEventStore(),
                SupabaseNotificationDeliveryStore(), SupabaseNotificationPRRevisionStore())
    return MemoryPreferencesStore(), MemoryEventStore(), MemoryDeliveryStore(), None
