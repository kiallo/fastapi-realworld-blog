"""体检：每道题实际有几个「不同文章」进了重排。

RECALL_N 管两件事：每路召回几条、去重后留几篇。45 篇文章切了 3642 块，
平均每篇 81 块，所以向量 top30 很容易被两三篇占满——去重之后，
真正进重排的篇数远小于 30。

用法：
    poetry run python scripts/rag/probe/rag_candidate_check.py
"""

import asyncio
import json
import statistics
import sys
from pathlib import Path

import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from app.core.config import get_app_settings  # noqa: E402
from app.services.rag.retriever import (
    CHUNKS_PER_ARTICLE,
    RECALL_CHUNKS,
    RERANK_ARTICLES,
    Retriever,
)

QUESTIONS = Path(__file__).resolve().parents[3] / "data" / "eval" / "questions.jsonl"


async def main() -> None:
    questions = [
        json.loads(line)
        for line in QUESTIONS.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    pool = await asyncpg.create_pool(
        dsn=str(get_app_settings().database_url), min_size=1, max_size=2
    )
    counts: list[int] = []
    docs: list[int] = []
    try:
        async with pool.acquire() as conn:
            retriever = Retriever(conn)
            for item in questions:
                hits = await retriever.search(
                    item["q"], top_k=RERANK_ARTICLES, rerank=False
                )
                counts.append(len({h.slug for h in hits}))
                docs.append(len(hits))
    finally:
        await pool.close()

    counts.sort()
    print(f"RECALL_CHUNKS={RECALL_CHUNKS} RERANK_ARTICLES={RERANK_ARTICLES} 每篇{CHUNKS_PER_ARTICLE}块")
    print(f"每题进重排：最少 {counts[0]} 篇 | 中位 {statistics.median(counts)} | 最多 {counts[-1]} 篇")
    print(f"平均 {statistics.mean(counts):.1f} 篇 / {statistics.mean(docs):.1f} 条")

if __name__ == "__main__":
    asyncio.run(main()) 