from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from contextlib import asynccontextmanager
import asyncio
import logging
import threading

from .config import settings
from .routes import incidents, events, postmortems, websocket, demo, predictions, guardrails, experiences
from .guardrails.notifications import NotificationDispatcher, DeliveryState
from .guardrails.notification_storage import _build_supabase_stores
from .services.experience_library import ExperienceLibrary, seed_demo_experiences

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

DESCRIPTION = """
**DejaVu Ops** ingests on-call context from **Slack** and **screen capture**, runs a **local privacy pipeline** before multimodal reasoning, and stores a structured **incident timeline** in **Supabase (pgvector)**.

It powers **proactive warnings**, **cascade failure predictions**, **post-mortems**, and a **real-time React UI** (WebSockets).

- **Evaluator quick path:** see repository `JUDGING.md`.
- **Demo without Slack:** `POST /api/demo/seed`, `POST /api/demo/replay`.
""".strip()

OPENAPI_TAGS = [
    {
        "name": "incidents",
        "description": "Create, list, update, resolve, and delete incidents (containers for timeline data).",
    },
    {
        "name": "events",
        "description": "Ingest text and redacted image events; retrieve timeline and aggregated analysis.",
    },
    {
        "name": "postmortems",
        "description": "Generate and export AI-assisted post-mortems for a resolved or active incident.",
    },
    {
        "name": "predictions",
        "description": "Cascade-style failure predictions with optional outcome tracking for calibration.",
    },
    {
        "name": "guardrails",
        "description": "Pre-merge guardrail: extract a hard limit from a past outage, approve it, and deterministically evaluate a proposed deploy against it.",
    },
    {
        "name": "demo",
        "description": "Deterministic demo seeding and replay for judges and local testing without Slack.",
    },
    {
        "name": "websocket",
        "description": "Subscribe to incident-scoped real-time updates (not shown as REST in this schema).",
    },
]


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting DejaVu Ops...")

    # Create notification stores (Supabase-backed when configured)
    prefs_store, event_store, delivery_store, pr_revision_store = _build_supabase_stores()
    dispatcher = NotificationDispatcher(prefs_store, delivery_store, event_store)

    # Seed demo experiences into the experience library
    try:
        exp_library = ExperienceLibrary()
        exp_library._ensure_tables()
        seed_demo_experiences(exp_library)
        logger.info("Experience Library initialized with demo experiences.")
    except Exception as exc:
        logger.warning("Could not initialize Experience Library: %s", exc)

    # Start background delivery worker
    _bg_stop = asyncio.Event()
    _bg_workers: list[asyncio.Task] = []

    async def _bg_dispatch_worker():
        """Periodically process pending deliveries and retries."""
        while not _bg_stop.is_set():
            try:
                # Process deliveries due now
                now = __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat()
                results = await dispatcher.dispatch_pending(until=now)
                if results:
                    logger.info("Background dispatch processed %d deliveries", len(results))
                    for r in results:
                        logger.info("  delivery %s: %s (attempt %d)", r.id, r.state, r.attempts)
            except Exception as exc:
                logger.error("Background dispatch worker error: %s", exc)

            # Wait before next poll (5 seconds)
            try:
                await asyncio.wait_for(_bg_stop.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                pass

    async def _bg_retry_worker():
        """Check for deliveries whose retry time has arrived."""
        while not _bg_stop.is_set():
            try:
                now = __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat()
                results = await dispatcher.dispatch_pending(until=now)
                if results:
                    logger.info("Background retry worker processed %d retries", len(results))
            except Exception as exc:
                logger.error("Background retry worker error: %s", exc)

            try:
                await asyncio.wait_for(_bg_stop.wait(), timeout=10.0)
            except asyncio.TimeoutError:
                pass

    # Start workers
    if settings.SLACK_BOT_TOKEN:
        logger.info("Starting background notification delivery workers...")
        worker1 = asyncio.create_task(_bg_dispatch_worker())
        worker2 = asyncio.create_task(_bg_retry_worker())
        _bg_workers = [worker1, worker2]
    else:
        logger.info("SLACK_BOT_TOKEN not configured; background delivery workers not started.")

    yield

    # Shutdown
    logger.info("Shutting down DejaVu Ops...")
    _bg_stop.set()
    for worker in _bg_workers:
        try:
            worker.cancel()
            try:
                await worker
            except asyncio.CancelledError:
                pass
        except Exception as exc:
            logger.warning("Error shutting down background worker: %s", exc)
    logger.info("Background notification delivery workers stopped.")


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description=DESCRIPTION,
    openapi_tags=OPENAPI_TAGS,
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
    license_info={"name": "MIT", "url": "https://opensource.org/licenses/MIT"},
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(incidents.router)
app.include_router(events.router)
app.include_router(postmortems.router)
app.include_router(predictions.router)
app.include_router(guardrails.router)
app.include_router(websocket.router)
app.include_router(demo.router)
app.include_router(experiences.router)


@app.get("/health", summary="Liveness and integration readiness (no secrets)")
async def health_check():
    """Returns process health plus boolean flags only—safe for monitors and automated graders."""
    return {
        "status": "healthy",
        "version": settings.APP_VERSION,
        "config": {
            "supabase": bool(settings.SUPABASE_URL and settings.SUPABASE_KEY),
            "gemini": bool(settings.GEMINI_API_KEY),
            "slack_tokens": bool(settings.SLACK_BOT_TOKEN and settings.SLACK_APP_TOKEN),
            "lobster_trap_proxy": bool(settings.LOBSTER_TRAP_BASE_URL),
        },
    }
