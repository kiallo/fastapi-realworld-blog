"""体检：两路召回各贡献了什么。

三种"关"必须分开测：
  两路投票   WEIGHTS={v:1.0,k:0.6} + ENABLED=True
  只提名     WEIGHTS={v:1.0,k:0.0} + ENABLED=True   ← 权重 0 仍会产生"零分候选"
  真关掉     ENABLED=False                            ← 连 SQL 都不发

用法：
    poetry run python scripts/rag/probe/rag_route_check.py
"""

import asyncio
import json
import sys
import time
from pathlib import Path

import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from app.core.config import get_app_settings  # noqa: E402
from app.services.rag import retriever as R  # noqa: E402

QUESTIONS = Path(__file__).resolve().parents[3] / "data" / "eval" / "questions.jsonl"
PROBE_K = 30
TOPK = 5


async def measure(retriever, questions: list[dict]) -> tuple[float, float, float]:
    hit5 = hit30 = 0
    rr = 0.0
    for item in questions:
        gold = set(item["gold_slugs"])
        hits = await retriever.search(item["q"], top_k=PROBE_K, rerank=True)
        slugs = [h.slug for h in hits]
        rank = next((i + 1 for i, s in enumerate(slugs) if s in gold), 0)
        hit5 += int(0 < rank <= TOPK)
        hit30 += int(0 < rank <= PROBE_K)
        rr += (1.0 / rank) if 0 < rank <= 10 else 0.0
    n = len(questions)
    return hit5 / n, hit30 / n, rr / n


async def main() -> None:
    questions = [
        json.loads(line)
        for line in QUESTIONS.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    pool = await asyncpg.create_pool(
        dsn=str(get_app_settings().database_url), min_size=1, max_size=2
    )
    configs = [
        ("两路都投票 1.0/0.6", True, {"vector": 1.0, "keyword": 0.6}),
        ("只提名不投票 1.0/0", True, {"vector": 1.0, "keyword": 0.0}),
        ("真关掉", False, {"vector": 1.0, "keyword": 0.6}),
    ]
    print(f"{'配置':<20}{'Recall@5':>10}{'Recall@30':>11}{'MRR@10':>9}{'耗时':>7}")
    try:
        async with pool.acquire() as conn:
            retriever = R.Retriever(conn)
            for name, enabled, weights in configs:
                R.KEYWORD_ENABLED = enabled
                R.WEIGHTS = weights
                started = time.perf_counter()
                r5, r30, mrr = await measure(retriever, questions)
                cost = time.perf_counter() - started
                print(f"{name:<20}{r5:>10.3f}{r30:>11.3f}{mrr:>9.3f}{cost:>6.0f}s")
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
