"""教案结构只读接口：元数据 + 检查点（项目演进 01）。"""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status

from app.api.dependencies.authentication import get_current_user_authorizer
from app.api.dependencies.database import get_connection_from_pool
from app.models.domain.users import User
from app.models.schemas.rwschema import RWSchema

router = APIRouter(prefix="/lessons", tags=["lessons"])


class LessonOut(RWSchema):
    slug: str
    title: str
    description: str
    series: Optional[str] = None
    lesson_no: Optional[int] = None
    lesson_sub: int = 0
    is_public: bool = True
    char_count: int
    section_count: int
    checkpoint_count: int
    reference_count: int


class CheckpointOut(RWSchema):
    key: str
    section: str
    ordinal: int
    text: str


class LessonsListOut(RWSchema):
    lessons: list[LessonOut]


class LessonDetailOut(RWSchema):
    lesson: LessonOut
    checkpoints: list[CheckpointOut]


def _to_lesson(row) -> LessonOut:
    """数据库行 → 响应模型；显式列字段，避免把 id / source_path 等内部列带出去。"""
    return LessonOut(
        slug=row["slug"],
        title=row["title"],
        description=row["description"],
        series=row["series"],
        lesson_no=row["lesson_no"],
        lesson_sub=row["lesson_sub"],
        is_public=row["is_public"],
        char_count=row["char_count"],
        section_count=row["section_count"],
        checkpoint_count=row["checkpoint_count"],
        reference_count=row["reference_count"],
    )


@router.get("", response_model=LessonsListOut, name="lessons:list")
async def list_lessons(
    series: Optional[str] = None,
    user: Optional[User] = Depends(get_current_user_authorizer(required=False)),
    conn=Depends(get_connection_from_pool),
) -> LessonsListOut:
    """全部结构化教案（可按 series 过滤）；匿名只见公开篇。"""
    rows = await conn.fetch(
        """
        SELECT a.slug, a.title, a.description, c.slug AS series,
               a.lesson_no, a.lesson_sub, a.is_public,
               m.char_count, m.section_count, m.checkpoint_count, m.reference_count
        FROM lesson_meta m
        JOIN articles a ON a.id = m.article_id
        LEFT JOIN collections c ON c.id = a.collection_id
        WHERE ($1::text IS NULL OR c.slug = $1)
          AND ($2::boolean OR a.is_public)
        ORDER BY c.ord NULLS LAST, a.lesson_no NULLS LAST, a.lesson_sub, a.slug
        """,
        series,
        user is not None,
    )
    return LessonsListOut(lessons=[_to_lesson(row) for row in rows])


@router.get("/{slug}", response_model=LessonDetailOut, name="lessons:get")
async def get_lesson(
    slug: str,
    user: Optional[User] = Depends(get_current_user_authorizer(required=False)),
    conn=Depends(get_connection_from_pool),
) -> LessonDetailOut:
    """一篇的结构元数据 + 按 ordinal 排好的检查点；匿名私密篇 404。"""
    row = await conn.fetchrow(
        """
        SELECT a.id, a.slug, a.title, a.description, c.slug AS series,
               a.lesson_no, a.lesson_sub, a.is_public,
               m.char_count, m.section_count, m.checkpoint_count, m.reference_count
        FROM lesson_meta m
        JOIN articles a ON a.id = m.article_id
        LEFT JOIN collections c ON c.id = a.collection_id
        WHERE a.slug = $1 AND ($2::boolean OR a.is_public)
        """,
        slug,
        user is not None,
    )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="教案结构不存在")

    checkpoints = await conn.fetch(
        """
        SELECT checkpoint_key AS key, section, ordinal, text
        FROM lesson_checkpoints
        WHERE article_id = $1
        ORDER BY ordinal
        """,
        row["id"],
    )
    return LessonDetailOut(
        lesson=_to_lesson(row),
        checkpoints=[CheckpointOut(**dict(checkpoint)) for checkpoint in checkpoints],
    )
