"""检索冒烟：不启服务，直接跑一次混合检索。

用法：
    poetry run python scripts/rag/rag_smoke.py "JWT 怎么撤销"
    poetry run python scripts/rag/rag_smoke.py "P95 没降说明什么" 3
"""

import argparse
import asyncio
import sys
from pathlib import Path

import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.core.config import get_app_settings  # noqa: E402
from app.services.rag.retriever import Retriever  # noqa: E402


async def main(query: str, top_k: int) -> None:
    pool = await asyncpg.create_pool(
        dsn=str(get_app_settings().database_url), min_size=1, max_size=2
    )
    try:
        async with pool.acquire() as conn:
            hits = await Retriever(conn).search(query, top_k)
            print(f"query={query!r} top_k={top_k} hits={len(hits)}")
            for h in hits:
                head = f" #{h.heading}" if h.heading else ""
                print(f"{h.score:.4f}  {h.source:<8s} {h.slug}{head}")
    finally:
        await pool.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("query")
    ap.add_argument("top_k", nargs="?", type=int, default=5)
    args = ap.parse_args()
    asyncio.run(main(args.query, args.top_k))
