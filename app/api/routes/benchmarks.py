"""评测与压测历史只读接口（项目演进 03）。"""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.api.dependencies.database import get_connection_from_pool
from app.models.schemas.rwschema import RWSchema
from app.services.content.benchmarks import group_metrics

router = APIRouter(tags=["benchmarks"])

EVAL_COLUMNS = "id, name, question_count, recall_at_5, recall_at_30, mrr_at_10, recorded_at"
LOADTEST_COLUMNS = (
    "id, source_file, workload, vus, think_time, page_limit, qps, failed_rate, "
    "p50_ms, p95_ms, p99_ms, max_ms, total_requests, recorded_at"
)


class EvalRunOut(RWSchema):
    id: int
    name: str
    question_count: int
    recall_at_5: float
    recall_at_30: float
    mrr_at_10: float
    recorded_at: str


class LoadtestRunOut(RWSchema):
    id: int
    source_file: str
    workload: str
    vus: int
    think_time: float
    page_limit: int
    qps: float
    failed_rate: float
    p50_ms: float
    p95_ms: float
    p99_ms: float
    max_ms: float
    total_requests: int
    recorded_at: str


class EvalGroupOut(RWSchema):
    group: str
    count: int
    recall_at_5: float
    recall_at_30: float
    mrr_at_10: float


class EvalItemOut(RWSchema):
    q: str
    q_type: str
    rank: int


class EvalRunDetailOut(RWSchema):
    run: EvalRunOut
    groups: list[EvalGroupOut]
    items: list[EvalItemOut]


class BenchmarksOverviewOut(RWSchema):
    latest_eval: Optional[EvalRunOut] = None
    eval_runs: list[EvalRunOut]
    latest_loadtest: Optional[LoadtestRunOut] = None
    loadtest_runs: list[LoadtestRunOut]


class LoadtestRunsOut(RWSchema):
    runs: list[LoadtestRunOut]


def _eval_out(row) -> EvalRunOut:
    return EvalRunOut(
        id=row["id"],
        name=row["name"],
        question_count=row["question_count"],
        recall_at_5=row["recall_at_5"],
        recall_at_30=row["recall_at_30"],
        mrr_at_10=row["mrr_at_10"],
        recorded_at=row["recorded_at"].isoformat(),
    )


def _loadtest_out(row) -> LoadtestRunOut:
    return LoadtestRunOut(
        id=row["id"],
        source_file=row["source_file"],
        workload=row["workload"],
        vus=row["vus"],
        think_time=row["think_time"],
        page_limit=row["page_limit"],
        qps=row["qps"],
        failed_rate=row["failed_rate"],
        p50_ms=row["p50_ms"],
        p95_ms=row["p95_ms"],
        p99_ms=row["p99_ms"],
        max_ms=row["max_ms"],
        total_requests=row["total_requests"],
        recorded_at=row["recorded_at"].isoformat(),
    )


@router.get("/benchmarks", response_model=BenchmarksOverviewOut, name="benchmarks:overview")
async def get_benchmarks(
    conn=Depends(get_connection_from_pool),
) -> BenchmarksOverviewOut:
    """基准总览：最新评测/压测 + 两条历史流（评测全部，压测最多 100 条）。"""
    eval_rows = await conn.fetch(
        f"SELECT {EVAL_COLUMNS} FROM eval_runs ORDER BY recorded_at DESC, id DESC"
    )
    load_sql = (
        f"SELECT {LOADTEST_COLUMNS} FROM loadtest_runs "
        "ORDER BY recorded_at DESC, id DESC LIMIT 100"
    )
    load_rows = await conn.fetch(load_sql)
    eval_runs = [_eval_out(row) for row in eval_rows]
    loadtests = [_loadtest_out(row) for row in load_rows]
    return BenchmarksOverviewOut(
        latest_eval=eval_runs[0] if eval_runs else None,
        eval_runs=eval_runs,
        latest_loadtest=loadtests[0] if loadtests else None,
        loadtest_runs=loadtests,
    )


@router.get(
    "/benchmarks/eval-runs/{run_id}",
    response_model=EvalRunDetailOut,
    name="benchmarks:eval_detail",
)
async def get_eval_run(run_id: int, conn=Depends(get_connection_from_pool)) -> EvalRunDetailOut:
    """单次评测：run 指标 + 按题型分层 + 逐题名次（只给 q / qType / rank）。"""
    run = await conn.fetchrow(f"SELECT {EVAL_COLUMNS} FROM eval_runs WHERE id = $1", run_id)
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="评测记录不存在")

    rows = await conn.fetch(
        "SELECT q, q_type, rank FROM eval_items WHERE run_id = $1 ORDER BY id", run_id
    )
    items = [EvalItemOut(q=row["q"], q_type=row["q_type"], rank=row["rank"]) for row in rows]
    groups = group_metrics([(item.q_type, item.rank) for item in items])
    return EvalRunDetailOut(
        run=_eval_out(run),
        groups=[
            EvalGroupOut(
                group=group.group,
                count=group.count,
                recall_at_5=group.recall_at_5,
                recall_at_30=group.recall_at_30,
                mrr_at_10=group.mrr_at_10,
            )
            for group in groups
        ],
        items=items,
    )


@router.get(
    "/benchmarks/loadtests",
    response_model=LoadtestRunsOut,
    name="benchmarks:loadtests",
)
async def list_loadtests(
    workload: Optional[str] = None,
    limit: int = Query(50, ge=1, le=200),
    conn=Depends(get_connection_from_pool),
) -> LoadtestRunsOut:
    """压测历史：可按 workload（detail/list_anon/list_auth）过滤，按时间倒序。"""
    sql = (
        f"SELECT {LOADTEST_COLUMNS} FROM loadtest_runs "
        "WHERE ($1::text IS NULL OR workload = $1) "
        "ORDER BY recorded_at DESC, id DESC LIMIT $2"
    )
    rows = await conn.fetch(sql, workload, limit)
    return LoadtestRunsOut(runs=[_loadtest_out(row) for row in rows])
