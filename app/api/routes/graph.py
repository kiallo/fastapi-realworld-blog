"""课程图谱只读接口（项目演进 04）。"""

from typing import Optional

from fastapi import APIRouter, Depends

from app.api.dependencies.authentication import get_current_user_authorizer
from app.api.dependencies.database import get_connection_from_pool
from app.models.domain.users import User
from app.models.schemas.rwschema import RWSchema

router = APIRouter(tags=["graph"])


class GraphNodeOut(RWSchema):
    slug: str
    title: str
    series: Optional[str] = None
    lesson_no: Optional[int] = None
    lesson_sub: int = 0


class GraphEdgeOut(RWSchema):
    src_slug: str
    dst_slug: str
    relation: str
    weight: int
    evidence: str


class GraphOut(RWSchema):
    nodes: list[GraphNodeOut]
    edges: list[GraphEdgeOut]


@router.get("/graph", response_model=GraphOut, name="graph:get")
async def get_graph(
    relation: Optional[str] = None,
    user: Optional[User] = Depends(get_current_user_authorizer(required=False)),
    conn=Depends(get_connection_from_pool),
) -> GraphOut:
    """课程图谱：可见节点 + 边；匿名隐藏私密篇节点与涉及它的边，可按关系过滤。"""
    node_rows = await conn.fetch(
        """
        SELECT a.slug, a.title, c.slug AS series, a.lesson_no, a.lesson_sub
        FROM lesson_meta m
        JOIN articles a ON a.id = m.article_id
        LEFT JOIN collections c ON c.id = a.collection_id
        WHERE ($1::boolean OR a.is_public)
        ORDER BY c.ord NULLS LAST, a.lesson_no NULLS LAST, a.lesson_sub, a.slug
        """,
        user is not None,
    )
    edge_rows = await conn.fetch(
        """
        SELECT e.src_slug, e.dst_slug, e.relation, e.weight, e.evidence
        FROM lesson_edges e
        JOIN articles src ON src.slug = e.src_slug
        JOIN articles dst ON dst.slug = e.dst_slug
        WHERE ($1::boolean OR (src.is_public AND dst.is_public))
          AND ($2::text IS NULL OR e.relation = $2)
        ORDER BY e.src_slug, e.dst_slug, e.relation
        """,
        user is not None,
        relation,
    )
    return GraphOut(
        nodes=[
            GraphNodeOut(
                slug=row["slug"],
                title=row["title"],
                series=row["series"],
                lesson_no=row["lesson_no"],
                lesson_sub=row["lesson_sub"],
            )
            for row in node_rows
        ],
        edges=[
            GraphEdgeOut(
                src_slug=row["src_slug"],
                dst_slug=row["dst_slug"],
                relation=row["relation"],
                weight=row["weight"],
                evidence=row["evidence"],
            )
            for row in edge_rows
        ],
    )
