"""把 data/article_tags.json 的 slug→标签映射回填到 tags / articles_to_tags。

用法：
    poetry run python scripts/data/backfill_tags.py --dry-run   # 只看不写
    poetry run python scripts/data/backfill_tags.py             # 真回填

行为：
- 缺的标签先 INSERT INTO tags ... ON CONFLICT DO NOTHING
- 再 INSERT INTO articles_to_tags ... ON CONFLICT (article_id, tag) DO NOTHING
- 清 articles:* 缓存（复用 ArticleCache.invalidate_all_articles）
- 打印每标签文章数；映射里有、库里找不到的 slug 直接报出来
- 幂等：可反复跑
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

import asyncpg
import redis.asyncio as redis

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.core.cache import ArticleCache  # noqa: E402
from app.core.config import get_app_settings  # noqa: E402

TAGS_PATH = Path(__file__).resolve().parents[2] / "data" / "article_tags.json"


def load_tag_map() -> dict[str, list[str]]:
    """读 slug → 标签列表 的映射。"""
    data = json.loads(TAGS_PATH.read_text(encoding="utf-8"))
    return {str(k): [str(t) for t in v] for k, v in data.items()}


async def main(dry_run: bool) -> None:
    tag_map = load_tag_map()
    settings = get_app_settings()
    pool = await asyncpg.create_pool(dsn=str(settings.database_url), min_size=1, max_size=2)
    try:
        async with pool.acquire() as conn:
            found = await conn.fetch(
                "SELECT id, slug FROM articles WHERE slug = ANY($1::text[])",
                list(tag_map),
            )
            id_by_slug = {row["slug"]: row["id"] for row in found}
            for slug in tag_map:
                if slug not in id_by_slug:
                    print(f"未找到文章: {slug}")

            pairs = [
                (id_by_slug[slug], tag)
                for slug, tags in tag_map.items()
                if slug in id_by_slug
                for tag in tags
            ]
            all_tags = sorted({tag for _, tag in pairs})
            print(
                f"映射 {len(tag_map)} 篇（命中 {len(id_by_slug)}）→ "
                f"{len(pairs)} 条关联、{len(all_tags)} 个标签"
            )

            if dry_run:
                print("[dry-run] 未写入数据库。去掉 --dry-run 才会回填。")
                return

            async with conn.transaction():
                await conn.executemany(
                    "INSERT INTO tags (tag) VALUES ($1) ON CONFLICT (tag) DO NOTHING",
                    [(tag,) for tag in all_tags],
                )
                await conn.executemany(
                    """
                    INSERT INTO articles_to_tags (article_id, tag)
                    VALUES ($1, $2)
                    ON CONFLICT (article_id, tag) DO NOTHING
                    """,
                    pairs,
                )

            counts = await conn.fetch("""
                SELECT tag, count(*) AS n
                FROM articles_to_tags
                GROUP BY tag
                ORDER BY n DESC, tag
                """)
            print("\n每标签文章数：")
            for row in counts:
                print(f"  {row['tag']:<8} {row['n']}")
            total = await conn.fetchval("SELECT count(*) FROM articles_to_tags")
            print(f"\narticles_to_tags 现有 {total} 条")

        client = redis.Redis(
            host=settings.redis_host,
            port=settings.redis_port,
            db=settings.redis_db,
        )
        try:
            removed = await ArticleCache(client).invalidate_all_articles()
            print(f"已清文章缓存 {removed} 个 key")
        finally:
            await client.aclose()
    finally:
        await pool.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="回填文章标签（data/article_tags.json）")
    ap.add_argument("--dry-run", action="store_true", help="只看不写")
    asyncio.run(main(dry_run=ap.parse_args().dry_run))
