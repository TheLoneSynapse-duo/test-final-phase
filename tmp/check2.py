import sys
sys.path.insert(0, "backend")

from app.guardrails.notifications import (
    MemoryPreferencesStore,
    MemoryDeliveryStore,
    MemoryEventStore,
    NotificationPreferences,
    NotificationDelivery,
    CheckEvent,
    _event_id,
    _delivery_id,
)

# 5) Check MemoryEventStore exists (or not)
try:
    from app.guardrails.notifications import MemoryEventStore
    print("MemoryEventStore exists")
    es = MemoryEventStore()
    print("event store created")
except ImportError as e:
    print("MemoryEventStore NOT found:", e)
except Exception as e:
    print("MemoryEventStore error:", e)

# 6) Delivery store tests
ds = MemoryDeliveryStore()
d = NotificationDelivery(
    id="d1",
    event_id="e1",
    service="svc",
    environment="env",
    channel="guardrail",
    state="pending",
    attempts=0,
    created_at="2026-01-01T00:00:00+00:00",
    updated_at="2026-01-01T00:00:00+00:00",
)
ds.upsert(d)
print("upsert ok, get:", ds.get("d1").id)

pending = ds.list_pending()
print("pending count:", len(pending), "ids:", [p.id for p in pending])

d2 = ds.get("d1")
d2.state = "retrying"
d2.next_retry_at = "2026-01-01T00:01:00+00:00"
ds.upsert(d2)
print("retrying pending:", len(ds.list_pending()))

# 7) CheckEvent fields
e = CheckEvent(
    service="svc",
    environment="env",
    commit_sha="abc123def456" * 4,
    rule_id="rule",
    rule_version=2,
    check_state="blocked",
    summary="summary",
    offending_file="deploy/prod/checkout-api/deployment.yaml",
    offending_line=17,
    calculation="17 × 15 = 255 > 160, over by 95",
    suggested_math="9",
    suggested_setting="DB_POOL_SIZE",
    allocation=9,
    peak_pods=13,
    timestamp="2026-01-01T00:00:00+00:00",
    event_id=_event_id("svc","env","abc123def456"*4,"rule",2,"blocked"),
)
print("CheckEvent fields:", e.service, e.rule_id, e.rule_version, e.check_state, e.offending_file, e.offending_line)
print("CheckEvent.event_id:", e.event_id)
print("CheckEvent has not None fields:", [k for k in ["id","event_id","created_at"] if getattr(e, k, None) is not None])
