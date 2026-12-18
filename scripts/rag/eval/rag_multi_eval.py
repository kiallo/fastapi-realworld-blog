"""多轮评测：同一批追问，"不重写" vs "重写"，比 Recall@5。

这是第 39 课留下的缺口——那课证明了改写能救回召回，但没量化。
用法：
    poetry run python scripts/rag/eval/rag_multi_eval.py

需要 LLM_API_KEY（每题调一次改写）和库里的 3642 块索引。20 题约 40 秒。
"""

import asyncio
import json
import sys
from pathlib import Path

import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from app.core.config import get_app_settings  # noqa: E402
from app.services.rag.answer import build_answer_service  # noqa: E402
from app.services.rag.retriever import Retriever  # noqa: E402

QUESTIONS = Path(__file__).resolve().parents[3] / "data" / "eval" / "questions_multi.jsonl"
PROBE_K = 30
TOPK = 5


def load() -> list[dict]:
    if not QUESTIONS.exists():
        return []
    return [
        json.loads(line)
        for line in QUESTIONS.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def rank_of(hits, gold: set[str]) -> int:
    """正确文章第一次出现的名次；0 = 前 PROBE_K 里没有。"""
    return next((i + 1 for i, hit in enumerate(hits) if hit.slug in gold), 0)


def is_hit(rank: int) -> bool:
    return 0 < rank <= TOPK


async def main() -> None:
    settings = get_app_settings()
    service = build_answer_service(settings)
    if service is None:
        print("LLM_API_KEY 没配：改写那一列跑不了，先配 .env")
        return

    items = load()
    if not items:
        print(f"{QUESTIONS.name} 是空的，先按 改动② 写题")
        return

    rows: list[dict] = []
    pool = await asyncpg.create_pool(dsn=str(settings.database_url), min_size=1, max_size=2)
    try:
        async with pool.acquire() as conn:
            retriever = Retriever(conn)
            for index, item in enumerate(items, 1):
                gold = set(item["gold_slugs"])
                raw_hits = await retriever.search(item["q"], top_k=PROBE_K, rerank=True)
                query = await service.rewrite(item["q"], item["history"])
                rew_hits = await retriever.search(query, top_k=PROBE_K, rerank=True)
                rows.append(
                    {
                        "q": item["q"],
                        "query": query,
                        "raw": rank_of(raw_hits, gold),
                        "rew": rank_of(rew_hits, gold),
                    }
                )
                print(f"  {index}/{len(items)} 已跑")
    finally:
        await pool.close()
        await service.aclose()

    print(f"\n{'题':<26}{'原文':>6}{'改写':>6}   改写后的 query")
    rescued = lost = 0
    for row in rows:
        flag = ""
        if not is_hit(row["raw"]) and is_hit(row["rew"]):
            flag, rescued = " ←救回", rescued + 1
        elif is_hit(row["raw"]) and not is_hit(row["rew"]):
            flag, lost = " ←丢掉", lost + 1
        print(f"{row['q']:<26}{row['raw'] or '-':>6}{row['rew'] or '-':>6}{flag}   {row['query']}")

    n = len(rows)
    raw5 = sum(1 for row in rows if is_hit(row["raw"])) / n
    rew5 = sum(1 for row in rows if is_hit(row["rew"])) / n
    print(f"\n题数 {n} | Recall@5 不重写 = {raw5:.3f} | Recall@5 重写 = {rew5:.3f}")
    print(f"改写救回 {rescued} 题，丢掉 {lost} 题，净 {rescued - lost:+d} 题")
    if not rescued and not lost:
        print("两列一模一样：这批题的追问本身可能就没有代词，改写无从发挥。")


if __name__ == "__main__":
    asyncio.run(main())
