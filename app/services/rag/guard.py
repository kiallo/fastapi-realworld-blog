"""问答兜底：IP 限流 + 全局日预算（第 09 课）。

08 之后 RAG 三个接口都要求登录，但登录挡不住两件事：
1. 一个人连点：单问约 ¥0.0047，1 QPS 跑一天 ≈ ¥406；
2. 换 IP / 注册小号绕限流：所以 IP 限流之上还要一层全站日预算兜底。

两个计数都放 Redis（进程重启不丢、多 worker 共享）：
- 限流：固定窗口   rag:rl:<ip>:<窗口序号>    过期 60 秒
- 预算：按天计数   rag:budget:<YYYY-MM-DD>   过期 48 小时
"""

import time
from datetime import date
from typing import Optional

import redis.asyncio as redis
from fastapi import Depends, HTTPException, Request, status

from app.core.dependencies import get_redis

RATE_LIMIT_WINDOW_SECONDS = 60
BUDGET_TTL_SECONDS = 48 * 3600


def rate_limit_key(ip: str, *, now: Optional[float] = None) -> str:
    """固定窗口的桶名：int(now // 60) 把时间切成整分钟的桶，跨桶即换新计数器。"""
    stamp = time.time() if now is None else now
    bucket = int(stamp // RATE_LIMIT_WINDOW_SECONDS)
    return f"rag:rl:{ip}:{bucket}"


def budget_key(day: Optional[date] = None) -> str:
    """日预算的 key：按服务器本地日期分桶，零点自动换新桶。"""
    return f"rag:budget:{(day or date.today()):%Y-%m-%d}"


async def enforce_rate_limit(redis_client: redis.Redis, ip: str, *, limit: int) -> None:
    """同一 IP 每 60 秒最多 limit 次；超了抛 429（带 Retry-After 秒数）。limit <= 0 不限。"""
    if limit <= 0:
        return
    key = rate_limit_key(ip)
    count = await redis_client.incr(key)
    if count == 1:
        await redis_client.expire(key, RATE_LIMIT_WINDOW_SECONDS)
    if count > limit:
        ttl = await redis_client.ttl(key)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="提问太快了，请稍后再试",
            headers={"Retry-After": str(max(ttl, 1))},
        )


async def consume_daily_budget(redis_client: redis.Redis, *, quota: int) -> int:
    """全站日预算：进门先扣 1 次，扣爆抛 503。返回今天已用次数。quota <= 0 不限额。

    先扣后做（预扣）而不是“生成完再加”：并发下“先 GET 再 SET”会超卖
    （两个请求同时读到 2 < 3 都放行）；INCR 是原子的，第 quota+1 个一定拿到 503。
    """
    if quota <= 0:
        return 0
    key = budget_key()
    used = await redis_client.incr(key)
    if used == 1:
        await redis_client.expire(key, BUDGET_TTL_SECONDS)
    if used > quota:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="今日额度已用完，明天再来",
        )
    return used


def client_ip(request: Request) -> str:
    """取客户端 IP。本地/直连看 request.client.host。

    ⚠️ 以后挂到 Nginx / 隧道后面，对端全是 127.0.0.1（所有人共用一个桶）；
    那时要读 X-Forwarded-For 最左一跳——但 XFF 客户端可伪造，只信自己可控的反代。
    """
    return request.client.host if request.client else "unknown"


async def rate_limit_dependency(
    request: Request,
    redis_client: redis.Redis = Depends(get_redis),
) -> None:
    """挂在 RAG router 上的依赖：排在登录依赖之后，未登录的请求不占限流额度。"""
    settings = request.app.state.settings
    await enforce_rate_limit(
        redis_client,
        client_ip(request),
        limit=settings.rag_rate_limit_per_minute,
    )
