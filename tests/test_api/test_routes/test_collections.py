import pytest
from httpx import AsyncClient

SERIES = ["fullstack", "ai-eng", "project-ext", "rag"]


@pytest.mark.asyncio
async def test_list_collections_returns_series_in_order(client: AsyncClient):
    """四个系列按 ord 排；字段名必须是驼峰"""
    response = await client.get("/collections")
    assert response.status_code == 200

    data = response.json()
    assert [c["slug"] for c in data["collections"]] == SERIES

    first = data["collections"][0]
    assert "lessonCount" in first
    assert "lesson_count" not in first


@pytest.mark.asyncio
async def test_unknown_collection_returns_404(client: AsyncClient):
    """系列不存在时是 404 + 中文文案，不是空数组"""
    response = await client.get("/collections/no-such-series")
    assert response.status_code == 404
    assert response.json()["errors"]["body"] == ["系列不存在"]
