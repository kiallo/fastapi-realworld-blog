"""教案结构只读接口：/lessons 与 /lessons/{slug} 的边界用例（项目演进 01）。"""

import uuid

import asyncpg
import pytest
from httpx import AsyncClient

from app.core.config import get_app_settings


def _payload(prefix: str = "lesson") -> dict:
    suffix = uuid.uuid4().hex[:8]
    return {
        "username": f"{prefix}_{suffix}",
        "email": f"{prefix}_{suffix}@test.com",
        "password": "testpassword123",
    }


async def _seed_lesson(
    client: AsyncClient,
    *,
    is_public: bool = True,
    points: list[tuple[int, str]] | None = None,
) -> tuple[str, str]:
    """注册临时作者 + 直写测试库造一篇结构化教案；返回 (slug, token)。"""
    payload = _payload()
    resp = await client.post("/users", json=payload)
    assert resp.status_code == 201, resp.text
    token = resp.json()["user"]["token"]
    slug = f"test-lesson-{uuid.uuid4().hex[:8]}"
    points = points or [(1, "先跑通一次导入")]

    settings = get_app_settings()
    conn = await asyncpg.connect(str(settings.database_url))
    try:
        article_id = await conn.fetchval(
            """
            INSERT INTO articles
                (slug, title, description, body, author_id, collection_id,
                 lesson_sub, is_public)
            VALUES ($1, $2, $3, $4,
                    (SELECT id FROM users WHERE username = $5),
                    (SELECT id FROM collections WHERE slug = 'rag'),
                    0, $6)
            RETURNING id
            """,
            slug,
            "测试教案结构",
            "测试用",
            "正文",
            payload["username"],
            is_public,
        )
        await conn.execute(
            """
            INSERT INTO lesson_meta
                (article_id, slug, char_count, section_count, checkpoint_count,
                 reference_count, source_path, content_hash)
            VALUES ($1, $2, 4, 2, $3, 1, 'test.md', 'hash')
            """,
            article_id,
            slug,
            len(points),
        )
        await conn.executemany(
            """
            INSERT INTO lesson_checkpoints
                (article_id, slug, checkpoint_key, section, ordinal, text)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            [
                (article_id, slug, f"k{ordinal}", "第 1 节", ordinal, text)
                for ordinal, text in points
            ],
        )
    finally:
        await conn.close()
    return slug, token


@pytest.mark.asyncio
async def test_list_lessons_returns_meta_and_filters_by_series(client: AsyncClient):
    """匿名列表：驼峰字段、series 过滤、不暴露 source_path。"""
    slug, _ = await _seed_lesson(client)

    resp = await client.get("/lessons", params={"series": "rag"})
    assert resp.status_code == 200
    items = resp.json()["lessons"]
    item = next(x for x in items if x["slug"] == slug)
    assert item["charCount"] == 4
    assert item["sectionCount"] == 2
    assert item["checkpointCount"] == 1
    assert item["referenceCount"] == 1
    assert "sourcePath" not in item

    empty = await client.get("/lessons", params={"series": "no-such-series"})
    assert empty.status_code == 200
    assert empty.json()["lessons"] == []


@pytest.mark.asyncio
async def test_lesson_detail_returns_checkpoints_in_ordinal_order(client: AsyncClient):
    """详情：检查点按 ordinal 1→2 返回（插入顺序是反的）。"""
    slug, _ = await _seed_lesson(client, points=[(2, "第二条"), (1, "第一条")])

    resp = await client.get(f"/lessons/{slug}")
    assert resp.status_code == 200
    data = resp.json()
    assert data["lesson"]["slug"] == slug
    assert [p["ordinal"] for p in data["checkpoints"]] == [1, 2]
    assert [p["text"] for p in data["checkpoints"]] == ["第一条", "第二条"]
    assert data["checkpoints"][0]["key"] == "k1"


@pytest.mark.asyncio
async def test_unknown_lesson_returns_404(client: AsyncClient):
    """不存在的 slug：404 + 中文 errors.body。"""
    resp = await client.get("/lessons/no-such-lesson")
    assert resp.status_code == 404
    assert resp.json()["errors"]["body"] == ["教案结构不存在"]


@pytest.mark.asyncio
async def test_private_lesson_hidden_from_anonymous_but_visible_logged_in(
    client: AsyncClient,
):
    """is_public=false：匿名详情 404 且列表没有；登录后详情 200、列表有。"""
    slug, token = await _seed_lesson(client, is_public=False)

    assert (await client.get(f"/lessons/{slug}")).status_code == 404
    anon = (await client.get("/lessons", params={"series": "rag"})).json()["lessons"]
    assert slug not in [x["slug"] for x in anon]

    headers = {"Authorization": f"Token {token}"}
    detail = await client.get(f"/lessons/{slug}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["lesson"]["isPublic"] is False
    auth_list = await client.get("/lessons", params={"series": "rag"}, headers=headers)
    assert slug in [x["slug"] for x in auth_list.json()["lessons"]]
