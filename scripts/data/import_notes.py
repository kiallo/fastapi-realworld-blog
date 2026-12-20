"""把 Markdown 笔记导入 articles 表，作为 RAG 语料。

用法：
    poetry run python scripts/data/import_notes.py --dry-run          # 只看不写
    poetry run python scripts/data/import_notes.py --author TTT       # 真写
    poetry run python scripts/data/import_notes.py --author TTT --dir "D:/language/codex/学习"

行为：
- 标题取 Markdown 的一级标题（没有就用文件名）
- 描述优先取 data/article_descriptions.json 里按 slug 配好的简介；
  其次取正文里显式的 `> **一句话简介**：...`；都没有就用标题兜底
- slug 由文件名拼音化生成；若冲突，追加 -2/-3
- 已存在同 slug 则更新标题/描述/正文（幂等，可反复跑）
- 导入/更新成功时写 article_revisions 版本快照；内容没变不建新版（--note 可写变更说明）
+ 标签读 data/article_tags.json（{slug: [tag, ...]}），写 tags 与 articles_to_tags；文件不存在则跳过
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

import asyncpg
import redis.asyncio as redis
from slugify import slugify

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.core.cache import ArticleCache  # noqa: E402
from app.core.config import get_app_settings  # noqa: E402
from app.services.content.revisions import record_revision  # noqa: E402

SKIP_PARTS = ("00_学习路线", "项目改造", "项目演进实战")  # 目录索引/工程教案，不是知识内容
DESCRIPTIONS_PATH = Path(__file__).resolve().parents[2] / "data" / "article_descriptions.json"
TAGS_PATH = Path(__file__).resolve().parents[2] / "data" / "article_tags.json"


def load_tags() -> dict[str, list[str]]:
    """按 slug 配好的文章标签；文件不存在就返回空字典（不报错）。"""
    if not TAGS_PATH.is_file():
        return {}
    data = json.loads(TAGS_PATH.read_text(encoding="utf-8"))
    return {str(k): [str(t) for t in v] for k, v in data.items()}


def load_descriptions() -> dict[str, str]:
    """按 slug 配好的文章简介；文件不存在就返回空字典（不报错）。"""
    if not DESCRIPTIONS_PATH.is_file():
        return {}
    data = json.loads(DESCRIPTIONS_PATH.read_text(encoding="utf-8"))
    return {str(k): str(v) for k, v in data.items()}


def extract_summary(body: str) -> str:
    """只认显式标记 `> **一句话简介**：...`；找不到返回空串。

    ★ 不再"从正文抓第一行普通文字"：课程正文第一段常是终端约定、路径代号、
      学习目标编号——抓出来就是挂在标题下面的错位句子（2026-12-16 排查过 50 篇）。
    """
    for line in body.splitlines()[:80]:
        text = line.strip().lstrip(">").strip()
        for prefix in ("**一句话简介**：", "**一句话简介**:", "一句话简介：", "一句话简介:"):
            if text.startswith(prefix):
                return text[len(prefix) :].strip()[:200]
    return ""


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
    return title[:255], extract_summary(body), body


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
    descriptions = load_descriptions()
    tags_map = load_tags()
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
        # 优先级：映射表 → 正文显式标记 → 标题（绝不从正文随手抓一行）
        description = descriptions.get(slug) or desc or title[:200]
        rows.append((slug, title, description, body))
        if args.dry_run:
            print(f"  {slug:45s} {len(body):7d} 字  {title[:30]}")

    if args.dry_run:
        print("\n[dry-run] 未写入数据库。去掉 --dry-run 才会真导入。")
        return

    settings = get_app_settings()
    pool = await asyncpg.create_pool(dsn=str(settings.database_url), min_size=1, max_size=2)
    try:
        async with pool.acquire() as conn:
            author_id = await conn.fetchval("SELECT id FROM users WHERE username = $1", args.author)
            if author_id is None:
                raise SystemExit(
                    f"找不到用户 {args.author}，现有用户："
                    + str([r["username"] for r in await conn.fetch("SELECT username FROM users")])
                )

            revision_added = 0
            revision_unchanged = 0
            async with conn.transaction():
                # 1) 先把映射里的标签补进 tags（一次全建，ON CONFLICT 幂等）
                for tag in sorted({t for tags in tags_map.values() for t in tags}):
                    await conn.execute(
                        "INSERT INTO tags (tag) VALUES ($1) ON CONFLICT (tag) DO NOTHING",
                        tag,
                    )
                # 2) 逐篇 upsert，写标签关联，并记录版本快照
                for slug, title, desc, body in rows:
                    article_id = await conn.fetchval(
                        """
                        INSERT INTO articles (slug, title, description, body, author_id)
                        VALUES ($1, $2, $3, $4, $5)
                        ON CONFLICT (slug) DO UPDATE
                        SET title = EXCLUDED.title,
                            description = EXCLUDED.description,
                            body = EXCLUDED.body,
                            updated_at = now()
                        RETURNING id
                        """,
                        slug,
                        title,
                        desc,
                        body,
                        author_id,
                    )
                    if await record_revision(
                        conn,
                        article_id=int(article_id),
                        slug=slug,
                        title=title,
                        description=desc,
                        body=body,
                        note=args.note,
                    ):
                        revision_added += 1
                    else:
                        revision_unchanged += 1
                    for tag in tags_map.get(slug, []):
                        await conn.execute(
                            """
                            INSERT INTO articles_to_tags (article_id, tag)
                            VALUES ($1, $2)
                            ON CONFLICT (article_id, tag) DO NOTHING
                            """,
                            article_id,
                            tag,
                        )
            total = await conn.fetchval("SELECT count(*) FROM articles")
            imported = await conn.fetchval(
                "SELECT count(*) FROM articles WHERE slug = ANY($1::text[])", [r[0] for r in rows]
            )
            print(f"完成：导入/更新 {imported} 篇，articles 现有 {total} 篇")
            print(f"版本记录：新增 {revision_added} 篇、未变 {revision_unchanged} 篇")

        # 列表/详情缓存里还有旧描述：清 articles:*（脚本里复用 ArticleCache，只删文章 key）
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
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=r"D:/language/codex/学习")
    ap.add_argument("--author", default="TTT")
    ap.add_argument("--note", default="", help="本批次的版本说明（留空自动用初始基线/导入更新）")
    ap.add_argument("--dry-run", action="store_true")
    asyncio.run(main(ap.parse_args()))
