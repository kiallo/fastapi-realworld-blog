"""拒答评测：15 道"库里确实没有"的题 + 85 道"库里有的"题，各看一边。

A 段（花钱）：拒答题走完整问答，看 refused 是否为 True。15 题约 ¥0.08。
B 段（不花钱）：单轮题只跑 `_precheck` 的两条规则，看会不会被误拒。

为什么 B 段不调模型：`_precheck` 是"没命中 / 最高分低于阈值"这两层，
**发生在调模型之前**。85 题全调一遍要 ¥0.4，而这一步要验的恰好就是不花钱的那两层。

用法：
    poetry run python scripts/rag/eval/rag_refusal_eval.py
"""

import asyncio
import json
import sys
from pathlib import Path

import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from app.core.config import get_app_settings  # noqa: E402
from app.services.rag.answer import build_answer_service  # noqa: E402
from app.services.rag.retriever import Retriever  # noqa: E402

EVAL_DIR = Path(__file__).resolve().parents[3] / "data" / "eval"
NONE = EVAL_DIR / "questions_none.jsonl"
SINGLE = EVAL_DIR / "questions.jsonl"
TOPK = 5


def load(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


async def main() -> None:
    settings = get_app_settings()
    service = build_answer_service(settings)
    if service is None:
        print("LLM_API_KEY 没配：A 段跑不了，先配 .env")
        return

    none_items = load(NONE)
    single_items = load(SINGLE)
    if not none_items:
        print(f"{NONE.name} 是空的，先按 改动③ 写题")
        return

    min_score = settings.rag_rerank_min_score if settings.rag_rerank_enabled else 0.0
    print(f"重排 {'开' if settings.rag_rerank_enabled else '关'} | 阈值 min_score={min_score}\n")

    pool = await asyncpg.create_pool(dsn=str(settings.database_url), min_size=1, max_size=2)
    try:
        async with pool.acquire() as conn:
            retriever = Retriever(conn)

            print("A 段：库里没有的题，应该全部拒答")
            correct = 0
            for item in none_items:
                hits = await retriever.search(item["q"], top_k=TOPK, rerank=True)
                result = await service.answer(item["q"], hits, min_score=min_score)
                if result.refused:
                    correct += 1
                flag = "OK " if result.refused else "漏 "
                print(f"  [{flag}] {item['q']}  reason={result.reason or '-'}")

            print("\nB 段：库里有的题，不该被两层预检拒掉（不调模型）")
            false_refuse = 0
            for item in single_items:
                hits = await retriever.search(item["q"], top_k=TOPK, rerank=True)
                refused = service._precheck(hits, min_score)
                if refused is not None:
                    false_refuse += 1
                    print(f"  [误拒] {item['q']}  reason={refused.reason}")
    finally:
        await pool.close()
        await service.aclose()

    n_none = len(none_items)
    n_single = len(single_items)
    print(f"\nA 段：正确拒答 {correct}/{n_none} = {correct / n_none:.3f}")
    if n_single:
        print(f"B 段：误拒 {false_refuse}/{n_single} = {false_refuse / n_single:.3f}")
    else:
        print("B 段：单轮题集是空的，跳过")
    if min_score == 0.0:
        print(
            "\n注：min_score=0.0，第 2 层（低分拒答）实际不会触发，"
            "所以误拒只可能来自 no_hit。这是 34 课实测两组分数重叠后的决定，不是漏配。"
        )


if __name__ == "__main__":
    asyncio.run(main())
