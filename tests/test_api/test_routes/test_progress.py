"""学习进度：一写一读、幂等、按用户隔离、系列已读数。

★ 为什么这一课能写真测试：conftest 会跑 `alembic upgrade head`，
  测试库允许注册用户、创建文章（见 test_rbac.py 的同一套做法），
  所以"要登录 + 要文章 slug"的接口不用退化成纯函数单测。
"""

import uuid

import asyncpg
import pytest
from httpx import AsyncClient

from app.core.config import get_app_settings


def _payload(prefix: str = "pg") -> dict:
    suffix = uuid.uuid4().hex[:8]
    return {
        "username": f"{prefix}_{suffix}",
        "email": f"{prefix}_{suffix}@test.com",
        "password": "testpassword123",
    }


async def _register(client: AsyncClient, payload: dict) -> str:
    resp = await client.post("/users", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()["user"]["token"]


async def _create_article(client: AsyncClient, token: str) -> str:
    title = f"progress test {uuid.uuid4().hex[:6]}"
    resp = await client.post(
        "/articles",
        json={"article": {"title": title, "description": "d", "body": "b", "tagList": []}},
        headers={"Authorization": f"Token {token}"},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["article"]["slug"]


async def _with_db(fn):
    """借一条直连跑一句 SQL —— 只用来读/改测试库，不参与接口调用。

    ★ 为什么要有它：创建文章时不能指定 collection_id（接口不收），
      而"系列已读数"必须要文章归位才能验。
    """
    settings = get_app_settings()
    conn = await asyncpg.connect(str(settings.database_url))
    try:
        return await fn(conn)
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_progress_requires_auth(client: AsyncClient) -> None:
    """匿名只能看课，不能有进度：两个接口都得 401"""
    assert (await client.get("/progress")).status_code == 401

    resp = await client.put("/progress/any-slug", json={"heading": "x"})
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_save_then_read(client: AsyncClient) -> None:
    token = await _register(client, _payload())
    slug = await _create_article(client, token)
    headers = {"Authorization": f"Token {token}"}

    saved = await client.put(
        f"/progress/{slug}", json={"heading": "第 3 部分：切块"}, headers=headers
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["heading"] == "第 3 部分：切块"

    data = (await client.get("/progress", headers=headers)).json()
    assert data["lessons"][slug] == "第 3 部分：切块"
    # 四个系列始终都在，哪怕一篇都没读
    assert len(data["collections"]) == 4


@pytest.mark.asyncio
async def test_save_is_idempotent(client: AsyncClient) -> None:
    """同一篇报两次：库里只有一行，值是最新那次"""
    token = await _register(client, _payload())
    slug = await _create_article(client, token)
    headers = {"Authorization": f"Token {token}"}

    await client.put(f"/progress/{slug}", json={"heading": "第一章"}, headers=headers)
    await client.put(f"/progress/{slug}", json={"heading": "第二章"}, headers=headers)

    data = (await client.get("/progress", headers=headers)).json()
    assert data["lessons"][slug] == "第二章"

    async def count(conn):
        return await conn.fetchval(
            "SELECT count(*) FROM reading_progress WHERE article_id = "
            "(SELECT id FROM articles WHERE slug = $1)",
            slug,
        )

    assert await _with_db(count) == 1


@pytest.mark.asyncio
async def test_save_unknown_slug_returns_404(client: AsyncClient) -> None:
    token = await _register(client, _payload())
    resp = await client.put(
        "/progress/no-such-article",
        json={"heading": "x"},
        headers={"Authorization": f"Token {token}"},
    )
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_progress_is_per_user(client: AsyncClient) -> None:
    """甲读过的，乙看不到"""
    token_a = await _register(client, _payload("pg_a"))
    token_b = await _register(client, _payload("pg_b"))
    slug = await _create_article(client, token_a)

    await client.put(
        f"/progress/{slug}",
        json={"heading": "第 1 部分"},
        headers={"Authorization": f"Token {token_a}"},
    )

    data_b = (await client.get("/progress", headers={"Authorization": f"Token {token_b}"})).json()
    assert slug not in data_b["lessons"]


@pytest.mark.asyncio
async def test_collection_counts_read(client: AsyncClient) -> None:
    """把文章归到 rag 系列，读一次之后 rag 的已读数要 +1"""
    token = await _register(client, _payload())
    slug = await _create_article(client, token)
    headers = {"Authorization": f"Token {token}"}

    async def assign(conn):
        await conn.execute(
            "UPDATE articles SET collection_id = "
            "(SELECT id FROM collections WHERE slug = 'rag') WHERE slug = $1",
            slug,
        )

    await _with_db(assign)
    await client.put(f"/progress/{slug}", json={"heading": "第 1 部分"}, headers=headers)

    data = (await client.get("/progress", headers=headers)).json()
    rag = next(c for c in data["collections"] if c["slug"] == "rag")
    assert rag["total"] >= 1
    assert rag["read"] >= 1
