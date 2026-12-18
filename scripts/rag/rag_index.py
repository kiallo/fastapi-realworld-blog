"""把 articles 表里的文章切块、向量化、写入 rag_chunks。

用法：
    poetry run python scripts/rag/rag_index.py            # 全量重建
    poetry run python scripts/rag/rag_index.py --limit 5  # 只跑 5 篇
"""

import argparse
import asyncio
import sys
from pathlib import Path

import asyncpg
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.core.config import get_app_settings  # noqa: E402
from app.services.rag.chunking import chunk_many, tokenize  # noqa: E402
from app.services.rag.embedding import embed_texts  # noqa: E402


async def fetch_articles(conn, limit: int | None) -> list[dict]:
    sql = """
        SELECT a.id, a.slug, a.title, a.body, u.username AS author
        FROM articles a JOIN users u ON u.id = a.author_id
        WHERE a.slug NOT LIKE 'seed-%' AND a.slug NOT LIKE 'test-page-%'
        ORDER BY a.id
    """
    rows = await conn.fetch(sql) if limit is None else await conn.fetch(sql + " LIMIT $1", limit)
    return [dict(r) for r in rows]


async def main(limit: int | None) -> None:
    settings = get_app_settings()
    pool = await asyncpg.create_pool(dsn=str(settings.database_url), min_size=1, max_size=2)
    try:
        async with pool.acquire() as conn:
            articles = await fetch_articles(conn, limit)
            print(f"读取文章 {len(articles)} 篇")

            chunks = chunk_many(articles)
            print(f"切出块 {len(chunks)} 个，平均每篇 {len(chunks)/max(len(articles),1):.1f}")

            print("向量化（首次会下载模型，约 95MB）…")
            vectors = embed_texts([c["embed_text"] for c in chunks])

            async with conn.transaction():
                await conn.execute("TRUNCATE rag_chunks RESTART IDENTITY")
                await conn.executemany(
                    """
                    INSERT INTO rag_chunks
                        (article_id, slug, title, author, heading, ord,
                         content, search_text, embedding)
                    VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9::float[])
                    """,
                    [
                        (
                            c["article_id"],
                            c["slug"],
                            c["title"],
                            c["author"],
                            c["heading"],
                            c["ord"],
                            c["content"],
                            tokenize(c["content"] + " " + c["title"] + " " + c["heading"]),
                            v.tolist(),
                        )
                        for c, v in zip(chunks, vectors)
                    ],
                )

            total = await conn.fetchval("SELECT count(*) FROM rag_chunks")
            print(f"入库完成，rag_chunks 共 {total} 行")

            if len(vectors):
                mem = np.asarray(vectors).nbytes / 1024 / 1024
                print(f"向量维度 {len(vectors[0])}；矩阵占用约 {mem:.1f} MB")
    finally:
        await pool.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args()
    asyncio.run(main(args.limit))
