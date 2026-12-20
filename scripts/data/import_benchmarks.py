"""把评测 dump 与 k6 压测结果汇总进 eval_runs / eval_items / loadtest_runs。

用法：
    poetry run python scripts/data/import_benchmarks.py

行为：
- 读 eval_results/*.json（rag_eval.py --dump 的 [{q, rank, slugs}]）→ eval_runs + eval_items
- 读 scripts/load/results/*.json（k6 汇总）→ loadtest_runs；failed_rate>=1 的失败记录跳过
- 指标（R@5 / R@30 / MRR@10）从逐题 rank 现算，口径同 scripts/rag/eval/rag_eval.py
- q_type 按 data/eval/questions.jsonl 补；题库里没有的问题记 unknown
- 幂等：source_file 唯一 + source_hash；文件内容没变就跳过，变了才重写该 run 与题项
"""

import argparse
import asyncio
import hashlib
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.core.config import get_app_settings  # noqa: E402
from app.services.content.benchmarks import summarize_ranks  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
EVAL_DIR = ROOT / "eval_results"
LOAD_DIR = ROOT / "scripts" / "load" / "results"
QUESTIONS_PATH = ROOT / "data" / "eval" / "questions.jsonl"
CST = timezone(timedelta(hours=8))
STAMP = re.compile(r"(\d{4})-(\d{2})-(\d{2})(?:T(\d{2})-(\d{2})-(\d{2}))?")


def load_question_types(path: Path = QUESTIONS_PATH) -> dict[str, str]:
    """题库 q → type（legacy / term / desc）；没有 type 字段的老题记 legacy。"""
    types: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            item = json.loads(line)
            types[str(item["q"])] = str(item.get("type", "legacy"))
    return types


def parse_recorded_at(path: Path) -> datetime:
    """从文件名里的日期/时间戳还原采集时间（东八区）；解析不到退回文件 mtime。"""
    match = STAMP.search(path.stem)
    if match:
        year, month, day, hour, minute, second = match.groups()
        return datetime(
            int(year),
            int(month),
            int(day),
            int(hour or 0),
            int(minute or 0),
            int(second or 0),
            tzinfo=CST,
        )
    return datetime.fromtimestamp(path.stat().st_mtime, tz=CST)


def file_hash(path: Path) -> str:
    """文件内容 sha256，作幂等判断：同名文件重新生成但内容没变不算更新。"""
    return hashlib.sha256(path.read_bytes()).hexdigest()


async def import_eval_runs(
    conn: asyncpg.Connection, eval_dir: Path, q_types: dict[str, str]
) -> tuple[int, int, int, int]:
    """导入 eval_results/*.json → (新增, 更新, 未变, 题项总数)。"""
    added = updated = unchanged = 0
    for path in sorted(eval_dir.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, list) or not data:
            continue
        digest = file_hash(path)
        existing = await conn.fetchrow(
            "SELECT id, source_hash FROM eval_runs WHERE source_file = $1", path.name
        )
        if existing is not None and existing["source_hash"] == digest:
            unchanged += 1
            continue

        recall_5, recall_30, mrr_10 = summarize_ranks(
            [int(item["rank"]) for item in data]
        )
        name = path.stem.removeprefix("eval_")
        recorded_at = parse_recorded_at(path)

        async with conn.transaction():
            if existing is None:
                inserted_id = await conn.fetchval(
                    """
                    INSERT INTO eval_runs
                        (source_file, name, question_count, recall_at_5, recall_at_30,
                         mrr_at_10, source_hash, recorded_at)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                    RETURNING id
                    """,
                    path.name,
                    name,
                    len(data),
                    recall_5,
                    recall_30,
                    mrr_10,
                    digest,
                    recorded_at,
                )
                if inserted_id is None:
                    raise RuntimeError("eval_runs INSERT 未返回 id")
                run_id = int(inserted_id)
                added += 1
            else:
                run_id = int(existing["id"])
                await conn.execute(
                    """
                    UPDATE eval_runs
                    SET name = $2, question_count = $3, recall_at_5 = $4,
                        recall_at_30 = $5, mrr_at_10 = $6, source_hash = $7,
                        recorded_at = $8, imported_at = now()
                    WHERE id = $1
                    """,
                    run_id,
                    name,
                    len(data),
                    recall_5,
                    recall_30,
                    mrr_10,
                    digest,
                    recorded_at,
                )
                await conn.execute("DELETE FROM eval_items WHERE run_id = $1", run_id)
                updated += 1
            await conn.executemany(
                """
                INSERT INTO eval_items (run_id, q, q_type, rank)
                VALUES ($1, $2, $3, $4)
                """,
                [
                    (
                        run_id,
                        str(item["q"]),
                        q_types.get(str(item["q"]), "unknown"),
                        int(item["rank"]),
                    )
                    for item in data
                ],
            )
    total = await conn.fetchval("SELECT count(*) FROM eval_items")
    if total is None:
        total = 0
    return added, updated, unchanged, int(total)


