"""End-to-end reviewed advice contracts, with no real provider calls or messages."""
import asyncio
import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import settings
from app.models.event import Event, EventType, EventSource
from app.models.experience import ExperienceCreate
from app.routes import experiences
from app.services.experience_advisor import ExperienceAdvisor, REVIEWS, WARNINGS, CONTEXTS
from app.services.experience_library import ExperienceLibrary, ExperienceStorageError, DEMO_EXPERIENCES
from app.services.embedding_service import MODE_API, MODE_LEXICAL
from app.services.event_pipeline import EventPipeline
from app.websocket.manager import ws_manager

INCIDENT = str(uuid4())
ACTION = "Increase PostgreSQL database connection pool size during rollout to clear connection exhaustion"
OBSERVATIONS = ["Database connection pool exhaustion during rollout; connections exceed reserved budget"]


@pytest.fixture
def setup(monkeypatch):
    for name in ("SUPABASE_URL", "SUPABASE_KEY", "SUPABASE_SERVICE_KEY", "GEMINI_API_KEY", "SLACK_BOT_TOKEN"):
        monkeypatch.setattr(settings, name, "")
    monkeypatch.setattr(settings, "EXPERIENCE_REVIEW_SECRET", "synthetic-review-key")
    library = ExperienceLibrary()
    advisor = ExperienceAdvisor(library)
    monkeypatch.setattr(experiences, "_library", library)
    monkeypatch.setattr(experiences, "_advisor", advisor)
    monkeypatch.setattr(experiences, "_seed_done", True)
    lesson = copy.deepcopy(DEMO_EXPERIENCES[0])
    lesson["source"]["author"] = "Synthetic reviewer fixture"
    lesson["source"]["reference"] = "synthetic-test-report"
    exp = asyncio.run(library.create_experience(ExperienceCreate(**lesson)))
    app = FastAPI()
    app.include_router(experiences.router)
    with TestClient(app) as client:
        yield client, advisor, exp


def approve(client, exp, **overrides):
    body = dict(reviewer="Synthetic team lead", service="checkout-api", environment="prod", approved=True)
    body.update(overrides)
    return client.put(f"/api/experiences/{exp.id}/review", json=body,
                      headers={"X-Experience-Review-Key": "synthetic-review-key"})


def scope(client, **overrides):
    body = dict(service="checkout-api", environment="prod", technology_tags=["postgresql"], enabled=True)
    body.update(overrides)
    response = client.put(f"/api/experiences/advisor/incidents/{INCIDENT}/context", json=body)
    assert response.status_code == 200
    return response.json()


def match(advisor, action=ACTION, observations=OBSERVATIONS):
    return asyncio.run(advisor.match(INCIDENT, action, observations))


def test_import_approve_live_match_feedback_and_reload(setup):
    client, advisor, exp = setup
    lesson = client.get(f"/api/experiences/{exp.id}/export").json()["experience"]
    lesson.update(title="Imported synthetic database lesson", verification_status="verified", review_status="approved")
    preview = client.post("/api/experiences/import/preview", json={"experiences": [lesson]}).json()
    imported = client.post("/api/experiences/import/confirm", json={"experiences": preview["experiences"]}).json()
    imported_id = imported["imported_ids"][0]
    saved = asyncio.run(advisor.library.get_experience(imported_id))
    assert client.get(f"/api/experiences/{imported_id}/review").json()["status"] == "pending"
    scope(client)
    assert match(advisor) == []
    assert approve(client, saved).status_code == 200
    warnings = match(advisor)
    assert len(warnings) == 1
    warning = warnings[0]
    assert warning["advisory_only"] is True
    assert warning["similarity"] is None
    assert "keyword fallback" in warning["match_mode"]
    assert warning["source"]["author"] == saved.source.author
    assert warning["evidence"] and warning["prevention_checklist"]
    assert match(advisor) == []
    url = f"/api/experiences/advisor/warnings/{warning['id']}/feedback"
    assert client.post(url, json={"value": "irrelevant"}).status_code == 200
    assert match(advisor) == []
    reloaded = client.get(f"/api/experiences/advisor/incidents/{INCIDENT}/warnings").json()
    assert reloaded[0]["feedback"] == "irrelevant"
    assert reloaded[0]["review_state"] == "approved"
    assert client.post(url, json={"value": "useful"}).json()["feedback"] == "useful"
    assert client.post(url, json={"value": "auto-block"}).status_code == 422


@pytest.mark.parametrize("changes", [dict(service="inventory"), dict(environment="staging"),
    dict(technology_tags=["redis"]), dict(enabled=False)])
def test_wrong_scope_technology_and_disabled_do_not_warn(setup, changes):
    client, advisor, exp = setup
    assert approve(client, exp).status_code == 200
    scope(client, **changes)
    assert match(advisor) == []


