"""扫 RERANK_MAX_CHARS：同一套题、同一份候选，只改喂给重排的字数。

为什么能在一个进程里换档：`rerank_text` 里写的是 `text[:RERANK_MAX_CHARS]`，
这个名字每次调用时才去模块全局里查，所以运行时改 `retriever.RERANK_MAX_CHARS`
立刻生效。也正因为如此，它是「可扫描的超参」，不是常量。

用法：
    poetry run python scripts/rag/eval/rag_rerank_sweep.py --tag base
    poetry run python scripts/rag/eval/rag_rerank_sweep.py --tag base --limits 280,400,600
"""

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from app.core.config import get_app_settings  # noqa: E402
from app.services.rag import retriever as R  # noqa: E402
from app.services.rag.rerank import DEFAULT_MODEL  # noqa: E402

QUESTIONS = Path(__file__).resolve().parents[3] / "data" / "eval" / "questions.jsonl"
PROBE_K = 30  # 与 rag_eval.py 一致：三个指标从同一份 30 条结果算


def load_questions(limit: int) -> list[dict]:
    items = [
        json.loads(line)
        for line in QUESTIONS.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    return items[:limit] if limit else items


async def score(
    conn, questions: list[dict], limit: int, top_k: int
) -> tuple[float, float, float]:
    R.RERANK_MAX_CHARS = limit  # ★ 换档：模块级名字在调用时才查，立即生效
    retriever = R.Retriever(conn)
    hit_k = hit_30 = 0
    rr = 0.0
    for item in questions:
        gold = set(item["gold_slugs"])
        hits = await retriever.search(item["q"], top_k=PROBE_K, rerank=True)
        slugs = [h.slug for h in hits]
        rank = next((i + 1 for i, s in enumerate(slugs) if s in gold), 0)
        hit_k += int(0 < rank <= top_k)
        hit_30 += int(0 < rank <= PROBE_K)
        rr += (1.0 / rank) if 0 < rank <= 10 else 0.0
    n = len(questions)
    return hit_k / n, hit_30 / n, rr / n


async def main(args) -> None:
    questions = load_questions(args.questions)
    limits = [int(x) for x in args.limits.split(",")]
    pool = await asyncpg.create_pool(
        dsn=str(get_app_settings().database_url), min_size=1, max_size=2
    )
    print(f"[{args.tag}] 模型 {DEFAULT_MODEL} | 题数 {len(questions)} | 候选 {PROBE_K}\n")
    print(f"{'上限':>6} {'Recall@5':>9} {'Recall@30':>10} {'MRR@10':>8} {'耗时':>8}")
    try:
        async with pool.acquire() as conn:
            for limit in limits:
                started = time.perf_counter()
                r5, r30, mrr = await score(conn, questions, limit, args.topk)
                cost = time.perf_counter() - started
                print(f"{limit:>6} {r5:>9.3f} {r30:>10.3f} {mrr:>8.3f} {cost:>7.1f}s")
    finally:
        await pool.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default="base", help="只是标记这一轮是哪个模型")
    ap.add_argument("--limits", default="280,400,600")
    ap.add_argument("--topk", type=int, default=5)
    ap.add_argument("--questions", type=int, default=0, help="只跑前 N 题，调试用")
    asyncio.run(main(ap.parse_args()))