"""Regression tests for the three claim-breaking defects.

* embeddings: supported Gemini model, labelled lexical fallback, no random vectors
* screenshots: only locally redacted text reaches the model, embeddings and storage
* outcomes: negation and later failures are not overridden by a recovery phrase
"""

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import embedding_service as embedding_module
from app.services.embedding_service import EmbeddingService
from app.services.outcome_classification import classify_outcome, is_negative_outcome, is_positive_resolution


# ── embeddings ─────────────────────────────────────────────────────────────


def test_embedding_model_is_the_supported_ga_model():
    service = EmbeddingService()
    assert service.model == "gemini-embedding-001"
    assert "exp-03-07" not in service.model

    captured = {}

    def fake_embed_content(**kwargs):
        captured.update(kwargs)
        return {"embedding": [0.5] * kwargs["output_dimensionality"]}

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(embedding_module.genai, "embed_content", fake_embed_content)
    try:
        vector = asyncio.run(service.get_embedding("checkout pool exhausted"))
    finally:
        monkeypatch.undo()

    assert captured["model"] == "gemini-embedding-001"
    assert captured["output_dimensionality"] == 768
    assert len(vector) == 768
    assert service.mode == embedding_module.MODE_API


def test_fallback_is_lexical_and_labelled_never_pseudorandom():
    service = EmbeddingService()

    def failing_embed_content(**kwargs):
        raise RuntimeError("429 quota exceeded")

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(embedding_module.genai, "embed_content", failing_embed_content)
    try:
        first = asyncio.run(service.get_embedding("database pool exhausted during rollout"))
        second = asyncio.run(service.get_embedding("database pool exhausted during rollout"))
        unrelated = asyncio.run(service.get_embedding("certificate rotation for the CDN"))
    finally:
        monkeypatch.undo()

    assert service.mode == embedding_module.MODE_LEXICAL
    assert first == second, "the fallback must be deterministic"
    assert len(first) == 768
    # Lexical overlap shows up as a larger cosine than an unrelated sentence.
    assert sum(a * b for a, b in zip(first, second)) > sum(a * b for a, b in zip(first, unrelated))
    assert service.mode.startswith("lexical")


# ── screenshot privacy ─────────────────────────────────────────────────────


class _FakePrivacy:
    """Stands in for OCR + Presidio: redacts, and can return no usable image."""

    def __init__(self, redacted_text, sanitized_image=b""):
        self.redacted_text = redacted_text
        self.sanitized_image = sanitized_image

    def process_screen_capture(self, image_bytes):
        return self.redacted_text, self.sanitized_image

    def redact_text(self, text):
        return text.replace("hunter2", "[REDACTED]").replace("AKIAIOSFODNN7EXAMPLE", "[AWS_KEY]"), []


class _CapturingGemini:
    def __init__(self):
        self.calls = []

    async def extract_events_from_image(self, image_bytes, context=""):
        self.calls.append(("image", image_bytes, context))
        return [SimpleNamespace(type=SimpleNamespace(value="observation"), actor="system",
                                content=f"saw {context}", confidence=0.9, references_prior_event=None)]

    async def extract_events_from_text(self, text, source="slack"):
        self.calls.append(("text", text, source))
        return [SimpleNamespace(type=SimpleNamespace(value="observation"), actor="system",
                                content=f"saw {text}", confidence=0.9, references_prior_event=None)]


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


class _EchoEmbedding:
    def __init__(self):
        self.seen = []

    async def get_embedding(self, text):
        self.seen.append(text)
        return [0.0] * 768


def test_screenshot_never_retries_the_raw_upload_and_sends_only_redacted_text():
    gemini = _CapturingGemini()
    memory = _Memory()
    embedding = _EchoEmbedding()
    privacy = _FakePrivacy("db password: [REDACTED] bucket key [AWS_KEY]", sanitized_image=b"")
    pipeline = _pipeline(privacy, gemini, memory, embedding)

    result = asyncio.run(pipeline.process_image_event("11111111-1111-1111-1111-111111111111", b"RAW-PNG-BYTES"))

    assert result["events"], "redacted OCR text should still produce events"
    assert [call[0] for call in gemini.calls] == ["text"]
    outbound = str(gemini.calls)
    assert "hunter2" not in outbound and "AKIAIOSFODNN7EXAMPLE" not in outbound
    assert "RAW-PNG-BYTES" not in outbound
    assert all("hunter2" not in text for text in embedding.seen)
    assert all("hunter2" not in event["content"] for event in memory.stored)


def test_empty_redaction_sends_nothing_to_the_model():
    gemini = _CapturingGemini()
    pipeline = _pipeline(_FakePrivacy("", sanitized_image=b""), gemini, _Memory(), _EchoEmbedding())

    result = asyncio.run(pipeline.process_image_event("11111111-1111-1111-1111-111111111111", b"RAW"))

    assert result["events"] == []
    assert gemini.calls == []


# ── outcome classification ─────────────────────────────────────────────────


@pytest.mark.parametrize("text", [
    "Rollback complete. DB connections dropping back to normal levels. Error rate decreasing.",
    "Rollback completed successfully and errors stopped.",
    "Payment service error rate returned to baseline 0.1%. Latency p99 back to 340ms. All systems nominal.",
    "Hotfix deployed. Monitoring shows stable connection pool and zero errors. Incident resolved.",
])
def test_recovery_is_positive(text):
    assert is_positive_resolution(text) is True
    assert is_negative_outcome(text) is False


@pytest.mark.parametrize("text", [
    "The service has not recovered; 500s continue at 41%.",
    "Pool still failing after the restart, connection limit still exceeded.",
    "We have not yet returned to normal; latency remains 8s.",
    "No real recovery since the rollback.",
])
def test_negated_recovery_is_not_positive(text):
    assessment = classify_outcome(text)
    assert assessment.resolved is False
    assert assessment.negative is True
    assert is_positive_resolution(text) is False


@pytest.mark.parametrize("text", [
    "Error rate returned to zero at 14:48, but the connection pool exhausted again at 15:10 and 500s resumed.",
    "Errors dropped to zero after the restart. Then the pool exhausted again and the outage returned.",
    "Latency fell back to normal briefly. However the database rejected new connections and failures resumed.",
])
def test_temporary_recovery_followed_by_failure_is_negative(text):
    assessment = classify_outcome(text)
    assert assessment.resolved is False
    assert assessment.negative is True
    assert is_positive_resolution(text) is False


def test_ambiguous_prose_requires_verification():
    assessment = classify_outcome("Connections look better than before, watching dashboards.")
    assert assessment.ambiguous is True
    assert assessment.requires_verification is True
    assert assessment.resolved is False


def test_failure_without_recovery_is_negative():
    assessment = classify_outcome("Restart failed - service still returning 500 errors. Connection pool still exhausted.")
    assert assessment.negative is True
    assert assessment.resolved is False
