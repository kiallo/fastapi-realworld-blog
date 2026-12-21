"""课程图谱接口与抽边规则用例（项目演进 04）。"""

import uuid

import asyncpg
import pytest
from httpx import AsyncClient

from app.core.config import get_app_settings
from app.services.content.graph import (
    CourseRef,
    build_number_map,
    build_series_edges,
    extract_reference_edges,
)


def _payload(prefix: str = "graph") -> dict:
    suffix = uuid.uuid4().hex[:8]
    return {
        "username": f"{prefix}_{suffix}",
        "email": f"{prefix}_{suffix}@test.com",
        "password": "testpassword123",
    }


async def _connect() -> asyncpg.Connection:
    return await asyncpg.connect(str(get_app_settings().database_url))


async def _register(client: AsyncClient) -> tuple[str, str]:
    payload = _payload()
    resp = await client.post("/users", json=payload)
    assert resp.status_code == 201, resp.text
    return payload["username"], resp.json()["user"]["token"]


async def _seed_article(
    conn: asyncpg.Connection, *, slug: str, username: str, is_public: bool = True
) -> None:
    """造一篇带 lesson_meta 的教案（归在 rag 系列，课号留空）。"""
    await conn.execute(
        """
        INSERT INTO articles
            (slug, title, description, body, author_id, collection_id,
             lesson_sub, is_public)
        VALUES ($1, $2, '测试用', '正文',
                (SELECT id FROM users WHERE username = $3),
                (SELECT id FROM collections WHERE slug = 'rag'),
                0, $4)
        """,
        slug,
        f"图谱 {slug[-8:]}",
        username,
        is_public,
    )
    await conn.execute(
        """
        INSERT INTO lesson_meta
            (article_id, slug, char_count, section_count, checkpoint_count,
             reference_count, source_path, content_hash)
        SELECT id, slug, 2, 0, 0, 0, 'test.md', 'hash' FROM articles WHERE slug = $1
        """,
        slug,
    )


async def _seed_edge(
    conn: asyncpg.Connection,
    src: str,
    dst: str,
    *,
    relation: str = "references",
    weight: int = 1,
) -> None:
    await conn.execute(
        """
        INSERT INTO lesson_edges (src_slug, dst_slug, relation, weight, evidence)
        VALUES ($1, $2, $3, $4, '测试引用')
        """,
        src,
        dst,
        relation,
        weight,
    )


@pytest.mark.asyncio
async def test_graph_returns_nodes_and_edges_with_camel_fields(client: AsyncClient):
    """图谱：节点/边字段驼峰；节点来自 lesson_meta，边带 weight 与 evidence。"""
    username, _ = await _register(client)
    suffix = uuid.uuid4().hex[:8]
    src = f"test-graph-src-{suffix}"
    dst = f"test-graph-dst-{suffix}"
    conn = await _connect()
    try:
        await _seed_article(conn, slug=src, username=username)
        await _seed_article(conn, slug=dst, username=username)
        await _seed_edge(conn, src, dst, weight=3)
    finally:
        await conn.close()

    resp = await client.get("/graph")
    assert resp.status_code == 200
    data = resp.json()
    node = next(n for n in data["nodes"] if n["slug"] == src)
    assert node["series"] == "rag"
    assert node["lessonNo"] is None
    assert node["lessonSub"] == 0
    assert "lesson_no" not in node

    edge = next(e for e in data["edges"] if e["srcSlug"] == src and e["dstSlug"] == dst)
    assert edge["relation"] == "references"
    assert edge["weight"] == 3
    assert edge["evidence"] == "测试引用"
    assert "src_slug" not in edge


@pytest.mark.asyncio
async def test_graph_filters_edges_by_relation(client: AsyncClient):
    """?relation= 只返回该关系的边。"""
    username, _ = await _register(client)
    suffix = uuid.uuid4().hex[:8]
    a, b, c = (f"test-graph-{x}-{suffix}" for x in "abc")
    conn = await _connect()
    try:
        for slug in (a, b, c):
            await _seed_article(conn, slug=slug, username=username)
        await _seed_edge(conn, a, b, relation="references")
        await _seed_edge(conn, b, c, relation="series_next")
    finally:
        await conn.close()

    refs = (await client.get("/graph", params={"relation": "references"})).json()["edges"]
    nxt = (await client.get("/graph", params={"relation": "series_next"})).json()["edges"]

    assert all(e["relation"] == "references" for e in refs)
    assert all(e["relation"] == "series_next" for e in nxt)
    ref_pairs = [(e["srcSlug"], e["dstSlug"]) for e in refs]
    next_pairs = [(e["srcSlug"], e["dstSlug"]) for e in nxt]
    assert (a, b) in ref_pairs
    assert (a, b) not in next_pairs
    assert (b, c) in next_pairs
    assert (b, c) not in ref_pairs


