from typing import Dict, List, Optional
from uuid import UUID
from datetime import datetime, timezone
import logging

from ..models.event import Event, EventType
from ..models.incident import Incident, IncidentStatus
from ..models.prediction import PredictionOutcome
from .incident_memory import IncidentMemory
from .gemini_service import GeminiService
from .cascade_prediction import CascadePredictionService

logger = logging.getLogger(__name__)


def _as_utc(value) -> Optional[datetime]:
    """Normalise DB timestamps (ISO strings or datetimes, aware or naive) to UTC."""
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class PostMortemEngine:
    def __init__(self, memory: IncidentMemory, gemini: GeminiService):
        self.memory = memory
        self.gemini = gemini
        self.prediction_service = CascadePredictionService(memory, gemini)

    async def generate_post_mortem(self, incident_id: UUID) -> Dict:
        incident = await self.memory.get_incident(incident_id)
        if not incident:
            raise ValueError(f"Incident {incident_id} not found")

        events = await self.memory.get_events(incident_id)
        predictions = await self.prediction_service.get_predictions(incident_id)

        # Resolved incidents summarise start-to-resolution; an active incident
        # generates a live draft covering the window so far. Timestamps come back
        # from Postgres tz-aware while utcnow() is naive, so normalise both.
        end_time = incident.resolved_at or (
            datetime.now(timezone.utc) if incident.status == IncidentStatus.ACTIVE else None
        )
        started_at = _as_utc(incident.started_at)
        end_time = _as_utc(end_time)
        duration_minutes = 0.0
        if end_time and started_at:
            duration_minutes = (end_time - started_at).total_seconds() / 60.0

        events_data = [
            {
                "timestamp": event.timestamp.isoformat(),
                "type": event.type.value,
                "actor": event.actor,
                "content": event.content,
                "source": event.source.value,
            }
            for event in events
        ]

        warnings_data = await self._collect_warnings(incident_id, events)

        predictions_data = [
            {
                "predicted_failure": p.predicted_failure,
                "confidence": p.confidence,
                "time_to_failure_minutes": p.time_to_failure_minutes,
                "outcome": p.outcome.value if p.outcome else "unresolved",
            }
            for p in predictions
        ]

        post_mortem_data = await self.gemini.generate_post_mortem(
            events=events_data,
            warnings=warnings_data,
            duration_minutes=duration_minutes,
            predictions=predictions_data if predictions_data else None,
        )

        post_mortem_data["incident_id"] = str(incident_id)

        if predictions:
            try:
                retrospective = await self.gemini.generate_prediction_retrospective(
                    predictions=predictions_data,
                    events=events_data,
                )
                post_mortem_data["prediction_retrospective"] = retrospective
            except Exception as e:
                logger.error(f"Prediction retrospective failed: {e}")
                post_mortem_data["prediction_retrospective"] = None

        saved = await self.memory.save_post_mortem(post_mortem_data)

        return self.annotate(incident, saved)

    def annotate(self, incident: Incident, post_mortem: Dict) -> Dict:
        """Mark a stored report as a live draft until it reflects the resolution."""
        result = dict(post_mortem)
        result["incident_status"] = incident.status.value
        is_draft = incident.status != IncidentStatus.RESOLVED
        if not is_draft:
            generated_at = _as_utc(result.get("generated_at"))
            resolved_at = _as_utc(incident.resolved_at)
            # A report written before the incident closed is still a draft.
            if generated_at and resolved_at and generated_at < resolved_at:
                is_draft = True
        result["is_draft"] = is_draft
        return result

    async def refresh_after_resolution(self, incident_id: UUID) -> Optional[Dict]:
        """Regenerate an existing draft once its incident resolves.

        Returns the fresh report, or None when there is nothing to regenerate.
        """
        incident = await self.memory.get_incident(incident_id)
        if not incident or incident.status != IncidentStatus.RESOLVED:
            return None

        existing = await self.memory.get_post_mortem(incident_id)
        if not existing:
            return None

        # A report already written after the resolution is final — don't spend
        # another model call on it.
        if not self.annotate(incident, existing)["is_draft"]:
            return None

        return await self.generate_post_mortem(incident_id)

    async def _collect_warnings(
        self, incident_id: UUID, events: List[Event]
    ) -> List[Dict]:
        warnings = []
        for event in events:
            if event.type == EventType.ACTION and event.embedding:
                similar = await self.memory.search_similar_events(
                    embedding=event.embedding,
                    event_type=EventType.ACTION,
                    threshold=0.85,
                    limit=1,
                )
                if similar:
                    warnings.append(
                        {
                            "action_content": event.content,
                            "similarity_score": similar[0].get("similarity", 0),
                        }
                    )
        return warnings

    async def export_as_markdown(self, incident_id: UUID) -> str:
        incident = await self.memory.get_incident(incident_id)
        post_mortem = await self.memory.get_post_mortem(incident_id)

        if not post_mortem:
            raise ValueError("Post-mortem not found")

        md = f"# Post-Mortem: {incident.title}\n\n"
        md += f"**Status:** {incident.status.value}\n"
        if self.annotate(incident, post_mortem)["is_draft"]:
            md += "**Draft:** yes — regenerated when the incident resolves\n"
        md += f"**Started:** {incident.started_at.isoformat()}\n"
        if incident.resolved_at:
            md += f"**Resolved:** {incident.resolved_at.isoformat()}\n"
        md += "\n---\n\n"

        md += f"## Summary\n\n{post_mortem['summary']}\n\n"

        md += "## Timeline\n\n"
        md += "| Time | Event |\n|---|---|\n"
        for item in post_mortem.get("timeline", []):
            md += f"| {item.get('time', 'N/A')} | {item.get('event', 'N/A')} |\n"
        md += "\n"

        md += f"## Root Cause Hypothesis\n\n{post_mortem['root_cause_hypothesis']}\n\n"

        md += "## Actions & Outcomes\n\n"
        for item in post_mortem.get("actions_and_outcomes", []):
            md += f"- **Action:** {item.get('action', 'N/A')}\n"
            md += f"  **Outcome:** {item.get('outcome', 'N/A')}\n\n"

        md += "## Contributing Factors\n\n"
        for factor in post_mortem.get("contributing_factors", []):
            md += f"- {factor}\n"
        md += "\n"

        md += "## Follow-up Action Items\n\n"
        for item in post_mortem.get("follow_up_items", []):
            md += f"- [ ] {item}\n"
        md += "\n"

        retrospective = post_mortem.get("prediction_retrospective")
        if retrospective:
            md += "## Prediction Retrospective\n\n"

            if retrospective.get("most_predictive_signals"):
                md += "### Most Predictive Signals\n\n"
                for signal in retrospective["most_predictive_signals"]:
                    md += f"- {signal}\n"
                md += "\n"

            if retrospective.get("most_accurate_prediction"):
                md += f"### Most Accurate Prediction\n\n{retrospective['most_accurate_prediction']}\n\n"

            if retrospective.get("earlier_prediction_opportunity"):
                md += f"### Earlier Prediction Opportunity\n\n{retrospective['earlier_prediction_opportunity']}\n\n"

            if retrospective.get("missed_signals"):
                md += "### Missed Signals\n\n"
                for signal in retrospective["missed_signals"]:
                    md += f"- {signal}\n"
                md += "\n"

        return md
