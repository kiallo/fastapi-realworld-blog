"""打印"这一篇讲没讲"的分数分布，以及第二跳会指到哪一课。

用法：
    poetry run python scripts/rag/probe/rag_escape_probe.py
    poetry run python scripts/rag/probe/rag_escape_probe.py --slug 31-ragjian-suo-ceng --topk 5

★ 为什么要有这个探针：阈值（0.10 / 0.25）不是拍出来的，是从这张表里挑空档挑出来的。
  换一张索引、换一个重排模型，这张表就得重打一遍。
"""

import argparse
import asyncio
import sys
from pathlib import Path

import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from app.core.config import get_app_settings  # noqa: E402
from app.services.rag.escape import find_elsewhere, needs_escape  # noqa: E402
from app.services.rag.retriever import Retriever  # noqa: E402

# 八种样本：自己的 / 擦边 / 别课 ×2 / 没索引 / 全库没有 / 同义漂移
# ★ 顺序就是第 0 部分那张表的顺序，改动 ③ 之后要能一样地打出来
SAMPLES = [
    ("RRF 融合解决什么问题", "这篇自己的"),
    ("P95 和平均值哪个更能说明问题", "27 课，这篇提过一句"),
    ("MySQL 索引什么时候失效", "24 课的"),
    ("幂等键和分布式锁有什么区别", "29 课的"),
    ("Grafana 面板怎么配", "27 课的，这篇没有"),
    ("重排喂多少字", "35 课，没索引"),
    ("怎么给 Kubernetes 配置 HPA", "库里没有"),
    ("Celery 的任务怎么重试", "29 课，同义漂移"),
]


async def main(slug: str, top_k: int) -> None:
    settings = get_app_settings()
    scope_min = settings.rag_escape_scope_min_score
    global_min = settings.rag_escape_global_min_score

    pool = await asyncpg.create_pool(dsn=str(settings.database_url), min_size=1, max_size=2)
    try:
        async with pool.acquire() as conn:
            indexed = await conn.fetchval("SELECT count(*) FROM rag_chunks WHERE slug = $1", slug)
            print(f"当前篇 {slug}：{indexed} 块")
            print(f"阈值：单篇 < {scope_min} 判「没讲」，第二跳 < {global_min} 判「全库也没有」\n")
            print(f"{'问题':<28}{'单篇top1':>9}{'判定':>7}   第二跳")
            print("-" * 78)

            retriever = Retriever(conn)
            for question, note in SAMPLES:
                hits = await retriever.search(question, top_k, rerank=True, scope_slug=slug)
                first = hits[0].score if hits else 0.0
                judged = "没讲" if needs_escape(hits, scope_min) else "能答"
                second = "—"
                if judged == "没讲":
                    found = await find_elsewhere(
                        conn, question, current_slug=slug, min_score=global_min
                    )
                    if found:
                        second = f"第 {found['lesson_no']} 课 {found['score']:.3f} {found['heading'][:18]}"
                    else:
                        second = "全库也没有"
                print(f"{question:<28}{first:>9.3f}{judged:>7}   {second}   （{note}）")
    finally:
        await pool.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--slug", default="31-ragjian-suo-ceng")
    ap.add_argument("--topk", type=int, default=5)
    args = ap.parse_args()
    asyncio.run(main(args.slug, args.topk))
