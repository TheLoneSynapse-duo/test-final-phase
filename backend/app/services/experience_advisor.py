"""Reviewed incident lessons: scoped, evidence-backed advice, never CI enforcement."""

import asyncio
import hashlib
import json
import math
import re
from datetime import datetime, timezone
from uuid import NAMESPACE_URL, uuid5

from app.config import settings
from app.services.embedding_service import EmbeddingService, MODE_API, MODE_LEXICAL
from app.services.experience_library import ExperienceStorageError, _sanitize_export, _regex_sanitize

REVIEWS = "experience_reviews"
CONTEXTS = "experience_incident_contexts"
WARNINGS = "experience_advisories"
CONTENT_FIELDS = (
    "title", "summary", "symptoms", "technology_tags", "service_tags", "mistake_category",
    "contributing_action", "contributing_configuration", "evidence", "actions_attempted",
    "outcomes", "resolution", "lessons", "prevention_checklist", "source", "impact",
)
STOP = set("the and for with from this that have has will was were are not into when before after "
           "service incident action proposed please would should could production prod deploy deployment "
           "application app server new current previous same our their using change update run check".split())


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(experience):
    data = experience.model_dump(mode="json")
    return hashlib.sha256(json.dumps({k: data.get(k) for k in CONTENT_FIELDS}, sort_keys=True).encode()).hexdigest()


def tokens(text):
    return {t for t in re.findall(r"[a-z][a-z0-9_]{2,}", text.lower()) if t not in STOP}


def document(data):
    return "\n".join(str(data.get(k) or "") for k in (
        "title", "summary", "symptoms", "contributing_action", "contributing_configuration", "evidence",
    ))[:16000]


def cosine(a, b):
    if not a or len(a) != len(b):
        return 0.0
    norm = math.sqrt(sum(x*x for x in a) * sum(x*x for x in b))
    return sum(x*y for x, y in zip(a, b)) / norm if norm else 0.0


