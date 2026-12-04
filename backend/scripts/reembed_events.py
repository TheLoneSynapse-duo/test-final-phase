"""Re-embed stored incident events with the supported Gemini model.

Run once after upgrading from `gemini-embedding-exp-03-07` (retired
2025-08-14) to `gemini-embedding-001`, so historical events and new queries
share one embedding space. The storage dimension stays 768; the script refuses
to write an event whose vector length differs.

    cd backend
    python scripts/reembed_events.py --dry-run
    python scripts/reembed_events.py

Requires SUPABASE_URL / SUPABASE_KEY and GEMINI_API_KEY in the environment or
backend/.env.
"""

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from supabase import create_client  # noqa: E402

from app.config import settings  # noqa: E402
from app.services.embedding_service import MODE_API, EmbeddingService  # noqa: E402

PAGE_SIZE = 100


def _format(vector) -> str:
    return "[" + ",".join(str(value) for value in vector) + "]"


async def reembed(limit: int, dry_run: bool) -> int:
    if not (settings.SUPABASE_URL and settings.SUPABASE_KEY):
        print("SUPABASE_URL/SUPABASE_KEY are not configured; nothing to re-embed.")
        return 1
    if not settings.GEMINI_API_KEY:
        print("GEMINI_API_KEY is not configured; the lexical fallback must not be written to storage.")
        return 1

    client = create_client(settings.SUPABASE_URL, settings.SUPABASE_KEY)
    service = EmbeddingService()
    updated = 0
    skipped = 0
    offset = 0

    while updated + skipped < limit:
        page = (
            client.table("events")
            .select("id,content")
            .order("timestamp", desc=False)
            .range(offset, offset + PAGE_SIZE - 1)
            .execute()
            .data
            or []
        )
        if not page:
            break
        offset += len(page)

        for row in page:
            if updated + skipped >= limit:
                break
            vector = await service.get_embedding(row["content"] or "")
            if service.mode != MODE_API:
                print("Embedding API degraded to the lexical fallback; stopping before writing mixed vectors.")
                return 1
            if len(vector) != settings.EMBEDDING_DIMENSION:
                print(f"unexpected dimension {len(vector)} for event {row['id']}; stopping.")
                return 1
            if dry_run:
                updated += 1
                continue
            client.table("events").update({"embedding": _format(vector)}).eq("id", row["id"]).execute()
            updated += 1
            if updated % 25 == 0:
                print(f"re-embedded {updated} events")

    action = "would re-embed" if dry_run else "re-embedded"
    print(f"{action} {updated} events; skipped {skipped}; model {service.model}; storage {settings.EMBEDDING_DIMENSION}d")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Re-embed incident events with gemini-embedding-001.")
    parser.add_argument("--limit", type=int, default=10_000)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    return asyncio.run(reembed(args.limit, args.dry_run))


if __name__ == "__main__":
    sys.exit(main())
