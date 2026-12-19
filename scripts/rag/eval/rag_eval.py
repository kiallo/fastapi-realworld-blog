"""跑评测集，输出 Recall@k、Recall@30、MRR@10，支持重排前后对比。

按题目的 `type` 字段分层统计：
  - 没有 type 的是第 40 课之前的老题，记为 legacy —— 只有这一组的数和历史可比；
  - term / desc 是本课新增的术语题与描述题，单独看，不和 legacy 混。

用法：
    poetry run python scripts/rag/eval/rag_eval.py
    poetry run python scripts/rag/eval/rag_eval.py --rerank --dump eval_rerank.json
    poetry run python scripts/rag/eval/rag_eval.py --rerank --baseline eval_norerank.json

`--dump` / `--baseline` 的相对路径统一解析到仓库根 `eval_results/`；绝对路径原样使用。
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from app.core.config import get_app_settings  # noqa: E402
from app.services.rag.retriever import Retriever  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]
EVAL_OUT_DIR = ROOT / "eval_results"
QUESTIONS = ROOT / "data" / "eval" / "questions.jsonl"


def resolve_eval_path(raw: str) -> Path:
    """`--dump` / `--baseline`：相对文件名统一落到 `eval_results/`；绝对路径原样用。"""
    path = Path(raw)
    return path if path.is_absolute() else EVAL_OUT_DIR / path


# 固定捞 30 条：三个指标必须从同一份结果算，否则互相矛盾时无法判断谁错了。
PROBE_K = 30


def load_questions() -> list[dict]:
    items = []
    for line in QUESTIONS.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            items.append(json.loads(line))
    return items


def load_dump(path: str) -> dict[str, int]:
    """读上一轮的 dump，返回 {问题: 名次}。0 表示没进前 30。"""
    data = json.loads(resolve_eval_path(path).read_text(encoding="utf-8"))
    return {item["q"]: int(item["rank"]) for item in data}


def summarize(ranks: list[int], top_k: int) -> tuple[float, float, float]:
    """一组名次 → (Recall@top_k, Recall@30, MRR@10)。

    名次 0 表示前 30 名里没有，三个指标都记 0；MRR@10 里排在 10 名外也记 0。
    """
    n = len(ranks)
    recall_k = sum(1 for rank in ranks if 0 < rank <= top_k) / n
    recall_30 = sum(1 for rank in ranks if 0 < rank <= PROBE_K) / n
    mrr = sum((1.0 / rank) if 0 < rank <= 10 else 0.0 for rank in ranks) / n
    return recall_k, recall_30, mrr


async def main(top_k: int, rerank: bool, dump: str, baseline: str) -> None:
    questions = load_questions()
    base = load_dump(baseline) if baseline else {}

    pool = await asyncpg.create_pool(
        dsn=str(get_app_settings().database_url), min_size=1, max_size=2
    )
    try:
        async with pool.acquire() as conn:
            retriever = Retriever(conn)
            rows: list[dict] = []

            for item in questions:
                q, gold = item["q"], set(item["gold_slugs"])
                hits = await retriever.search(q, top_k=PROBE_K, rerank=rerank)
                slugs = [h.slug for h in hits]
                rank = next((i + 1 for i, s in enumerate(slugs) if s in gold), 0)
                rows.append({"q": q, "rank": rank, "slugs": slugs[:10]})

            groups: dict[str, list[int]] = {}
            for item, row in zip(questions, rows):
                groups.setdefault(str(item.get("type", "legacy")), []).append(row["rank"])

            print(f"题数 {len(questions)} | 重排 {'开' if rerank else '关'} | 探针 {PROBE_K} 条\n")
            print(
                f"{'组':<8}{'题数':>6}{'R@' + str(top_k):>8}{'R@' + str(PROBE_K):>9}{'MRR@10':>9}"
            )
            for name in ["ALL"] + list(groups):
                ranks = [row["rank"] for row in rows] if name == "ALL" else groups[name]
                recall_k, recall_30, mrr = summarize(ranks, top_k)
                print(f"{name:<8}{len(ranks):>6}{recall_k:>8.3f}{recall_30:>9.3f}{mrr:>9.3f}")
            print()

            for item, row in zip(questions, rows):
                rank = row["rank"]
                flag = "OK" if 0 < rank <= top_k else ("MID" if rank else "MISS")
                note = ""
                if base:
                    old = base.get(item["q"], 0)
                    note = f"(旧 {old or '-':>2} → {rank or '-':>2})"
                print(f"[{flag:>4}] rank={rank or '-':>2} {note:<14} {item['q']}")

            if dump:
                dump_path = resolve_eval_path(dump)
                dump_path.parent.mkdir(parents=True, exist_ok=True)
                dump_path.write_text(
                    json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                print(f"\n逐题结果已写入 {dump_path}")
    finally:
        await pool.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--topk", type=int, default=5)
    ap.add_argument("--rerank", action="store_true", help="开启交叉编码器重排")
    ap.add_argument("--dump", default="", help="把逐题结果写成 JSON（相对路径落到 eval_results/）")
    ap.add_argument(
        "--baseline", default="", help="与上一份 dump 对比名次（相对路径落到 eval_results/）"
    )
    args = ap.parse_args()
    asyncio.run(main(args.topk, args.rerank, args.dump, args.baseline))
