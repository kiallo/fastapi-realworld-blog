import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_neighbors_unknown_slug_returns_404(client: AsyncClient):
    """文章不存在时必须是 404，不是四个 null"""
    response = await client.get("/articles/no-such-article/neighbors")
    assert response.status_code == 404
    assert response.json()["errors"]["body"] == ["文章不存在"]
