"""一条命令打出 RAG 检索层的关键数字。

用法：
    poetry run python scripts/rag/eval/rag_report.py

面试时可现场跑：40 秒出结果，配置和指标一起打，避免"数字离开配置"。
"""

import asyncio
import json
import sys
from pathlib import Path

import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from app.core.config import get_app_settings  # noqa: E402
from app.services.rag import retriever as R  # noqa: E402
from app.services.rag.chunking import MAX_CHARS  # noqa: E402
from app.services.rag.embedding import MODEL_NAME  # noqa: E402
from app.services.rag.rerank import DEFAULT_MODEL  # noqa: E402

QUESTIONS = Path(__file__).resolve().parents[3] / "data" / "eval" / "questions.jsonl"
PROBE_K = 30
TOPK = 5


async def main() -> None:
    questions = [
        json.loads(line)
        for line in QUESTIONS.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    pool = await asyncpg.create_pool(
        dsn=str(get_app_settings().database_url), min_size=1, max_size=2
    )
    hit5 = hit30 = 0
    rr = 0.0
    articles = 0
    fed = 0
    try:
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT count(*) AS n, count(DISTINCT article_id) AS a, "
                "array_length(max(embedding), 1) AS dim FROM rag_chunks"
            )
            retriever = R.Retriever(conn)
            for item in questions:
                gold = set(item["gold_slugs"])
                hits = await retriever.search(item["q"], top_k=PROBE_K, rerank=True)
                slugs = [h.slug for h in hits]
                rank = next((i + 1 for i, s in enumerate(slugs) if s in gold), 0)
                hit5 += int(0 < rank <= TOPK)
                hit30 += int(0 < rank <= PROBE_K)
                rr += (1.0 / rank) if 0 < rank <= 10 else 0.0
                fed += len(hits)
                articles += len({h.slug for h in hits})
    finally:
        await pool.close()

    n = len(questions)
    print("=== RAG 检索层体检 ===")
    print(f"库        ：{row['a']} 篇 / {row['n']} 块 / {row['dim']} 维")
    print(f"切块      ：MAX_CHARS={MAX_CHARS}")
    print(f"向量模型  ：{MODEL_NAME}")
    print(f"重排模型  ：{DEFAULT_MODEL}，输入 {R.RERANK_MAX_CHARS} 字")
    print(
        f"召回配置  ：每路 {R.RECALL_CHUNKS} 块，进重排 {R.RERANK_ARTICLES} 篇"
        f"（每篇 {R.CHUNKS_PER_ARTICLE} 块），关键词 {R.WEIGHTS['keyword']}"
    )
    print(f"候选      ：每题平均 {articles / n:.1f} 篇 / {fed / n:.1f} 条")
    print(f"评测      ：{n} 题")
    print(
        f"指标      ：Recall@5 {hit5 / n:.3f} | Recall@{PROBE_K} {hit30 / n:.3f} "
        f"| MRR@10 {rr / n:.3f}"
    )


if __name__ == "__main__":
    asyncio.run(main())
