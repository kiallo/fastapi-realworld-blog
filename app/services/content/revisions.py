"""教案版本快照与行级 diff（项目演进 02）。

- content_hash(body)：正文 sha256，与 lesson_meta.content_hash 同算法
- diff_stats(old_body, new_body)：返回 (新增行数, 删除行数)
- build_unified_diff(...)：返回 unified diff 行列表（不含行尾换行）
- record_revision(...)：没有变化返回 False；否则写入下一版本快照并返回 True
"""

from __future__ import annotations

import difflib
import hashlib

import asyncpg


def content_hash(body: str) -> str:
    """单篇正文的内容指纹（64 位十六进制）。"""
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def diff_stats(old_body: str, new_body: str) -> tuple[int, int]:
    """行级 diff 统计：返回 (added_lines, removed_lines)。

    autojunk=False：教案是几百行的长中文文档；difflib 默认 autojunk=True 会把
    高频行当噪声跳过，导致相似度和增删行统计失真。
    """
    old_lines = old_body.splitlines()
    new_lines = new_body.splitlines()
    matcher = difflib.SequenceMatcher(a=old_lines, b=new_lines, autojunk=False)
    added = 0
    removed = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag in ("replace", "delete"):
            removed += i2 - i1
        if tag in ("replace", "insert"):
            added += j2 - j1
    return added, removed


def build_unified_diff(
    old_body: str,
    new_body: str,
    *,
    old_label: str,
    new_label: str,
    context: int = 3,
) -> list[str]:
    """两版正文 → unified diff 行列表（可直接按行渲染红绿）。"""
    return list(
        difflib.unified_diff(
            old_body.splitlines(),
            new_body.splitlines(),
            fromfile=old_label,
            tofile=new_label,
            n=context,
            lineterm="",
        )
    )


async def record_revision(
    conn: asyncpg.Connection,
    *,
    article_id: int,
    slug: str,
    title: str,
    description: str,
    body: str,
    note: str = "",
) -> bool:
    """记录一篇文章的版本快照。

    返回 True = 新增了一版；False = 标题/简介/正文与最新版完全一致，不建新版。
    """
    latest = await conn.fetchrow(
        """
        SELECT version, title, description, content_hash
        FROM article_revisions
        WHERE article_id = $1
        ORDER BY version DESC
        LIMIT 1
        """,
        article_id,
    )
    new_hash = content_hash(body)
    if (
        latest is not None
        and latest["title"] == title
        and latest["description"] == description
        and latest["content_hash"] == new_hash
    ):
        return False

    if latest is None:
        version = 1
        added_lines = 0
        removed_lines = 0
        final_note = note or "初始基线"
    else:
        previous_body = await conn.fetchval(
            "SELECT body FROM article_revisions WHERE article_id = $1 AND version = $2",
            article_id,
            latest["version"],
        )
        added_lines, removed_lines = diff_stats(previous_body or "", body)
        version = int(latest["version"]) + 1
        final_note = note or "导入更新"

    await conn.execute(
        """
        INSERT INTO article_revisions
            (article_id, slug, version, title, description, body, content_hash,
             char_count, added_lines, removed_lines, note)
        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
        """,
        article_id,
        slug,
        version,
        title,
        description,
        body,
        new_hash,
        len(body),
        added_lines,
        removed_lines,
        final_note,
    )
    return True
