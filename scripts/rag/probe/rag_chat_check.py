"""对比：同一句追问，三种 query 谁检索得更准。

三列：
  原文   "那它过期了怎么办？"                    → 指望向量自己悟出"它"是缓存
  拼接   上一轮用户问题 + 原文（0 次模型调用）     → 上下文有了，但语义被稀释
  改写   模型消解代词后的一句话（1 次模型调用）    → 本课采用的方案

开头会先把库里所有文章 slug 打出来——你得先知道"正确答案是哪篇"，
才谈得上判断哪一列检索对了。

用法：
    poetry run python scripts/rag/probe/rag_chat_check.py

⚠️ 需要库里有索引（3642 块）；没跑过 rag_index.py 会全是空结果。
⚠️ 需要 LLM_API_KEY；没配就只打前两列。
"""

import asyncio
import sys
from pathlib import Path

import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from app.core.config import get_app_settings  # noqa: E402
from app.services.rag.answer import build_answer_service  # noqa: E402
from app.services.rag.retriever import Retriever  # noqa: E402

HISTORY = [
    {"role": "user", "content": "项目的缓存是怎么做的？"},
    {
        "role": "assistant",
        "content": "两级：本地进程内 LRU 挡热点，Redis 挡跨进程。列表接口 QPS 186→243。",
    },
]
QUESTION = "那它过期了怎么办？"
TOPK = 5


async def show_corpus(conn) -> None:
    """把有块的文章 slug 全打出来。41 篇，一眼扫完。"""
    rows = await conn.fetch("SELECT DISTINCT slug FROM rag_chunks ORDER BY slug")
    print(f"库里有块的 {len(rows)} 篇：")
    for row in rows:
        print("  " + row["slug"])


async def show(conn, label: str, query: str) -> None:
    hits = await Retriever(conn).search(query, top_k=TOPK, rerank=True)
    print(f"\n=== {label} ===\nquery = {query}")
    if not hits:
        print("  （空结果：库里有索引吗？）")
        return
    for index, hit in enumerate(hits, start=1):
        print(f"  {index}. {hit.slug:<40}{hit.score:>7.3f}")


async def main() -> None:
    settings = get_app_settings()
    service = build_answer_service(settings)

    rewritten = QUESTION
    if service is None:
        print("LLM_API_KEY 没配：只看原文 / 拼接两列\n")
    else:
        rewritten = await service.rewrite(QUESTION, HISTORY)

    joined = f"{HISTORY[0]['content']} {QUESTION}"
    queries = [("原文", QUESTION), ("拼接", joined), ("改写", rewritten)]

    pool = await asyncpg.create_pool(dsn=str(settings.database_url), min_size=1, max_size=2)
    try:
        async with pool.acquire() as conn:
            await show_corpus(conn)
            for label, query in queries:
                await show(conn, label, query)
    finally:
        await pool.close()
        if service is not None:
            await service.aclose()


if __name__ == "__main__":
    asyncio.run(main())
