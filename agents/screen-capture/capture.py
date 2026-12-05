#!/usr/bin/env python3
"""Screen capture agent.

The frame never leaves this machine. It is OCR'd and redacted locally, the
masked image is kept local (not uploaded), and only the redacted text is posted
to ``POST /api/events/text`` with ``source=screen``.

If OCR fails, or redaction cannot complete safely, the capture is discarded and
the reason is printed — nothing is uploaded and no model sees the raw screen.
"""
import asyncio
import os
import sys
from typing import Optional

import httpx

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'backend'))

from app.services.screen_capture import ScreenCaptureAgent, KeystrokeTriggeredCapture
from app.services.privacy_pipeline import PrivacyPipeline, RedactionError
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


def text_event_url() -> str:
    return f"{api_base_url()}/api/events/text"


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


async def send_redacted_text(redacted_text: str):
    """Post only sanitized OCR text; the image bytes stay in this process."""
    global _active_incident_id

    if not (redacted_text or "").strip():
        print("Nothing to send: redaction produced no text.")
        return

    async with httpx.AsyncClient() as client:
        incident_id = await resolve_incident_id(client)
        if not incident_id:
            return

        params = {
            'incident_id': incident_id,
            'content': redacted_text,
            'source': 'screen',
            'actor': 'screen-ocr',
        }

        try:
            response = await client.post(
                text_event_url(),
                params=params,
                timeout=60.0,
            )
        except Exception as e:
            print(f"Failed to send redacted screen text: {e}")
            return

        if response.status_code == 200:
            payload = response.json()
            print(
                f"Sent redacted screen text to incident {incident_id}: "
                f"{len(payload.get('events', []))} event(s), "
                f"{'prediction attached' if payload.get('prediction') else 'no prediction'}"
            )
            return

        # A resolved or deleted incident should not wedge every later capture.
        _active_incident_id = None
        print(
            f"API error {response.status_code} from {text_event_url()}: "
            f"{response.text[:300]}"
        )


async def main():
    privacy = PrivacyPipeline()

    async def on_capture(image_bytes: bytes):
        print("Processing screen capture locally (OCR + redaction)...")
        try:
            redacted_text, _masked_local_only = await asyncio.to_thread(
                privacy.process_screen_capture, image_bytes
            )
        except RedactionError as exc:
            print(f"Capture discarded: {exc}")
            return
        print(f"Redacted text length: {len(redacted_text)}")
        # Only the sanitized text is outbound; the frame is never uploaded.
        await send_redacted_text(redacted_text)

    mode = os.environ.get('CAPTURE_MODE', 'interval')
    print(f"Captures are processed locally; redacted text goes to {text_event_url()}")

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