async def import_loadtest_runs(
    conn: asyncpg.Connection, load_dir: Path
) -> tuple[int, int, int, int]:
    """导入 scripts/load/results/*.json → (新增, 更新, 未变, 跳过失败记录)。"""
    added = updated = unchanged = skipped = 0
    for path in sorted(load_dir.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if float(data.get("failed_rate", 0)) >= 1 or int(data.get("http_reqs", 0)) <= 0:
            skipped += 1
            continue
        digest = file_hash(path)
        existing = await conn.fetchrow(
            "SELECT id, source_hash FROM loadtest_runs WHERE source_file = $1",
            path.name,
        )
        if existing is not None and existing["source_hash"] == digest:
            unchanged += 1
            continue

        duration = data.get("duration", {})
        values = (
            path.name,
            str(data["workload"]),
            int(data["vus"]),
            float(data["think_time"]),
            int(data.get("limit", 20)),
            float(data["qps"]),
            float(data["failed_rate"]),
            float(duration["p50"]),
            float(duration["p95"]),
            float(duration["p99"]),
            float(duration["max"]),
            int(data["http_reqs"]),
            digest,
            parse_recorded_at(path),
        )
        async with conn.transaction():
            if existing is None:
                await conn.execute(
                    """
                    INSERT INTO loadtest_runs
                        (source_file, workload, vus, think_time, page_limit, qps,
                         failed_rate, p50_ms, p95_ms, p99_ms, max_ms, total_requests,
                         source_hash, recorded_at)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
                    """,
                    *values,
                )
                added += 1
            else:
                await conn.execute(
                    """
                    UPDATE loadtest_runs
                    SET workload = $2, vus = $3, think_time = $4, page_limit = $5,
                        qps = $6, failed_rate = $7, p50_ms = $8, p95_ms = $9,
                        p99_ms = $10, max_ms = $11, total_requests = $12,
                        source_hash = $13, recorded_at = $14, imported_at = now()
                    WHERE source_file = $1
                    """,
                    *values,
                )
                updated += 1
    return added, updated, unchanged, skipped


async def main(args: argparse.Namespace) -> None:
    conn = await asyncpg.connect(str(get_app_settings().database_url))
    try:
        q_types = load_question_types()
        eval_added, eval_updated, eval_unchanged, eval_items = await import_eval_runs(
            conn, Path(args.eval_dir), q_types
        )
        lt_added, lt_updated, lt_unchanged, lt_skipped = await import_loadtest_runs(
            conn, Path(args.load_dir)
        )
    finally:
        await conn.close()

    print(
        f"评测：新增 {eval_added} 条、更新 {eval_updated} 条、"
        f"未变 {eval_unchanged} 条（题项 {eval_items} 条）"
    )
    print(
        f"压测：新增 {lt_added} 条、更新 {lt_updated} 条、"
        f"未变 {lt_unchanged} 条、跳过失败记录 {lt_skipped} 条"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--eval-dir", default=str(EVAL_DIR))
    parser.add_argument("--load-dir", default=str(LOAD_DIR))
    asyncio.run(main(parser.parse_args()))