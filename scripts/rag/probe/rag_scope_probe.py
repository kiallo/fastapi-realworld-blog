"""单篇检索探针：先复现"配额把单篇压成 1 块"，再验证改动后的效果。

用法：
    poetry run python scripts/rag/probe/rag_scope_probe.py
    poetry run python scripts/rag/probe/rag_scope_probe.py --slug 35-ragzhong-pai-gui-yin --q "重排喂多少字"
"""

import argparse
import asyncio
import sys
from pathlib import Path

import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from app.core.config import get_app_settings  # noqa: E402
from app.services.rag.retriever import (  # noqa: E402
    CHUNKS_PER_ARTICLE,
    RERANK_ARTICLES,
    RRF_K,
    WEIGHTS,
    Retriever,
    quota_by_slug,
)


async def main(slug: str, query: str) -> None:
    pool = await asyncpg.create_pool(
        dsn=str(get_app_settings().database_url), min_size=1, max_size=2
    )
    try:
        async with pool.acquire() as conn:
            retriever = Retriever(conn)
            chunks = {c["id"]: c for c in await retriever._load()}
            mine = sum(1 for c in chunks.values() if c["slug"] == slug)
            print(f"全库 {len(chunks)} 块；{slug} 占 {mine} 块")
            if not mine:
                print("这一篇没有块——先跑 scripts/rag/rag_index.py")
                return

            vec = await retriever._vector_recall(query, 30)
            kw = await retriever._keyword_recall(query, 30)
            scores: dict[int, float] = {}
            for name, hits in (("vector", vec), ("keyword", kw)):
                for rank, (cid, _score) in enumerate(hits, start=1):
                    scores[cid] = scores.get(cid, 0.0) + WEIGHTS[name] / (RRF_K + rank)

            ordered = sorted(scores.items(), key=lambda kv: -kv[1])
            inside = [(cid, s) for cid, s in ordered if chunks[cid]["slug"] == slug]
            buckets = quota_by_slug(inside, chunks, RERANK_ARTICLES, CHUNKS_PER_ARTICLE)

            print(f"全库召回 {len(ordered)} 块，其中属于这一篇 {len(inside)} 块")
            print(f"[改动前] 过滤后仍走配额 → 只剩 {sum(len(v) for v in buckets.values())} 块")

            try:
                hits = await retriever.search(query, 5, rerank=False, scope_slug=slug)  # type: ignore
            except TypeError:
                print("[改动后] 还没有 scope_slug 参数（改动 ⑤ 还没做）")
                return

            print(f"[改动后] search(scope_slug=...) → {len(hits)} 块")
            for hit in hits:
                print(f"  {hit.score:6.3f}  [{hit.heading[:30]}]")
    finally:
        await pool.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--slug", default="31-ragjian-suo-ceng")
    parser.add_argument("--q", default="RRF 融合解决什么问题")
    args = parser.parse_args()
    asyncio.run(main(args.slug, args.q))
