from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from starlette import status

from app.api.dependencies.articles import (
    get_article_by_slug_from_path,
    invalidate_articles_cache,
)
from app.api.dependencies.authentication import get_current_user_authorizer
from app.api.dependencies.database import get_connection_from_pool, get_repository
from app.db.repositories.articles import ArticlesRepository
from app.models.domain.articles import Article
from app.models.domain.users import User
from app.models.schemas.articles import ArticleForResponse, ArticleInResponse
from app.models.schemas.rwschema import RWSchema
from app.resources import strings

router = APIRouter()


def _article_to_response(article: Article) -> ArticleForResponse:
    """Article 领域对象 → 响应 Schema"""
    from app.models.schemas.profiles import ProfileForResponse

    return ArticleForResponse(
        slug=article.slug,
        title=article.title,
        description=article.description,
        body=article.body,
        tag_list=article.tags,  # type: ignore
        created_at=str(article.created_at),
        updated_at=str(article.updated_at),
        favorited=article.favorited,
        favorites_count=article.favorites_count,  # type: ignore
        author=ProfileForResponse(
            username=article.author.username,
            bio=article.author.bio,
            image=article.author.image,
            following=article.author.following,
        ),
    )


@router.post("/{slug}/favorite", response_model=ArticleInResponse, name="articles:mark-favorite")
async def favorite_article(
    article: Article = Depends(get_article_by_slug_from_path),
    current_user: User = Depends(get_current_user_authorizer()),
    articles_repo: ArticlesRepository = Depends(get_repository(ArticlesRepository)),
    _cache=Depends(invalidate_articles_cache),  # ★ 收藏数变了，列表缓存要清
) -> ArticleInResponse:
    """收藏文章"""
    if article.favorited:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=strings.ALREADY_FAVORITED,
        )

    await articles_repo.add_article_into_favorites(article=article, user=current_user)

    return ArticleInResponse(
        article=_article_to_response(
            article.model_copy(
                update={
                    "favorited": True,
                    "favorites_count": article.favorites_count + 1,
                }
            )
        )
    )


@router.delete(
    "/{slug}/favorite", response_model=ArticleInResponse, name="articles:unmark-favorite"
)
async def unfavorite_article(
    article: Article = Depends(get_article_by_slug_from_path),
    current_user: User = Depends(get_current_user_authorizer()),
    articles_repo: ArticlesRepository = Depends(get_repository(ArticlesRepository)),
    _cache=Depends(invalidate_articles_cache),  # ★ 收藏数变了，列表缓存要清
) -> ArticleInResponse:
    """取消收藏"""
    if not article.favorited:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=strings.ARTICLE_IS_NOT_FAVORITED,
        )

    await articles_repo.remove_article_from_favorites(article=article, user=current_user)

    return ArticleInResponse(
        article=_article_to_response(
            article.model_copy(
                update={
                    "favorited": False,
                    "favorites_count": article.favorites_count - 1,
                }
            )
        )
    )


class NeighborOut(RWSchema):
    """课表里的一行（不带正文）"""

    slug: str
    title: str
    lesson_no: Optional[int] = None
    lesson_sub: int = 0


class CollectionBrief(RWSchema):
    slug: str
    title: str


class NeighborsOut(RWSchema):
    """当前文章在系列里的位置，以及前后各一篇"""

    collection: Optional[CollectionBrief] = None
    current: Optional[NeighborOut] = None
    prev: Optional[NeighborOut] = None
    next: Optional[NeighborOut] = None


@router.get("/{slug}/neighbors", response_model=NeighborsOut, name="articles:neighbors")
async def get_neighbors(
    slug: str,
    user: Optional[User] = Depends(get_current_user_authorizer(required=False)),
    conn=Depends(get_connection_from_pool),
) -> NeighborsOut:
    """当前文章在系列里的位置与前后课（匿名看不到私密文章）

    不在任何系列里的文章（种子、测试残留）返回四个 null，
    前端据此不渲染"上一课/下一课"，不当作错误。
    """
    include_private = user is not None
    me = await conn.fetchrow(
        "SELECT collection_id, is_public FROM articles WHERE slug = $1",
        slug,
    )
    if me is None or (not me["is_public"] and not include_private):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="文章不存在")
    if me["collection_id"] is None:
        return NeighborsOut()

    collection = await conn.fetchrow(
        "SELECT slug, title FROM collections WHERE id = $1",
        me["collection_id"],
    )
    rows = await conn.fetch(
        """
        SELECT slug, title, lesson_no, lesson_sub
        FROM articles
        WHERE collection_id = $1 AND ($2::boolean OR is_public)
        ORDER BY lesson_no, lesson_sub, slug
        """,
        me["collection_id"],
        include_private,
    )

    # 复盘文档没有课号，不参与"上一课/下一课"的串行
    lessons = [row for row in rows if row["lesson_no"] is not None]
    index = next((i for i, row in enumerate(lessons) if row["slug"] == slug), -1)

    def to_out(row) -> NeighborOut:
        return NeighborOut(
            slug=row["slug"],
            title=row["title"],
            lesson_no=row["lesson_no"],
            lesson_sub=row["lesson_sub"],
        )

    brief = None
    if collection is not None:
        brief = CollectionBrief(slug=collection["slug"], title=collection["title"])

    current = next((row for row in rows if row["slug"] == slug), None)

    return NeighborsOut(
        collection=brief,
        current=to_out(current) if current is not None else None,
        prev=to_out(lessons[index - 1]) if index > 0 else None,
        next=to_out(lessons[index + 1]) if 0 <= index < len(lessons) - 1 else None,
    )