def test_generic_action_and_unrelated_incident_do_not_warn(setup):
    client, advisor, exp = setup
    approve(client, exp)
    scope(client)
    assert match(advisor, "Update checkout-api service in prod", []) == []
    assert match(advisor, "Rotate frontend image assets and improve CSS", []) == []
    assert match(advisor, "Update checkout-api service in prod", OBSERVATIONS) == []


def test_pending_revoked_and_edited_lessons_are_excluded(setup):
    client, advisor, exp = setup
    scope(client)
    assert match(advisor) == []
    approve(client, exp)
    assert len(match(advisor)) == 1
    assert approve(client, exp, approved=False).json()["status"] == "revoked"
    assert match(advisor) == []
    assert asyncio.run(advisor.warnings(INCIDENT))[0]["review_state"] == "revoked"
    approve(client, exp)
    client.put(f"/api/experiences/{exp.id}", json={"evidence": "Changed evidence requires review again"})
    assert client.get(f"/api/experiences/{exp.id}/review").json()["status"] == "stale"
    assert match(advisor) == []
    assert asyncio.run(advisor.warnings(INCIDENT))[0]["review_state"] == "stale"


def test_review_requires_key_and_evidence_and_nonblank_reviewer(setup, monkeypatch):
    client, advisor, exp = setup
    body = dict(reviewer="Reviewer", service="checkout-api", environment="prod", approved=True)
    url = f"/api/experiences/{exp.id}/review"
    assert client.put(url, json=body).status_code == 403
    assert client.put(url, json=body, headers={"X-Experience-Review-Key": "bad-key"}).status_code == 403
    assert approve(client, exp, reviewer="  ").status_code == 422
    client.put(f"/api/experiences/{exp.id}", json={"evidence": None})
    assert approve(client, exp).status_code == 422
    monkeypatch.setattr(settings, "EXPERIENCE_REVIEW_SECRET", "")
    assert approve(client, exp).status_code == 503


def test_redaction_precedes_embedding_snapshot_and_warning(setup, monkeypatch):
    client, advisor, exp = setup
    secret = "SyntheticOnlyPassword123"
    client.put(f"/api/experiences/{exp.id}", json={"evidence": f"Database pool exhaustion password={secret}"})
    captured = []
    async def embed(text, task_type="retrieval_document"):
        captured.append(text)
        return [1.0, 0.0], MODE_LEXICAL, "synthetic"
    monkeypatch.setattr(advisor, "_embed", embed)
    assert approve(client, exp).status_code == 200
    scope(client)
    warnings = match(advisor, ACTION + f" password={secret}")
    assert warnings
    assert secret not in str(captured)
    assert secret not in str(advisor.local)


@pytest.mark.parametrize("model,mode,vector,expected", [
    ("model-a", MODE_API, [1.0, 0.0], True),
    ("model-a", MODE_API, [0.0, 1.0], False),
    ("model-b", MODE_API, [0.0, 1.0], True),
    ("model-a", MODE_LEXICAL, [0.0, 1.0], True),
])
def test_semantic_scores_require_same_embedding_space(setup, monkeypatch, model, mode, vector, expected):
    client, advisor, exp = setup
    monkeypatch.setattr(advisor, "_embed", AsyncMock(return_value=([1.0, 0.0], MODE_API, "model-a")))
    approve(client, exp)
    scope(client)
    monkeypatch.setattr(advisor, "_embed", AsyncMock(return_value=(vector, mode, model)))
    result = match(advisor)
    assert bool(result) is expected
    if result:
        assert (result[0]["similarity"] is not None) is (model == "model-a" and mode == MODE_API)


def test_atomic_insert_restart_feedback_and_storage_failure(setup, monkeypatch):
    client, advisor, exp = setup
    db = {REVIEWS: {}, WARNINGS: {}, CONTEXTS: {}}
    class Query:
        def __init__(self, table):
            self.table = table; self.filters = {}; self.row = None; self.ignore = False
        def select(self, *_): return self
        def eq(self, key, value): self.filters[key] = value; return self
        def upsert(self, row, **options):
            self.row = copy.deepcopy(row); self.ignore = options.get("ignore_duplicates"); return self
        def execute(self):
            if self.row is not None:
                if self.ignore and self.row["id"] in db[self.table]:
                    return SimpleNamespace(data=[])
                db[self.table][self.row["id"]] = self.row
                return SimpleNamespace(data=[copy.deepcopy(self.row)])
            return SimpleNamespace(data=[copy.deepcopy(r) for r in db[self.table].values()
                if all(r.get(k) == v for k, v in self.filters.items())])
    # Experience content remains in the fixture library; only advisor tables use this DB contract.
    original_get = advisor.library.get_experience
    monkeypatch.setattr(advisor.library, "get_experience", original_get)
    monkeypatch.setattr(advisor.library, "_get_client", lambda: SimpleNamespace(table=Query))
    monkeypatch.setattr(advisor.library, "get_experience", AsyncMock(return_value=exp))
    approve(client, exp); scope(client)
    async def concurrent():
        return await asyncio.gather(advisor.match(INCIDENT, ACTION, OBSERVATIONS), advisor.match(INCIDENT, ACTION, OBSERVATIONS))
    results = asyncio.run(concurrent())
    assert sum(len(r) for r in results) == 1
    replacement = ExperienceAdvisor(advisor.library)
    warning = asyncio.run(replacement.warnings(INCIDENT))[0]
    asyncio.run(replacement.feedback(warning["id"], "useful"))
    assert asyncio.run(advisor.warnings(INCIDENT))[0]["feedback"] == "useful"
    class Broken:
        def table(self, *_): raise RuntimeError("Synthetic database unavailable")
    monkeypatch.setattr(advisor.library, "_get_client", lambda: Broken())
    assert client.get(f"/api/experiences/advisor/incidents/{INCIDENT}/warnings").status_code == 503
    assert approve(client, exp).status_code == 503


