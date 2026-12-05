"""Database contracts, restart recovery, idempotency and concurrent retry claims."""
import asyncio
import copy
import json
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock
from unittest.mock import AsyncMock
import threading

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import settings
from app.guardrails import notification_storage as storage
from app.guardrails.notifications import (
    CheckEvent, DeliveryState, MemoryDeliveryStore, MemoryEventStore, MemoryPreferencesStore,
    NotificationDispatcher, NotificationPreferences, _delivery_id, _iso_after, _now_iso,
)
from app.routes import guardrails


class Database:
    def __init__(self):
        self.tables = {}
        self.broken = False

    def table(self, name):
        return Query(self, name)


class Query:
    def __init__(self, database, table):
        self.database, self.table = database, table
        self.filters, self.groups = [], []
        self.payload, self.operation, self.options = None, 'read', {}

    def select(self, *args): return self
    def order(self, *args, **kwargs): return self
    def limit(self, *args): return self
    def eq(self, key, value):
        self.filters.append(lambda row: row.get(key) == value)
        return self
    def in_(self, key, values):
        self.filters.append(lambda row: row.get(key) in values)
        return self
    def is_(self, key, value):
        self.filters.append(lambda row: row.get(key) is None)
        return self
    def or_(self, expression):
        conditions = [part.split('.', 2) for part in expression.split(',')]
        self.groups.append(conditions)
        return self
    def upsert(self, data, **options):
        self.payload, self.operation, self.options = copy.deepcopy(data), 'upsert', options
        return self
    def update(self, data):
        self.payload, self.operation = copy.deepcopy(data), 'update'
        return self
    def execute(self):
        if self.database.broken:
            raise RuntimeError('Synthetic database failure')
        rows = self.database.tables.setdefault(self.table, [])
        def matches(row):
            return (all(check(row) for check in self.filters) and all(
                any((op == 'is' and row.get(key) is None) or
                    (op == 'lte' and row.get(key) is not None and row[key] <= value)
                    for key, op, value in group) for group in self.groups))
        if self.operation == 'upsert':
            if self.table == 'notification_deliveries':
                uuid.UUID(self.payload['id'])  # enforce migration 005's UUID contract
                assert any(row['event_id'] == self.payload['event_id']
                           for row in self.database.tables.get('notification_events', []))
            conflict = self.options.get('on_conflict', 'id').split(',')
            existing = next((row for row in rows if all(row.get(k) == self.payload.get(k) for k in conflict)), None)
            if existing is not None:
                if self.options.get('ignore_duplicates'):
                    return SimpleNamespace(data=[])
                existing.update(self.payload)
                result = existing
            else:
                result = {'id': str(uuid.uuid4()), **self.payload}
                rows.append(result)
            return SimpleNamespace(data=[copy.deepcopy(result)])
        selected = [row for row in rows if matches(row)]
        if self.operation == 'update':
            for row in selected:
                row.update(self.payload)
        return SimpleNamespace(data=copy.deepcopy(selected))


@pytest.fixture
def database(monkeypatch):
    database = Database()
    monkeypatch.setattr(settings, 'SUPABASE_URL', 'https://synthetic.supabase.co')
    monkeypatch.setattr(storage, '_client', lambda: database)
    return database


def stores():
    prefs = storage.SupabaseNotificationPreferencesStore()
    events = storage.SupabaseNotificationEventStore()
    deliveries = storage.SupabaseNotificationDeliveryStore()
    return prefs, events, deliveries


async def enqueue(dispatcher, sha='a', run='100'):
    return await dispatcher.store_event(
        service='checkout-api', environment='prod', pull_request='42', commit_sha=sha * 40,
        workflow_run_id=run, workflow_run_attempt=1, rule_id='checkout-db-pool-budget',
        rule_version=2, check_state='blocked', conclusion='failure', summary='Synthetic pool failure',
    )


def test_delivery_ids_are_stable_database_uuids():
    first = _delivery_id('synthetic-event', '2026-01-01T00:00:00Z')
    assert str(uuid.UUID(first)) == first
    assert first == _delivery_id('synthetic-event', '2026-12-05T00:00:00Z')


