"""内容层开关 is_public：匿名只看到公开文章，登录看全部。

★ 为什么用"直接改库"来设私密：创建文章接口不收 is_public（作者默认公开），
  和 test_progress 里"归位到系列"是同一条路径。
"""

import uuid

import asyncpg
import pytest
from httpx import AsyncClient

from app.core.config import get_app_settings


def _payload(prefix: str = "vis") -> dict:
    suffix = uuid.uuid4().hex[:8]
    return {
        "username": f"{prefix}_{suffix}",
        "email": f"{prefix}_{suffix}@test.com",
        "password": "testpassword123",
    }


async def _register(client: AsyncClient) -> tuple[str, str]:
    payload = _payload()
    resp = await client.post("/users", json=payload)
    assert resp.status_code == 201, resp.text
    return payload["username"], resp.json()["user"]["token"]


async def _create_article(client: AsyncClient, token: str) -> str:
    title = f"visibility test {uuid.uuid4().hex[:6]}"
    resp = await client.post(
        "/articles",
        json={"article": {"title": title, "description": "d", "body": "b", "tagList": []}},
        headers={"Authorization": f"Token {token}"},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["article"]["slug"]


async def _exec(sql: str, *args):
    """借一条直连改测试库 —— 只用来造"私密 / 归位 / 课号"这些接口不暴露的状态。"""
    settings = get_app_settings()
    conn = await asyncpg.connect(str(settings.database_url))
    try:
        return await conn.execute(sql, *args)
    finally:
        await conn.close()


async def _next_lesson_no() -> int:
    """取一个没用过的课号 —— 测试库是跨次保留的，写死 901/902 第二次跑就撞了。"""
    settings = get_app_settings()
    conn = await asyncpg.connect(str(settings.database_url))
    try:
        current = await conn.fetchval("SELECT COALESCE(MAX(lesson_no), 0) FROM articles")
    finally:
        await conn.close()
    return int(current) + 10


@pytest.mark.asyncio
async def test_private_article_hidden_from_anonymous(client: AsyncClient) -> None:
    """匿名：详情 404、列表里没有；登录：详情 200、列表里有"""
    username, token = await _register(client)
    slug = await _create_article(client, token)
    await _exec("UPDATE articles SET is_public = false WHERE slug = $1", slug)

    assert (await client.get(f"/articles/{slug}")).status_code == 404

    # 用 author 过滤：缓存 key 带唯一用户名，不会撞上别的用例留下的列表缓存
    anon_list = await client.get("/articles", params={"author": username, "limit": 50})
    assert slug not in [a["slug"] for a in anon_list.json()["articles"]]

    headers = {"Authorization": f"Token {token}"}
    assert (await client.get(f"/articles/{slug}", headers=headers)).status_code == 200
    auth_list = await client.get(
        "/articles", params={"author": username, "limit": 50}, headers=headers
    )
    assert slug in [a["slug"] for a in auth_list.json()["articles"]]


@pytest.mark.asyncio
async def test_private_article_excluded_from_collection_for_anonymous(
    client: AsyncClient,
) -> None:
    """课表：匿名的 lessons 与 lessonCount 都不含私密篇；登录后恢复"""
    _, token = await _register(client)
    slug = await _create_article(client, token)
    await _exec(
        "UPDATE articles SET collection_id = "
        "(SELECT id FROM collections WHERE slug = 'rag'), is_public = false WHERE slug = $1",
        slug,
    )

    anon = (await client.get("/collections/rag")).json()
    anon_slugs = [x["slug"] for x in anon["lessons"]]
    assert slug not in anon_slugs
    assert anon["collection"]["lessonCount"] == len(anon_slugs)

    anon_cards = (await client.get("/collections")).json()["collections"]
    rag_card = next(c for c in anon_cards if c["slug"] == "rag")
    assert rag_card["lessonCount"] == len(anon_slugs)

    headers = {"Authorization": f"Token {token}"}
    auth = (await client.get("/collections/rag", headers=headers)).json()
    auth_slugs = [x["slug"] for x in auth["lessons"]]
    assert slug in auth_slugs
    assert auth["collection"]["lessonCount"] == len(auth_slugs)


@pytest.mark.asyncio
async def test_private_lesson_skipped_in_neighbors(client: AsyncClient) -> None:
    """上一课/下一课：匿名跳过私密篇，登录后私密篇照常串在系列里"""
    _, token = await _register(client)
    public_slug = await _create_article(client, token)
    private_slug = await _create_article(client, token)
    first = await _next_lesson_no()
    await _exec(
        "UPDATE articles SET collection_id = "
        "(SELECT id FROM collections WHERE slug = 'rag'), lesson_no = $2 WHERE slug = $1",
        public_slug,
        first,
    )
    await _exec(
        "UPDATE articles SET collection_id = "
        "(SELECT id FROM collections WHERE slug = 'rag'), lesson_no = $2, "
        "is_public = false WHERE slug = $1",
        private_slug,
        first + 1,
    )

    assert (await client.get(f"/articles/{private_slug}/neighbors")).status_code == 404

    anon = (await client.get(f"/articles/{public_slug}/neighbors")).json()
    assert anon["next"] is None

    headers = {"Authorization": f"Token {token}"}
    auth = (await client.get(f"/articles/{public_slug}/neighbors", headers=headers)).json()
    assert auth["next"]["slug"] == private_slug
