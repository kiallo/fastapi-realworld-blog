"""探针 ②：问题离正确答案到底有多远（只看向量，不看融合与重排）。

对每题算三个数：
  cos_top1  —— 全库最像的那一块的余弦
  cos_gold  —— 正确答案那篇里最像的一块
  margin    —— 两者之差（0 表示第一名就是正确答案）

如果 cos_gold 本身就很低，说明 embedding 没抓住这句口语；
如果 cos_gold 不低、只是被别的块压住，那是竞争问题，不是模型问题。

用法：
    poetry run python scripts/rag/probe/rag_probe_cosine.py
"""

import asyncio
import json
import statistics
import sys
from pathlib import Path

import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from app.core.config import get_app_settings  # noqa: E402
from app.services.rag.retriever import Retriever  # noqa: E402

QUESTIONS = Path(__file__).resolve().parents[3] / "data" / "eval" / "questions.jsonl"


def load() -> list[dict]:
    return [
        json.loads(line)
        for line in QUESTIONS.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


async def main() -> None:
    items = load()
    pool = await asyncpg.create_pool(
        dsn=str(get_app_settings().database_url), min_size=1, max_size=2
    )
    try:
        async with pool.acquire() as conn:
            retriever = Retriever(conn)
            chunks = await retriever._load()
            id2slug = {c["id"]: c["slug"] for c in chunks}
            total = len(chunks)

            rows: list[dict] = []
            for index, item in enumerate(items, 1):
                gold = set(item["gold_slugs"])
                pairs = await retriever._vector_recall(item["q"], total)
                cos_top1 = pairs[0][1]
                gold_cos = max((cos for cid, cos in pairs if id2slug.get(cid) in gold), default=0.0)
                rank = next(
                    (i + 1 for i, (cid, _c) in enumerate(pairs) if id2slug.get(cid) in gold), 0
                )
                rows.append(
                    {
                        "type": item.get("type", "legacy"),
                        "q": item["q"],
                        "cos_top1": cos_top1,
                        "cos_gold": gold_cos,
                        "rank": rank,
                    }
                )
                print(f"  {index}/{len(items)}")
    finally:
        await pool.close()

    print(f"\n{'组':<8}{'题数':>5}{'cos_top1':>10}{'cos_gold':>10}{'margin':>9}{'中位名次':>9}")
    for name in ("ALL", "legacy", "term", "desc"):
        group = rows if name == "ALL" else [r for r in rows if r["type"] == name]
        c1 = statistics.mean(r["cos_top1"] for r in group)
        cg = statistics.mean(r["cos_gold"] for r in group)
        ranks = [r["rank"] or 999 for r in group]
        print(
            f"{name:<8}{len(group):>5}{c1:>10.3f}{cg:>10.3f}{c1 - cg:>9.3f}{statistics.median(ranks):>9.0f}"
        )

    print("\ndesc 里离得最远的 5 题（cos_gold 最低）：")
    desc = sorted((r for r in rows if r["type"] == "desc"), key=lambda r: r["cos_gold"])[:5]
    for row in desc:
        print(f"  cos_gold={row['cos_gold']:.3f}  rank={row['rank'] or '-':>4}  {row['q']}")


if __name__ == "__main__":
    asyncio.run(main())
