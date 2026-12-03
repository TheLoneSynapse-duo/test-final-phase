#!/usr/bin/env python3
"""Screen capture agent.

Captures the screen, redacts sensitive text locally, then posts the sanitised
frame to ``POST /api/events/image``.

Note on the request shape: that endpoint declares ``incident_id: UUID`` and
``source: EventSource`` as bare scalars, so FastAPI binds them to the *query
string* even for a multipart upload. Passing them as form fields leaves the
required query parameter missing, which the API answers with 422. The redacted
OCR text, by contrast, is a real ``Form`` field and rides in the multipart body
so the backend can record it when Gemini Vision returns no events.
"""
import asyncio
import os
import sys
from typing import Optional

import httpx

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'backend'))

from app.services.screen_capture import ScreenCaptureAgent, KeystrokeTriggeredCapture
from app.services.privacy_pipeline import PrivacyPipeline
from app.services.gemini_service import GeminiService
from app.services.embedding_service import EmbeddingService
from app.services.event_pipeline import EventPipeline
from app.config import settings


# settings.HOST defaults to the wildcard address for uvicorn's benefit; it is
# not something a client can dial, so talk to loopback instead.
_WILDCARD_HOSTS = {"0.0.0.0", "::", "[::]", ""}

# The newest active incident, looked up once and reused for every capture.
_active_incident_id: Optional[str] = None


def api_base_url() -> str:
    host = (settings.HOST or "").strip()
    if host in _WILDCARD_HOSTS:
        host = "127.0.0.1"
    return f"http://{host}:{settings.PORT}"


def incidents_url() -> str:
    # Trailing slash: the router path is "/api/incidents/", and without it the
    # request is answered with a redirect instead of the list.
    return f"{api_base_url()}/api/incidents/"


def image_event_url() -> str:
    return f"{api_base_url()}/api/events/image"


async def resolve_incident_id(client: httpx.AsyncClient) -> Optional[str]:
    """DEFAULT_INCIDENT_ID, or else the newest incident whose status is active."""
    global _active_incident_id

    configured = (os.environ.get('DEFAULT_INCIDENT_ID') or "").strip()
    if configured:
        return configured

    if _active_incident_id:
        return _active_incident_id

    try:
        response = await client.get(
            incidents_url(),
            params={'status': 'active'},
            timeout=10.0,
        )
        response.raise_for_status()
        incidents = response.json()
    except Exception as e:
        print(f"Could not look up an active incident: {e}")
        return None

    # The API already returns incidents newest-first.
    for incident in incidents if isinstance(incidents, list) else []:
        if incident.get('status') == 'active' and incident.get('id'):
            _active_incident_id = incident['id']
            print(
                f"Attaching captures to active incident {_active_incident_id} "
                f"({incident.get('title', 'untitled')})"
            )
            return _active_incident_id

    print(
        "No active incident found. Start one in the dashboard, or set "
        "DEFAULT_INCIDENT_ID to pin a specific incident."
    )
    return None


async def send_to_api(image_bytes: bytes, redacted_text: str = ""):
    global _active_incident_id

    async with httpx.AsyncClient() as client:
        incident_id = await resolve_incident_id(client)
        if not incident_id:
            return

        files = {'image': ('capture.png', image_bytes, 'image/png')}
        params = {
            'incident_id': incident_id,
            'source': 'screen',
        }
        data = {'redacted_text': redacted_text or ''}

        try:
            # Generous timeout: the backend may fall back to OCR + Presidio +
            # classification on this frame when Gemini Vision finds nothing.
            response = await client.post(
                image_event_url(),
                params=params,
                data=data,
                files=files,
                timeout=60.0,
            )
        except Exception as e:
            print(f"Failed to send to API: {e}")
            return

        if response.status_code == 200:
            payload = response.json()
            print(
                f"Sent capture to incident {incident_id}: "
                f"{len(payload.get('events', []))} event(s), "
                f"{'prediction attached' if payload.get('prediction') else 'no prediction'}"
            )
            return

        # A resolved or deleted incident should not wedge every later capture.
        _active_incident_id = None
        print(
            f"API error {response.status_code} from {image_event_url()}: "
            f"{response.text[:300]}"
        )


async def main():
    privacy = PrivacyPipeline()

    async def on_capture(image_bytes: bytes):
        print("Processing screen capture...")
        redacted_text, sanitized_image = privacy.process_screen_capture(image_bytes)
        print(f"Redacted text length: {len(redacted_text)}")
        # Send the sanitised frame plus the locally redacted OCR text, which the
        # backend records as an event when Gemini Vision returns an empty list.
        await send_to_api(sanitized_image, redacted_text)

    mode = os.environ.get('CAPTURE_MODE', 'interval')
    print(f"Posting captures to {image_event_url()}")

    if mode == 'keystroke':
        agent = KeystrokeTriggeredCapture(
            on_capture=on_capture,
            enabled=True,
        )
        await agent.start()
        print("Keystroke-triggered capture running. Press Ctrl+C to stop.")
        try:
            while True:
                await asyncio.sleep(1)
        except KeyboardInterrupt:
            await agent.stop()
    else:
        agent = ScreenCaptureAgent(
            on_capture=on_capture,
            interval=settings.SCREEN_CAPTURE_INTERVAL,
            enabled=True,
        )
        await agent.start()
        print(f"Interval capture running (every {settings.SCREEN_CAPTURE_INTERVAL}s). Press Ctrl+C to stop.")
        try:
            while True:
                await asyncio.sleep(1)
        except KeyboardInterrupt:
            await agent.stop()


if __name__ == '__main__':
    asyncio.run(main())
