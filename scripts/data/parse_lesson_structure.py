"""把教案 Markdown 的结构解析进 lesson_meta / lesson_checkpoints / lesson_edges。

用法：
    poetry run python scripts/data/parse_lesson_structure.py --dry-run
    poetry run python scripts/data/parse_lesson_structure.py
"""

import argparse
import asyncio
import hashlib
import re
import sys
from pathlib import Path
from typing import TypedDict

import asyncpg
from slugify import slugify

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from import_notes import collect  # noqa: E402

from app.core.config import get_app_settings  # noqa: E402
from app.services.content.graph import (  # noqa: E402
    CourseRef,
    EdgeRow,
    build_number_map,
    build_series_edges,
    extract_reference_edges,
)

LESSON_ROOT = Path("D:/language/codex/学习")
FENCE_RE = re.compile(r"^\s*```")
HEADING_RE = re.compile(r"^#{2,6}\s+(.+?)\s*$")
CHECKBOX_RE = re.compile(r"^\s*[-*] \[[ xX]\]\s+(.+?)\s*$")
REFERENCE_RE = re.compile(r"第\s*\d{1,2}\s*课")


class CheckpointRow(TypedDict):
    checkpoint_key: str
    section: str
    ordinal: int
    text: str


class CheckpointRowWithSlug(CheckpointRow):
    slug: str


class MetaRow(TypedDict):
    slug: str
    char_count: int
    section_count: int
    checkpoint_count: int
    reference_count: int
    source_path: str
    content_hash: str


def parse_structure(body: str) -> tuple[list[CheckpointRow], int, int]:
    """一段正文 → (检查点列表, 小节数, 第 N 课引用数)。只认围栏外的行。"""
    checkpoints: list[CheckpointRow] = []
    section = ""
    section_count = 0
    reference_count = 0
    ordinal = 0
    seen_keys: dict[str, int] = {}
    in_fence = False

    for line in body.splitlines():
        if FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue

        heading_match = HEADING_RE.match(line)
        if heading_match:
            section = heading_match.group(1).strip()[:255]
            section_count += 1

        reference_count += len(REFERENCE_RE.findall(line))

        checkbox_match = CHECKBOX_RE.match(line)
        if checkbox_match is None:
            continue

        text = checkbox_match.group(1).strip()[:500]
        base_key = hashlib.sha1(f"{section}\n{text}".encode("utf-8")).hexdigest()[:12]
        n = seen_keys.get(base_key, 0) + 1
        seen_keys[base_key] = n
        key = base_key if n == 1 else f"{base_key}-{n}"
        ordinal += 1
        checkpoints.append(
            {
                "checkpoint_key": key,
                "section": section,
                "ordinal": ordinal,
                "text": text,
            }
        )

    return checkpoints, section_count, reference_count


def build_rows(
    root: Path,
) -> tuple[list[MetaRow], list[CheckpointRowWithSlug], dict[str, str]]:
    """扫教案 → (meta 行列表, checkpoint 行列表, {slug: 正文})；不连数据库。"""
    items = collect(root)
    used_slugs: set[str] = set()
    meta_rows: list[MetaRow] = []
    bodies: dict[str, str] = {}
    checkpoint_rows: list[CheckpointRowWithSlug] = []

    for path, _title, _description, body in items:
        base = slugify(path.stem, max_length=80) or "note"
        slug = base
        n = 1
        while slug in used_slugs:
            n += 1
            slug = f"{base}-{n}"
        used_slugs.add(slug)

        checkpoints, section_count, reference_count = parse_structure(body)
        meta_rows.append(
            {
                "slug": slug,
                "char_count": len(body),
                "section_count": section_count,
                "checkpoint_count": len(checkpoints),
                "reference_count": reference_count,
                "source_path": path.relative_to(root).as_posix(),
                "content_hash": hashlib.sha256(body.encode("utf-8")).hexdigest(),
            }
        )
        for checkpoint in checkpoints:
            checkpoint_rows.append(
                {
                    "slug": slug,
                    "checkpoint_key": checkpoint["checkpoint_key"],
                    "section": checkpoint["section"],
                    "ordinal": checkpoint["ordinal"],
                    "text": checkpoint["text"],
                }
            )

        bodies[slug] = body

    return meta_rows, checkpoint_rows, bodies


def print_preview(meta_rows: list[MetaRow], checkpoint_rows: list[CheckpointRowWithSlug]) -> None:
    total_chars = sum(r["char_count"] for r in meta_rows)
    total_sections = sum(r["section_count"] for r in meta_rows)
    total_refs = sum(r["reference_count"] for r in meta_rows)
    print(f"扫描 {LESSON_ROOT}")
    print(
        f"教案 {len(meta_rows)} 篇｜检查点 {len(checkpoint_rows)} 条｜"
        f"小节 {total_sections} 个｜引用 {total_refs} 处｜"
        f"正文 {total_chars / 10000:.1f} 万字\n"
    )
    print(f"{'slug':50s}{'chars':>8s}{'sec':>6s}{'chk':>6s}{'ref':>6s}")
    for row in meta_rows:
        print(
            f"{row['slug']:50s}{row['char_count']:8d}"
            f"{row['section_count']:6d}{row['checkpoint_count']:6d}"
            f"{row['reference_count']:6d}"
        )


