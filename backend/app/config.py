from pydantic_settings import BaseSettings
from typing import Optional


DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"


class Settings(BaseSettings):
    APP_NAME: str = "DejaVu Ops"
    APP_VERSION: str = "1.0.0"
    DEBUG: bool = False

    HOST: str = "0.0.0.0"
    PORT: int = 8000

    SUPABASE_URL: str = ""
    SUPABASE_KEY: str = ""
    SUPABASE_SERVICE_KEY: str = ""

    GEMINI_API_KEY: str = ""
    GEMINI_MODEL: str = DEFAULT_GEMINI_MODEL
    GEMINI_VISION_MODEL: str = DEFAULT_GEMINI_MODEL
    # gemini-embedding-001 is GA (retired: gemini-embedding-exp-03-07).
    GEMINI_EMBEDDING_MODEL: str = "gemini-embedding-001"

    # Optional: Policy & DPI Security Proxy. Use the OpenAI-compatible prefix on the proxy,
    # e.g. http://127.0.0.1:8080/v1beta/openai  (see README). Embeddings still use google-generativeai.
    LOBSTER_TRAP_BASE_URL: Optional[str] = None

    SLACK_BOT_TOKEN: str = ""
    SLACK_APP_TOKEN: str = ""
    SLACK_SIGNING_SECRET: str = ""
    SLACK_INCIDENT_CHANNEL: str = "incidents"
    SLACK_NOTIFIER_CHANNEL: str = "guardrail"
    NOTIFICATION_SECRET: str = ""
    EXPERIENCE_REVIEW_SECRET: str = ""
    NOTIFICATION_MAX_RETRIES: int = 5
    NOTIFICATION_RETRY_BASE_SECONDS: int = 10
    NOTIFICATION_IDEMPOTENCY_TTL_SECONDS: int = 3600

    WARNING_SIMILARITY_THRESHOLD: float = 0.85
    EMBEDDING_DIMENSION: int = 768

    SCREEN_CAPTURE_INTERVAL: int = 30
    SCREEN_CAPTURE_ENABLED: bool = False

    CORS_ORIGINS: list[str] = [
        "http://localhost:3000",
        "http://localhost:5173",
        "https://dejavu-ops.vercel.app",
    ]

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"


settings = Settings()
