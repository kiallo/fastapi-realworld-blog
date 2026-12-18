"""校验三份评测集：slug 存在、无重复、多轮 history 合法。

为什么必须有这一步：`gold_slugs` 打错一个字母，评测**不会报错**，
只会让那道题永远 MISS——你会以为是检索不行，其实是题写错了。

用法：
    poetry run python scripts/rag/eval/eval_check.py

退出码 0 = 三份文件都合法；1 = 有问题，按提示改完再跑评测。
"""

import asyncio
import json
import sys
from pathlib import Path

import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from app.core.config import get_app_settings  # noqa: E402

EVAL_DIR = Path(__file__).resolve().parents[3] / "data" / "eval"
SINGLE = EVAL_DIR / "questions.jsonl"
MULTI = EVAL_DIR / "questions_multi.jsonl"
NONE = EVAL_DIR / "questions_none.jsonl"

# 接口 AnswerIn.q 的 max_length；超了请求根本发不出去，评测前就该拦下。
MAX_Q_LEN = 200
VALID_ROLES = ("user", "assistant")


def load(path: Path) -> list[dict]:
    """读 jsonl，坏行就地报出来并跳过，不中断整个文件。"""
    if not path.exists():
        return []
    items: list[dict] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        text = line.strip()
        if not text:
            continue
        try:
            items.append(json.loads(text))
        except json.JSONDecodeError as exc:
            print(f"[坏行] {path.name}:{lineno} 不是合法 JSON：{exc}")
    return items


def check_basic(path: Path, item: dict, index: int) -> list[str]:
    """q 字段本身：有、非空、不超过接口上限。"""
    q = item.get("q")
    if not isinstance(q, str) or not q.strip():
        return [f"{path.name}:{index} 缺 q 字段"]
    if len(q) > MAX_Q_LEN:
        return [f"{path.name}:{index} q 有 {len(q)} 字，超过接口上限 {MAX_Q_LEN}"]
    return []


def check_gold(path: Path, item: dict, index: int, slugs: set[str]) -> list[str]:
    """gold_slugs：有、非空、每个都真的在库里。"""
    gold = item.get("gold_slugs")
    if not isinstance(gold, list) or not gold:
        return [f"{path.name}:{index} 缺 gold_slugs（检索题必须有正确答案）"]
    return [f"{path.name}:{index} gold_slug 不在库里：{slug}" for slug in gold if slug not in slugs]


def check_multi(path: Path, item: dict, index: int) -> list[str]:
    """多轮题：history 必须存在、role 合法、最后一条不是本题。"""
    history = item.get("history")
    if not isinstance(history, list) or not history:
        return [f"{path.name}:{index} 多轮题缺 history"]
    problems = []
    for turn in history:
        if turn.get("role") not in VALID_ROLES:
            problems.append(f"{path.name}:{index} history 里有非法 role：{turn.get('role')}")
    if history[-1].get("content") == item.get("q"):
        problems.append(f"{path.name}:{index} history 最后一条就是本题，应删掉")
    return problems


async def main() -> None:
    pool = await asyncpg.create_pool(
        dsn=str(get_app_settings().database_url), min_size=1, max_size=1
    )
    try:
        async with pool.acquire() as conn:
            rows = await conn.fetch("SELECT DISTINCT slug FROM rag_chunks")
            slugs = {row["slug"] for row in rows}
    finally:
        await pool.close()

    print(f"库里有块的文章 {len(slugs)} 篇\n")

    single = load(SINGLE)
    multi = load(MULTI)
    none = load(NONE)

    problems: list[str] = []
    seen: dict[str, str] = {}

    for path, items in ((SINGLE, single), (MULTI, multi), (NONE, none)):
        if not items:
            problems.append(f"{path.name} 是空的，或文件不存在")
            continue
        for index, item in enumerate(items, 1):
            problems += check_basic(path, item, index)
            if path is not NONE:
                problems += check_gold(path, item, index, slugs)
            else:
                if "gold_slugs" in item:
                    problems.append(f"{path.name}:{index} 拒答题不该有 gold_slugs")
            if path is MULTI:
                problems += check_multi(path, item, index)
            q = item.get("q", "")
            if q in seen:
                problems.append(f"题目重复：{q}（{seen[q]} 与 {path.name}:{index}）")
            seen[q] = f"{path.name}:{index}"

    total = len(single) + len(multi) + len(none)
    print(f"单轮 {len(single)} | 多轮 {len(multi)} | 拒答 {len(none)} | 合计 {total}\n")

    if problems:
        print(f"发现 {len(problems)} 个问题：")
        for line in problems:
            print("  " + line)
        print("\n改完再跑一次。有问题的题集跑出来的指标不能用。")
        raise SystemExit(1)
    print("三份文件都合法。")


if __name__ == "__main__":
    asyncio.run(main())
