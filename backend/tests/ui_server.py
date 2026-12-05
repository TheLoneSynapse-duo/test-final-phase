"""Local-only browser test host. Uses real feature routes and no external services."""

import os
import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

for name in (
    "SUPABASE_URL", "SUPABASE_KEY", "SUPABASE_SERVICE_KEY", "GEMINI_API_KEY",
    "SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "SLACK_SIGNING_SECRET",
):
    os.environ[name] = ""

state = Path(tempfile.mkdtemp(prefix="dejavu-ui-test-"))
(state / "rules").mkdir()
for path in (Path(__file__).resolve().parents[2] / ".dejavu/rules").glob("*.json"):
    shutil.copy(path, state / "rules" / path.name)
os.environ["DEJAVU_RULE_DIR"] = str(state / "rules")
os.environ["DEJAVU_DRAFT_DIR"] = str(state / "drafts")

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from app.routes import experiences, guardrails
from app.config import settings
from app.models.event import Event, EventType, EventSource
from app.services.event_pipeline import EventPipeline
from app.websocket.manager import ws_manager

settings.EXPERIENCE_REVIEW_SECRET = "synthetic-browser-review-key"
INCIDENT = "572b4ab7-dc7a-41d3-b393-9146ce87db71"
incident = {"id": INCIDENT, "title": "Synthetic connection pool incident", "status": "active",
            "started_at": "2026-12-05T10:00:00Z", "warning_count": 0}
recorded_events = []


async def save_event(data):
    event = Event(**{k: v for k, v in data.items() if k != "references_prior_event"})
    recorded_events.append(event)
    return event


# Production pipeline and advisor, deterministic external-provider boundaries only.
pipeline = EventPipeline.__new__(EventPipeline)
pipeline.memory = SimpleNamespace(create_event=save_event, get_events=AsyncMock(side_effect=lambda _: list(recorded_events)),
                                  get_incident=AsyncMock(return_value=SimpleNamespace(status="active")))
pipeline.embedding = SimpleNamespace(get_embedding=AsyncMock(return_value=[1.0, 0.0]))
pipeline.warning_system = SimpleNamespace(check_for_warnings=AsyncMock(return_value=None))
pipeline.prediction_service = SimpleNamespace(generate_prediction=AsyncMock(return_value=None))
pipeline._post_warning_to_slack = AsyncMock()

app = FastAPI()
app.include_router(experiences.router)
app.include_router(guardrails.router)


@app.get("/api/incidents/")
async def incidents():
    return [incident]


@app.get("/api/incidents/{incident_id}")
async def get_incident(incident_id: str):
    return incident


@app.get("/api/events/incident/{incident_id}")
async def get_events(incident_id: str):
    return [e.model_dump(mode="json") for e in recorded_events]


@app.get("/api/predictions/incident/{incident_id}")
async def predictions(incident_id: str):
    return []


@app.post("/test/action")
async def action():
    result = await pipeline.process_event(UUID(INCIDENT),
        "Increase PostgreSQL database connection pool size during rollout to clear connection exhaustion",
        EventType.ACTION, EventSource.SLACK, "synthetic-engineer")
    return {"warnings": result.get("experience_warnings", [])}


@app.get("/health")
async def health():
    return {"status": "healthy", "config": {}}


@app.websocket("/ws/{client_id}")
async def websocket(client_id: str, websocket: WebSocket):
    await ws_manager.connect(websocket, client_id)
    try:
        while True:
            data = await websocket.receive_json()
            if data.get("action") == "subscribe_incident":
                await ws_manager.subscribe_to_incident(websocket, data["incident_id"])
    except WebSocketDisconnect:
        await ws_manager.disconnect(websocket, client_id)
