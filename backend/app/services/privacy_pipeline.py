"""Local OCR + redaction for screen context.

Nothing from a screenshot leaves this process: the frame is OCR'd here, the text
is redacted here, and only that redacted text is ever used as model context. The
image itself is masked (best effort) and kept local; it is not uploaded and there
is no "retry with the raw frame" path.

Redaction has a deterministic credential pass (passwords, database URLs with
credentials, bearer tokens, API/cloud keys) and a Presidio pass for personal data
(emails, phone numbers, IP addresses, names). If OCR fails, or the privacy engine
fails while sensitive text is present, `RedactionError` is raised so the caller
sends nothing rather than guessing.
"""

from io import BytesIO
import logging
import re
from typing import Dict, List, Optional, Tuple

from PIL import Image

logger = logging.getLogger(__name__)

try:  # OCR is optional at import time so the API still starts without tesseract
    import pytesseract
except Exception:  # pragma: no cover - exercised only on hosts without OCR
    pytesseract = None

try:
    from presidio_analyzer import AnalyzerEngine, Pattern, PatternRecognizer
    from presidio_anonymizer import AnonymizerEngine
    from presidio_anonymizer.entities import OperatorConfig
except Exception:  # pragma: no cover - optional dependency
    AnalyzerEngine = None
    AnonymizerEngine = None
    OperatorConfig = None
    Pattern = None
    PatternRecognizer = None


class RedactionError(Exception):
    """Screen content that cannot be read or safely redacted."""


# Entity names used by the deterministic credential pass.
CREDENTIAL_ENTITIES = {
    "PASSWORD",
    "DB_URL_CREDENTIALS",
    "BEARER_TOKEN",
    "AWS_ACCESS_KEY",
    "AWS_SECRET_KEY",
    "GCP_KEY",
    "GITHUB_TOKEN",
    "SLACK_TOKEN",
    "API_KEY",
}

_DB_URL_RE = re.compile(
    r"(?i)\b(postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|redis|rediss|amqp|amqps|mssql)://"
    r"[^\s:/@]+:([^\s@/]+)@"
)
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9\-._~+/]{8,}=*")
_PASSWORD_RE = re.compile(
    # Env-var style names count: DB_PASSWORD=..., MYSQL_ROOT_PASSWORD: ...
    r"(?i)(?<![\w-])([a-z0-9_.-]*(?:pass(?:word|wd|phrase)?|pwd|secret)[a-z0-9_.-]*)\s*[:=]\s*"
    r"(\"[^\"]*\"|'[^']*'|[^\s,;]+)"
)
_AWS_ACCESS_RE = re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")
_AWS_SECRET_RE = re.compile(r"(?i)aws_?secret_?access_?key\s*[:=]\s*\S+")
_GCP_KEY_RE = re.compile(r"\bAIza[0-9A-Za-z\-_]{35}\b")
_GITHUB_TOKEN_RE = re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")
_SLACK_TOKEN_RE = re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b")
_OPENAI_KEY_RE = re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}\b")
_GENERIC_KEY_RE = re.compile(
    r"(?i)\b(api[_-]?key|apikey|access[_-]?token|client[_-]?secret|private[_-]?key)"
    r"\s*[:=]\s*(\"[^\"]*\"|'[^']*'|[A-Za-z0-9_\-./+=]{8,})"
)

# Safe fallbacks used only when Presidio is unavailable.
_EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")


