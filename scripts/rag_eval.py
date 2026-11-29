"""跑评测集，输出 Recall@k、Recall@30、MRR@10，支持重排前后对比。

用法：
    poetry run python scripts/rag_eval.py
    poetry run python scripts/rag_eval.py --rerank --dump eval_rerank.json
    poetry run python scripts/rag_eval.py --rerank --baseline eval_norerank.json
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_app_settings  # noqa: E402
from app.services.rag.retriever import Retriever  # noqa: E402

QUESTIONS = Path(__file__).resolve().parents[1] / "data" / "eval" / "questions.jsonl"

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
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return {item["q"]: int(item["rank"]) for item in data}


async def main(top_k: int, rerank: bool, dump: str, baseline: str) -> None:
    questions = load_questions()
    base = load_dump(baseline) if baseline else {}

    pool = await asyncpg.create_pool(
        dsn=str(get_app_settings().database_url), min_size=1, max_size=2
    )
    try:
        async with pool.acquire() as conn:
            retriever = Retriever(conn)
            hit_at_k = 0
            hit_at_30 = 0
            rr_sum = 0.0
            rows: list[dict] = []

            for item in questions:
                q, gold = item["q"], set(item["gold_slugs"])
                hits = await retriever.search(q, top_k=PROBE_K, rerank=rerank)
                slugs = [h.slug for h in hits]

                rank = next((i + 1 for i, s in enumerate(slugs) if s in gold), 0)
                hit_at_k += int(0 < rank <= top_k)
                hit_at_30 += int(0 < rank <= PROBE_K)
                # MRR@10：排在 10 名之外一律记 0，不是记 1/rank
                rr_sum += (1.0 / rank) if 0 < rank <= 10 else 0.0
                rows.append({"q": q, "rank": rank, "slugs": slugs[:10]})

            n = len(questions)
            print(
                f"题数 {n} | 重排 {'开' if rerank else '关'} | "
                f"Recall@{top_k} = {hit_at_k / n:.3f} | "
                f"Recall@{PROBE_K} = {hit_at_30 / n:.3f} | "
                f"MRR@10 = {rr_sum / n:.3f}\n"
            )

            for item, row in zip(questions, rows):
                rank = row["rank"]
                flag = "OK" if 0 < rank <= top_k else ("MID" if rank else "MISS")
                note = ""
                if base:
                    old = base.get(item["q"], 0)
                    note = f"(旧 {old or '-':>2} → {rank or '-':>2})"
                print(f"[{flag:>4}] rank={rank or '-':>2} {note:<14} {item['q']}")

            if dump:
                Path(dump).write_text(
                    json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                print(f"\n逐题结果已写入 {dump}")
    finally:
        await pool.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--topk", type=int, default=5)
    ap.add_argument("--rerank", action="store_true", help="开启交叉编码器重排")
    ap.add_argument("--dump", default="", help="把逐题结果写成 JSON")
    ap.add_argument("--baseline", default="", help="与上一份 dump 对比名次")
    args = ap.parse_args()
    asyncio.run(main(args.topk, args.rerank, args.dump, args.baseline))
