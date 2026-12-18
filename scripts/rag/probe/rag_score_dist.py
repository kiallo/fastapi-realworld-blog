"""统计 top1 重排分的分布：命中组 vs 未命中组。

用途：给 rag_rerank_min_score 定一个来自数据的值，而不是拍一个 0.4。

用法：
    poetry run python scripts/rag/probe/rag_score_dist.py
"""

import asyncio
import json
import sys
from pathlib import Path

import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from app.core.config import get_app_settings  # noqa: E402
from app.services.rag.retriever import Retriever  # noqa: E402

QUESTIONS = Path(__file__).resolve().parents[3] / "data" / "eval" / "questions.jsonl"


def percentile(values: list[float], p: float) -> float:
    """线性插值分位数。样本少时比"取第 n 个"平滑，但仍要记住样本量。"""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    pos = (len(ordered) - 1) * p / 100.0
    low = int(pos)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


def describe(name: str, values: list[float]) -> None:
    if not values:
        print(f"{name}：无样本")
        return
    print(
        f"{name}：n={len(values):2d}  "
        f"min={min(values):.3f}  p10={percentile(values, 10):.3f}  "
        f"p50={percentile(values, 50):.3f}  p90={percentile(values, 90):.3f}  "
        f"max={max(values):.3f}"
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
    hit: list[float] = []
    miss: list[float] = []
    rows: list[tuple[str, float, bool]] = []
    try:
        async with pool.acquire() as conn:
            retriever = Retriever(conn)
            for item in questions:
                hits = await retriever.search(item["q"], top_k=5, rerank=True)
                if not hits:
                    rows.append((item["q"], 0.0, False))
                    continue
                score = hits[0].score
                ok = hits[0].slug in set(item["gold_slugs"])
                rows.append((item["q"], score, ok))
                if ok:
                    hit.append(score)
                else:
                    miss.append(score)
    finally:
        await pool.close()

    describe("命中组 top1 分数", hit)
    describe("未命中组 top1 分数", miss)

    if hit and miss:
        print(f"\n未命中组 p90 = {percentile(miss, 90):.3f}   ← 阈值取这里，可拒掉多数未命中")
        print(f"命中组  p10 = {percentile(hit, 10):.3f}   ← 阈值不能高于这里，否则误拒")
        if percentile(miss, 90) >= percentile(hit, 10):
            print("\n⚠️ 两组重叠：单靠重排分分不开该不该拒。见 5.3 的判据表。")

    print("\n逐题 top1：")
    for q, score, ok in rows:
        flag = "命中" if ok else "未中"
        print(f"  {flag}  {score:.3f}  {q}")


if __name__ == "__main__":
    asyncio.run(main())