@pytest.mark.asyncio
async def test_graph_hides_private_nodes_and_edges_from_anonymous(client: AsyncClient):
    """私密篇：匿名看不到节点，也看不到指向它的边；登录后可见。"""
    username, token = await _register(client)
    suffix = uuid.uuid4().hex[:8]
    public_slug = f"test-graph-pub-{suffix}"
    private_slug = f"test-graph-priv-{suffix}"
    conn = await _connect()
    try:
        await _seed_article(conn, slug=public_slug, username=username)
        await _seed_article(conn, slug=private_slug, username=username, is_public=False)
        await _seed_edge(conn, public_slug, private_slug)
    finally:
        await conn.close()

    anon = (await client.get("/graph")).json()
    assert private_slug not in [n["slug"] for n in anon["nodes"]]
    assert all(private_slug not in (e["srcSlug"], e["dstSlug"]) for e in anon["edges"])

    headers = {"Authorization": f"Token {token}"}
    auth = (await client.get("/graph", headers=headers)).json()
    assert private_slug in [n["slug"] for n in auth["nodes"]]
    assert any(e["srcSlug"] == public_slug and e["dstSlug"] == private_slug for e in auth["edges"])


def test_build_series_edges_orders_by_lesson_no_and_sub():
    """课表边：同系列按 (lesson_no, lesson_sub) 排序相邻连边；lesson_no 为空跳过。"""
    courses = [
        CourseRef(slug="l25-2", series="ai-eng", lesson_no=25, lesson_sub=2),
        CourseRef(slug="l25", series="ai-eng", lesson_no=25, lesson_sub=0),
        CourseRef(slug="l25-1", series="ai-eng", lesson_no=25, lesson_sub=1),
        CourseRef(slug="extra", series="rag", lesson_no=None, lesson_sub=0),
        CourseRef(slug="l31", series="rag", lesson_no=31, lesson_sub=0),
        CourseRef(slug="l32", series="rag", lesson_no=32, lesson_sub=0),
    ]
    edges = build_series_edges(courses)
    assert [(e.src_slug, e.dst_slug, e.relation) for e in edges] == [
        ("l25", "l25-1", "series_next"),
        ("l25-1", "l25-2", "series_next"),
        ("l31", "l32", "series_next"),
    ]
    assert "第 25-1 课 → 第 25-2 课" in edges[1].evidence
    assert all(e.weight == 1 for e in edges)


def test_extract_reference_edges_dedupes_and_skips_self_and_dangling():
    """引用边：围栏内不算；自引/查不到跳过；同一目标合并权重，evidence 取首次行。"""
    body = "\n".join(
        [
            "第 1 课是自己，不算。",
            "第 2 课讲过锁；第 2 课又讲了一次。",
            "```python",
            "# 围栏里的第 3 课不算",
            "```",
            "第 42 课还没写。",
        ]
    )
    number_to_slug = {1: "self-lesson", 2: "target-lesson", 3: "fenced-lesson"}
    edges = extract_reference_edges("self-lesson", body, number_to_slug)
    assert [(e.src_slug, e.dst_slug, e.relation) for e in edges] == [
        ("self-lesson", "target-lesson", "references")
    ]
    assert edges[0].weight == 2
    assert "第 2 课讲过锁" in edges[0].evidence


def test_build_number_map_only_keeps_main_lessons():
    """课号映射：同课号多个子课时只取 lesson_sub=0 的主课；无课号的不进映射。"""
    courses = [
        CourseRef(slug="25-sub0", series="ai-eng", lesson_no=25, lesson_sub=0),
        CourseRef(slug="25-sub1", series="ai-eng", lesson_no=25, lesson_sub=1),
        CourseRef(slug="27", series="project-ext", lesson_no=27, lesson_sub=0),
        CourseRef(slug="extra", series="rag", lesson_no=None, lesson_sub=0),
    ]
    assert build_number_map(courses) == {25: "25-sub0", 27: "27"}
