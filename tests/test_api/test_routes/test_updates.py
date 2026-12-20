"""教案版本快照、更新流与 diff 接口用例（项目演进 02）。"""

import uuid

import asyncpg
import pytest
from httpx import AsyncClient

from app.core.config import get_app_settings
from app.services.content.revisions import record_revision


def _payload(prefix: str = "rev") -> dict:
    suffix = uuid.uuid4().hex[:8]
    return {
        "username": f"{prefix}_{suffix}",
        "email": f"{prefix}_{suffix}@test.com",
        "password": "testpassword123",
    }


async def _seed_article(
    client: AsyncClient,
    *,
    bodies: list[str],
    notes: list[str] | None = None,
    is_public: bool = True,
) -> tuple[str, str, int]:
    """注册临时作者、造文章并按 bodies 写版本；返回 (slug, token, article_id)。"""
    payload = _payload()
    resp = await client.post("/users", json=payload)
    assert resp.status_code == 201, resp.text
    token = resp.json()["user"]["token"]
    slug = f"test-revision-{uuid.uuid4().hex[:8]}"
    settings = get_app_settings()
    conn = await asyncpg.connect(str(settings.database_url))
    try:
        article_id = int(
            await conn.fetchval(
                """
                INSERT INTO articles
                    (slug, title, description, body, author_id, collection_id,
                     lesson_sub, is_public)
                VALUES ($1, '版本测试', '测试版本', $2,
                        (SELECT id FROM users WHERE username = $3),
                        (SELECT id FROM collections WHERE slug = 'rag'),
                        0, $4)
                RETURNING id
                """,
                slug,
                bodies[0],
                payload["username"],
                is_public,
            )
        )
        rev_notes = notes or [""] * len(bodies)
        for body, note in zip(bodies, rev_notes):
            inserted = await record_revision(
                conn,
                article_id=article_id,
                slug=slug,
                title="版本测试",
                description="测试版本",
                body=body,
                note=note,
            )
            assert inserted is True
    finally:
        await conn.close()
    return slug, token, article_id


@pytest.mark.asyncio
async def test_updates_feed_lists_visible_revisions(client: AsyncClient):
    """更新流：字段驼峰、匿名不含私密篇、登录后包含。"""
    slug, token, _ = await _seed_article(client, bodies=["正文第一版"], notes=["基线"])
    private_slug, _, _ = await _seed_article(client, bodies=["私密版本"], is_public=False)

    resp = await client.get("/updates", params={"limit": 100})
    assert resp.status_code == 200
    updates = resp.json()["updates"]
    item = next(x for x in updates if x["slug"] == slug)
    assert item["version"] == 1
    assert item["charCount"] == len("正文第一版")
    assert item["addedLines"] == 0
    assert item["removedLines"] == 0
    assert item["note"] == "基线"
    assert "createdAt" in item
    assert "created_at" not in item
    assert private_slug not in [x["slug"] for x in updates]

    headers = {"Authorization": f"Token {token}"}
    auth = await client.get("/updates", params={"limit": 100}, headers=headers)
    assert private_slug in [x["slug"] for x in auth.json()["updates"]]


@pytest.mark.asyncio
async def test_revision_list_returns_versions_newest_first(client: AsyncClient):
    """版本列表：v2 在前、v1 在后；增删行和 note 取真实值。"""
    slug, _, _ = await _seed_article(
        client,
        bodies=["第一行\n旧内容", "第一行\n新内容\n新增行"],
        notes=["初始基线", "改了两处"],
    )

    resp = await client.get(f"/lessons/{slug}/revisions")
    assert resp.status_code == 200
    revisions = resp.json()["revisions"]
    assert [r["version"] for r in revisions] == [2, 1]
    assert revisions[0]["addedLines"] == 2
    assert revisions[0]["removedLines"] == 1
    assert revisions[0]["note"] == "改了两处"
    assert revisions[0]["charCount"] == len("第一行\n新内容\n新增行")
    assert revisions[1]["note"] == "初始基线"


@pytest.mark.asyncio
async def test_revision_diff_returns_unified_diff_between_versions(client: AsyncClient):
    """diff：v2 相对 v1 的行级差异；v1 没有上一版返回空。"""
    slug, _, _ = await _seed_article(client, bodies=["第一行\n旧内容", "第一行\n新内容\n新增行"])

    resp = await client.get(f"/lessons/{slug}/revisions/2/diff")
    assert resp.status_code == 200
    data = resp.json()
    assert data["fromVersion"] == 1
    assert data["toVersion"] == 2
    assert data["titleChanged"] is False
    assert data["descriptionChanged"] is False
    assert data["addedLines"] == 2
    assert data["removedLines"] == 1
    joined = "\n".join(data["diff"])
    assert "--- v1" in joined
    assert "+++ v2" in joined
    assert "-旧内容" in joined
    assert "+新内容" in joined
    assert "+新增行" in joined

    first = await client.get(f"/lessons/{slug}/revisions/1/diff")
    assert first.status_code == 200
    assert first.json()["fromVersion"] is None
    assert first.json()["diff"] == []

    missing = await client.get(f"/lessons/{slug}/revisions/99/diff")
    assert missing.status_code == 404
    assert missing.json()["errors"]["body"] == ["版本不存在"]


@pytest.mark.asyncio
async def test_record_revision_skips_unchanged_and_tracks_description_change(
    client: AsyncClient,
):
    """同内容再写返回 False；只改 description 也建 v2，但正文 diff 为空。"""
    slug, _, article_id = await _seed_article(client, bodies=["第一行\n旧内容"])

    settings = get_app_settings()
    conn = await asyncpg.connect(str(settings.database_url))
    try:
        same = await record_revision(
            conn,
            article_id=article_id,
            slug=slug,
            title="版本测试",
            description="测试版本",
            body="第一行\n旧内容",
        )
        assert same is False
        changed = await record_revision(
            conn,
            article_id=article_id,
            slug=slug,
            title="版本测试",
            description="新的简介",
            body="第一行\n旧内容",
        )
        assert changed is True
    finally:
        await conn.close()

    revisions = (await client.get(f"/lessons/{slug}/revisions")).json()["revisions"]
    assert [r["version"] for r in revisions] == [2, 1]

    diff = (await client.get(f"/lessons/{slug}/revisions/2/diff")).json()
    assert diff["descriptionChanged"] is True
    assert diff["addedLines"] == 0
    assert diff["removedLines"] == 0
    assert diff["diff"] == []


@pytest.mark.asyncio
async def test_private_lesson_revisions_hidden_from_anonymous(client: AsyncClient):
    """私密篇的版本列表与 diff：匿名 404，登录 200。"""
    slug, token, _ = await _seed_article(client, bodies=["私密正文"], is_public=False)

    assert (await client.get(f"/lessons/{slug}/revisions")).status_code == 404
    assert (await client.get(f"/lessons/{slug}/revisions/1/diff")).status_code == 404

    headers = {"Authorization": f"Token {token}"}
    revisions = await client.get(f"/lessons/{slug}/revisions", headers=headers)
    assert revisions.status_code == 200
    assert len(revisions.json()["revisions"]) == 1
    diff = await client.get(f"/lessons/{slug}/revisions/1/diff", headers=headers)
    assert diff.status_code == 200
