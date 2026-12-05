"""Experience models for the DejaVu Ops Experience Library."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class ExperienceLevel(str, Enum):
    BEGINNER = "beginner"
    INTERMEDIATE = "intermediate"
    ADVANCED = "advanced"


class MistakeCategory(str, Enum):
    DEPLOYMENT_CONFIGURATION = "deployment_configuration"
    DATABASE_CONNECTIONS = "database_connections"
    RESOURCE_LIMITS = "resource_limits"
    RETRY_TIMEOUT_CONFIG = "retry_timeout_configuration"
    APP_COMPATIBILITY = "application_compatibility"
    INCIDENT_RESPONSE = "incident_response"
    TESTING_VERIFICATION = "testing_verification"


class DeveloperRole(str, Enum):
    FRONTEND_DEVELOPER = "frontend_developer"
    BACKEND_DEVELOPER = "backend_developer"
    DEVOPS_SRE = "devops_sre"
    DATABASE_ENGINEER = "database_engineer"
    QA_TEST_ENGINEER = "qa_test_engineer"
    TECH_LEAD = "tech_lead"


class VerificationStatus(str, Enum):
    UNVERIFIED = "unverified"
    REVIEWED = "reviewed"
    VERIFIED = "verified"


class ExperienceSource(BaseModel):
    """Attribution and provenance for an experience."""

    author: Optional[str] = None
    author_expertise_basis: Optional[str] = None
    original_url: Optional[str] = None
    reference: Optional[str] = None
    source_type: str = "shared"  # "shared", "imported", "demo"
    organization: Optional[str] = None


class ExperienceCreate(BaseModel):
    """Fields required to create a new experience."""

    title: str
    summary: str
    relevant_roles: List[DeveloperRole] = Field(default_factory=list)
    experience_level: ExperienceLevel = ExperienceLevel.INTERMEDIATE
    technology_tags: List[str] = Field(default_factory=list)
    service_tags: List[str] = Field(default_factory=list)
    mistake_category: MistakeCategory
    symptoms: List[str] = Field(default_factory=list)
    impact: Optional[str] = None
    contributing_action: Optional[str] = None
    contributing_configuration: Optional[str] = None
    evidence: Optional[str] = None
    root_cause_confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    actions_attempted: List[str] = Field(default_factory=list)
    outcomes: List[str] = Field(default_factory=list)
    resolution: Optional[str] = None
    lessons: List[str] = Field(default_factory=list)
    prevention_checklist: List[str] = Field(default_factory=list)
    source: ExperienceSource
    incident_date: Optional[str] = None
    published_at: Optional[str] = None
    updated_at: Optional[str] = None
    local_practice: Optional[Dict[str, Any]] = None  # exercise practice metadata
    id: Optional[str] = None  # optional pre-assigned id (for import preview flows)


class Experience(BaseModel):
    """Full experience record with server-assigned fields."""

    id: str
    schema_version: int = 1
    title: str
    summary: str
    relevant_roles: List[DeveloperRole] = Field(default_factory=list)
    experience_level: ExperienceLevel
    technology_tags: List[str] = Field(default_factory=list)
    service_tags: List[str] = Field(default_factory=list)
    mistake_category: MistakeCategory
    symptoms: List[str] = Field(default_factory=list)
    impact: Optional[str] = None
    contributing_action: Optional[str] = None
    contributing_configuration: Optional[str] = None
    evidence: Optional[str] = None
    root_cause_confidence: float = 0.5
    actions_attempted: List[str] = Field(default_factory=list)
    outcomes: List[str] = Field(default_factory=list)
    resolution: Optional[str] = None
    lessons: List[str] = Field(default_factory=list)
    prevention_checklist: List[str] = Field(default_factory=list)
    source: ExperienceSource
    incident_date: Optional[str] = None
    published_at: Optional[str] = None
    updated_at: Optional[str] = None
    verification_status: VerificationStatus = VerificationStatus.UNVERIFIED
    content_fingerprint: Optional[str] = None  # SHA-256 of canonical content for dedup
    imported_from_id: Optional[str] = None  # Original experience ID if imported
    import_date: Optional[str] = None
    importing_user: Optional[str] = None
    local_notes: Optional[str] = None
    local_practice: Optional[Dict[str, Any]] = None  # exercise practice metadata
    review_status: str = "pending"  # "pending", "reviewed", "approved"


class ExperienceListItem(BaseModel):
    """Lightweight experience for list/search results."""

    id: str
    title: str
    summary: str
    relevant_roles: List[DeveloperRole]
    experience_level: ExperienceLevel
    mistake_category: MistakeCategory
    technology_tags: List[str]
    service_tags: List[str]
    source_type: str
    author: Optional[str] = None
    verification_status: VerificationStatus = VerificationStatus.UNVERIFIED
    published_at: Optional[str] = None


class ExperienceSearchResult(BaseModel):
    """Search result with relevance explanation."""

    experience: Experience
    match_reasons: List[str] = Field(default_factory=list)
    similarity_score: Optional[float] = None


class ImportedExperience(BaseModel):
    """Experience imported from an external source."""

    original_experience_id: str
    original_author: Optional[str] = None
    original_source: Optional[str] = None
    original_incident_date: Optional[str] = None
    import_date: str
    importing_user: Optional[str] = None
    local_notes: Optional[str] = None
    review_status: str = "pending"
    is_update: bool = False  # True if re-importing same experience


class ImportPreview(BaseModel):
    """Preview of an import before confirmation."""

    experiences: List[Experience] = Field(default_factory=list)
    duplicates: List[Dict[str, Any]] = Field(default_factory=list)
    sanitization_applied: List[str] = Field(default_factory=list)
    missing_information: List[Dict[str, Any]] = Field(default_factory=list)
    validation_errors: List[str] = Field(default_factory=list)
    total_count: int = 0
    importable_count: int = 0


class DraftRuleFromExperience(BaseModel):
    """Draft rule created from an experience."""

    experience_id: str
    experience_title: str
    experience_source: str
    experience_evidence: Optional[str] = None
    target_service: str
    target_namespace: str = "prod"
    candidate_constraint: str
    rule_id: str
    rule_version: int = 1
    manifests: List[str] = Field(default_factory=list)
    evidence_reference: Optional[str] = None
    explanation: str
    automatic_enforcement_available: bool = True
