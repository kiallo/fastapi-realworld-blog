import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_answer_with_unknown_scope_returns_404(client: AsyncClient):
    """scope 指向不存在的文章时必须 404，不能静默退回全库"""
    response = await client.post(
        "/rag/answer",
        json={"q": "x", "scope": "no-such-article"},
    )
    assert response.status_code == 404
    assert response.json()["errors"]["body"] == ["文章不存在"]
