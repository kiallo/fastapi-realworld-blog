"""跑评测集，输出 Recall@k 与 MRR@10。

用法：
    poetry run python scripts/rag_eval.py
    poetry run python scripts/rag_eval.py --topk 5
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_app_settings      # noqa: E402
from app.services.rag.retriever import Retriever  # noqa: E402

QUESTIONS = Path(__file__).resolve().parents[1] / "data" / "eval" / "questions.jsonl"


def load_questions() -> list[dict]:
    items = []
    for line in QUESTIONS.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            items.append(json.loads(line))
    return items


async def main(top_k: int) -> None:
    questions = load_questions()
    pool = await asyncpg.create_pool(
        dsn=str(get_app_settings().database_url), min_size=1, max_size=2
    )
    try:
        async with pool.acquire() as conn:
            retriever = Retriever(conn)
            recall_hits = 0
            rr_sum = 0.0
            details = []

            for item in questions:
                q, gold = item["q"], set(item["gold_slugs"])
                hits = await retriever.search(q, top_k=max(top_k, 10))
                slugs = [h.slug for h in hits]

                hit_at_k = any(s in gold for s in slugs[:top_k])
                rank = next((i + 1 for i, s in enumerate(slugs) if s in gold), 0)
                recall_hits += int(hit_at_k)
                rr_sum += (1.0 / rank) if rank else 0.0
                details.append((q, slugs[:top_k], rank))

            n = len(questions)
            print(f"题数 {n} | Recall@{top_k} = {recall_hits/n:.3f} | MRR@10 = {rr_sum/n:.3f}\n")
            for q, slugs, rank in details:
                flag = "OK" if rank and rank <= top_k else ("MID" if rank else "MISS")
                print(f"[{flag:>4}] rank={rank or '-':>2}  {q}  ->  {slugs[:3]}")
    finally:
        await pool.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--topk", type=int, default=5)
    args = ap.parse_args()
    asyncio.run(main(args.topk))
