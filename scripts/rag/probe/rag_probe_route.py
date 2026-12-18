"""探针 ①：把召回拆成三路，看描述题是在哪一路掉的。

三路各算一次 Recall@5（按"篇"去重后的前 5）：
  纯向量   —— 只用 embed_query + 余弦，不融合、不重排
  纯关键词 —— 只用 tsvector，不融合、不重排
  现状     —— Retriever.search()，融合 + 配额 + 重排

用法：
    poetry run python scripts/rag/probe/rag_probe_route.py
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
PROBE_K = 30
TOPK = 5


def load() -> list[dict]:
    return [
        json.loads(line)
        for line in QUESTIONS.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def first_slugs(pairs: list[tuple[int, float]], id2slug: dict[int, str], k: int) -> list[str]:
    """按名次取前 k 个**不同文章**的 slug。"""
    out: list[str] = []
    seen: set[str] = set()
    for chunk_id, _score in pairs:
        slug = id2slug.get(chunk_id)
        if not slug or slug in seen:
            continue
        seen.add(slug)
        out.append(slug)
        if len(out) >= k:
            break
    return out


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

            rows: list[dict] = []
            for index, item in enumerate(items, 1):
                q, gold = item["q"], set(item["gold_slugs"])
                vec = await retriever._vector_recall(q, PROBE_K)
                kw = await retriever._keyword_recall(q, PROBE_K)
                now = await retriever.search(q, top_k=TOPK, rerank=True)
                rows.append(
                    {
                        "type": item.get("type", "legacy"),
                        "vec": bool(gold & set(first_slugs(vec, id2slug, TOPK))),
                        "kw": bool(gold & set(first_slugs(kw, id2slug, TOPK))),
                        "now": bool(gold & {h.slug for h in now}),
                    }
                )
                print(f"  {index}/{len(items)}")
    finally:
        await pool.close()

    print(f"\n{'组':<8}{'题数':>5}{'纯向量':>8}{'纯关键词':>9}{'现状':>8}")
    for name in ("ALL", "legacy", "term", "desc"):
        group = rows if name == "ALL" else [r for r in rows if r["type"] == name]
        n = len(group)
        print(
            f"{name:<8}{n:>5}"
            f"{sum(r['vec'] for r in group) / n:>8.3f}"
            f"{sum(r['kw'] for r in group) / n:>9.3f}"
            f"{sum(r['now'] for r in group) / n:>8.3f}"
        )
    print("\n注：三列不是同一条流水线，纯向量/纯关键词各自排序，没有融合。")


if __name__ == "__main__":
    asyncio.run(main())
