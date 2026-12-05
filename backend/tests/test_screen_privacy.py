"""Screen privacy: the real redactor, and a text-only outbound path.

These tests exercise the shipping implementations — `PrivacyPipeline` for
redaction and `EventPipeline.process_image_event` for the screen flow — not
stand-ins, and assert that credential strings, email/phone/IP data and image
bytes never reach a model, an embedding or stored event content.
"""

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.privacy_pipeline import PrivacyPipeline, RedactionError  # noqa: E402

SECRETS = {
    "password_value": "Sup3rS3cret!",
    "quoted_password": "hunter2",
    "db_password": "s3cr3t-pg",
    "bearer_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9payloadsignature",
    "openai_key": "sk-proj-AbCdEfGhIjKlMnOp1234567890",
    "aws_access_key": "AKIAIOSFODNN7EXAMPLE",
    "aws_secret_key": "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    "github_token": "ghp_0123456789abcdefghijABCDEFGHIJ012345",
    "email": "oncall@example.com",
    "ip": "10.2.3.4",
}

SYNTHETIC_SCREEN = "\n".join([
    "$ export DB_PASSWORD=Sup3rS3cret!",
    "password: \"hunter2\"",
    "DATABASE_URL=postgres://checkout:s3cr3t-pg@db.internal:5432/checkout",
    "Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9payloadsignature",
    "OPENAI_API_KEY=sk-proj-AbCdEfGhIjKlMnOp1234567890",
    "aws_access_key_id=AKIAIOSFODNN7EXAMPLE",
    "aws_secret_access_key=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    "GITHUB_TOKEN=ghp_0123456789abcdefghijABCDEFGHIJ012345",
    "paging oncall@example.com about 10.2.3.4",
    "connection pool exhausted at 158 of 160",
])


def test_the_real_redactor_removes_every_synthetic_credential():
    pipeline = PrivacyPipeline()
    redacted, hits = pipeline.redact_text(SYNTHETIC_SCREEN)

    for label, secret in SECRETS.items():
        assert secret not in redacted, f"{label} survived redaction: {redacted}"

    assert "[PASSWORD]" in redacted
    assert "[CREDENTIALS]" in redacted
    assert "[TOKEN]" in redacted
    assert "[EMAIL]" in redacted
    assert "[IP]" in redacted
    assert hits, "the redactor must report what it removed"

    # Operational context survives so the incident is still readable.
    assert "connection pool exhausted at 158 of 160" in redacted


def test_redaction_is_idempotent():
    pipeline = PrivacyPipeline()
    once, _ = pipeline.redact_text(SYNTHETIC_SCREEN)
    twice, _ = pipeline.redact_text(once)
    assert twice == once


def test_ocr_failure_is_reported_not_swallowed():
    pipeline = PrivacyPipeline()
    with pytest.raises(RedactionError) as excinfo:
        pipeline.process_screen_capture(b"this is not a png")
    assert "nothing was sent" in str(excinfo.value).lower()


# ── outbound path ───────────────────────────────────────────────────────────


class _CapturingGemini:
    def __init__(self):
        self.calls = []

    async def extract_events_from_text(self, text, source="slack"):
        self.calls.append(text)
        return [SimpleNamespace(
            type=SimpleNamespace(value="observation"),
            actor="system",
            content=f"screen shows: {text}",
            confidence=0.9,
            references_prior_event=None,
        )]


class _Memory:
    def __init__(self):
        self.stored = []

    async def create_event(self, data):
        self.stored.append(data)
        return SimpleNamespace(
            id="e1",
            type=SimpleNamespace(value=data["type"]),
            content=data["content"],
            actor=data["actor"],
        )

    async def get_events(self, incident_id):
        return []


class _Embedding:
    def __init__(self):
        self.seen = []

    async def get_embedding(self, text):
        self.seen.append(text)
        return [0.0] * 768


def _pipeline(privacy, gemini, memory, embedding):
    from app.services.event_pipeline import EventPipeline

    pipeline = EventPipeline.__new__(EventPipeline)
    pipeline.privacy = privacy
    pipeline.gemini = gemini
    pipeline.memory = memory
    pipeline.embedding = embedding
    pipeline.warning_system = None
    pipeline.prediction_service = None
    pipeline._slack_listener = None
    return pipeline


def test_screen_context_reaches_the_model_as_sanitized_text_only(monkeypatch):
    real = PrivacyPipeline()
    redacted, _ = real.redact_text(SYNTHETIC_SCREEN)
    gemini, memory, embedding = _CapturingGemini(), _Memory(), _Embedding()
    pipeline = _pipeline(real, gemini, memory, embedding)

    masked_image = b"LOCAL-ONLY-MASKED-PNG"
    monkeypatch.setattr(
        pipeline.privacy, "process_screen_capture",
        lambda image_bytes: (redacted, masked_image),
    )

    result = asyncio.run(
        pipeline.process_image_event("11111111-1111-1111-1111-111111111111", b"RAW-SCREEN-PNG")
    )

    assert result["events"], "sanitized text should still produce an event"
    assert len(gemini.calls) == 1

    outbound = repr(gemini.calls) + repr(embedding.seen) + repr(memory.stored)
    for label, secret in SECRETS.items():
        assert secret not in outbound, f"{label} reached the model, an embedding or storage"
    assert "RAW-SCREEN-PNG" not in outbound
    assert b"LOCAL-ONLY-MASKED-PNG" not in repr(gemini.calls).encode()

    # The outbound context is text, not an image payload.
    assert all(isinstance(call, str) for call in gemini.calls)


def test_gemini_service_has_no_image_entry_point():
    from app.services.gemini_service import GeminiService

    assert not hasattr(GeminiService, "extract_events_from_image")
    assert not hasattr(GeminiService, "_complete_vision")


def test_screen_capture_that_cannot_be_read_sends_nothing():
    class _FailingPrivacy:
        def process_screen_capture(self, image_bytes):
            raise RedactionError("OCR unavailable; nothing was sent")

    gemini = _CapturingGemini()
    pipeline = _pipeline(_FailingPrivacy(), gemini, _Memory(), _Embedding())

    result = asyncio.run(
        pipeline.process_image_event("11111111-1111-1111-1111-111111111111", b"RAW")
    )

    assert result["events"] == []
    assert "OCR unavailable" in (result.get("error") or "")
    assert gemini.calls == []