class ExperienceAdvisor:
    def __init__(self, library):
        self.library = library
        self.local = {REVIEWS: {}, CONTEXTS: {}, WARNINGS: {}}

    async def _rows(self, table, **filters):
        client = self.library._get_client()
        if not client:
            return [dict(r) for r in self.local[table].values()
                    if all(r.get(k) == v for k, v in filters.items())]
        def read():
            query = client.table(table).select("*")
            for key, value in filters.items():
                query = query.eq(key, value)
            return query.execute().data
        try:
            return await asyncio.to_thread(read)
        except Exception as exc:
            raise ExperienceStorageError("Advisor storage unavailable; apply migration 009") from exc

    async def _save(self, table, row, *, insert_only=False):
        client = self.library._get_client()
        if not client:
            if insert_only and row["id"] in self.local[table]:
                return False
            self.local[table][row["id"]] = dict(row)
            return True
        try:
            result = await asyncio.to_thread(lambda: client.table(table).upsert(
                row, on_conflict="id", ignore_duplicates=insert_only,
            ).execute())
            if not result.data and not insert_only:
                raise RuntimeError("No saved record returned")
            return bool(result.data)
        except Exception as exc:
            raise ExperienceStorageError("Advisor record was not saved; apply migration 009") from exc

    async def _embed(self, text, task_type="retrieval_document"):
        # A new instance keeps the mode attached to this result, even under concurrency.
        service = EmbeddingService()
        if not settings.GEMINI_API_KEY:
            return service._lexical_embedding(text), MODE_LEXICAL, service.model
        try:
            vector = await asyncio.wait_for(service.get_embedding(text, task_type), timeout=5)
            return vector, service.mode, service.model
        except asyncio.TimeoutError:
            return service._lexical_embedding(text), MODE_LEXICAL, service.model

    async def review(self, experience_id, reviewer, service, environment, approved, notes=""):
        exp = await self.library.get_experience(experience_id)
        if not exp:
            raise LookupError("Experience not found")
        if len(reviewer.strip()) < 2:
            raise ValueError("Reviewer label must contain at least two non-space characters")
        if approved and not (exp.source.author and (exp.source.original_url or exp.source.reference)
                             and exp.evidence and exp.resolution and exp.lessons):
            raise ValueError("Approval needs an author, source URL/reference, evidence, resolution and lessons")
        safe = _sanitize_export(exp).model_dump(mode="json")
        # Private practice data has no place in warnings, embeddings or approval snapshots.
        safe = {k: safe.get(k) for k in CONTENT_FIELDS}
        vector, mode, model = await self._embed(document(safe)) if approved else ([], "", "")
        payload = dict(reviewer=reviewer, notes=notes, reviewed_at=now(), content_digest=digest(exp),
                       snapshot=safe, embedding=vector, embedding_mode=mode, embedding_model=model)
        row = dict(id=experience_id, service=service, environment=environment,
                   status="approved" if approved else "revoked", payload=payload)
        await self._save(REVIEWS, row)
        return await self.get_review(experience_id)

    async def get_review(self, experience_id):
        rows = await self._rows(REVIEWS, id=experience_id)
        if not rows:
            return {"status": "pending", "storage_mode": self.storage_mode}
        row = rows[0]
        exp = await self.library.get_experience(experience_id)
        status = row["status"]
        if status == "approved" and (not exp or digest(exp) != row["payload"]["content_digest"]):
            status = "stale"
        return {"status": status, "service": row["service"], "environment": row["environment"],
                **{k: row["payload"].get(k) for k in ("reviewer", "notes", "reviewed_at", "embedding_mode")},
                "storage_mode": self.storage_mode}

    @property
    def storage_mode(self):
        return "database" if self.library._get_client() else "temporary local memory"

    async def context(self, incident_id, data=None):
        if data is not None:
            await self._save(CONTEXTS, {"id": str(incident_id), "payload": data})
        rows = await self._rows(CONTEXTS, id=str(incident_id))
        return {**(rows[0]["payload"] if rows else {}), "storage_mode": self.storage_mode}

    async def match(self, incident_id, action, observations=()):
        context = await self.context(incident_id)
        if not context.get("enabled") or not context.get("service") or not context.get("environment"):
            return []
        candidates = await self._rows(REVIEWS, status="approved", service=context["service"], environment=context["environment"])
        if not candidates:
            return []
        # Reuse the export redactor on a tiny copy; raw incident text never goes to this embedder.
        template = await self.library.get_experience(candidates[0]["id"])
        if template is None:
            candidates = [r for r in candidates if await self.library.get_experience(r["id"])]
            if not candidates:
                return []
            template = await self.library.get_experience(candidates[0]["id"])
        raw = "\n".join([*list(observations)[-3:], action])[:16000]
        safe_text = _regex_sanitize(template.model_copy(update={"summary": raw})).summary
        action_text = _regex_sanitize(template.model_copy(update={"summary": action})).summary
        ignored = tokens(context["service"] + " " + context["environment"])
        query_tokens = tokens(safe_text) - ignored
        action_tokens = tokens(action_text) - ignored
        query_vector, query_mode, query_model = await self._embed(safe_text, "retrieval_query")
        ranked = []
        for row in candidates:
            exp = await self.library.get_experience(row["id"])
            payload = row["payload"]
            if not exp or digest(exp) != payload["content_digest"]:
                continue
            snapshot = payload["snapshot"]
            incident_tags = {t.lower() for t in context.get("technology_tags", [])}
            lesson_tags = {t.lower() for t in snapshot.get("technology_tags", [])}
            if incident_tags and lesson_tags and not incident_tags.intersection(lesson_tags):
                continue
            doc_tokens = tokens(document(snapshot)) - ignored
            overlap = sorted(query_tokens & doc_tokens)
            # Similar service names or semantic scores alone are insufficient to raise an alert.
            if len(overlap) < 3 or not (action_tokens & doc_tokens):
                continue
            compatible = (query_mode == MODE_API and payload.get("embedding_mode") == MODE_API
                          and query_model == payload.get("embedding_model"))
            score = cosine(query_vector, payload.get("embedding", [])) if compatible else None
            if score is not None and score < 0.65:
                continue
            if score is None and len(overlap) < 4:
                continue
            revision = hashlib.sha256((payload["content_digest"] + row["service"] + row["environment"]).encode()).hexdigest()
            warning_id = str(uuid5(NAMESPACE_URL, f"dejavu-advisor:{incident_id}:{row['id']}:{revision}"))
            warning = dict(id=warning_id, incident_id=str(incident_id), experience_id=row["id"],
                           revision=revision, content_digest=payload["content_digest"], created_at=now(),
                           title=snapshot["title"], source=snapshot["source"], evidence=snapshot["evidence"],
                           recorded_action=snapshot["contributing_action"], resolution=snapshot["resolution"],
                           prevention_checklist=snapshot["prevention_checklist"] or snapshot["lessons"],
                           reviewer=payload["reviewer"], reviewed_at=payload["reviewed_at"],
                           service=row["service"], environment=row["environment"], matched_terms=overlap[:12],
                           match_mode="semantic + keyword evidence" if compatible else "keyword fallback — verify manually",
                           similarity=round(score, 3) if score is not None else None,
                           advisory_only=True, feedback=None)
            ranked.append((score if score is not None else len(overlap)/100, warning))
        emitted = []
        for _, warning in sorted(ranked, key=lambda pair: pair[0], reverse=True)[:3]:
            # Recheck after embedding latency: a review can be revoked while retrieval runs.
            current = await self._rows(REVIEWS, id=warning["experience_id"])
            if not current or current[0]["status"] != "approved" or any(
                current[0][key] != warning[key] for key in ("service", "environment")
            ) or current[0]["payload"]["content_digest"] != warning["content_digest"]:
                continue
            if await self._save(WARNINGS, {"id": warning["id"], "incident_id": str(incident_id), "payload": warning}, insert_only=True):
                emitted.append(warning)
        return emitted

    async def warnings(self, incident_id):
        result = []
        context = await self.context(incident_id)
        for row in await self._rows(WARNINGS, incident_id=str(incident_id)):
            warning = dict(row["payload"])
            review = await self.get_review(warning["experience_id"])
            reviews = await self._rows(REVIEWS, id=warning["experience_id"])
            current_revision = None
            if reviews:
                r = reviews[0]
                current_revision = hashlib.sha256((r["payload"]["content_digest"] + r["service"] + r["environment"]).encode()).hexdigest()
            warning["review_state"] = review["status"] if current_revision == warning["revision"] else "superseded"
            if context.get("service") and (context["service"] != warning["service"] or context.get("environment") != warning["environment"]):
                warning["review_state"] = "outside_current_scope"
            result.append(warning)
        return sorted(result, key=lambda w: w["created_at"], reverse=True)

    async def feedback(self, warning_id, value):
        rows = await self._rows(WARNINGS, id=str(warning_id))
        if not rows:
            raise LookupError("Warning not found")
        row = rows[0]
        row["payload"] = {**row["payload"], "feedback": value, "feedback_at": now()}
        await self._save(WARNINGS, row)
        return row["payload"]