def _credential_redactions(text: str) -> Tuple[str, List[Dict]]:
    """Redact credentials that must never reach a model, deterministically."""
    hits: List[Dict] = []

    def apply(pattern: re.Pattern, entity: str, repl) -> None:
        nonlocal text

        def _sub(match: re.Match) -> str:
            hits.append({
                "entity_type": entity,
                "start": match.start(),
                "end": match.end(),
                "score": 1.0,
            })
            return repl(match)

        text = pattern.sub(_sub, text)

    apply(_DB_URL_RE, "DB_URL_CREDENTIALS", lambda m: f"{m.group(1)}://[CREDENTIALS]@")
    apply(_BEARER_RE, "BEARER_TOKEN", lambda m: "Bearer [TOKEN]")
    apply(_PASSWORD_RE, "PASSWORD", lambda m: f"{m.group(1)}=[PASSWORD]")
    apply(_AWS_SECRET_RE, "AWS_SECRET_KEY", lambda m: "aws_secret_access_key=[AWS_SECRET]")
    apply(_AWS_ACCESS_RE, "AWS_ACCESS_KEY", lambda m: "[AWS_KEY]")
    apply(_GCP_KEY_RE, "GCP_KEY", lambda m: "[GCP_KEY]")
    apply(_GITHUB_TOKEN_RE, "GITHUB_TOKEN", lambda m: "[GITHUB_TOKEN]")
    apply(_SLACK_TOKEN_RE, "SLACK_TOKEN", lambda m: "[SLACK_TOKEN]")
    apply(_OPENAI_KEY_RE, "API_KEY", lambda m: "[API_KEY]")
    apply(_GENERIC_KEY_RE, "API_KEY", lambda m: f"{m.group(1)}=[API_KEY]")

    return text, hits


