"""把文章标成公开 / 仅登录可见（内容层开关）。

用法：
    poetry run python scripts/data/set_visibility.py --private 30-shou-kou-yu-biao-da
    poetry run python scripts/data/set_visibility.py --public 30-shou-kou-yu-biao-da
    poetry run python scripts/data/set_visibility.py --private slug-a slug-b

★ 为什么用脚本而不是直接 UPDATE：改完要清 articles:* 缓存。
  列表缓存 5 分钟、详情缓存 10 分钟——不清的话，标了私密还能从缓存里被匿名看到。
"""

import argparse
import asyncio
import sys
from pathlib import Path

import asyncpg
import redis.asyncio as redis

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.core.cache import ArticleCache  # noqa: E402
from app.core.config import get_app_settings  # noqa: E402


async def main(slugs: list[str], *, private: bool) -> None:
    settings = get_app_settings()
    conn = await asyncpg.connect(str(settings.database_url))
    try:
        rows = await conn.fetch(
            """
            UPDATE articles SET is_public = $1
            WHERE slug = ANY($2::text[])
            RETURNING slug, is_public
            """,
            not private,
            slugs,
        )
    finally:
        await conn.close()

    found = {row["slug"] for row in rows}
    for slug in slugs:
        if slug not in found:
            print(f"未找到: {slug}")
    for row in sorted(rows, key=lambda r: r["slug"]):
        print(f"{row['slug']} -> is_public={row['is_public']}")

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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="设置文章是否公开（is_public）")
    parser.add_argument("slugs", nargs="+", help="文章 slug（可多个）")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--private", action="store_true", help="仅登录可见（匿名 404）")
    mode.add_argument("--public", action="store_true", help="公开（默认）")
    args = parser.parse_args()
    asyncio.run(main(args.slugs, private=args.private))
