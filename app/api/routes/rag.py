from typing import AsyncIterator, Literal, Optional, cast

import redis.asyncio as redis
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.api.dependencies.authentication import get_current_user_authorizer
from app.api.dependencies.database import get_connection_from_pool
from app.core.dependencies import get_redis
from app.core.settings.app import AppSettings
from app.services.rag.answer import get_answer_service
from app.services.rag.escape import plan_escape
from app.services.rag.guard import consume_daily_budget, rate_limit_dependency
from app.services.rag.retriever import Retriever

# ★ 能力层（第 08 课）：问答是花钱的能力，三个接口全部要求登录（匿名 401）
# ★ 兜底（第 09 课）：登录门之后按 IP 限流（429）；两个 answer 接口另扣全站日预算（503）
router = APIRouter(
    dependencies=[
        Depends(get_current_user_authorizer()),
        Depends(rate_limit_dependency),
    ]
)

# 三条流（正常作答 / 指路 / 拒答）共用同一组响应头
STREAM_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    # nginx 默认会缓冲响应；不写这一行，用户要等到最后才看到字
    "X-Accel-Buffering": "no",
}


async def ensure_scope_exists(conn, slug: Optional[str]) -> None:
    """scope 传了但文章不存在 → 404，不静默退化成全库。

    校验的是 articles 而不是 rag_chunks：32–41 课在 articles 里存在但没有块，
    它们应该返回"0 块"，不是"文章不存在"。
    """
    if not slug:
        return
    exists = await conn.fetchval("SELECT 1 FROM articles WHERE slug = $1", slug)
    if not exists:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="文章不存在")


class SearchIn(BaseModel):
    q: str = Field(..., min_length=1, max_length=200)
    top_k: int = Field(5, ge=1, le=20)
    # None = 跟 rag_rerank_enabled 配置走
    rerank: Optional[bool] = None
    # 只在这篇文章里检索；None = 全库（与改动前完全一致）
    scope: Optional[str] = Field(default=None, max_length=255)


class ChatTurn(BaseModel):
    """一轮历史。role 只给两种：user / assistant。

    不接受 system：外来的 system 会盖掉防注入约束（prompt.py 规则 3）。
    """

    role: Literal["user", "assistant"]
    content: str = Field(..., min_length=1, max_length=2000)


class HitOut(BaseModel):
    article_id: int
    slug: str
    title: str
    heading: str
    content: str
    score: float
    source: str


@router.post("/search", response_model=list[HitOut], name="rag:search")
async def rag_search(
    payload: SearchIn,
    request: Request,
    conn=Depends(get_connection_from_pool),
):
    await ensure_scope_exists(conn, payload.scope)
    """混合检索：返回最相关的若干片段（公开接口）。"""
    settings = cast(AppSettings, request.app.state.settings)
    use_rerank = settings.rag_rerank_enabled if payload.rerank is None else payload.rerank
    hits = await Retriever(conn).search(
        payload.q,
        payload.top_k,
        rerank=use_rerank,
        scope_slug=payload.scope,
    )
    return [HitOut(**h.__dict__) for h in hits]


class AnswerIn(BaseModel):
    q: str = Field(..., min_length=1, max_length=200)
    top_k: int = Field(5, ge=1, le=10)
    # None = 跟 rag_rerank_enabled 配置走；显式传 false 可以强制关掉，方便对比
    rerank: Optional[bool] = None
    # 只在这篇文章里检索；None = 全库
    scope: Optional[str] = Field(default=None, max_length=255)
    # 之前的轮次，**不含本次问题**。20 条是硬上限，服务端再按字符预算裁一次。
    history: list[ChatTurn] = Field(default_factory=list, max_length=20)


class AnswerOut(BaseModel):
    answer: str
    citations: list[int]
    confidence: float
    refused: bool
    reason: str
    sources: list[HitOut]
    input_tokens: int
    output_tokens: int
    cost_yuan: float
    rewritten_query: str


@router.post("/answer", response_model=AnswerOut, name="rag:answer")
async def rag_answer(
    payload: AnswerIn,
    request: Request,
    redis_client: redis.Redis = Depends(get_redis),
    conn=Depends(get_connection_from_pool),
) -> AnswerOut:
    await ensure_scope_exists(conn, payload.scope)
    """问答：检索 → 重排 → 生成 → 引用校验 → 拒答（同步 JSON）。"""
    settings = cast(AppSettings, request.app.state.settings)
    await consume_daily_budget(redis_client, quota=settings.rag_daily_quota)
    service = get_answer_service(request)
    use_rerank = settings.rag_rerank_enabled if payload.rerank is None else payload.rerank

    history = [turn.model_dump() for turn in payload.history]
    # 检索用改写后的 query，生成用原问题 + history：两件事分开，别混（1.3）。
    query = await service.rewrite(payload.q, history)
    hits = await Retriever(conn).search(
        query,
        payload.top_k,
        rerank=use_rerank,
        scope_slug=payload.scope,
    )
    # 阈值只在重排开时有意义：关掉重排时 score 是 RRF 分（0.01 量级）
    min_score = settings.rag_rerank_min_score if use_rerank else 0.0

    result = await service.answer(payload.q, hits, min_score=min_score, history=history)
    return AnswerOut(
        answer=result.answer,
        citations=result.citations,
        confidence=result.confidence,
        refused=result.refused,
        reason=result.reason,
        sources=[HitOut(**h.__dict__) for h in result.sources],
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
        cost_yuan=result.cost_yuan,
        rewritten_query=query,
    )


@router.post("/answer/stream", name="rag:answer_stream")
async def rag_answer_stream(
    payload: AnswerIn,
    request: Request,
    redis_client: redis.Redis = Depends(get_redis),
    conn=Depends(get_connection_from_pool),
) -> StreamingResponse:
    await ensure_scope_exists(conn, payload.scope)
    """问答（SSE）：先发来源列表，再逐字发正文，最后 done。

    事件格式（标准 SSE，前端用 fetch + ReadableStream 读）：
        event: citations
        data: {"sources": [...], "refused": false}

        event: delta
        data: {"text": "JWT"}

        event: done
        data: {"refused": false}
    """
    settings = cast(AppSettings, request.app.state.settings)
    await consume_daily_budget(redis_client, quota=settings.rag_daily_quota)
    service = get_answer_service(request)
    use_rerank = settings.rag_rerank_enabled if payload.rerank is None else payload.rerank

    history = [turn.model_dump() for turn in payload.history]
    query = await service.rewrite(payload.q, history)

    # 检索先做完：连接要尽快归还连接池，不能让它横跨整个流。
    hits = await Retriever(conn).search(
        query,
        payload.top_k,
        rerank=use_rerank,
        scope_slug=payload.scope,
    )
    min_score = settings.rag_rerank_min_score if use_rerank else 0.0

    # 越界指路：只在 scoped 模式下判断；全库路径（/ask）一行不变
    if payload.scope and settings.rag_escape_enabled:
        escape = await plan_escape(
            conn,
            query,
            payload.scope,
            hits,
            scope_min=settings.rag_escape_scope_min_score,
            global_min=settings.rag_escape_global_min_score,
        )
        if escape is not None:
            return StreamingResponse(
                (f"event: {name}\ndata: {data}\n\n" for name, data in escape),
                media_type="text/event-stream",
                headers=STREAM_HEADERS,
            )

    async def event_stream() -> AsyncIterator[str]:
        async for event, data in service.answer_stream(
            payload.q, hits, min_score=min_score, history=history
        ):
            yield f"event: {event}\ndata: {data}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers=STREAM_HEADERS,
    )
