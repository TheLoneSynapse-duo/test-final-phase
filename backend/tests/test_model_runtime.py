"""Provider latency must not block the application's event loop."""
import asyncio
import threading

from app.services.embedding_service import EmbeddingService
from app.services import embedding_service


def test_embedding_request_yields_while_provider_is_pending(monkeypatch):
    release = threading.Event()
    def slow_provider(**kwargs):
        release.wait(timeout=1)
        return {'embedding': [0.5] * 768}
    monkeypatch.setattr(embedding_service.genai, 'embed_content', slow_provider)
    async def scenario():
        task = asyncio.create_task(EmbeddingService().get_embedding('Synthetic pool outage'))
        try:
            await asyncio.sleep(0)
            assert not task.done(), 'A synchronous provider request blocked the event loop'
        finally:
            release.set()
        assert len(await task) == 768
    asyncio.run(scenario())
