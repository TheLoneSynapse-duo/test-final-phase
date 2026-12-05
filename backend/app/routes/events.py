import asyncio
import logging

from fastapi import APIRouter, HTTPException, UploadFile, File, Form
from typing import List, Optional
from uuid import UUID

from ..models.event import Event, EventCreate, EventType, EventSource
from ..services.incident_memory import IncidentMemory
from ..services.event_pipeline import EventPipeline
from ..websocket.manager import ws_manager

router = APIRouter(prefix="/api/events", tags=["events"])

memory = IncidentMemory()
pipeline = EventPipeline()
logger = logging.getLogger(__name__)


async def _ingest_screen_text(
    incident_id: UUID,
    text: str,
    source: EventSource,
    actor: Optional[str] = None,
) -> List[Event]:
    """Save OCR text from a screen frame as incident events.

    PrivacyPipeline redacts the text first (defence in depth when the frame was
    OCR'd here rather than by the local capture agent), then the text pipeline
    classifies it. That classifier already falls back to a heuristic, so a
    readable frame still lands as events instead of an empty capture.
    """
    try:
        redacted, _ = await asyncio.to_thread(pipeline.privacy.redact_text, text)
    except Exception:
        logger.exception("Privacy redaction failed for screen capture")
        return []

    content = (redacted or "").strip()
    if not content:
        return []

    try:
        result = await pipeline.process_text_event(
            incident_id=incident_id,
            content=content,
            source=source,
            actor=actor or "screen-ocr",
        )
    except Exception:
        logger.exception("Screen text pipeline failed")
        return []

    events = list(result.get("events") or [])
    if not events:
        logger.warning("Screen OCR text produced no events for incident %s", incident_id)
    return events


@router.post("/text")
async def create_text_event(
    incident_id: UUID,
    content: str,
    source: EventSource = EventSource.SLACK,
    actor: Optional[str] = None,
):
    result = await pipeline.process_text_event(
        incident_id=incident_id,
        content=content,
        source=source,
        actor=actor,
    )

    events = result.get("events", [])
    prediction = result.get("prediction", None)

    for event in events:
        await ws_manager.send_event(
            str(incident_id), event.model_dump(mode="json")
        )

    return {
        "events": [e.model_dump(mode="json") for e in events],
        "prediction": prediction,
    }


@router.post("/image")
async def create_image_event(
    incident_id: UUID,
    image: UploadFile = File(...),
    source: EventSource = EventSource.SCREEN,
    actor: Optional[str] = None,
    redacted_text: Optional[str] = Form(None),
):
    """Accept a screen frame, but never use its pixels as model context.

    The frame is OCR'd and redacted here (the local capture agent already did the
    same before uploading). Only sanitized text is classified, embedded and
    stored; the image bytes are discarded after local processing.
    """
    image_data = await image.read()

    text = (redacted_text or "").strip()
    if text:
        try:
            text, _ = await asyncio.to_thread(pipeline.privacy.redact_text, text)
        except Exception:
            logger.exception("Redaction of supplied screen text failed")
            raise HTTPException(
                status_code=422,
                detail="screen text could not be redacted safely; nothing was sent",
            )
        events = await _ingest_screen_text(incident_id, text, source, actor)
        prediction = None
    else:
        result = await pipeline.process_image_event(
            incident_id=incident_id,
            image_data=image_data,
            source=source,
            actor=actor,
        )
        if result.get("error"):
            raise HTTPException(status_code=422, detail=result["error"])
        events = list(result.get("events") or [])
        prediction = None

    for event in events:
        await ws_manager.send_event(
            str(incident_id), event.model_dump(mode="json")
        )

    return {
        "events": [e.model_dump(mode="json") for e in events],
        "prediction": prediction,
    }


@router.get("/incident/{incident_id}", response_model=List[Event])
async def get_events_for_incident(
    incident_id: UUID,
    event_type: Optional[EventType] = None,
):
    return await memory.get_events(incident_id, event_type)


@router.get("/incident/{incident_id}/analysis")
async def get_ai_analysis(incident_id: UUID):
    try:
        analysis = await pipeline.get_ai_analysis(incident_id)
        return {"analysis": analysis}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Analysis failed: {str(e)}")
