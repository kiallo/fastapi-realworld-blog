from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status

from app.api.dependencies.authentication import get_current_user_authorizer
from app.api.dependencies.database import get_connection_from_pool
from app.models.domain.users import User
from app.models.schemas.rwschema import RWSchema

router = APIRouter(prefix="/collections", tags=["collections"])


class CollectionForResponse(RWSchema):
    """一个系列（课表上的一张卡）"""

    slug: str
    title: str
    intro: str
    ord: int
    # 对外是 lessonCount，靠 RWSchema 的 alias_generator 自动转
    lesson_count: int


class CollectionsListInResponse(RWSchema):
    collections: list[CollectionForResponse]


class LessonForResponse(RWSchema):
    """课表里的一行。复盘文档没有课号，两个字段会是 null / 0。"""

    slug: str
    title: str
    description: str
    lesson_no: Optional[int] = None
    lesson_sub: int = 0


class CollectionDetailInResponse(RWSchema):
    collection: CollectionForResponse
    lessons: list[LessonForResponse]


@router.get("", response_model=CollectionsListInResponse, name="collections:list")
async def list_collections(
    user: Optional[User] = Depends(get_current_user_authorizer(required=False)),
    conn=Depends(get_connection_from_pool),
) -> CollectionsListInResponse:
    """四个系列 + 各自的篇数（匿名只数公开文章）"""
    rows = await conn.fetch(
        """
        SELECT c.slug, c.title, c.intro, c.ord, count(a.id) AS lesson_count
        FROM collections c
        LEFT JOIN articles a
               ON a.collection_id = c.id AND ($1::boolean OR a.is_public)
        GROUP BY c.id
        ORDER BY c.ord
        """,
        user is not None,
    )
    return CollectionsListInResponse(
        collections=[
            CollectionForResponse(
                slug=r["slug"],
                title=r["title"],
                intro=r["intro"],
                ord=r["ord"],
                lesson_count=r["lesson_count"],
            )
            for r in rows
        ]
    )


@router.get("/{slug}", response_model=CollectionDetailInResponse, name="collections:get")
async def get_collection(
    slug: str,
    user: Optional[User] = Depends(get_current_user_authorizer(required=False)),
    conn=Depends(get_connection_from_pool),
) -> CollectionDetailInResponse:
    """一个系列 + 按课号排好的课表（复盘排在最后；匿名只列公开文章）"""
    row = await conn.fetchrow(
        "SELECT id, slug, title, intro, ord FROM collections WHERE slug = $1",
        slug,
    )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="系列不存在")

    lessons = await conn.fetch(
        """
        SELECT slug, title, description, lesson_no, lesson_sub
        FROM articles
        WHERE collection_id = $1 AND ($2::boolean OR is_public)
        ORDER BY lesson_no, lesson_sub, slug
        """,
        row["id"],
        user is not None,
    )
    return CollectionDetailInResponse(
        collection=CollectionForResponse(
            slug=row["slug"],
            title=row["title"],
            intro=row["intro"],
            ord=row["ord"],
            lesson_count=len(lessons),
        ),
        lessons=[
            LessonForResponse(
                slug=r["slug"],
                title=r["title"],
                description=r["description"],
                lesson_no=r["lesson_no"],
                lesson_sub=r["lesson_sub"],
            )
            for r in lessons
        ],
    )
