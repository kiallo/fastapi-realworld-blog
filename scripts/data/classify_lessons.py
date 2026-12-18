"""把 articles 归位到系列：按 slug 前缀写 collection_id / lesson_no / lesson_sub。

用法：
    poetry run python scripts/data/classify_lessons.py --dry-run    # 只看不写
    poetry run python scripts/data/classify_lessons.py              # 真写

幂等：每次都按 slug 重算一遍，跑多少遍结果都一样。
以后每导入一批新教案，重跑一次即可。
"""

import argparse
import asyncio
import re
import sys
from pathlib import Path

import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.core.config import get_app_settings  # noqa: E402

# 前缀规则算不出来的三篇，显式列出来：(系列 slug, 课号, 子课号)
SPECIAL: dict[str, tuple[str, int | None, int]] = {
    "00-ragfu-pan-31-32": ("rag", None, 0),
    "00-xin-zeng-nei-rong-fu-pan-26-30": ("project-ext", None, 0),
    "01-xin-zeng-nei-rong-ye-wu-shu-li-26-30": ("project-ext", None, 0),
}


def classify(slug: str) -> tuple[str, int | None, int] | None:
    """slug → (系列, 课号, 子课号)；不是教案就返回 None。

    规则来自 2026-12-09 对 50 篇真实 slug 的清点：
        31-ragjian-suo-ceng   → rag / 31 / 0
        25-2-aiying-yong-...  → ai-eng / 25 / 2
        26-djangoqian-...     → project-ext / 26 / 0
    """
    if slug in SPECIAL:
        return SPECIAL[slug]
    # 25-2-xxx：第 25 课的第 2 周，多带一个子课号
    m = re.match(r"^(\d{2})-(\d)-", slug)
    if m and int(m.group(1)) == 25:
        return ("ai-eng", 25, int(m.group(2)))
    m = re.match(r"^(\d{2})-", slug)
    if m is None:
        return None
    n = int(m.group(1))
    if 1 <= n <= 24:
        return ("fullstack", n, 0)
    if n == 25:
        return ("ai-eng", 25, 0)
    if 26 <= n <= 30:
        return ("project-ext", n, 0)
    if 31 <= n <= 41:
        return ("rag", n, 0)
    return None


async def main(dry_run: bool) -> None:
    pool = await asyncpg.create_pool(
        dsn=str(get_app_settings().database_url), min_size=1, max_size=2
    )
    try:
        async with pool.acquire() as conn:
            collected = await conn.fetch("SELECT id, slug FROM collections")
            series = {r["slug"]: r["id"] for r in collected}
            if not series:
                raise SystemExit("collections 表是空的，先跑 poetry run alembic upgrade head")

            rows = await conn.fetch("SELECT id, slug FROM articles ORDER BY slug")
            updates: list[tuple[int, int, int | None, int]] = []
            skipped = 0
            for r in rows:
                got = classify(r["slug"])
                if got is None:
                    skipped += 1
                    continue
                updates.append((r["id"], series[got[0]], got[1], got[2]))

            print(f"可归位 {len(updates)} 篇，不归位 {skipped} 篇")

            if dry_run:
                for r in rows:
                    got = classify(r["slug"])
                    if got is not None:
                        no = "-" if got[1] is None else got[1]
                        print(f"  {got[0]:12s} {no}  {r['slug']}")
                print("[dry-run] 没有写库")
                return

            if updates:
                async with conn.transaction():
                    await conn.executemany(
                        """
                        UPDATE articles
                        SET collection_id = $2, lesson_no = $3, lesson_sub = $4
                        WHERE id = $1
                        """,
                        updates,
                    )

            stat = await conn.fetch("""
                SELECT c.slug, count(a.id) AS lessons
                FROM collections c
                LEFT JOIN articles a ON a.collection_id = c.id
                GROUP BY c.id
                ORDER BY c.ord
                """)
            print("写入完成，当前分布：")
            for r in stat:
                print(f"  {r['slug']:12s} {r['lessons']}")
    finally:
        await pool.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="只打印，不写库")
    args = parser.parse_args()
    asyncio.run(main(args.dry_run))
