"""重排 A/B：固定同一批候选，只换喂进去的文本，看指标怎么变。

用法：poetry run python scripts/rag/eval/rag_rerank_ab.py
输出四行：不重排 / 原始 content / 清洗 / 清洗+截断 的 Recall@5 与 MRR@10。
"""

import asyncio
import json
import sys
from pathlib import Path

import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from app.core.config import get_app_settings  # noqa: E402
from app.services.rag.chunking import to_embed_text  # noqa: E402
from app.services.rag.rerank import rerank_scores  # noqa: E402
from app.services.rag.retriever import Retriever  # noqa: E402

QUESTIONS = Path(__file__).resolve().parents[3] / "data" / "eval" / "questions.jsonl"
PROBE_K = 30
MAX_CHARS = 280


def metrics(ranks: list[int]) -> tuple[float, float]:
    n = len(ranks)
    return (
        sum(1 for r in ranks if 0 < r <= 5) / n,
        sum(1.0 / r for r in ranks if 0 < r <= 10) / n,
    )


async def main() -> None:
    questions = [
        json.loads(line)
        for line in QUESTIONS.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    pool = await asyncpg.create_pool(
        dsn=str(get_app_settings().database_url), min_size=1, max_size=2
    )
    names = ["不重排", "原始content", "清洗", "清洗+截断"]
    ranks: dict[str, list[int]] = {name: [] for name in names}

    try:
        async with pool.acquire() as conn:
            retriever = Retriever(conn)
            for item in questions:
                q, gold = item["q"], set(item["gold_slugs"])
                hits = await retriever.search(q, top_k=PROBE_K, rerank=False)
                slugs = [hit.slug for hit in hits]
                ranks["不重排"].append(next((i + 1 for i, s in enumerate(slugs) if s in gold), 0))

                raw = [hit.content for hit in hits]
                clean = [to_embed_text(hit.title, hit.heading, hit.content) for hit in hits]
                cut = [text[:MAX_CHARS] for text in clean]

                for name, docs in (("原始content", raw), ("清洗", clean), ("清洗+截断", cut)):
                    scores = rerank_scores(q, docs)
                    order = sorted(range(len(scores)), key=lambda i: -scores[i])
                    new_slugs = [slugs[i] for i in order]
                    ranks[name].append(
                        next((i + 1 for i, s in enumerate(new_slugs) if s in gold), 0)
                    )
    finally:
        await pool.close()

    for name in names:
        recall, mrr = metrics(ranks[name])
        print(f"{name:12s} Recall@5={recall:.3f}  MRR@10={mrr:.3f}")


if __name__ == "__main__":
    asyncio.run(main())