def build_edge_rows(courses: list[CourseRef], bodies: dict[str, str]) -> list[EdgeRow]:
    """正文引用边 + 课表相邻边；全量重算，不读旧边。"""
    number_to_slug = build_number_map(courses)
    edges: list[EdgeRow] = []
    for slug, body in bodies.items():
        edges.extend(extract_reference_edges(slug, body, number_to_slug))
    edges.extend(build_series_edges(courses))
    return edges


async def main(dry_run: bool) -> None:
    meta_rows, checkpoint_rows, bodies = build_rows(LESSON_ROOT)
    print_preview(meta_rows, checkpoint_rows)

    if dry_run:
        print("\n[dry-run] 未写库。去掉 --dry-run 才会真导入。")
        return

    settings = get_app_settings()
    pool = await asyncpg.create_pool(dsn=str(settings.database_url), min_size=1, max_size=2)
    try:
        async with pool.acquire() as conn:
            article_rows = await conn.fetch("SELECT id, slug FROM articles")
            article_ids = {str(r["slug"]): int(r["id"]) for r in article_rows}
            missing = [str(r["slug"]) for r in meta_rows if str(r["slug"]) not in article_ids]
            if missing:
                raise SystemExit(
                    "articles 表里找不到这些 slug，先跑 import_notes.py：\n  "
                    + "\n  ".join(missing)
                )

            course_rows = await conn.fetch("""
                SELECT a.slug, c.slug AS series, a.lesson_no, a.lesson_sub
                FROM articles a
                JOIN collections c ON c.id = a.collection_id
                WHERE a.lesson_no IS NOT NULL
                """)
            courses = [
                CourseRef(
                    slug=str(r["slug"]),
                    series=str(r["series"]),
                    lesson_no=int(r["lesson_no"]),
                    lesson_sub=int(r["lesson_sub"]),
                )
                for r in course_rows
            ]
            edge_rows = build_edge_rows(courses, bodies)
            edge_payload = [
                (e.src_slug, e.dst_slug, e.relation, e.weight, e.evidence) for e in edge_rows
            ]
            parsed_slugs = [str(r["slug"]) for r in meta_rows]

            meta_payload = [
                (
                    article_ids[str(r["slug"])],
                    r["slug"],
                    r["char_count"],
                    r["section_count"],
                    r["checkpoint_count"],
                    r["reference_count"],
                    r["source_path"],
                    r["content_hash"],
                )
                for r in meta_rows
            ]
            checkpoint_payload = [
                (
                    article_ids[str(r["slug"])],
                    r["slug"],
                    r["checkpoint_key"],
                    r["section"],
                    r["ordinal"],
                    r["text"],
                )
                for r in checkpoint_rows
            ]
            parsed_article_ids = list(dict.fromkeys(article_ids[str(r["slug"])] for r in meta_rows))

            async with conn.transaction():
                await conn.executemany(
                    """
                    INSERT INTO lesson_meta
                        (article_id, slug, char_count, section_count, checkpoint_count,
                         reference_count, source_path, content_hash, parsed_at)
                    VALUES ($1,$2,$3,$4,$5,$6,$7,$8, now())
                    ON CONFLICT (article_id) DO UPDATE SET
                        slug = EXCLUDED.slug,
                        char_count = EXCLUDED.char_count,
                        section_count = EXCLUDED.section_count,
                        checkpoint_count = EXCLUDED.checkpoint_count,
                        reference_count = EXCLUDED.reference_count,
                        source_path = EXCLUDED.source_path,
                        content_hash = EXCLUDED.content_hash,
                        parsed_at = now()
                    """,
                    meta_payload,
                )
                await conn.execute(
                    "DELETE FROM lesson_checkpoints WHERE article_id = ANY($1::int[])",
                    parsed_article_ids,
                )
                await conn.executemany(
                    """
                    INSERT INTO lesson_checkpoints
                        (article_id, slug, checkpoint_key, section, ordinal, text)
                    VALUES ($1,$2,$3,$4,$5,$6)
                    """,
                    checkpoint_payload,
                )
                await conn.execute(
                    "DELETE FROM lesson_edges WHERE src_slug = ANY($1::text[])",
                    parsed_slugs,
                )
                await conn.executemany(
                    """
                    INSERT INTO lesson_edges
                        (src_slug, dst_slug, relation, weight, evidence, parsed_at)
                    VALUES ($1,$2,$3,$4,$5, now())
                    """,
                    edge_payload,
                )

            stat = await conn.fetchrow("""
                SELECT (SELECT count(*) FROM lesson_meta) AS metas,
                       (SELECT count(*) FROM lesson_checkpoints) AS points,
                       (SELECT count(*) FROM lesson_edges) AS edges
                """)
            relation_counts: dict[str, int] = {}
            for edge in edge_rows:
                relation_counts[edge.relation] = relation_counts.get(edge.relation, 0) + 1
            summary = " / ".join(
                f"{name} {count}" for name, count in sorted(relation_counts.items())
            )
            print(
                f"写入 lesson_meta {len(meta_rows)} 篇、lesson_checkpoints {len(checkpoint_rows)} 条"
            )
            print(f"写入 lesson_edges {len(edge_rows)} 条（{summary}）")
            print(
                f"库内合计：lesson_meta {stat['metas']} 篇｜"
                f"lesson_checkpoints {stat['points']} 条｜lesson_edges {stat['edges']} 条"
            )
    finally:
        await pool.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="只打印，不写库")
    args = parser.parse_args()
    asyncio.run(main(args.dry_run))
