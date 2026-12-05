import sys
sys.path.insert(0, "backend")
from app.guardrails.notifications import (
    MemoryPreferencesStore,
    MemoryDeliveryStore,
    NotificationPreferences,
    NotificationDelivery,
    CheckEvent,
    _event_id,
    _delivery_id,
    _build_message,
    _sanitize_for_slack,
    NotificationDispatcher,
)
import json

# 1) Correct MemoryPreferencesStore usage
s = MemoryPreferencesStore()
p = s.load()
print("load ok:", p.enabled, p.service, p.events[:3])

# Save via instance method (not class call)
s.save(p)
p2 = s.load()
print("save+reload ok, equal:", p == p2)

# 2) CheckEvent with event_id
e = CheckEvent(
    service="svc",
    environment="env",
    commit_sha="abc123def456" * 4,
    rule_id="rule",
    rule_version=2,
    check_state="blocked",
    summary="test",
    timestamp="2026-01-01T00:00:00+00:00",
    event_id=_event_id("svc","env","abc123def456"*4,"rule",2,"blocked"),
)
print("event_id present:", getattr(e, "event_id", None) is not None, e.event_id)

# 3) Reconstruct
def _reconstruct_event(delivery): return None
from app.guardrails.notifications import _reconstruct_event as r
print("_reconstruct_event exists, returns:", r.__name__)

# 4) Sanitize
raw = "password=supersecret123 DB_POOL_SIZE=\"17\" Bearer abcd1234efgh5678 AKIA1234567890ABCDEF test@example.com 10.0.0.1"
clean = _sanitize_for_slack(raw, e)
print("sanitized:", clean)
assert "supersecret123" not in clean
assert "DB_POOL_SIZE" in clean  # pool size should be preserved
assert "10.0.0.1" not in clean
print("sanitize checks pass")
