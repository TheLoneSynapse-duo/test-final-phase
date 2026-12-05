"""Local-only browser test host. Uses real feature routes and no external services."""

import os
import shutil
import tempfile
from pathlib import Path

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

app = FastAPI()
app.include_router(experiences.router)
app.include_router(guardrails.router)


@app.get("/api/incidents/")
async def incidents():
    return []


@app.get("/health")
async def health():
    return {"status": "healthy", "config": {}}


@app.websocket("/ws/{client_id}")
async def websocket(client_id: str, websocket: WebSocket):
    await websocket.accept()
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
