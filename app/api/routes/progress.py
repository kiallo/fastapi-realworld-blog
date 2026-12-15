"""学习进度：记住你读到哪一节。

两个接口，一写一读：

    PUT  /api/progress/{slug}   上报「读到这一篇的哪一节」（幂等）
    GET  /api/progress          一次拿全：每个系列读了几篇 + 每篇读到哪一节

★ 为什么只有一个读接口：首页四张卡（n/N）、课表（打勾）、阅读页都要这份数据。
  三个接口各算一次等于三份口径，迟早就对不上。
★ 为什么粒度是"篇 + 一节"而不是百分比：课是一节一节读的，"读到第 3 部分"
  是一个可操作的位置；"37%" 只是网课模板。
★ 为什么用 PUT 不用 POST：同一篇同一节重复上报，结果必须一样（幂等）。
  断网重发、页面来回切，都不该多出一行。
"""

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.api.dependencies.authentication import get_current_user_authorizer
from app.api.dependencies.database import get_connection_from_pool
from app.models.domain.users import UserInDB
from app.models.schemas.rwschema import RWSchema

router = APIRouter(prefix="/progress", tags=["progress"])


class ProgressIn(BaseModel):
    """只收一个字段：读到哪一节。

    空串是合法的——表示"读到这篇开头"（第一个 `## ` 之前那一段没有标题）。
    """

    heading: str = Field("", max_length=255)


class ProgressSavedOut(RWSchema):
    heading: str
    updated_at: str


class CollectionProgressOut(RWSchema):
    slug: str
    title: str
    read: int
    total: int


class ProgressOut(RWSchema):
    collections: list[CollectionProgressOut]
    # {文章 slug: 上次读到的 heading}。前端只关心"这篇读过没有"，值是什么不重要
    lessons: dict[str, str]


@router.get("", response_model=ProgressOut, name="progress:get")
async def get_progress(
    user: UserInDB = Depends(get_current_user_authorizer()),
    conn=Depends(get_connection_from_pool),
) -> ProgressOut:
    """一次拿全。

    ⚠️ 两条 SQL 就够，别按"每个系列查一次"写——那是 4 次往返。
       `count(p.article_id)` 数的是"连上了进度的文章"，NULL 不算，正好是已读数。
    """
    rows = await conn.fetch(
        """
        SELECT c.slug, c.title, c.ord,
               count(a.id) AS total,
               count(p.article_id) AS read
        FROM collections c
        LEFT JOIN articles a ON a.collection_id = c.id
        LEFT JOIN reading_progress p ON p.article_id = a.id AND p.user_id = $1
        GROUP BY c.id
        ORDER BY c.ord
        """,
        user.id,
    )
    lessons = await conn.fetch(
        """
        SELECT a.slug, p.heading
        FROM reading_progress p
        JOIN articles a ON a.id = p.article_id
        WHERE p.user_id = $1
        """,
        user.id,
    )
    return ProgressOut(
        collections=[
            CollectionProgressOut(
                slug=r["slug"],
                title=r["title"],
                read=r["read"],
                total=r["total"],
            )
            for r in rows
        ],
        lessons={r["slug"]: r["heading"] for r in lessons},
    )


@router.put("/{slug}", response_model=ProgressSavedOut, name="progress:save")
async def save_progress(
    slug: str,
    payload: ProgressIn,
    user: UserInDB = Depends(get_current_user_authorizer()),
    conn=Depends(get_connection_from_pool),
) -> ProgressSavedOut:
    """上报「读到哪一节」。

    ⚠️ ON CONFLICT 那一行是本接口的全部技术含量：
       有没有进度、换没换节，都走同一条 SQL，不需要先 SELECT 再分支。
    """
    article_id = await conn.fetchval("SELECT id FROM articles WHERE slug = $1", slug)
    if article_id is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="文章不存在")

    row = await conn.fetchrow(
        """
        INSERT INTO reading_progress (user_id, article_id, heading, updated_at)
        VALUES ($1, $2, $3, now())
        ON CONFLICT (user_id, article_id)
        DO UPDATE SET heading = EXCLUDED.heading, updated_at = now()
        RETURNING heading, updated_at
        """,
        user.id,
        article_id,
        payload.heading,
    )
    return ProgressSavedOut(heading=row["heading"], updated_at=row["updated_at"].isoformat())
