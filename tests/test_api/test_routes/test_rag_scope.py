import uuid

import pytest
from httpx import AsyncClient


def _payload() -> dict:
    suffix = uuid.uuid4().hex[:8]
    return {
        "username": f"rag_{suffix}",
        "email": f"rag_{suffix}@test.com",
        "password": "testpassword123",
    }


async def _register(client: AsyncClient) -> str:
    resp = await client.post("/users", json=_payload())
    assert resp.status_code == 201, resp.text
    return resp.json()["user"]["token"]


@pytest.mark.asyncio
async def test_rag_requires_login(client: AsyncClient):
    """能力层：匿名不能调 RAG 三个接口（问答是要花钱的）"""
    for path in ("/rag/search", "/rag/answer", "/rag/answer/stream"):
        resp = await client.post(path, json={"q": "x"})
        assert resp.status_code == 401, f"{path} -> {resp.status_code}"


@pytest.mark.asyncio
async def test_answer_with_unknown_scope_returns_404(client: AsyncClient):
    """登录后：scope 指向不存在的文章时必须 404，不能静默退回全库"""
    token = await _register(client)
    response = await client.post(
        "/rag/answer",
        json={"q": "x", "scope": "no-such-article"},
        headers={"Authorization": f"Token {token}"},
    )
    assert response.status_code == 404
    assert response.json()["errors"]["body"] == ["文章不存在"]
