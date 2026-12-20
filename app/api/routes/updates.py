"""教案更新流、版本列表与行级 diff 只读接口（项目演进 02）。"""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.api.dependencies.authentication import get_current_user_authorizer
from app.api.dependencies.database import get_connection_from_pool
from app.models.domain.users import User
from app.models.schemas.rwschema import RWSchema
from app.services.content.revisions import build_unified_diff

router = APIRouter(tags=["updates"])


class UpdateOut(RWSchema):
    slug: str
    title: str
    version: int
    char_count: int
    added_lines: int
    removed_lines: int
    note: str
    created_at: str


class UpdatesOut(RWSchema):
    updates: list[UpdateOut]


class RevisionOut(RWSchema):
    version: int
    title: str
    description: str
    char_count: int
    added_lines: int
    removed_lines: int
    note: str
    created_at: str


class RevisionsOut(RWSchema):
    slug: str
    revisions: list[RevisionOut]


class RevisionDiffOut(RWSchema):
    slug: str
    from_version: Optional[int] = None
    to_version: int
    title_changed: bool
    description_changed: bool
    added_lines: int
    removed_lines: int
    diff: list[str]


def _update_out(row) -> UpdateOut:
    return UpdateOut(
        slug=row["slug"],
        title=row["title"],
        version=row["version"],
        char_count=row["char_count"],
        added_lines=row["added_lines"],
        removed_lines=row["removed_lines"],
        note=row["note"],
        created_at=row["created_at"].isoformat(),
    )


def _revision_out(row) -> RevisionOut:
    return RevisionOut(
        version=row["version"],
        title=row["title"],
        description=row["description"],
        char_count=row["char_count"],
        added_lines=row["added_lines"],
        removed_lines=row["removed_lines"],
        note=row["note"],
        created_at=row["created_at"].isoformat(),
    )


@router.get("/updates", response_model=UpdatesOut, name="updates:list")
async def list_updates(
    limit: int = Query(20, ge=1, le=100),
    user: Optional[User] = Depends(get_current_user_authorizer(required=False)),
    conn=Depends(get_connection_from_pool),
) -> UpdatesOut:
    """最近的版本快照流；按 created_at 倒序，匿名过滤私密篇。"""
    rows = await conn.fetch(
        """
        SELECT r.slug, r.title, r.version, r.char_count,
               r.added_lines, r.removed_lines, r.note, r.created_at
        FROM article_revisions r
        JOIN articles a ON a.id = r.article_id
        WHERE ($1::boolean OR a.is_public)
        ORDER BY r.created_at DESC, r.id DESC
        LIMIT $2
        """,
        user is not None,
        limit,
    )
    return UpdatesOut(updates=[_update_out(row) for row in rows])


@router.get(
    "/lessons/{slug}/revisions",
    response_model=RevisionsOut,
    name="updates:revisions",
)
async def list_revisions(
    slug: str,
    user: Optional[User] = Depends(get_current_user_authorizer(required=False)),
    conn=Depends(get_connection_from_pool),
) -> RevisionsOut:
    """一篇教案的全部版本（新→旧）；私密篇匿名 404。"""
    article = await conn.fetchrow(
        "SELECT id FROM articles WHERE slug = $1 AND ($2::boolean OR is_public)",
        slug,
        user is not None,
    )
    if article is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="教案不存在")

    rows = await conn.fetch(
        """
        SELECT version, title, description, char_count,
               added_lines, removed_lines, note, created_at
        FROM article_revisions
        WHERE article_id = $1
        ORDER BY version DESC
        """,
        article["id"],
    )
    return RevisionsOut(slug=slug, revisions=[_revision_out(row) for row in rows])


@router.get(
    "/lessons/{slug}/revisions/{version}/diff",
    response_model=RevisionDiffOut,
    name="updates:diff",
)
async def get_revision_diff(
    slug: str,
    version: int,
    user: Optional[User] = Depends(get_current_user_authorizer(required=False)),
    conn=Depends(get_connection_from_pool),
) -> RevisionDiffOut:
    """某一版相对上一版的行级 diff；v1 返回空 diff（fromVersion=null）。"""
    article = await conn.fetchrow(
        "SELECT id FROM articles WHERE slug = $1 AND ($2::boolean OR is_public)",
        slug,
        user is not None,
    )
    if article is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="教案不存在")

    target = await conn.fetchrow(
        """
        SELECT version, title, description, body, added_lines, removed_lines
        FROM article_revisions
        WHERE article_id = $1 AND version = $2
        """,
        article["id"],
        version,
    )
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="版本不存在")

    previous = await conn.fetchrow(
        """
        SELECT version, title, description, body
        FROM article_revisions
        WHERE article_id = $1 AND version < $2
        ORDER BY version DESC
        LIMIT 1
        """,
        article["id"],
        version,
    )
    if previous is None:
        return RevisionDiffOut(
            slug=slug,
            from_version=None,
            to_version=target["version"],
            title_changed=False,
            description_changed=False,
            added_lines=target["added_lines"],
            removed_lines=target["removed_lines"],
            diff=[],
        )

    diff_lines = build_unified_diff(
        previous["body"],
        target["body"],
        old_label=f"v{previous['version']}",
        new_label=f"v{target['version']}",
    )
    return RevisionDiffOut(
        slug=slug,
        from_version=previous["version"],
        to_version=target["version"],
        title_changed=previous["title"] != target["title"],
        description_changed=previous["description"] != target["description"],
        added_lines=target["added_lines"],
        removed_lines=target["removed_lines"],
        diff=diff_lines,
    )
