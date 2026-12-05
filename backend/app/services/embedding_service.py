"""Embeddings for incident memory.

`gemini-embedding-exp-03-07` was retired by Google on 2025-08-14; this service
now calls `gemini-embedding-001`, which is generally available, supports
`output_dimensionality`, and is scheduled for shutdown no sooner than May 2028
(https://ai.google.dev/gemini-api/docs/deprecations).

Storage stays at `settings.EMBEDDING_DIMENSION` (768) so existing pgvector rows
keep working; `output_dimensionality` asks the model for exactly that width.
When the API is unavailable the service degrades to a *lexical* hashing
embedding and says so — it never fabricates a pseudorandom vector that would
look like real semantic similarity.
"""

import asyncio
import hashlib
import logging
import math
import re
from typing import Dict, List, Optional

import google.generativeai as genai

from ..config import settings

logger = logging.getLogger(__name__)

# Retired: gemini-embedding-exp-03-07 (shut down 2025-08-14).
DEFAULT_EMBEDDING_MODEL = "gemini-embedding-001"

_TOKEN_RE = re.compile(r"[a-z0-9_]+")

MODE_API = "gemini-embedding-001"
MODE_LEXICAL = "lexical-fallback (not semantic: verify retrieval manually)"


class EmbeddingService:
    def __init__(self, model: Optional[str] = None):
        genai.configure(api_key=settings.GEMINI_API_KEY, transport="rest")
        self.model = model or getattr(settings, "GEMINI_EMBEDDING_MODEL", DEFAULT_EMBEDDING_MODEL)
        self.mode = "not-used-yet"
        self._logged_fallback_warning = False

    async def get_embedding(self, text: str, task_type: str = "retrieval_document") -> List[float]:
        if not (text or "").strip():
            return self._get_zero_embedding()
        try:
            result = await asyncio.to_thread(
                genai.embed_content,
                model=self.model,
                content=text,
                task_type=task_type,
                output_dimensionality=settings.EMBEDDING_DIMENSION,
                request_options={"timeout": 30, "retry": None},
            )
            self.mode = MODE_API
            return self._normalize_embedding(result["embedding"])
        except Exception as e:
            self._log_fallback_once(e)
            self.mode = MODE_LEXICAL
            return self._lexical_embedding(text)

    async def get_batch_embeddings(self, texts: List[str], task_type: str = "retrieval_document") -> List[List[float]]:
        embeddings = []
        for text in texts:
            embeddings.append(await self.get_embedding(text, task_type=task_type))
        return embeddings

    def _get_zero_embedding(self) -> List[float]:
        return [0.0] * settings.EMBEDDING_DIMENSION

    def _normalize_embedding(self, embedding: List[float]) -> List[float]:
        if not isinstance(embedding, list):
            return self._get_zero_embedding()

        target = settings.EMBEDDING_DIMENSION
        if len(embedding) == target:
            return embedding
        if len(embedding) > target:
            return embedding[:target]
        return embedding + ([0.0] * (target - len(embedding)))

    def _lexical_embedding(self, text: str) -> List[float]:
        """Deterministic bag-of-tokens hashing, L2-normalised.

        This is a lexical match: it keeps incident wording searchable when the
        embedding API is down, and it is labelled as such instead of pretending
        to be a semantic vector.
        """
        target = settings.EMBEDDING_DIMENSION
        counts: Dict[int, float] = {}
        for token in _TOKEN_RE.findall(text.lower()):
            index = int(hashlib.sha256(token.encode("utf-8")).hexdigest()[:8], 16) % target
            counts[index] = counts.get(index, 0.0) + 1.0

        if not counts:
            return self._get_zero_embedding()

        norm = math.sqrt(sum(value * value for value in counts.values())) or 1.0
        vector = [0.0] * target
        for index, value in counts.items():
            vector[index] = value / norm
        return vector

    def _log_fallback_once(self, error: Exception) -> None:
        if self._logged_fallback_warning:
            return
        self._logged_fallback_warning = True
        logger.warning(
            "Embedding API unavailable with %s (%s). Retrieval now uses a labelled lexical "
            "fallback, not semantic similarity.",
            self.model,
            error,
        )