@pytest.mark.parametrize("text_path", [False, True])
def test_pipeline_records_advisory_and_broadcasts_without_enforcement(setup, monkeypatch, text_path):
    client, advisor, exp = setup
    approve(client, exp); scope(client)
    pipeline = EventPipeline.__new__(EventPipeline)
    event = Event(incident_id=UUID(INCIDENT), type=EventType.ACTION, source=EventSource.SLACK,
                  content=ACTION, actor="synthetic-engineer")
    pipeline.memory = SimpleNamespace(create_event=AsyncMock(return_value=event), get_events=AsyncMock(return_value=[event]),
                                      get_incident=AsyncMock(return_value=SimpleNamespace(status="active")))
    pipeline.embedding = SimpleNamespace(get_embedding=AsyncMock(return_value=[1.0, 0.0]))
    pipeline.warning_system = SimpleNamespace(check_for_warnings=AsyncMock(return_value=None))
    pipeline.gemini = SimpleNamespace(extract_events_from_text=AsyncMock(return_value=[SimpleNamespace(
        actor="synthetic-engineer", content=ACTION, type=EventType.ACTION, confidence=0.95, references_prior_event=None,
    )]))
    pipeline._post_warning_to_slack = AsyncMock()
    broadcast = AsyncMock()
    monkeypatch.setattr(ws_manager, "broadcast_to_incident", broadcast)
    def process():
        return asyncio.run(pipeline.process_text_event(UUID(INCIDENT), ACTION) if text_path
                           else pipeline.process_event(UUID(INCIDENT), ACTION, EventType.ACTION))
    result = process()
    assert len(result["events"]) == 1
    assert len(result["experience_warnings"]) == 1
    assert result["warnings"] == []
    assert broadcast.call_args.args[1]["type"] == "experience_warning"
    assert "advisory only" in pipeline._post_warning_to_slack.call_args.args[0]
    monkeypatch.setattr(advisor, "match", AsyncMock(side_effect=ExperienceStorageError("Synthetic outage")))
    result = process()
    assert len(result["events"]) == 1
    assert result["experience_warnings"] == []
    assert broadcast.call_args.args[1]["type"] == "experience_advisor_status"


@pytest.mark.parametrize("incident", [None, SimpleNamespace(status="resolved")])
def test_resolved_or_missing_incident_never_emits_new_advice(setup, incident):
    _, advisor, _ = setup
    pipeline = EventPipeline.__new__(EventPipeline)
    pipeline.memory = SimpleNamespace(get_incident=AsyncMock(return_value=incident))
    result = asyncio.run(pipeline._experience_advice(UUID(INCIDENT), SimpleNamespace(content=ACTION), []))
    assert result == []
    assert not advisor.local[WARNINGS]


@pytest.mark.parametrize("delivery", ["pipeline", "warning", "co_responder"])
def test_slow_channel_delivery_keeps_the_event_loop_responsive(monkeypatch, delivery):
    import threading
    from app.services import event_pipeline
    from app.services import slack_listener
    released = threading.Event()
    outcome = []
    def send(**kwargs):
        outcome.append(released.wait(timeout=0.5))
    monkeypatch.setattr(settings, "SLACK_BOT_TOKEN", "synthetic-token")
    module = event_pipeline if delivery == "pipeline" else slack_listener
    monkeypatch.setattr(module, "WebClient", lambda **_: SimpleNamespace(chat_postMessage=send))
    async def check():
        if delivery == "pipeline":
            pipeline = EventPipeline.__new__(EventPipeline)
            call = pipeline._post_to_slack("Synthetic advice")
        else:
            listener = slack_listener.SlackListener.__new__(slack_listener.SlackListener)
            method = listener.post_warning_to_channel if delivery == "warning" else listener.post_co_responder_to_channel
            call = method("Synthetic advice", "synthetic-channel")
        task = asyncio.create_task(call)
        await asyncio.sleep(0.02)
        released.set()
        await task
    asyncio.run(check())
    assert outcome == [True]