class PrivacyPipeline:
    def __init__(self):
        self.analyzer: Optional[object] = None
        self.anonymizer: Optional[object] = None
        if AnalyzerEngine is not None:
            try:
                self.analyzer = AnalyzerEngine()
                self.anonymizer = AnonymizerEngine()
                self._add_custom_recognizers()
            except Exception as exc:  # a missing spaCy model must not stop the app
                logger.warning(
                    "Presidio unavailable (%s); credential redaction still runs, "
                    "personal-data detection falls back to regex",
                    exc,
                )
                self.analyzer = None
                self.anonymizer = None

    # ── recognizers ────────────────────────────────────────────────────────

    def _add_custom_recognizers(self):
        if self.analyzer is None or PatternRecognizer is None:
            return

        specs = [
            ("AWS_ACCESS_KEY", r"(?i)(AKIA[0-9A-Z]{16})", 0.95),
            ("GCP_SERVICE_KEY", r'"private_key_id":\s*"[a-f0-9]{40}"', 0.9),
            (
                "API_KEY",
                r"(?i)(api[_-]?key|apikey|secret[_-]?key|access[_-]?token)\s*[:=]\s*[\"']?([a-zA-Z0-9_\-]{20,})[\"']?",
                0.85,
            ),
            ("INTERNAL_HOSTNAME", r"(?i)([a-z0-9-]+\.(internal|local|corp|private|intranet))", 0.7),
        ]
        for entity, regex, score in specs:
            self.analyzer.registry.add_recognizer(
                PatternRecognizer(
                    supported_entity=entity,
                    patterns=[Pattern(name=entity.lower(), regex=regex, score=score)],
                )
            )

    # ── OCR ────────────────────────────────────────────────────────────────

    def extract_text_from_image(self, image_bytes: bytes) -> str:
        if pytesseract is None:
            raise RedactionError(
                "OCR is unavailable (pytesseract/tesseract missing); the screen was not sent anywhere"
            )
        try:
            image = Image.open(BytesIO(image_bytes))
            return pytesseract.image_to_string(image)
        except Exception as exc:
            raise RedactionError(
                f"screen OCR failed ({exc.__class__.__name__}: {exc}); nothing was sent to the model"
            ) from exc

    # ── redaction ──────────────────────────────────────────────────────────

    def analyze_text(self, text: str) -> List[Dict]:
        if self.analyzer is None:
            return []
        results = self.analyzer.analyze(
            text=text,
            entities=[
                "PHONE_NUMBER",
                "EMAIL_ADDRESS",
                "CREDIT_CARD",
                "IP_ADDRESS",
                "PERSON",
            ],
            language="en",
        )
        return [
            {
                "entity_type": result.entity_type,
                "start": result.start,
                "end": result.end,
                "score": result.score,
            }
            for result in results
        ]

    def redact_text(self, text: str) -> Tuple[str, List[Dict]]:
        """Redact credentials, then personal data. Raises RedactionError if unsafe."""
        if text is None:
            return "", []

        original = text
        cleaned, credential_hits = _credential_redactions(text)

        personal_hits: List[Dict] = []
        if self.analyzer is not None and self.anonymizer is not None:
            try:
                results = self.analyzer.analyze(
                    text=cleaned,
                    entities=[
                        "PHONE_NUMBER",
                        "EMAIL_ADDRESS",
                        "CREDIT_CARD",
                        "IP_ADDRESS",
                        "PERSON",
                    ],
                    language="en",
                )
            except Exception as exc:
                logger.exception("Presidio analysis failed")
                raise RedactionError(
                    f"redaction could not complete safely ({exc.__class__.__name__}); nothing was sent"
                ) from exc
            personal_hits = [
                {
                    "entity_type": result.entity_type,
                    "start": result.start,
                    "end": result.end,
                    "score": result.score,
                }
                for result in results
            ]
            if results:
                operators = {
                    "DEFAULT": OperatorConfig("replace", {"new_value": "[REDACTED]"}),
                    "PHONE_NUMBER": OperatorConfig("replace", {"new_value": "[PHONE]"}),
                    "EMAIL_ADDRESS": OperatorConfig("replace", {"new_value": "[EMAIL]"}),
                    "CREDIT_CARD": OperatorConfig("replace", {"new_value": "[CARD]"}),
                    "IP_ADDRESS": OperatorConfig("replace", {"new_value": "[IP]"}),
                    "PERSON": OperatorConfig("replace", {"new_value": "[PERSON]"}),
                }
                try:
                    cleaned = self.anonymizer.anonymize(
                        text=cleaned,
                        analyzer_results=results,
                        operators=operators,
                    ).text
                except Exception as exc:
                    logger.exception("Presidio anonymisation failed")
                    raise RedactionError(
                        f"redaction could not complete safely ({exc.__class__.__name__}); nothing was sent"
                    ) from exc
        else:
            cleaned = _EMAIL_RE.sub("[EMAIL]", cleaned)
            cleaned = _IPV4_RE.sub("[IP]", cleaned)

        # Fail closed: re-run the credential pass and require it to be a no-op.
        # A match it still changes means something survived and must not be sent.
        verified, _ = _credential_redactions(cleaned)
        if verified != cleaned:
            raise RedactionError(
                "sensitive text was detected but could not be removed; nothing was sent"
            )

        return cleaned, credential_hits + personal_hits

    # ── local image masking ────────────────────────────────────────────────

    def sanitize_image(self, image_bytes: bytes) -> bytes:
        """Mask every OCR line that carries a secret. The frame stays local."""
        if pytesseract is None:
            return image_bytes
        try:
            from PIL import ImageDraw
        except ImportError:  # pragma: no cover
            return image_bytes

        try:
            image = Image.open(BytesIO(image_bytes))
            data = pytesseract.image_to_data(image, output_type=pytesseract.Output.DICT)
        except Exception as exc:
            logger.warning("Image masking skipped: %s", exc)
            return image_bytes

        draw = ImageDraw.Draw(image)
        lines: Dict[Tuple[int, int, int], List[int]] = {}
        for index, word in enumerate(data.get("text", [])):
            if not word or not word.strip():
                continue
            key = (
                data["block_num"][index],
                data["par_num"][index],
                data["line_num"][index],
            )
            lines.setdefault(key, []).append(index)

        for indexes in lines.values():
            line_text = " ".join(data["text"][i] for i in indexes)
            redacted_line, _ = _credential_redactions(line_text)
            sensitive = (
                redacted_line != line_text
                or (self.analyzer is not None and bool(self.analyze_text(line_text)))
                or bool(_EMAIL_RE.search(line_text))
            )
            if not sensitive:
                continue
            for i in indexes:
                x, y = data["left"][i], data["top"][i]
                w, h = data["width"][i], data["height"][i]
                draw.rectangle([x, y, x + w, y + h], fill="black")

        output = BytesIO()
        image.save(output, format="PNG")
        return output.getvalue()

    # ── the screen path ────────────────────────────────────────────────────

    def process_screen_capture(self, image_bytes: bytes) -> Tuple[str, bytes]:
        """OCR + redact a frame locally. Returns (redacted text, masked image).

        The masked image is for local retention only; it is never uploaded and
        never sent to a model.
        """
        raw_text = self.extract_text_from_image(image_bytes)
        if not (raw_text or "").strip():
            raise RedactionError(
                "the screen frame contained no readable text after OCR; nothing was sent"
            )

        redacted_text, _records = self.redact_text(raw_text)
        masked_image = self.sanitize_image(image_bytes)
        return redacted_text, masked_image


