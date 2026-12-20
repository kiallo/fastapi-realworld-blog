"""评测与压测历史接口及指标口径用例（项目演进 03）。"""

import uuid
from datetime import datetime, timezone

import asyncpg
import pytest
from httpx import AsyncClient

from app.core.config import get_app_settings
from app.services.content.benchmarks import summarize_ranks

FUTURE = datetime(2099, 1, 1, tzinfo=timezone.utc)


async def _connect() -> asyncpg.Connection:
    return await asyncpg.connect(str(get_app_settings().database_url))


async def _seed_eval_run(conn: asyncpg.Connection, items: list[tuple[str, str, int]]) -> int:
    """插入一条评测 run 与逐题名次；recorded_at 用未来时间保证排最前。"""
    suffix = uuid.uuid4().hex[:8]
    name = f"test-eval-{suffix}"
    recall_5, recall_30, mrr_10 = summarize_ranks([rank for _, _, rank in items])
    run_id = await conn.fetchval(
        """
        INSERT INTO eval_runs
            (source_file, name, question_count, recall_at_5, recall_at_30,
             mrr_at_10, source_hash, recorded_at)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
        RETURNING id
        """,
        f"{name}.json",
        name,
        len(items),
        recall_5,
        recall_30,
        mrr_10,
        f"hash-{suffix}",
        FUTURE,
    )
    if run_id is None:
        raise RuntimeError("eval_runs INSERT 未返回 id")
    for q, q_type, rank in items:
        await conn.execute(
            "INSERT INTO eval_items (run_id, q, q_type, rank) VALUES ($1, $2, $3, $4)",
            int(run_id),
            q,
            q_type,
            rank,
        )
    return int(run_id)


async def _seed_loadtest(conn: asyncpg.Connection, *, workload: str, qps: float = 200.0) -> int:
    """插入一条压测记录，其余列给可断言的默认值。"""
    suffix = uuid.uuid4().hex[:8]
    run_id = await conn.fetchval(
        """
        INSERT INTO loadtest_runs
            (source_file, workload, vus, think_time, page_limit, qps, failed_rate,
             p50_ms, p95_ms, p99_ms, max_ms, total_requests, source_hash, recorded_at)
        VALUES ($1, $2, 50, 0.2, 20, $3, 0, 8.0, 18.0, 34.0, 90.0, 30000, $4, $5)
        RETURNING id
        """,
        f"test-{workload}-{suffix}.json",
        workload,
        qps,
        f"hash-{suffix}",
        FUTURE,
    )
    if run_id is None:
        raise RuntimeError("loadtest_runs INSERT 未返回 id")
    return int(run_id)


@pytest.mark.asyncio
async def test_benchmarks_overview_orders_latest_first(client: AsyncClient):
    """总览：最新评测/压测是刚插入的一条；字段驼峰；历史按时间倒序。"""
    conn = await _connect()
    try:
        old_id = await _seed_eval_run(conn, items=[("旧题", "legacy", 5)])
        new_id = await _seed_eval_run(conn, items=[("新题一", "term", 1), ("新题二", "desc", 0)])
        loadtest_id = await _seed_loadtest(conn, workload="detail", qps=200.5)
    finally:
        await conn.close()

    data = (await client.get("/benchmarks")).json()
    assert data["latestEval"]["id"] == new_id
    assert data["latestEval"]["questionCount"] == 2
    assert data["latestEval"]["recallAt5"] == 0.5
    assert data["latestEval"]["mrrAt10"] == 0.5
    assert "recordedAt" in data["latestEval"]
    assert "recorded_at" not in data["latestEval"]

    ids = [run["id"] for run in data["evalRuns"]]
    assert ids.index(new_id) < ids.index(old_id)

    assert data["latestLoadtest"]["id"] == loadtest_id
    assert data["latestLoadtest"]["qps"] == 200.5
    assert "p95Ms" in data["latestLoadtest"]
    assert data["loadtestRuns"][0]["id"] == loadtest_id


@pytest.mark.asyncio
async def test_eval_run_detail_returns_groups_and_items(client: AsyncClient):
    """详情：题型分层按 legacy/term/desc 顺序；逐题只给 q/qType/rank。"""
    items = [
        ("q1", "legacy", 1),
        ("q2", "legacy", 5),
        ("q3", "legacy", 6),
        ("q4", "legacy", 0),
        ("q5", "term", 1),
        ("q6", "term", 1),
        ("q7", "desc", 10),
    ]
    conn = await _connect()
    try:
        run_id = await _seed_eval_run(conn, items=items)
    finally:
        await conn.close()

    data = (await client.get(f"/benchmarks/eval-runs/{run_id}")).json()
    assert [group["group"] for group in data["groups"]] == ["legacy", "term", "desc"]
    groups = {group["group"]: group for group in data["groups"]}
    assert groups["legacy"]["count"] == 4
    assert groups["legacy"]["recallAt5"] == 0.5
    assert groups["legacy"]["recallAt30"] == 0.75
    assert round(groups["legacy"]["mrrAt10"], 4) == 0.3417
    assert groups["term"]["recallAt5"] == 1.0
    assert groups["desc"]["mrrAt10"] == 0.1

    assert len(data["items"]) == 7
    assert set(data["items"][0]) == {"q", "qType", "rank"}
    assert data["items"][0]["rank"] == 1


@pytest.mark.asyncio
async def test_eval_run_not_found_returns_404(client: AsyncClient):
    """不存在的评测 id：404 + 统一错误体。"""
    resp = await client.get("/benchmarks/eval-runs/999999")
    assert resp.status_code == 404
    assert resp.json()["errors"]["body"] == ["评测记录不存在"]


@pytest.mark.asyncio
async def test_loadtests_filter_by_workload_and_limit(client: AsyncClient):
    """压测列表：workload 过滤生效、limit 生效、按时间倒序。"""
    conn = await _connect()
    try:
        detail_id = await _seed_loadtest(conn, workload="detail", qps=199.5)
        anon_id = await _seed_loadtest(conn, workload="list_anon", qps=201.5)
    finally:
        await conn.close()

    resp = await client.get("/benchmarks/loadtests", params={"workload": "detail", "limit": 50})
    assert resp.status_code == 200
    runs = resp.json()["runs"]
    assert all(run["workload"] == "detail" for run in runs)
    ids = [run["id"] for run in runs]
    assert detail_id in ids
    assert anon_id not in ids

    limited = (await client.get("/benchmarks/loadtests", params={"limit": 1})).json()
    assert len(limited["runs"]) == 1


def test_summarize_ranks_matches_eval_formula():
    """指标口径：rank=0 计入分母记 0 分；rank>10 只影响 Recall；空列表全 0。"""
    assert summarize_ranks([]) == (0.0, 0.0, 0.0)

    recall_5, recall_30, mrr_10 = summarize_ranks([1, 2, 3, 0])
    assert recall_5 == 0.75
    assert recall_30 == 0.75
    assert mrr_10 == pytest.approx((1 + 0.5 + 1 / 3) / 4)

    recall_5, recall_30, mrr_10 = summarize_ranks([11, 30, 31])
    assert recall_5 == 0.0
    assert recall_30 == pytest.approx(2 / 3)
    assert mrr_10 == 0.0
