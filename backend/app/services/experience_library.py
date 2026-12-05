"""Experience Library service for DejaVu Ops.

Provides durable storage, search, import, and retrieval of shared
developer experiences (mistakes, incidents, lessons learned).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import uuid
from datetime import timezone
from typing import Any, Dict, List, Optional

from pydantic import ValidationError

from app.config import settings
from app.models.experience import (
    DraftRuleFromExperience,
    Experience,
    ExperienceCreate,
    ExperienceListItem,
    ExperienceSearchResult,
    ImportPreview,
    ImportedExperience,
    VerificationStatus,
)

logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return dt.datetime.now(timezone.utc).isoformat()


def _fingerprint(experience: Experience) -> str:
    """Compute a content fingerprint for duplicate detection."""
    canonical = (
        f"{experience.title}|{experience.summary}|{experience.mistake_category}|"
        f"{','.join(experience.relevant_roles)}|{experience.experience_level}|"
        f"{','.join(experience.technology_tags)}|{','.join(experience.service_tags)}|"
        f"{experience.source.author or ''}|{experience.source.original_url or ''}"
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


def _redact_export(experience: Experience, redact) -> Experience:
    """Visit every text value, including nested practice notes and attribution."""
    def visit(value):
        if isinstance(value, str):
            return redact(value)
        if isinstance(value, list):
            return [visit(item) for item in value]
        if isinstance(value, dict):
            return {redact(key) if isinstance(key, str) else key: visit(item) for key, item in value.items()}
        return value

    data = visit(experience.model_dump(mode="json"))
    # Sanitized content has changed; its original fingerprint is no longer valid.
    data["content_fingerprint"] = None
    return Experience(**data)


def _sanitize_export(experience: Experience) -> Experience:
    """Redact the entire export; a failed redactor must never return raw data."""
    try:
        from app.services.privacy_pipeline import PrivacyPipeline
        sanitizer = PrivacyPipeline()
        return _redact_export(experience, lambda value: sanitizer.redact_text(value)[0])
    except Exception:
        return _regex_sanitize(experience)


def _regex_sanitize(experience: Experience) -> Experience:
    """Dependency-free credential/PII redaction when the privacy engine fails."""
    import re

    patterns = [
        (r"(?i)\b(postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|mssql)://[^\s:/@]+:[^\s@/]+@", r"\1://[CREDENTIALS]@"),
        (r"(?i)\bBearer\s+[A-Za-z0-9\-._~+/]{8,}=*", "Bearer [TOKEN]"),
        (r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b", "[AWS_KEY]"),
        (r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}|sk-[A-Za-z0-9_-]{16,})\b", "[TOKEN]"),
        (r"(?i)(?<![\w-])([a-z0-9_.-]*(?:password|passwd|secret|api[_-]?key|access[_-]?token|private[_-]?key)[a-z0-9_.-]*)\s*[:=]\s*(\"[^\"]*\"|'[^']*'|[^\s,;]+)", r"\1=[REDACTED]"),
        (r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b", "[EMAIL]"),
        (r"\b\d{1,3}(?:\.\d{1,3}){3}\b", "[IP]"),
        (r"(?<!\w)(?:\+\d{1,3}[ -]?)?(?:\d[ -]?){10,13}(?!\w)", "[PHONE]"),
    ]

    def redact(text: str) -> str:
        for pattern, replacement in patterns:
            text = re.sub(pattern, replacement, text)
        return text

    return _redact_export(experience, redact)


class ExperienceStorageError(RuntimeError):
    """Configured durable storage failed; do not claim an in-memory save succeeded."""


class ExperienceLibrary:
    """Durable experience storage backed by Supabase.

    When Supabase is not configured, falls back to an in-memory store.
    """

    def __init__(self):
        self._client = None
        self._cache: Dict[str, Experience] = {}
        self._in_memory: Dict[str, Experience] = {}

    def _get_client(self):
        if self._client is None:
            if not settings.SUPABASE_URL:
                self._client = False
                return False
            try:
                from supabase import create_client
                key = settings.SUPABASE_SERVICE_KEY or settings.SUPABASE_KEY
                self._client = create_client(settings.SUPABASE_URL, key)
            except Exception as exc:
                raise ExperienceStorageError("Could not connect to configured experience storage") from exc
        return self._client

    def _ensure_tables(self) -> None:
        """Check the migrated schema without attempting DDL through the data API."""
        client = self._get_client()
        if client:
            try:
                client.table("experiences").select("id,local_practice").limit(1).execute()
            except Exception as exc:
                raise ExperienceStorageError("Apply experience migrations 006 and 007") from exc

    async def create_experience(
        self, create: ExperienceCreate, *, imported_from_id: Optional[str] = None,
        importing_user: Optional[str] = None, local_notes: Optional[str] = None,
    ) -> Experience:
        """Persist the same validated record in durable storage or explicit local mode."""
        data = create.model_dump(mode="json")
        data.update(
            id=create.id or f"exp-{uuid.uuid4().hex}", schema_version=1,
            published_at=create.published_at or _now_iso(), updated_at=_now_iso(),
            verification_status="unverified", review_status="pending",
            imported_from_id=imported_from_id,
            import_date=_now_iso() if imported_from_id else None,
            importing_user=importing_user, local_notes=local_notes,
        )
        exp = Experience(**data)
        exp.content_fingerprint = _fingerprint(exp)
        client = self._get_client()
        if client:
            try:
                result = client.table("experiences").insert(exp.model_dump(mode="json")).execute()
                if not result.data:
                    raise RuntimeError("Database did not return the saved experience")
                return self._row_to_experience(result.data[0])
            except Exception as exc:
                raise ExperienceStorageError("Experience was not saved to configured storage") from exc
        self._in_memory[exp.id] = exp
        return exp

    async def get_experience(self, experience_id: str) -> Optional[Experience]:
        client = self._get_client()
        if client:
            try:
                result = client.table("experiences").select("*").eq("id", experience_id).execute()
                exp = self._row_to_experience(result.data[0]) if result.data else None
            except Exception as exc:
                raise ExperienceStorageError("Could not read experience") from exc
        else:
            exp = self._in_memory.get(experience_id)
        return exp if exp and exp.review_status != "rejected" else None

    async def list_experiences(
        self, role: Optional[str] = None, level: Optional[str] = None,
        category: Optional[str] = None, search: Optional[str] = None,
        limit: int = 50, offset: int = 0,
    ) -> List[ExperienceListItem]:
        client = self._get_client()
        if client:
            try:
                query = client.table("experiences").select("*").neq("review_status", "rejected")
                if role:
                    query = query.contains("relevant_roles", [role])
                if level:
                    query = query.eq("experience_level", level)
                if category:
                    query = query.eq("mistake_category", category)
                if search:
                    # PostgREST quoted values protect commas/parentheses in search text.
                    term = search.replace(chr(92), chr(92) * 2).replace(chr(34), chr(92) + chr(34))
                    query = query.or_(f'title.ilike."%{term}%",summary.ilike."%{term}%"')
                result = query.order("published_at", desc=True).range(offset, offset + limit - 1).execute()
                return [self._to_list_item(self._row_to_experience(row)) for row in result.data]
            except Exception as exc:
                raise ExperienceStorageError("Could not list experiences") from exc

        results = []
        for exp in self._in_memory.values():
            if exp.review_status == "rejected":
                continue
            if role and role not in exp.relevant_roles:
                continue
            if level and exp.experience_level != level:
                continue
            if category and exp.mistake_category != category:
                continue
            if search and search.lower() not in exp.title.lower() and search.lower() not in exp.summary.lower():
                continue
            results.append(self._to_list_item(exp))
        results.sort(key=lambda item: item.published_at or "", reverse=True)
        return results[offset:offset + limit]

    async def search_experiences(
        self,
        query: str,
        roles: Optional[List[str]] = None,
        limit: int = 10,
    ) -> List[ExperienceSearchResult]:
        """Search experiences by text with relevance scoring."""
        client = self._get_client()
        results: List[ExperienceSearchResult] = []
        query_lower = query.lower()

        # Fetch all experiences (with optional role filter)
        experiences = await self.list_experiences(
            role=roles[0] if roles else None,
            limit=limit * 5,  # Fetch more for ranking
        )

        for item in experiences:
            score = 0.0
            reasons: List[str] = []

            # Title match (highest weight)
            if query_lower in item.title.lower():
                score += 3.0
                reasons.append(f"Title contains '{query}'")

            # Summary match
            if query_lower in item.summary.lower():
                score += 2.0
                reasons.append(f"Summary mentions '{query}'")

            # Category match
            if query_lower in item.mistake_category.value.lower():
                score += 1.5
                reasons.append(f"Mistake category matches '{query}'")

            # Technology tags
            for tag in item.technology_tags:
                if query_lower in tag.lower():
                    score += 1.0
                    reasons.append(f"Technology tag matches '{tag}'")
                    break

            # Role relevance
            if roles:
                for role in roles:
                    if role in [r.value for r in item.relevant_roles]:
                        score += 0.5
                        reasons.append(f"Relevant for {role}")
                        break

            if score > 0:
                full_exp = await self.get_experience(item.id)
                if full_exp:
                    results.append(
                        ExperienceSearchResult(
                            experience=full_exp,
                            match_reasons=reasons,
                            similarity_score=min(score / 5.0, 1.0),
                        )
                    )

        # Sort by similarity score descending
        results.sort(key=lambda r: r.similarity_score or 0, reverse=True)
        return results[:limit]

    async def update_experience(
        self, experience_id: str, updates: Dict[str, Any]
    ) -> Optional[Experience]:
        existing = await self.get_experience(experience_id)
        if not existing:
            return None
        allowed = set(ExperienceCreate.model_fields) - {"id", "published_at", "updated_at"}
        data = existing.model_dump(mode="json")
        data.update({key: value for key, value in updates.items() if key in allowed})
        data["updated_at"] = _now_iso()
        exp = Experience(**data)
        exp.content_fingerprint = _fingerprint(exp)
        client = self._get_client()
        if client:
            try:
                result = client.table("experiences").update(exp.model_dump(mode="json")).eq("id", experience_id).execute()
                if not result.data:
                    raise RuntimeError("Database did not confirm update")
                return self._row_to_experience(result.data[0])
            except Exception as exc:
                raise ExperienceStorageError("Experience update was not saved") from exc
        self._in_memory[experience_id] = exp
        return exp

    async def delete_experience(self, experience_id: str) -> bool:
        existing = await self.get_experience(experience_id)
        if not existing:
            return False
        client = self._get_client()
        if client:
            try:
                result = client.table("experiences").update({"review_status": "rejected", "updated_at": _now_iso()}).eq("id", experience_id).execute()
                if not result.data:
                    raise RuntimeError("Database did not confirm deletion")
                return True
            except Exception as exc:
                raise ExperienceStorageError("Experience deletion was not saved") from exc
        existing.review_status = "rejected"
        return True

    # ── Import / Export ──────────────────────────────────────────────────────

    async def import_experiences(
        self,
        experiences: List[Experience],
        importing_user: Optional[str] = None,
        local_notes: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Import a collection of experiences, handling duplicates."""
        results = {
            "imported": [],
            "duplicates": [],
            "failed": [],
        }

        for exp in experiences:
            fingerprint = _fingerprint(exp)

            # Check for duplicates by fingerprint
            existing = await self._find_by_fingerprint(fingerprint)
            if existing:
                results["duplicates"].append(
                    {
                        "original_id": existing.id,
                        "imported_title": exp.title,
                        "message": "Experience already exists in library",
                    }
                )
                continue

            # Create the experience
            try:
                created = await self.create_experience(
                    ExperienceCreate(
                        id=f"exp-{uuid.uuid4().hex}",
                        title=exp.title,
                        summary=exp.summary,
                        relevant_roles=exp.relevant_roles,
                        experience_level=exp.experience_level,
                        technology_tags=exp.technology_tags,
                        service_tags=exp.service_tags,
                        mistake_category=exp.mistake_category,
                        symptoms=exp.symptoms,
                        impact=exp.impact,
                        contributing_action=exp.contributing_action,
                        contributing_configuration=exp.contributing_configuration,
                        evidence=exp.evidence,
                        root_cause_confidence=exp.root_cause_confidence,
                        actions_attempted=exp.actions_attempted,
                        outcomes=exp.outcomes,
                        resolution=exp.resolution,
                        lessons=exp.lessons,
                        prevention_checklist=exp.prevention_checklist,
                        source=exp.source,
                        incident_date=exp.incident_date,
                        published_at=exp.published_at,
                        updated_at=_now_iso(),
                        local_practice=exp.local_practice,
                    ),
                    imported_from_id=exp.id,
                    importing_user=importing_user,
                    local_notes=local_notes if local_notes is not None else exp.local_notes,
                )
                results["imported"].append(created)
            except ExperienceStorageError:
                raise
            except Exception as exc:
                results["failed"].append(
                    {"title": exp.title, "error": str(exc)}
                )

        return results

    async def _find_by_fingerprint(self, fingerprint: str) -> Optional[Experience]:
        """Find an experience by content fingerprint."""
        client = self._get_client()
        if client and client is not False:
            try:
                result = (
                    client.table("experiences")
                    .select("*")
                    .eq("content_fingerprint", fingerprint)
                    .execute()
                )
                if result.data and len(result.data) > 0:
                    return self._row_to_experience(result.data[0])
            except Exception as exc:
                raise ExperienceStorageError("Could not check experience duplicates") from exc
        return next((exp for exp in self._in_memory.values() if exp.content_fingerprint == fingerprint), None)

    async def export_experience(self, experience_id: str) -> Optional[Dict]:
        """Export a single experience as versioned JSON."""
        exp = await self.get_experience(experience_id)
        if not exp:
            return None

        sanitized = _sanitize_export(exp)
        return {
            "schema_version": 1,
            "exported_at": _now_iso(),
            "experience": sanitized.model_dump(),
        }

    async def export_selected_experiences(
        self, experience_ids: List[str]
    ) -> Dict[str, Any]:
        """Export multiple experiences as a versioned collection."""
        export_time = _now_iso()
        collection = {
            "schema_version": 1,
            "exported_at": export_time,
            "exported_by": "user",  # Would come from auth context
            "experience_count": 0,
            "experiences": [],
        }

        for exp_id in experience_ids:
            exp = await self.get_experience(exp_id)
            if exp:
                sanitized = _sanitize_export(exp)
                collection["experiences"].append(sanitized.model_dump())

        collection["experience_count"] = len(collection["experiences"])
        return collection

    # ── Import Preview ───────────────────────────────────────────────────────

    async def preview_import(
        self,
        experiences_data: List[Dict[str, Any]],
    ) -> ImportPreview:
        """Preview an import: validate, check duplicates, identify missing info."""
        preview = ImportPreview(
            experiences=[],
            duplicates=[],
            sanitization_applied=[],
            missing_information=[],
            validation_errors=[],
        )

        seen = set()
        for data in experiences_data:
            # Auto-generate an id if missing for preview/validation purposes
            data_with_id = dict(data)
            if "id" not in data_with_id or not data_with_id["id"]:
                data_with_id["id"] = f"exp-{hashlib.md5(data.get('title', 'unknown').encode()).hexdigest()[:8]}"

            # Validate schema
            try:
                exp = Experience(**data_with_id)
            except ValidationError as exc:
                preview.validation_errors.append(f"Validation failed for '{data.get('title', 'unknown')}': {exc}")
                continue

            # Check for duplicates
            fingerprint = _fingerprint(exp)
            existing = await self._find_by_fingerprint(fingerprint)
            if existing or fingerprint in seen:
                preview.duplicates.append(
                    {
                        "original_id": existing.id if existing else exp.id,
                        "imported_title": exp.title,
                        "original_author": existing.source.author if existing else exp.source.author,
                        "original_source": existing.source.original_url if existing else exp.source.original_url,
                        "message": "Duplicate — this experience already exists",
                    }
                )
                continue

            seen.add(fingerprint)
            # Identify missing information
            missing = []
            if not exp.source.author:
                missing.append({"field": "source.author", "note": "Author attribution missing"})
            if not exp.source.original_url and not exp.source.reference:
                missing.append({"field": "source.original_url", "note": "Source URL or reference missing"})
            if not exp.incident_date:
                missing.append({"field": "incident_date", "note": "Original incident date unknown"})
            if not exp.evidence:
                missing.append({"field": "evidence", "note": "Evidence not recorded"})

            if missing:
                preview.missing_information.append(
                    {"title": exp.title, "missing": missing}
                )

            # Track sanitization
            preview.sanitization_applied.append(
                "All exported text fields, including nested notes, are sanitized"
            )

            preview.experiences.append(exp)
            preview.importable_count += 1

        preview.total_count = len(experiences_data)
        return preview

    async def create_draft_rule_from_experience(
        self, experience_id: str, target_service: str, target_namespace: str = "prod"
    ) -> Optional[DraftRuleFromExperience]:
        """Create a draft rule from a supported experience."""
        exp = await self.get_experience(experience_id)
        if not exp:
            return None

        # Only supported experience categories can create draft rules
        supported_categories = [
            "database_connections",
            "resource_limits",
            "deployment_configuration",
        ]

        if exp.mistake_category.value not in supported_categories:
            return None

        # Map experience to draft rule fields
        if exp.mistake_category.value == "database_connections":
            candidate_constraint = (
                f"db_pool_size <= {exp.allocation if hasattr(exp, 'allocation') else 'N/A'}"
            )
            explanation = (
                f"Based on experience '{exp.title}': {exp.summary}. "
                f"The recorded evidence suggests a database connection pool constraint."
            )
            rule_id = f"{target_service}-db-pool-budget"
            manifests = [f"deploy/{target_namespace}/{target_service}/deployment.yaml"]
        elif exp.mistake_category.value == "resource_limits":
            candidate_constraint = "resource_limits <= allocation"
            explanation = (
                f"Based on experience '{exp.title}': {exp.summary}. "
                f"Resource limits should be constrained based on recorded impact."
            )
            rule_id = f"{target_service}-resource-limits"
            manifests = [f"deploy/{target_namespace}/{target_service}/deployment.yaml"]
        else:
            candidate_constraint = "deployment_config_validated"
            explanation = (
                f"Based on experience '{exp.title}': {exp.summary}. "
                f"Deployment configuration should be validated against this lesson."
            )
            rule_id = f"{target_service}-deploy-config"
            manifests = [f"deploy/{target_namespace}/{target_service}/deployment.yaml"]

        return DraftRuleFromExperience(
            experience_id=experience_id,
            experience_title=exp.title,
            experience_source=exp.source.original_url or exp.source.author or "shared experience",
            experience_evidence=exp.evidence,
            target_service=target_service,
            target_namespace=target_namespace,
            candidate_constraint=candidate_constraint,
            rule_id=rule_id,
            rule_version=1,
            manifests=manifests,
            evidence_reference=exp.source.original_url or exp.source.reference,
            explanation=explanation,
            automatic_enforcement_available=(
                exp.mistake_category.value == "database_connections"
            ),
        )

    # ── Incident Memory Integration ──────────────────────────────────────────

    async def find_relevant_experiences(
        self,
        symptoms: List[str],
        context_roles: Optional[List[str]] = None,
        limit: int = 5,
    ) -> List[ExperienceSearchResult]:
        """Find experiences relevant to current incident symptoms."""
        query = " ".join(symptoms[:3])  # Use first 3 symptoms as search query
        return await self.search_experiences(query, roles=context_roles, limit=limit)

    # ── Row mapping ──────────────────────────────────────────────────────────

    def _row_to_experience(self, row: Dict[str, Any]) -> Experience:
        """Use the canonical model for every persisted field, including practice."""
        source = row.get("source") or {}
        if isinstance(source, str):
            import json
            source = json.loads(source)
        return Experience(**{**row, "source": source})

    def _to_list_item(self, exp: Experience) -> ExperienceListItem:
        """Convert a full Experience to a list item."""
        return ExperienceListItem(
            id=exp.id,
            title=exp.title,
            summary=exp.summary,
            relevant_roles=exp.relevant_roles,
            experience_level=exp.experience_level,
            mistake_category=exp.mistake_category,
            technology_tags=exp.technology_tags,
            service_tags=exp.service_tags,
            source_type=exp.source.source_type,
            author=exp.source.author,
            verification_status=exp.verification_status,
            published_at=exp.published_at,
        )


