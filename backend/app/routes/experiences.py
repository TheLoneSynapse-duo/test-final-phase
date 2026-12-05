"""Experience Library API routes for DejaVu Ops."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query, Header
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field
from uuid import UUID
from typing import Literal
import hmac
from app.config import settings
from app.services.experience_advisor import ExperienceAdvisor

from app.guardrails.rules import (
    build_draft, default_draft_dir, default_rule_dir, load_rules, save_rule, validate_rule,
)
from app.models.experience import (
    DraftRuleFromExperience,
    Experience,
    ExperienceCreate,
    ExperienceListItem,
    ExperienceSearchResult,
    ImportPreview,
    VerificationStatus,
)
from app.services.experience_library import (
    ExperienceLibrary,
    ExperienceStorageError,
    _sanitize_export,
    seed_demo_experiences,
)

logger = logging.getLogger(__name__)

class ExperienceRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def storage_errors(request):
            try:
                return await handler(request)
            except ExperienceStorageError as exc:
                logger.error("Experience storage unavailable: %s", exc)
                raise HTTPException(
                    status_code=503,
                    detail="Experience storage is unavailable. Check the database connection and apply migrations 006, 007 and 009.",
                ) from exc

        return storage_errors


router = APIRouter(prefix="/api/experiences", tags=["experiences"], route_class=ExperienceRoute)

# Module-level library instance (uses Supabase when configured)
_library = ExperienceLibrary()
_advisor = ExperienceAdvisor(_library)

# Seed demo experiences on first access
_seed_done = False


_seed_lock = asyncio.Lock()


async def _get_library() -> ExperienceLibrary:
    global _seed_done
    if not _seed_done:
        async with _seed_lock:
            if not _seed_done:
                await seed_demo_experiences(_library)
                _seed_done = True
    return _library


async def _get_advisor():
    library = await _get_library()
    _advisor.library = library
    return _advisor


class LessonReview(BaseModel):
    reviewer: str = Field(min_length=2, max_length=80)
    service: str = Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9._-]+$")
    environment: str = Field(min_length=1, max_length=60, pattern=r"^[a-zA-Z0-9._-]+$")
    approved: bool
    notes: str = Field(default="", max_length=1000)


class AdvisorContext(BaseModel):
    service: str = Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9._-]+$")
    environment: str = Field(min_length=1, max_length=60, pattern=r"^[a-zA-Z0-9._-]+$")
    technology_tags: List[str] = Field(default_factory=list, max_length=20)
    enabled: bool = True


class AdvisorFeedback(BaseModel):
    value: Literal["useful", "irrelevant"]


@router.get("/advisor/incidents/{incident_id}/context")
async def advisor_context(incident_id: UUID):
    return await (await _get_advisor()).context(incident_id)


@router.put("/advisor/incidents/{incident_id}/context")
async def save_advisor_context(incident_id: UUID, payload: AdvisorContext):
    data = payload.model_dump()
    data["service"] = data["service"].lower()
    data["environment"] = data["environment"].lower()
    data["technology_tags"] = [tag.strip().lower()[:80] for tag in data["technology_tags"] if tag.strip()]
    return await (await _get_advisor()).context(incident_id, data)


@router.get("/advisor/incidents/{incident_id}/warnings")
async def advisor_warnings(incident_id: UUID):
    return await (await _get_advisor()).warnings(incident_id)


@router.post("/advisor/warnings/{warning_id}/feedback")
async def advisor_feedback(warning_id: UUID, payload: AdvisorFeedback):
    try:
        return await (await _get_advisor()).feedback(warning_id, payload.value)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/{experience_id}/review")
async def get_lesson_review(experience_id: str):
    advisor = await _get_advisor()
    if not await advisor.library.get_experience(experience_id):
        raise HTTPException(404, "Experience not found")
    return await advisor.get_review(experience_id)


@router.put("/{experience_id}/review")
async def review_lesson(experience_id: str, payload: LessonReview,
                        x_experience_review_key: Optional[str] = Header(default=None)):
    if not settings.EXPERIENCE_REVIEW_SECRET:
        raise HTTPException(503, "Set EXPERIENCE_REVIEW_SECRET on the backend to enable workspace review")
    if not x_experience_review_key or not hmac.compare_digest(
        x_experience_review_key.encode(), settings.EXPERIENCE_REVIEW_SECRET.encode(),
    ):
        raise HTTPException(403, "Invalid workspace review key")
    try:
        return await (await _get_advisor()).review(
            experience_id, payload.reviewer.strip(), payload.service.lower(),
            payload.environment.lower(), payload.approved, payload.notes.strip(),
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


# ── exercise state persistence (in-memory, for the interactive exercise API) ──

# In-memory store keyed by exercise_id. State persists across requests
# within a single process only — it is lost on server restart or across
# multiple server workers. This is sufficient for the interactive exercise
# demo but is not a durable store; in production, exercise run state would
# be persisted alongside the saved learning record.
_exercise_state: Dict[str, Any] = {}


def _get_exercise_state(exercise_id: str) -> Any:
    """Return the persisted exercise instance for the given id, or create a fresh one."""
    if exercise_id not in _exercise_state:
        exercise = find_exercise(exercise_id)
        if exercise is None:
            return None
        _exercise_state[exercise_id] = exercise
    return _exercise_state[exercise_id]


def _reset_exercise_state(exercise_id: str) -> bool:
    """Reset the exercise state to initial and return True, or False if unknown."""
    exercise = find_exercise(exercise_id)
    if exercise is None:
        return False
    exercise.reset()
    _exercise_state[exercise_id] = exercise
    return True


# ── Experience CRUD ──────────────────────────────────────────────────────────

@router.post("", response_model=Experience)
async def create_experience(payload: ExperienceCreate):
    """Create a new experience record."""
    library = await _get_library()
    try:
        return await library.create_experience(payload)
    except ExperienceStorageError:
        raise
    except Exception as exc:
        logger.error("Failed to create experience: %s", exc)
        raise HTTPException(status_code=500, detail=f"Failed to create experience: {exc}")


@router.get("", response_model=List[ExperienceListItem])
async def list_experiences(
    role: Optional[str] = Query(None, description="Filter by developer role"),
    level: Optional[str] = Query(None, description="Filter by experience level"),
    category: Optional[str] = Query(None, description="Filter by mistake category"),
    search: Optional[str] = Query(None, description="Search in title and summary"),
    limit: int = Query(50, ge=1, le=200, description="Maximum results"),
    offset: int = Query(0, ge=0, description="Offset for pagination"),
):
    """List experiences with optional filtering."""
    library = await _get_library()
    return await library.list_experiences(
        role=role,
        level=level,
        category=category,
        search=search,
        limit=limit,
        offset=offset,
    )


@router.get("/search", response_model=List[ExperienceSearchResult])
async def search_experiences(
    q: str = Query(..., description="Search query"),
    roles: Optional[str] = Query(None, description="Comma-separated roles to filter"),
    limit: int = Query(10, ge=1, le=100, description="Maximum results"),
):
    """Search experiences by text with relevance scoring."""
    library = await _get_library()
    role_list = [r.strip() for r in roles.split(",")] if roles else None
    return await library.search_experiences(query=q, roles=role_list, limit=limit)


@router.put("/{experience_id}", response_model=Experience)
async def update_experience(
    experience_id: str,
    payload: Dict[str, Any],
):
    """Update an experience record."""
    library = await _get_library()
    exp = await library.update_experience(experience_id, payload)
    if not exp:
        raise HTTPException(status_code=404, detail=f"Experience {experience_id} not found")
    return exp


@router.delete("/{experience_id}")
async def delete_experience(experience_id: str):
    """Mark an experience as rejected (soft delete)."""
    library = await _get_library()
    success = await library.delete_experience(experience_id)
    if not success:
        raise HTTPException(status_code=404, detail=f"Experience {experience_id} not found")
    return {"status": "deleted", "experience_id": experience_id}


# ── Export ───────────────────────────────────────────────────────────────────

@router.get("/{experience_id}/export")
async def export_experience(experience_id: str):
    """Export a single experience as versioned JSON."""
    library = await _get_library()
    export_data = await library.export_experience(experience_id)
    if not export_data:
        raise HTTPException(status_code=404, detail=f"Experience {experience_id} not found")
    return export_data


@router.post("/export-selected")
async def export_selected_experiences(payload: Dict[str, List[str]]):
    """Export multiple selected experiences as a versioned collection."""
    library = await _get_library()
    experience_ids = payload.get("experience_ids", [])
    if not experience_ids:
        raise HTTPException(status_code=400, detail="No experience_ids provided")
    return await library.export_selected_experiences(experience_ids)


# ── Import ───────────────────────────────────────────────────────────────────

@router.post("/import/preview", response_model=ImportPreview)
async def preview_import(payload: Dict[str, List[Dict[str, Any]]]):
    """Preview an import: validate, check duplicates, identify missing info."""
    library = await _get_library()
    experiences_data = payload.get("experiences", [])
    return await library.preview_import(experiences_data)


class ImportConfirmRequest(BaseModel):
    experiences: List[Experience]
    importing_user: Optional[str] = None
    local_notes: Optional[str] = None


@router.post("/import/confirm")
async def confirm_import(payload: ImportConfirmRequest):
    """Confirm and execute an import."""
    library = await _get_library()
    experiences_data = payload.experiences
    importing_user = payload.importing_user
    local_notes = payload.local_notes

    if not experiences_data:
        raise HTTPException(status_code=400, detail="No experiences to import")

    results = await library.import_experiences(
        experiences_data,
        importing_user=importing_user,
        local_notes=local_notes,
    )

    return {
        "imported_count": len(results["imported"]),
        "duplicate_count": len(results["duplicates"]),
        "failed_count": len(results["failed"]),
        "imported_ids": [exp.id for exp in results["imported"]],
        "duplicates": results["duplicates"],
        "failed": results["failed"],
    }


# ── Draft Rule from Experience ───────────────────────────────────────────────

@router.post("/{experience_id}/draft-rule")
async def create_draft_rule_from_experience(
    experience_id: str,
    payload: Dict[str, str],
):
    """Create a draft rule from a supported experience."""
    library = await _get_library()
    target_service = payload.get("target_service", "checkout-api")
    target_namespace = payload.get("target_namespace", "prod")

    import re
    if not all(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", name) for name in (target_service, target_namespace)):
        raise HTTPException(status_code=422, detail="Service and namespace must be valid Kubernetes names.")

    draft = await library.create_draft_rule_from_experience(
        experience_id, target_service, target_namespace
    )
    if not draft:
        # Check if experience exists but category not supported
        exp = await library.get_experience(experience_id)
        if not exp:
            raise HTTPException(status_code=404, detail=f"Experience {experience_id} not found")
        raise HTTPException(
            status_code=400,
            detail=f"Experience category '{exp.mistake_category.value}' does not support automatic rule drafting. "
                   f"Manual review required.",
        )

    if not draft.automatic_enforcement_available:
        raise HTTPException(status_code=400, detail="Automatic enforcement currently supports database connection budgets only.")

    adopted, _ = load_rules(default_rule_dir())
    drafts, _ = load_rules(default_draft_dir())
    # Extend the adopted rule for this exact target. Its ID can differ from the
    # service-derived candidate (checkout-db-pool-budget vs checkout-api-...).
    matching_ids = {
        item.rule["rule_id"] for item in adopted
        if item.rule.get("class") == "k8s-deployment-db-pool"
        and item.rule.get("target") == {
            "namespace": target_namespace, "deployment": target_service, "container": target_service,
        }
    }
    if len(matching_ids) > 1:
        raise HTTPException(status_code=409, detail="Multiple capacity rules target this service. Select the rule to extend before drafting.")
    if matching_ids:
        draft.rule_id = matching_ids.pop()
    draft.rule_version = max(
        (item.rule["version"] for item in adopted + drafts if item.rule.get("rule_id") == draft.rule_id),
        default=0,
    ) + 1
    rule = build_draft(
        rule_id=draft.rule_id,
        version=draft.rule_version,
        incident={
            "id": draft.experience_id,
            "title": draft.experience_title,
            "url": draft.experience_source,
            "note": "Imported from experience library",
        },
        evidence_reference=draft.evidence_reference or f"experience:{experience_id}",
        evidence_quote=draft.experience_evidence or draft.explanation,
        target={
            "namespace": draft.target_namespace,
            "deployment": draft.target_service,
            "container": draft.target_service,
        },
        allocation_connections=None,  # To be filled by reviewer
        allocation_source="to be determined by reviewer",
        pool_env_var="DB_POOL_SIZE",
        title=f"Draft: {draft.experience_title}",
        manifests=draft.manifests,
    )

    # Save the draft
    problems = validate_rule(rule)
    rule["review"]["blocked_by"] = [problem["code"] for problem in problems]
    path = save_rule(rule, default_draft_dir(), allow_incomplete_draft=True)

    return {
        "draft_rule": rule,
        "ready_for_review": not problems,
        "issues": problems,
        "draft_path": str(path),
        "draft_rule_from_experience": draft.model_dump(),
        "message": (
            f"Draft rule created from experience '{draft.experience_title}'. "
            f"Review the allocation and evidence, then adopt: POST /api/guardrails/rules/adopt. "
            f"{'Automatic enforcement is available for this category.' if draft.automatic_enforcement_available else 'Automatic enforcement is not available for this category; manual review required.'}"
        ),
    }


# ── Incident Memory Integration ─────────────────────────────────────────────

@router.get("/relevant")
async def get_relevant_experiences(
    symptoms: str = Query(..., description="Comma-separated symptoms"),
    roles: Optional[str] = Query(None, description="Comma-separated roles"),
):
    """Find experiences relevant to current incident symptoms."""
    library = await _get_library()
    symptom_list = [s.strip() for s in symptoms.split(",")]
    role_list = [r.strip() for r in roles.split(",")] if roles else None
    return await library.find_relevant_experiences(symptom_list, role_list)


# ── Health / Demo Data ───────────────────────────────────────────────────────

@router.get("/demo")
async def get_demo_experiences():
    """Get the bundled demonstration experiences."""
    from app.services.experience_library import DEMO_EXPERIENCES

    return {
        "count": len(DEMO_EXPERIENCES),
        "experiences": DEMO_EXPERIENCES,
        "note": "These are demonstration experiences for the Experience Library feature.",
    }


@router.get("/categories")
async def list_categories():
    """List available mistake categories and their descriptions."""
    from app.models.experience import MistakeCategory

    return {
        "categories": [
            {
                "value": cat.value,
                "label": cat.value.replace("_", " ").title(),
                "description": _category_description(cat.value),
            }
            for cat in MistakeCategory
        ]
    }


def _category_description(category: str) -> str:
    descriptions = {
        "deployment_configuration": "Issues with Kubernetes deployment YAML, manifest structure, or configuration values.",
        "database_connections": "Database connection pool sizing, connection limits, and allocation management.",
        "resource_limits": "CPU, memory, and other resource limits in container orchestration.",
        "retry_timeout_configuration": "Retry policies, timeouts, backoff strategies, and circuit breakers.",
        "application_compatibility": "Version mismatches, API compatibility, and dependency issues.",
        "incident_response": "Response procedures, communication, and coordination during incidents.",
        "testing_verification": "Test environment configuration, verification gaps, and false positives.",
    }
    return descriptions.get(category, "No description available.")


# ── Incident Exercises API ──────────────────────────────────────────────────

from app.guardrails.exercises import (
    ALL_EXERCISES,
    ExerciseResult,
    describe_all_exercises,
    find_exercise,
)


class ExerciseResultResponse(BaseModel):
    """Pydantic mirror of the ExerciseResult dataclass for API serialization."""
    exercise_id: str
    step: str
    ok: bool
    message: str
    state_snapshot: Dict[str, Any] = Field(default_factory=dict)


class ExerciseCatalogEntry(BaseModel):
    exercise_id: str
    incident_date: str
    organization: str
    source_url: str
    relevant_roles: List[str]
    technologies: List[str]
    historical_summary: str
    local_reproduction: str
    synthetic_data: str


class ExerciseMetadata(BaseModel):
    exercise_id: str
    incident_date: str
    organization: str
    source_url: str
    relevant_roles: List[str]
    technologies: List[str]
    historical_summary: str
    local_reproduction: str
    synthetic_data: str
    available_steps: List[str]


class ExerciseStateResponse(BaseModel):
    exercise_id: str
    state_snapshot: Dict[str, Any]


class StepRequest(BaseModel):
    step: str
    params: Dict[str, Any] = Field(default_factory=dict)


class SaveLearningRequest(BaseModel):
    user_id: str
    notes: str = ""
    practice_outcome: str = ""


class SaveLearningResponse(BaseModel):
    success: bool
    experience_id: Optional[str] = None
    message: str


@router.get("/exercises", response_model=List[ExerciseCatalogEntry])
async def list_exercise_catalog():
    """Return the catalog of available incident exercises."""
    return describe_all_exercises()


@router.get("/exercises/{exercise_id}", response_model=ExerciseMetadata)
async def get_exercise_metadata(exercise_id: str):
    """Get metadata and available steps for an exercise."""
    exercise = _get_exercise_state(exercise_id)
    if exercise is None:
        raise HTTPException(status_code=404, detail=f"Exercise {exercise_id} not found")
    return ExerciseMetadata(
        exercise_id=exercise.exercise_id,
        incident_date=exercise.incident_date,
        organization=exercise.organization,
        source_url=exercise.source_url,
        relevant_roles=exercise.relevant_roles,
        technologies=exercise.technologies,
        historical_summary=exercise.historical_summary,
        local_reproduction=exercise.local_reproduction,
        synthetic_data=exercise.synthetic_data,
        available_steps=exercise.step_names(),
    )


@router.post("/exercises/{exercise_id}/reset")
async def reset_exercise(exercise_id: str):
    """Reset an exercise to its initial state."""
    if not _reset_exercise_state(exercise_id):
        raise HTTPException(status_code=404, detail=f"Exercise {exercise_id} not found")
    return {"status": "reset", "exercise_id": exercise_id}


@router.post("/exercises/{exercise_id}/step", response_model=ExerciseResultResponse)
async def run_exercise_step(
    exercise_id: str,
    request: StepRequest,
):
    """Execute a single step of an exercise.

    The request body must contain a `step` name and optional `params`.
    Step names are the public method names on the exercise instance.
    """
    exercise = _get_exercise_state(exercise_id)
    if exercise is None:
        raise HTTPException(status_code=404, detail=f"Exercise {exercise_id} not found")

    step_name = request.step
    params = request.params

    # Validate the step name is a known public method
    if step_name not in exercise.step_names():
        raise HTTPException(
            status_code=400,
            detail=f"Unknown step {step_name!r}. Available steps: {exercise.step_names()}",
        )

    try:
        result = getattr(exercise, step_name)(**params)
    except TypeError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid parameters for step {step_name!r}: {exc}",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Step {step_name!r} failed: {exc}",
        )

    # ExerciseResult steps return the dataclass; dict-returning steps
    # (e.g. Cloudflare demonstrate) are wrapped into an ExerciseResult;
    # None-returning steps (e.g. setters) are treated as successful.
    if result is None:
        result = ExerciseResult(
            exercise_id=exercise_id,
            step=step_name,
            ok=True,
            message=f"Step '{step_name}' completed",
        )
    elif isinstance(result, dict):
        result = ExerciseResult(
            exercise_id=exercise_id,
            step=step_name,
            ok=True,
            message=f"Step '{step_name}' completed",
            state_snapshot=result,
        )

    return ExerciseResultResponse(
        exercise_id=result.exercise_id,
        step=result.step,
        ok=result.ok,
        message=result.message,
        state_snapshot=result.state_snapshot,
    )


@router.get("/exercises/{exercise_id}/state", response_model=ExerciseStateResponse)
async def get_exercise_state(exercise_id: str):
    """Get the current state snapshot of an exercise."""
    exercise = _get_exercise_state(exercise_id)
    if exercise is None:
        raise HTTPException(status_code=404, detail=f"Exercise {exercise_id} not found")
    return ExerciseStateResponse(
        exercise_id=exercise_id,
        state_snapshot=exercise._snapshot(),
    )


@router.post("/exercises/{exercise_id}/save-learning", response_model=SaveLearningResponse)
async def save_exercise_learning(
    exercise_id: str,
    request: SaveLearningRequest,
):
    """Save the practice outcome as a saved learning in the Experience Library.

    Creates a new Experience record with the practice metadata preserved:
    incident date, organization, source URL, local reproduction description,
    synthetic data designation, user actions, and practice outcome.

    Metadata is read from a fresh exercise instance so the saved record
    reflects the exercise's canonical description, not any in-progress
    state from a current run.
    """
    from datetime import datetime, timezone

    # Snapshot canonical metadata from a fresh instance — these fields
    # (organization, source_url, synthetic_data, local_reproduction, etc.)
    # are constant per exercise and should not depend on run state.
    exercise = find_exercise(exercise_id)
    if exercise is None:
        raise HTTPException(status_code=404, detail=f"Exercise {exercise_id} not found")

    lib = await _get_library()

    # Build the experience data from exercise metadata + practice record
    import_data = {
        "title": f"Practiced: {exercise.organization} — {exercise.exercise_id}",
        "summary": (
            f"Reproduction exercise for the {exercise.organization} "
            f"incident on {exercise.incident_date}. "
            f"Practice outcome: {request.practice_outcome or 'not recorded'}."
        ),
        "relevant_roles": exercise.relevant_roles,
        "experience_level": "intermediate",
        "mistake_category": "incident_response",
        "incident_date": exercise.incident_date,
        "source": {
            "author": request.user_id,
            "original_url": exercise.source_url,
            "source_type": "imported",
        },
        "local_notes": request.notes,
        "local_practice": {
            "exercise_id": exercise.exercise_id,
            "exercise_title": f"{exercise.organization} incident reproduction",
            "practice_outcome": request.practice_outcome,
            "synthetic_data": exercise.synthetic_data,
            "local_reproduction": exercise.local_reproduction,
            "practiced_at": datetime.now(timezone.utc).isoformat(),
            "practicing_user": request.user_id,
        },
    }

    try:
        # Preview to validate and get the auto-generated id
        preview = await lib.preview_import([import_data])
        if preview.importable_count == 0:
            return SaveLearningResponse(
                success=False,
                message=f"Preview failed: {preview.validation_errors}",
            )
        # Use the preview-generated experience (includes auto id)
        exp = preview.experiences[0]
        # Import the experience (create_experience stores in _in_memory)
        import_result = await lib.import_experiences(
            [exp],
            importing_user=request.user_id,
        )
        if import_result["imported"]:
            saved_title = import_result["imported"][0].title
            return SaveLearningResponse(
                success=True,
                experience_id=import_result["imported"][0].id,
                message=f"Practice record saved as experience '{saved_title}'.",
            )
        return SaveLearningResponse(
            success=False,
            message="Import produced no imported experiences",
        )
    except Exception as exc:
        return SaveLearningResponse(
            success=False,
            message=f"Failed to save learning: {exc}",
        )


# Static GET routes must precede this catch-all identifier route.
@router.get("/{experience_id}", response_model=Experience)
async def get_experience(experience_id: str):
    """Get a single experience by ID."""
    library = await _get_library()
    exp = await library.get_experience(experience_id)
    if not exp:
        raise HTTPException(status_code=404, detail=f"Experience {experience_id} not found")
    return exp