def test_queue_survives_restart_and_replay_does_not_send_again(database, monkeypatch):
    async def scenario():
        prefs, events, deliveries = stores()
        prefs.save(NotificationPreferences(enabled=True))
        first = await enqueue(NotificationDispatcher(prefs, deliveries, events))
        # New store instances have no caches and must reconstruct the database row.
        prefs, events, deliveries = stores()
        slack = MagicMock()
        slack.chat_postMessage.return_value = {'ts': '123.456'}
        dispatcher = NotificationDispatcher(prefs, deliveries, events, slack_webhook=slack)
        sent = await dispatcher.dispatch_pending(until=_now_iso())
        assert len(sent) == 1 and sent[0].state == DeliveryState.SENT
        assert sent[0].id == first.id
        prefs, events, deliveries = stores()
        replay = await enqueue(NotificationDispatcher(prefs, deliveries, events, slack_webhook=slack))
        assert replay.id == first.id and replay.state == DeliveryState.SENT
        assert await dispatcher.dispatch_pending(until=_now_iso()) == []
        slack.chat_postMessage.assert_called_once()
    monkeypatch.setattr(settings, 'SLACK_BOT_TOKEN', 'synthetic-token')
    asyncio.run(scenario())


@pytest.mark.parametrize('retrying', [False, True])
def test_two_workers_claim_each_delivery_once(database, monkeypatch, retrying):
    async def scenario():
        prefs, events, deliveries = stores()
        prefs.save(NotificationPreferences(enabled=True))
        first = await enqueue(NotificationDispatcher(prefs, deliveries, events))
        if retrying:
            first.state = DeliveryState.RETRYING
            first.next_retry_at = '2020-01-01T00:00:00+00:00'
            deliveries.upsert(first)
        slack = MagicMock()
        slack.chat_postMessage.return_value = {'ts': '123.456'}
        first_worker = NotificationDispatcher(prefs, deliveries, events, slack_webhook=slack)
        other_prefs, other_events, other_deliveries = stores()
        second_worker = NotificationDispatcher(other_prefs, other_deliveries, other_events, slack_webhook=slack)
        batches = await asyncio.gather(first_worker.dispatch_pending(until=_now_iso()),
                                       second_worker.dispatch_pending(until=_now_iso()))
        assert sum(len(batch) for batch in batches) == 1
        slack.chat_postMessage.assert_called_once()
    monkeypatch.setattr(settings, 'SLACK_BOT_TOKEN', 'synthetic-token')
    asyncio.run(scenario())


def test_expired_worker_lease_can_be_recovered(database):
    async def scenario():
        prefs, events, deliveries = stores()
        delivery = await enqueue(NotificationDispatcher(prefs, deliveries, events))
        assert deliveries.claim_pending(delivery.id, before=_now_iso())
        assert not deliveries.claim_pending(delivery.id, before=_now_iso())
        row = database.tables['notification_deliveries'][0]
        row['claimed_until'] = '2020-01-01T00:00:00+00:00'
        assert storage.SupabaseNotificationDeliveryStore().claim_pending(delivery.id, before=_now_iso())
    asyncio.run(scenario())


def test_newer_commit_is_not_suppressed_by_a_previous_sent_alert(database, monkeypatch):
    async def scenario():
        prefs, events, deliveries = stores()
        prefs.save(NotificationPreferences(enabled=True))
        slack = MagicMock()
        slack.chat_postMessage.return_value = {'ts': '123.456'}
        dispatcher = NotificationDispatcher(prefs, deliveries, events, slack_webhook=slack)
        older = await enqueue(dispatcher, 'a', '100')
        await dispatcher.dispatch_pending(until=_now_iso())
        newer = await enqueue(dispatcher, 'b', '200')
        assert newer.id != older.id and newer.state == DeliveryState.PENDING
        await dispatcher.dispatch_pending(until=_now_iso())
        assert slack.chat_postMessage.call_count == 2
    monkeypatch.setattr(settings, 'SLACK_BOT_TOKEN', 'synthetic-token')
    asyncio.run(scenario())