# ── Demo experiences ──────────────────────────────────────────────────────────

DEMO_EXPERIENCES: List[Dict[str, Any]] = [
    {
        "title": "DB Pool Oversubscription During Rollout",
        "summary": "A rollout increased the combined database pool capacity beyond the service's allocation, causing connection exhaustion and request timeouts.",
        "relevant_roles": ["backend_developer", "devops_sre", "database_engineer"],
        "experience_level": "intermediate",
        "technology_tags": ["postgresql", "kubernetes", "connection-pooler"],
        "service_tags": ["checkout-api", "order-service"],
        "mistake_category": "database_connections",
        "symptoms": [
            "Connection timeout errors in application logs",
            "Increasing database connection count",
            "Request latency spike during rollout",
        ],
        "impact": "Checkout API became intermittently unavailable for 23 minutes during the rollout window.",
        "contributing_action": "Deployment configuration was updated to increase max_connections without updating the allocation record.",
        "contributing_configuration": "deployment.yaml: resources.limits.db_pool_size set to 255 without corresponding allocation update.",
        "evidence": "Database metrics showed 255 active connections vs 160 allocated. Application logs showed 'connection timeout' errors starting 5 minutes after rollout.",
        "root_cause_confidence": 0.9,
        "actions_attempted": [
            "Rolled back the deployment to previous configuration",
            "Increased connection pooler capacity temporarily",
            "Investigated connection leak hypothesis",
        ],
        "outcomes": [
            "Rollback restored service within 8 minutes",
            "Connection pooler capacity increase prevented immediate re-occurrence",
            "Connection leak investigation found no leak — the issue was capacity, not leakage",
        ],
        "resolution": "Rolled back deployment, updated allocation record to reflect actual usage, implemented pre-rollout capacity check.",
        "lessons": [
            "Always verify database allocation before increasing pool size in deployment",
            "Use the guardrail checker before merging deployment changes",
            "Capacity changes should include a corresponding allocation update",
        ],
        "prevention_checklist": [
            "Run dejavu_guardrail.py check before merging",
            "Verify allocation matches deployment configuration",
            "Include capacity calculations in PR description",
        ],
        "source": {
            "author": "DejaVu Ops Demo",
            "author_expertise_basis": "Based on the bundled incident fixture at backend/.dejavu/fixtures/incident-checkout-pool-2026-03.json",
            "original_url": "https://github.com/example/dejavu-ops/blob/main/backend/.dejavu/fixtures/incident-checkout-pool-2026-03.json",
            "reference": "incident-checkout-pool-2026-03",
            "source_type": "demo",
            "organization": "DejaVu Ops",
        },
        "incident_date": "2026-03-15",
        "published_at": "2026-03-20",
        "updated_at": "2026-03-20",
        "verification_status": "verified",
        "review_status": "approved",
    },
    {
        "title": "Missing Resource Limits Caused OOM Kill",
        "summary": "A Kubernetes deployment without resource limits was OOM-killed during a traffic spike because the container could use unlimited memory.",
        "relevant_roles": ["backend_developer", "devops_sre", "tech_lead"],
        "experience_level": "beginner",
        "technology_tags": ["kubernetes", "docker"],
        "service_tags": ["api-gateway", "user-service"],
        "mistake_category": "resource_limits",
        "symptoms": [
            "Pod restarting repeatedly with Exit Code 137",
            "Memory usage growing unbounded",
            "No resource limits defined in deployment",
        ],
        "impact": "API gateway pod restarted 12 times in 30 minutes, causing intermittent 502 errors for users.",
        "contributing_action": "Deployment was created without resource limits, assuming the platform would handle memory management.",
        "contributing_configuration": "deployment.yaml: resources.limits not defined, resources.requests only had CPU specified.",
        "evidence": "kubectl describe pod showed OOMKilled status. Deployment YAML had no memory limits. Metrics showed memory growth from 200MB to 4GB before kill.",
        "root_cause_confidence": 0.95,
        "actions_attempted": [
            "Added memory limits to deployment",
            "Investigated memory leak in application code",
            "Implemented memory monitoring alert",
        ],
        "outcomes": [
            "Adding limits stopped OOM kills immediately",
            "Memory leak investigation found a cache that grew without bounds",
            "Monitoring alert now triggers at 80% of limit",
        ],
        "resolution": "Added memory limits (512Mi) to deployment, fixed cache unbounded growth, added monitoring alert.",
        "lessons": [
            "Always define both requests and limits for Kubernetes resources",
            "Unbounded caches can cause OOM kills even without memory leaks",
            "Monitor resource usage relative to limits, not absolute values",
        ],
        "prevention_checklist": [
            "Define memory and CPU limits in every deployment",
            "Set limits based on observed peak usage + 20% headroom",
            "Add monitoring alerts at 80% of defined limits",
        ],
        "source": {
            "author": "DejaVu Ops Demo",
            "author_expertise_basis": "Common Kubernetes operational experience documented in platform runbooks",
            "original_url": None,
            "reference": "kubernetes-oom-prevention",
            "source_type": "demo",
            "organization": "DejaVu Ops",
        },
        "incident_date": "2026-02-10",
        "published_at": "2026-02-15",
        "updated_at": "2026-02-15",
        "verification_status": "verified",
        "review_status": "approved",
    },
    {
        "title": "Retry Storm Amplified Database Load",
        "summary": "A misconfigured retry policy with no backoff caused a retry storm that amplified database load 10x during a partial outage.",
        "relevant_roles": ["backend_developer", "devops_sre", "qa_test_engineer"],
        "experience_level": "intermediate",
        "technology_tags": ["python", "http-client", "database"],
        "service_tags": ["order-service", "payment-service"],
        "mistake_category": "retry_timeout_configuration",
        "symptoms": [
            "Database CPU spikes to 100% during partial outage",
            "Retry count increasing exponentially",
            "Timeout errors cascading across services",
        ],
        "impact": "During a 5-minute database partial outage, retry storms amplified load from 1000 req/s to 10000 req/s, extending recovery time to 25 minutes.",
        "contributing_action": "HTTP client was configured with immediate retries (no backoff) and unlimited retry count.",
        "contributing_configuration": "http_client_config: retry_count=5, retry_delay=0ms, backoff_strategy=none.",
        "evidence": "Application logs showed 5 retry attempts per request with no delay. Database metrics showed request rate 10x normal during outage window.",
        "root_cause_confidence": 0.85,
        "actions_attempted": [
            "Disabled retries temporarily to stabilize database",
            "Implemented exponential backoff with jitter",
            "Added circuit breaker pattern for repeated failures",
        ],
        "outcomes": [
            "Disabling retries restored database capacity within 2 minutes",
            "Exponential backoff reduced amplified load by 90%",
            "Circuit breaker prevented cascade during subsequent partial outages",
        ],
        "resolution": "Implemented exponential backoff (100ms base, 2x multiplier, 10s max), added jitter, configured circuit breaker with 50% failure threshold.",
        "lessons": [
            "Never use immediate retries without backoff in production",
            "Retry storms can amplify load beyond service capacity",
            "Circuit breakers prevent cascade failures during partial outages",
        ],
        "prevention_checklist": [
            "Use exponential backoff with minimum 100ms delay",
            "Add jitter to prevent synchronized retries",
            "Implement circuit breaker for dependent services",
            "Set maximum retry count (not unlimited)",
            "Test retry behavior under load in staging",
        ],
        "source": {
            "author": "DejaVu Ops Demo",
            "author_expertise_basis": "Common distributed systems failure pattern documented in SRE literature",
            "original_url": None,
            "reference": "retry-storm-pattern",
            "source_type": "demo",
            "organization": "DejaVu Ops",
        },
        "incident_date": "2026-01-20",
        "published_at": "2026-01-25",
        "updated_at": "2026-01-25",
        "verification_status": "verified",
        "review_status": "approved",
    },
    {
        "title": "Test Environment Drift Caused False Positive",
        "summary": "A CI check passed in the test environment but failed in production because the test environment had different resource allocations.",
        "relevant_roles": ["qa_test_engineer", "backend_developer", "tech_lead"],
        "experience_level": "beginner",
        "technology_tags": ["ci-cd", "kubernetes", "testing"],
        "service_tags": ["checkout-api", "inventory-service"],
        "mistake_category": "testing_verification",
        "symptoms": [
            "CI check passes consistently",
            "Production deployment fails capacity check",
            "Test environment has different resource allocation",
        ],
        "impact": "A deployment that passed all CI checks failed in production, requiring a rollback and 2 hours of investigation to find the environment mismatch.",
        "contributing_action": "Test environment was configured with higher resource limits than production, masking capacity issues.",
        "contributing_configuration": "test-deployment.yaml: resources.limits.cpu=4, production-deployment.yaml: resources.limits.cpu=1.",
        "evidence": "Comparing test and production deployment YAML files showed different resource limits. CI logs showed check passing with test environment config.",
        "root_cause_confidence": 0.9,
        "actions_attempted": [
            "Aligned test environment resources with production",
            "Added CI check to verify environment parity",
            "Implemented deployment preview in production-like environment",
        ],
        "outcomes": [
            "Aligning resources caught the capacity issue in CI",
            "Environment parity check prevented future drift",
            "Production-like preview environment reduced deployment failures",
        ],
        "resolution": "Standardized test and production resource allocations, added environment parity verification to CI, created production-like staging environment.",
        "lessons": [
            "Test environments must match production resources to catch capacity issues",
            "CI checks are only valid if the environment matches production",
            "Environment drift is a common source of false positives",
        ],
        "prevention_checklist": [
            "Verify test environment matches production resources",
            "Add CI check for environment configuration parity",
            "Use infrastructure-as-code for both environments",
            "Review environment changes in PRs",
        ],
        "source": {
            "author": "DejaVu Ops Demo",
            "author_expertise_basis": "Common CI/CD testing pitfall documented in platform engineering practices",
            "original_url": None,
            "reference": "test-environment-drift",
            "source_type": "demo",
            "organization": "DejaVu Ops",
        },
        "incident_date": "2026-04-01",
        "published_at": "2026-04-05",
        "updated_at": "2026-04-05",
        "verification_status": "verified",
        "review_status": "approved",
    },
    {
        "title": "Deployment Configuration Typo Blocked Rollout",
        "summary": "A YAML indentation error in a deployment configuration caused a rollout to fail validation, but the error message was unclear about the actual problem.",
        "relevant_roles": ["frontend_developer", "backend_developer", "devops_sre"],
        "experience_level": "beginner",
        "technology_tags": ["yaml", "kubectl", "kubernetes"],
        "service_tags": ["web-frontend", "api-gateway"],
        "mistake_category": "deployment_configuration",
        "symptoms": [
            "Rollout fails with validation error",
            "Error message points to line but not the actual issue",
            "YAML indentation appears correct visually",
        ],
        "impact": "Rollout blocked for 45 minutes while team searched for the issue. The actual problem was a single-space indentation error that YAML parsers reject.",
        "contributing_action": "Deployment YAML was edited manually without a YAML linter, introducing a subtle indentation error.",
        "contributing_configuration": "deployment.yaml: containers[0].env[2].value indentation was 3 spaces instead of 2.",
        "evidence": "kubectl apply failed with 'invalid field' error. YAML linter (when run manually) showed indentation error at line 47.",
        "root_cause_confidence": 0.95,
        "actions_attempted": [
            "Reviewed deployment YAML line by line",
            "Used YAML linter to validate syntax",
            "Compared with previous working version",
        ],
        "outcomes": [
            "YAML linter identified the indentation error quickly",
            "Comparing with previous version confirmed the change",
            "Adding YAML lint to CI would prevent this in future",
        ],
        "resolution": "Fixed indentation error, applied deployment successfully, added YAML lint step to CI pipeline.",
        "lessons": [
            "Always run a YAML linter before applying deployment changes",
            "YAML indentation errors are common and hard to spot visually",
            "Clear error messages matter — the default kubectl error was unhelpful",
        ],
        "prevention_checklist": [
            "Run yaml lint (yamllint) before applying deployments",
            "Use an editor with YAML syntax highlighting",
            "Add YAML validation to CI pipeline",
            "Keep a reference copy of working configurations",
        ],
        "source": {
            "author": "DejaVu Ops Demo",
            "author_expertise_basis": "Common YAML configuration error documented in platform onboarding guides",
            "original_url": None,
            "reference": "yaml-indentation-error",
            "source_type": "demo",
            "organization": "DejaVu Ops",
        },
        "incident_date": "2026-03-28",
        "published_at": "2026-03-30",
        "updated_at": "2026-03-30",
        "verification_status": "verified",
        "review_status": "approved",
    },
]


async def seed_demo_experiences(library: ExperienceLibrary) -> None:
    """Seed the shared library exactly once without nesting event loops."""
    library._ensure_tables()
    for data in DEMO_EXPERIENCES:
        existing = await library.list_experiences(search=data["title"])
        if not any(item.title == data["title"] for item in existing):
            await library.create_experience(ExperienceCreate(**data))
