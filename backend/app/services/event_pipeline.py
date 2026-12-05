import asyncio
import logging
from typing import Optional
from uuid import UUID

from ..models.event import EventType, EventSource
from ..services.gemini_service import GeminiService
from ..services.incident_memory import IncidentMemory
from ..services.cascade_prediction import CascadePredictionService
from ..services.embedding_service import EmbeddingService
from ..services.privacy_pipeline import PrivacyPipeline, RedactionError
from ..services.warning_system import WarningSystem
from ..services.slack_listener import SlackListener
from ..websocket.manager import ws_manager
from ..config import settings
from slack_sdk import WebClient

logger = logging.getLogger(__name__)


class EventPipeline:
    def __init__(self):
        self.gemini = GeminiService()
        self.memory = IncidentMemory()
        self.prediction_service = CascadePredictionService(self.memory, self.gemini)
        self.embedding = EmbeddingService()
        self.privacy = PrivacyPipeline()
        self.warning_system = WarningSystem(self.memory, self.gemini)
        self._slack_listener: Optional[SlackListener] = None

    def set_slack_listener(self, listener: SlackListener):
        self._slack_listener = listener

    async def process_text_event(
        self,
        incident_id: UUID,
        content: str,
        source: EventSource = EventSource.SLACK,
        actor: Optional[str] = None,
    ) -> dict:
        try:
            extractions = await self.gemini.extract_events_from_text(content, source.value)

            if not extractions:
                extractions = self.gemini._fallback_extract(content)

            events = []
            warnings = []
            experience_warnings = []
            co_responder = None

            for extraction in extractions:
                event_actor = actor or extraction.actor

                event_data = {
                    "incident_id": incident_id,
                    "source": source.value,
                    "actor": event_actor,
                    "type": extraction.type.value,
                    "content": extraction.content,
                    "embedding": await self.embedding.get_embedding(extraction.content),
                    "confidence": extraction.confidence,
                    "references_prior_event": extraction.references_prior_event,
                }

                event = await self.memory.create_event(event_data)
                events.append(event)

                if event.type == EventType.ACTION:
                    all_events = await self.memory.get_events(incident_id)
                    experience_warnings.extend(await self._experience_advice(incident_id, event, all_events))
                    warning = await self.warning_system.check_for_warnings(event, all_events)
                    if warning:
                        warnings.append(warning)
                        await self._handle_warning(incident_id, warning)

                        if warning.get("co_responder_triggered"):
                            co_responder = warning.get("co_responder")
                            await self._handle_co_responder(incident_id, co_responder)

            all_events = await self.memory.get_events(incident_id)
            if len(all_events) >= 2:
                try:
                    prediction = await self.prediction_service.generate_prediction(incident_id)
                    if prediction and prediction.confidence >= 0.55:
                        await self.prediction_service._store_and_broadcast(incident_id, prediction)
                except Exception as e:
                    logger.error(f"Prediction generation failed: {e}")

            return {
                "events": events,
                "warnings": warnings,
                "co_responder": co_responder,
                "experience_warnings": experience_warnings,
            }

        except Exception as e:
            logger.error(f"Text event processing failed: {e}", exc_info=True)
            return {"events": [], "warnings": [], "co_responder": None}

    async def process_event(
        self,
        incident_id: UUID,
        content: str,
        event_type: EventType,
        source: EventSource = EventSource.SLACK,
        actor: Optional[str] = None,
        confidence: float = 0.95,
    ) -> dict:
        """Record one event with an explicit type, skipping Gemini classification.

        Used by the deterministic demo scenario, where the stage is known up front.
        The embedding is real (pgvector), and the action/warning + cascade
        prediction side effects run exactly as they do for ingested text.
        """
        try:
            events = []
            warnings = []
            experience_warnings = []
            co_responder = None

            event = await self.memory.create_event({
                "incident_id": incident_id,
                "source": source.value,
                "actor": actor or "on-call-engineer",
                "type": event_type.value,
                "content": content,
                "embedding": await self.embedding.get_embedding(content),
                "confidence": confidence,
                "references_prior_event": None,
            })
            events.append(event)

            if event.type == EventType.ACTION:
                all_events = await self.memory.get_events(incident_id)
                experience_warnings.extend(await self._experience_advice(incident_id, event, all_events))
                warning = await self.warning_system.check_for_warnings(event, all_events)
                if warning:
                    warnings.append(warning)
                    await self._handle_warning(incident_id, warning)

                    if warning.get("co_responder_triggered"):
                        co_responder = warning.get("co_responder")
                        await self._handle_co_responder(incident_id, co_responder)

            all_events = await self.memory.get_events(incident_id)
            if len(all_events) >= 2:
                try:
                    prediction = await self.prediction_service.generate_prediction(incident_id)
                    if prediction and prediction.confidence >= 0.55:
                        await self.prediction_service._store_and_broadcast(incident_id, prediction)
                except Exception as e:
                    logger.error(f"Prediction generation failed: {e}")

            return {
                "events": events,
                "warnings": warnings,
                "co_responder": co_responder,
                "experience_warnings": experience_warnings,
            }

        except Exception as e:
            logger.error(f"Explicit event processing failed: {e}", exc_info=True)
            return {"events": [], "warnings": [], "co_responder": None}

    async def process_image_event(
        self,
        incident_id: UUID,
        image_data: bytes,
        source: EventSource = EventSource.SCREEN,
        actor: Optional[str] = None,
    ) -> dict:
        """Screen frames are OCR'd and redacted locally; only text goes outbound.

        No image bytes are sent to a model, and there is no image retry path: the
        sanitized text is classified by the text pipeline, which is also what
        gets embedded and persisted.
        """
        try:
            redacted_text, _masked_local_only = await asyncio.to_thread(
                self.privacy.process_screen_capture, image_data
            )
        except RedactionError as exc:
            logger.warning("Screen capture rejected before any model call: %s", exc)
            return {"events": [], "warnings": [], "co_responder": None, "error": str(exc)}
        except Exception as exc:
            logger.error("Image event processing failed: %s", exc, exc_info=True)
            return {"events": [], "warnings": [], "co_responder": None,
                    "error": "screen capture could not be processed safely"}

        redacted_text = (redacted_text or "").strip()
        if not redacted_text:
            return {"events": [], "warnings": [], "co_responder": None,
                    "error": "screen capture produced no readable text after local redaction"}

        result = await self.process_text_event(
            incident_id=incident_id,
            content=redacted_text,
            source=source,
            actor=actor or "screen-ocr",
        )
        return {**result, "error": None}

    async def _experience_advice(self, incident_id, event, all_events):
        # Advisory outages must not discard the incident event or existing warnings.
        try:
            incident = await self.memory.get_incident(incident_id)
            if not incident or getattr(incident.status, "value", incident.status) != "active":
                return []
            from ..routes.experiences import _get_advisor
            advisor = await _get_advisor()
            matches = await advisor.match(incident_id, event.content, [
                e.content for e in all_events if e.type == EventType.OBSERVATION
            ])
            for warning in matches:
                await ws_manager.broadcast_to_incident(str(incident_id), {
                    "type": "experience_warning", "data": warning,
                })
                # Existing incident-channel integration; durable advice remains in the API
                # even if this best-effort channel delivery fails.
                def escape(value):
                    return str(value or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                source = warning["source"]
                message = (f"Reviewed lesson (advisory only): {escape(warning['title'])}\n"
                           f"Scope: {escape(warning['service'])}/{escape(warning['environment'])}\n"
                           f"Why: {escape(', '.join(warning['matched_terms']))} ({escape(warning['match_mode'])})\n"
                           f"Evidence: {escape(warning['evidence'])}\n"
                           f"Recorded resolution: {escape(warning['resolution'])}\n"
                           f"Checks: {escape('; '.join(warning['prevention_checklist']))}\n"
                           f"Source: {escape(source.get('author'))} — {escape(source.get('original_url') or source.get('reference'))}")
                try:
                    await self._post_warning_to_slack(message[:3500])
                except Exception:
                    logger.warning("Experience advice channel delivery failed")
            return matches
        except Exception:
            logger.exception("Experience advisor unavailable; incident recording continues")
            await ws_manager.broadcast_to_incident(str(incident_id), {
                "type": "experience_advisor_status", "data": {"incident_id": str(incident_id), "error": "Lesson matching unavailable; check advisor storage"},
            })
            return []

    async def _handle_warning(self, incident_id: UUID, warning: dict):
        try:
            incident_id_str = str(incident_id)
            await ws_manager.send_warning(incident_id_str, warning)
            if warning.get("warning_message"):
                await self._post_warning_to_slack(warning["warning_message"])
        except Exception as e:
            logger.error(f"Failed to handle warning: {e}", exc_info=True)

    async def _handle_co_responder(self, incident_id: UUID, co_responder: dict):
        try:
            incident_id_str = str(incident_id)

            if co_responder.get("event"):
                await ws_manager.send_event(incident_id_str, co_responder["event"])
            await ws_manager.send_intervention(incident_id_str, co_responder)

            if co_responder.get("message"):
                await self._post_co_responder_to_slack(co_responder["message"])

            logger.info(f"Co-responder intervention broadcast for incident {incident_id_str}")

        except Exception as e:
            logger.error(f"Failed to handle co-responder: {e}", exc_info=True)

    async def _post_warning_to_slack(self, warning_message: str):
        if self._slack_listener:
            await self._slack_listener.post_warning_to_channel(
                warning_message,
                settings.SLACK_INCIDENT_CHANNEL,
            )
            return
        await self._post_to_slack(f"⚠️ *DejaVu Ops Warning*\n\n{warning_message}")

    async def _post_co_responder_to_slack(self, message: str):
        if self._slack_listener:
            await self._slack_listener.post_co_responder_to_channel(
                message,
                settings.SLACK_INCIDENT_CHANNEL,
            )
            return
        await self._post_to_slack(f"🧠 {message}")

    async def _post_to_slack(self, text: str):
        if not settings.SLACK_BOT_TOKEN:
            return
        try:
            client = WebClient(token=settings.SLACK_BOT_TOKEN, timeout=5, retry_handlers=[])
            await asyncio.to_thread(
                client.chat_postMessage,
                channel=settings.SLACK_INCIDENT_CHANNEL,
                text=text,
                unfurl_links=False,
            )
        except Exception as e:
            logger.error(f"Failed to post message to Slack: {e}")

    async def resolve_incident(self, incident_id: UUID) -> None:
        await self.memory.reset_warning_count(incident_id)
        self.warning_system.reset_incident_state(incident_id)

    async def get_ai_analysis(self, incident_id: UUID) -> str:
        events = await self.memory.get_events(incident_id)
        events_data = [
            {
                "timestamp": e.timestamp.isoformat(),
                "type": e.type.value,
                "actor": e.actor,
                "content": e.content,
            }
            for e in events
        ]
        return await self.gemini.analyze_and_speculate(events_data)

    async def start_predictions(self, incident_id: UUID):
        await self.prediction_service.start_prediction_loop(incident_id)

    async def stop_predictions(self, incident_id: UUID):
        await self.prediction_service.stop_prediction_loop(incident_id)
