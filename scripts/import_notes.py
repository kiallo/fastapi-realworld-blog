"""把 Markdown 笔记导入 articles 表，作为 RAG 语料。

用法：
    poetry run python scripts/import_notes.py --dry-run          # 只看不写
    poetry run python scripts/import_notes.py --author TTT       # 真写
    poetry run python scripts/import_notes.py --author TTT --dir "D:/language/codex/学习"

行为：
- 标题取 Markdown 的一级标题（没有就用文件名）
- 描述取正文第一段非标题、非表格、非代码的文字（前 200 字）
- slug 由文件名拼音化生成；若冲突，追加 -2/-3
- 已存在同 slug 则更新标题/描述/正文（幂等，可反复跑）
"""

import argparse
import asyncio
import sys
from pathlib import Path

import asyncpg
from slugify import slugify

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_app_settings  # noqa: E402

SKIP_PARTS = ("00_学习路线", "项目改造")  # 目录索引类文件，不是知识内容


def parse_markdown(p: Path) -> tuple[str, str, str]:
    text = p.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
    title = p.stem
    body_lines: list[str] = []
    for line in text.splitlines():
        if line.startswith("# ") and title == p.stem:
            title = line[2:].strip()
            continue
        body_lines.append(line)
    body = "\n".join(body_lines).strip()

    desc = ""
    in_code = False
    for line in body.splitlines():
        s = line.strip()
        if s.startswith("```"):
            in_code = not in_code
            continue
        if in_code or not s:
            continue
        if s[0] in "#|>-" or s.startswith("!["):
            continue
        desc = s[:200]
        break
    return title[:255], desc, body


def collect(root: Path) -> list[tuple[Path, str, str, str]]:
    items = []
    for p in sorted(root.rglob("*.md")):
        if any(part in str(p) for part in SKIP_PARTS):
            continue
        title, desc, body = parse_markdown(p)
        if len(body) < 200:  # 太短的跳过（目录、占位）
            continue
        items.append((p, title, desc, body))
    return items


async def main(args: argparse.Namespace) -> None:
    root = Path(args.dir)
    items = collect(root)
    total_chars = sum(len(b) for _, _, _, b in items)
    print(f"扫描 {root}")
    print(f"待导入 {len(items)} 篇，正文合计 {total_chars/10000:.1f} 万字")
    print(f"按每块 400 字估算，约 {total_chars//400} 个块\n")

    used: set[str] = set()
    rows = []
    for p, title, desc, body in items:
        base = slugify(p.stem, max_length=80) or "note"
        slug = base
        n = 1
        while slug in used:
            n += 1
            slug = f"{base}-{n}"
        used.add(slug)
        rows.append((slug, title, desc, body))
        if args.dry_run:
            print(f"  {slug:45s} {len(body):7d} 字  {title[:30]}")

    if args.dry_run:
        print("\n[dry-run] 未写入数据库。去掉 --dry-run 才会真导入。")
        return

    pool = await asyncpg.create_pool(
        dsn=str(get_app_settings().database_url), min_size=1, max_size=2
    )
    try:
        async with pool.acquire() as conn:
            author_id = await conn.fetchval("SELECT id FROM users WHERE username = $1", args.author)
            if author_id is None:
                raise SystemExit(
                    f"找不到用户 {args.author}，现有用户："
                    + str([r["username"] for r in await conn.fetch("SELECT username FROM users")])
                )

            async with conn.transaction():
                for slug, title, desc, body in rows:
                    await conn.execute(
                        """
                        INSERT INTO articles (slug, title, description, body, author_id)
                        VALUES ($1, $2, $3, $4, $5)
                        ON CONFLICT (slug) DO UPDATE
                        SET title = EXCLUDED.title,
                            description = EXCLUDED.description,
                            body = EXCLUDED.body,
                            updated_at = now()
                        """,
                        slug,
                        title,
                        desc,
                        body,
                        author_id,
                    )
            total = await conn.fetchval("SELECT count(*) FROM articles")
            imported = await conn.fetchval(
                "SELECT count(*) FROM articles WHERE slug = ANY($1::text[])", [r[0] for r in rows]
            )
            print(f"完成：导入/更新 {imported} 篇，articles 现有 {total} 篇")
    finally:
        await pool.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=r"D:\language\codex\学习")
    ap.add_argument("--author", default="TTT")
    ap.add_argument("--dry-run", action="store_true")
    asyncio.run(main(ap.parse_args()))
