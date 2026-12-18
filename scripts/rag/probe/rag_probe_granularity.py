"""探针 ③：问题离"那一块"近，还是离"那一块里的某一句"更近？

只测一件事：把命中程度最高的那块**拆成句子**再算一次余弦。
  - 句子分明显更高 → 块太大，语义被稀释（粒度问题）
  - 句子分几乎一样 → 不是粒度问题，是问法和用词的差距（改写/换模型的问题）

用法：
    poetry run python scripts/rag/probe/rag_probe_granularity.py
"""

import asyncio
import json
import re
import statistics
import sys
from pathlib import Path

import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from app.core.config import get_app_settings  # noqa: E402
from app.services.rag.embedding import embed_query, embed_texts  # noqa: E402
from app.services.rag.retriever import Retriever  # noqa: E402

QUESTIONS = Path(__file__).resolve().parents[3] / "data" / "eval" / "questions.jsonl"

# 按中英文句末标点和换行切；太短的碎片（"如下："）丢掉，它们单独没有语义。
SENTENCE_SPLIT = re.compile(r"[。！？!?\n]+")
MIN_SENTENCE_CHARS = 12


def load() -> list[dict]:
    return [
        json.loads(line)
        for line in QUESTIONS.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def split_sentences(text: str) -> list[str]:
    parts = [p.strip() for p in SENTENCE_SPLIT.split(text)]
    return [p for p in parts if len(p) >= MIN_SENTENCE_CHARS]


async def main() -> None:
    items = load()
    pool = await asyncpg.create_pool(
        dsn=str(get_app_settings().database_url), min_size=1, max_size=2
    )
    try:
        async with pool.acquire() as conn:
            retriever = Retriever(conn)
            chunks = await retriever._load()
            id2slug = {c["id"]: c["slug"] for c in chunks}

            rows: list[dict] = []
            for index, item in enumerate(items, 1):
                gold = set(item["gold_slugs"])
                q_vec = embed_query(item["q"])
                pairs = await retriever._vector_recall(item["q"], len(chunks))
                cos_top1 = pairs[0][1]

                best = None
                for cid, cos in pairs:
                    if id2slug.get(cid) in gold:
                        best = (cid, cos)
                        break
                if best is None:
                    rows.append(
                        {
                            "type": item.get("type", "legacy"),
                            "q": item["q"],
                            "cos_chunk": 0.0,
                            "cos_sentence": 0.0,
                            "beat_top1": False,
                        }
                    )
                    continue

                chunk = next(c for c in chunks if c["id"] == best[0])
                sentences = split_sentences(chunk["content"])
                if sentences:
                    mat = embed_texts(sentences)
                    cos_sentence = float((mat @ q_vec).max())
                else:
                    cos_sentence = best[1]
                rows.append(
                    {
                        "type": item.get("type", "legacy"),
                        "q": item["q"],
                        "cos_chunk": best[1],
                        "cos_sentence": cos_sentence,
                        "beat_top1": cos_sentence > cos_top1,
                    }
                )
                print(f"  {index}/{len(items)}")
    finally:
        await pool.close()

    print(f"\n{'组':<8}{'题数':>5}{'cos_块':>9}{'cos_句':>9}{'差':>8}{'句超第一名':>11}")
    for name in ("ALL", "legacy", "term", "desc"):
        group = rows if name == "ALL" else [r for r in rows if r["type"] == name]
        cc = statistics.mean(r["cos_chunk"] for r in group)
        cs = statistics.mean(r["cos_sentence"] for r in group)
        beat = sum(r["beat_top1"] for r in group)
        print(f"{name:<8}{len(group):>5}{cc:>9.3f}{cs:>9.3f}{cs - cc:>8.3f}{beat:>7}/{len(group)}")

    print("\ndesc 里句子分涨得最多的 5 题：")
    desc = sorted(
        (r for r in rows if r["type"] == "desc"),
        key=lambda r: r["cos_sentence"] - r["cos_chunk"],
        reverse=True,
    )[:5]
    for row in desc:
        print(
            f"  块 {row['cos_chunk']:.3f} → 句 {row['cos_sentence']:.3f}"
            f"（+{row['cos_sentence'] - row['cos_chunk']:.3f}）  {row['q']}"
        )


if __name__ == "__main__":
    asyncio.run(main())