def test_failed_durable_save_returns_503_without_cache_success(database, monkeypatch):
    database.broken = True
    prefs, events, deliveries = stores()
    monkeypatch.setattr(guardrails, '_notification_prefs_store', prefs)
    monkeypatch.setattr(guardrails, '_notification_event_store', events)
    monkeypatch.setattr(guardrails, '_notification_delivery_store', deliveries)
    monkeypatch.setattr(settings, 'NOTIFICATION_SECRET', 'synthetic-secret')
    app = FastAPI()
    app.include_router(guardrails.router)
    with TestClient(app) as client:
        response = client.post('/api/guardrails/notifications/ingest',
            json={'service':'checkout-api','environment':'prod','commit_sha':'a'*40,
                  'rule_id':'checkout-db-pool-budget','check_state':'blocked'},
            headers={'X-Notification-Secret':'synthetic-secret'})
    assert response.status_code == 503
    assert not events._events and not deliveries._deliveries


@pytest.mark.parametrize('changes', [
    {'enabled': False}, {'service': 'another-service'},
    {'environment': 'staging'}, {'events': ['unavailable']},
])
def test_notification_subscriptions_prevent_unwanted_messages(database, monkeypatch, changes):
    async def scenario():
        prefs, events, deliveries = stores()
        prefs.save(NotificationPreferences(**{'enabled': True, **changes}))
        slack = MagicMock()
        dispatcher = NotificationDispatcher(prefs, deliveries, events, slack_webhook=slack)
        await enqueue(dispatcher)
        result = await dispatcher.dispatch_pending(until=_now_iso())
        assert result[0].state == DeliveryState.FAILED
        assert result[0].attempts == 0
        slack.chat_postMessage.assert_not_called()
    monkeypatch.setattr(settings, 'SLACK_BOT_TOKEN', 'synthetic-token')
    asyncio.run(scenario())


def test_slack_regex_fallback_removes_secrets_and_keeps_capacity_math(monkeypatch):
    from app.guardrails import notifications
    monkeypatch.setattr(notifications, '_SANITIZER', False)
    text = ('password=SyntheticSecret123 Bearer SyntheticToken12345678 '
            'AKIAIOSFODNN7EXAMPLE synthetic@example.com 10.1.2.3 '
            '17 x 15 = 255 > 160')
    sanitized = notifications._sanitize_for_slack(text, None)
    for value in ('SyntheticSecret123', 'SyntheticToken12345678', 'AKIAIOSFODNN7EXAMPLE',
                  'synthetic@example.com', '10.1.2.3'):
        assert value not in sanitized
    assert '17 x 15 = 255 > 160' in sanitized


def test_storage_failure_during_dispatch_preserves_recoverable_lease(database, monkeypatch):
    async def scenario():
        prefs, events, deliveries = stores()
        prefs.save(NotificationPreferences(enabled=True))
        dispatcher = NotificationDispatcher(prefs, deliveries, events)
        delivery = await enqueue(dispatcher)
        monkeypatch.setattr(prefs, 'load', MagicMock(side_effect=storage.NotificationStorageError('offline')))
        with pytest.raises(storage.NotificationStorageError):
            await dispatcher.dispatch_pending(until=_now_iso())
        saved = storage.SupabaseNotificationDeliveryStore().get(delivery.id)
        assert saved.state == DeliveryState.RETRYING
        assert saved.claimed_until is not None
        assert saved.attempts == 0
    asyncio.run(scenario())


def test_background_worker_uses_the_http_route_stores(monkeypatch):
    # Client construction is local. No provider calls or messages are permitted.
    monkeypatch.setattr(settings, 'SUPABASE_URL', 'https://synthetic.supabase.co')
    monkeypatch.setattr(settings, 'SUPABASE_KEY', 'synthetic-key')
    monkeypatch.setattr(settings, 'SLACK_BOT_TOKEN', '')
    from app.main import app
    from app.routes import experiences
    monkeypatch.setattr(experiences, '_get_library', AsyncMock(return_value=None))
    monkeypatch.setattr(settings, 'SLACK_BOT_TOKEN', 'synthetic-token')
    ready = threading.Event()
    shared = []
    async def dispatch(dispatcher, **kwargs):
        shared.append(dispatcher.prefs_store is guardrails._notification_prefs_store
                      and dispatcher.event_store is guardrails._notification_event_store
                      and dispatcher.delivery_store is guardrails._notification_delivery_store)
        ready.set()
        return []
    monkeypatch.setattr(NotificationDispatcher, 'dispatch_pending', dispatch)
    with TestClient(app):
        assert ready.wait(1), 'The background worker did not start'
    assert shared and all(shared)
