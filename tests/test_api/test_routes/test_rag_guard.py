"""09 问答兜底：IP 限流（429）+ 全局日预算（503）的四个用例。

不跑 lifespan、不加载模型：
- `_get_current_user` 换成假用户（跳过 JWT / Redis 会话）；
- `get_redis` 换成 fakeredis；
- `get_connection_from_pool` 换成只回 None 的假连接 → scope 查不到 → 路由 404，
  走不到 `get_answer_service`，不触发模型 / LLM。
"""

from datetime import datetime

import fakeredis.aioredis
import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient

from app.api.dependencies.authentication import _get_current_user
from app.api.dependencies.database import get_connection_from_pool
from app.core.dependencies import get_redis
from app.main import get_application
from app.models.domain.users import UserInDB
from app.services.rag.guard import budget_key, consume_daily_budget, enforce_rate_limit


class _FakeConn:
    """只实现 ensure_scope_exists 用到的 fetchval：返回 None = 文章不存在 → 404。"""

    async def fetchval(self, *args, **kwargs):
        return None


def _fake_user() -> UserInDB:
    return UserInDB(
        id=1,
        username="guard_user",
        email="guard@test.com",
        salt="s",
        hashed_password="h",
        created_at=datetime(2024, 1, 1),
        updated_at=datetime(2024, 1, 1),
    )


@pytest.fixture
def guard_app():
    return get_application()


@pytest.fixture
async def client(guard_app):
    async with AsyncClient(
        transport=ASGITransport(app=guard_app), base_url="http://testserver/api"
    ) as c:
        yield c


@pytest.fixture
async def fake_redis():
    return fakeredis.aioredis.FakeRedis(decode_responses=True)


@pytest.fixture
def wired(guard_app, fake_redis):
    guard_app.dependency_overrides[_get_current_user] = lambda: _fake_user()
    guard_app.dependency_overrides[get_redis] = lambda: fake_redis
    guard_app.dependency_overrides[get_connection_from_pool] = lambda: _FakeConn()
    yield
    guard_app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_rate_limit_exceeded_returns_429(client, guard_app, wired, monkeypatch):
    """同一 IP 每分钟 2 次：前两次进路由（scope 不存在 → 404），第 3 次 429 + Retry-After。"""
    monkeypatch.setattr(guard_app.state.settings, "rag_rate_limit_per_minute", 2)
    codes = []
    for _ in range(3):
        resp = await client.post(
            "/rag/answer",
            json={"q": "x", "scope": "no-such-article"},
        )
        codes.append(resp.status_code)
    assert codes == [404, 404, 429]
    assert resp.json()["errors"]["body"] == ["提问太快了，请稍后再试"]
    assert int(resp.headers["retry-after"]) >= 1


@pytest.mark.asyncio
async def test_rate_limit_is_per_ip(fake_redis):
    """限流按 IP 分桶：A 超限不影响 B。"""
    await enforce_rate_limit(fake_redis, "10.0.0.1", limit=1)
    with pytest.raises(HTTPException) as exc_info:
        await enforce_rate_limit(fake_redis, "10.0.0.1", limit=1)
    assert exc_info.value.status_code == 429
    await enforce_rate_limit(fake_redis, "10.0.0.2", limit=1)


@pytest.mark.asyncio
async def test_budget_exhausted_returns_503(client, guard_app, wired, fake_redis, monkeypatch):
    """今天已用 3 次、配额 3：再问 → 503「今日额度已用完」。"""
    monkeypatch.setattr(guard_app.state.settings, "rag_daily_quota", 3)
    await fake_redis.set(budget_key(), 3)
    resp = await client.post("/rag/answer", json={"q": "x"})
    assert resp.status_code == 503
    assert "今日额度已用完" in resp.json()["errors"]["body"][0]


@pytest.mark.asyncio
async def test_budget_increments_and_expires(fake_redis):
    """每进门扣 1 次；key 带 48 小时过期，零点自动换新桶。"""
    assert await consume_daily_budget(fake_redis, quota=3) == 1
    assert await fake_redis.get(budget_key()) == "1"
    ttl = await fake_redis.ttl(budget_key())
    assert 0 < ttl <= 48 * 3600
