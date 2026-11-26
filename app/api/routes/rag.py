from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.api.dependencies.database import get_connection_from_pool
from app.services.rag.retriever import Retriever

router = APIRouter()


class SearchIn(BaseModel):
    q: str = Field(..., min_length=1, max_length=200)
    top_k: int = Field(5, ge=1, le=20)


class HitOut(BaseModel):
    article_id: int
    slug: str
    title: str
    heading: str
    content: str
    score: float
    source: str


@router.post("/search", response_model=list[HitOut], name="rag:search")
async def rag_search(payload: SearchIn, conn=Depends(get_connection_from_pool)):
    """混合检索：返回最相关的若干片段（公开接口）。"""
    hits = await Retriever(conn).search(payload.q, payload.top_k)
    return [HitOut(**h.__dict__) for h in hits]
