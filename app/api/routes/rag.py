from typing import Optional, cast

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.api.dependencies.database import get_connection_from_pool
from app.core.settings.app import AppSettings
from app.services.rag.answer import get_answer_service
from app.services.rag.retriever import Retriever

router = APIRouter()


class SearchIn(BaseModel):
    q: str = Field(..., min_length=1, max_length=200)
    top_k: int = Field(5, ge=1, le=20)
    # None = 跟 rag_rerank_enabled 配置走
    rerank: Optional[bool] = None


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
    """混合检索：返回最相关的若干片段（公开接口）。"""
    settings = cast(AppSettings, request.app.state.settings)
    use_rerank = settings.rag_rerank_enabled if payload.rerank is None else payload.rerank
    hits = await Retriever(conn).search(payload.q, payload.top_k, rerank=use_rerank)
    return [HitOut(**h.__dict__) for h in hits]


class AnswerIn(BaseModel):
    q: str = Field(..., min_length=1, max_length=200)
    top_k: int = Field(5, ge=1, le=10)
    # None = 跟 rag_rerank_enabled 配置走；显式传 false 可以强制关掉，方便对比
    rerank: Optional[bool] = None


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


@router.post("/answer", response_model=AnswerOut, name="rag:answer")
async def rag_answer(
    payload: AnswerIn,
    request: Request,
    conn=Depends(get_connection_from_pool),
) -> AnswerOut:
    """问答：检索 → 重排 → 生成 → 引用校验 → 拒答（同步 JSON）。"""
    settings = cast(AppSettings, request.app.state.settings)
    service = get_answer_service(request)
    use_rerank = settings.rag_rerank_enabled if payload.rerank is None else payload.rerank

    hits = await Retriever(conn).search(payload.q, payload.top_k, rerank=use_rerank)
    # 阈值只在重排开时有意义：关掉重排时 score 是 RRF 分（0.01 量级）
    min_score = settings.rag_rerank_min_score if use_rerank else 0.0

    result = await service.answer(payload.q, hits, min_score=min_score)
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
    )
