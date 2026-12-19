"""四组对比：全库 / 单篇 × 重排 开 / 关，只看 81 道「gold 只有一篇」的题。

用法：
    poetry run python scripts/rag/eval/rag_eval_matrix.py
    poetry run python scripts/rag/eval/rag_eval_matrix.py --dump eval_matrix.json

`--dump` 的相对路径统一解析到仓库根 `eval_results/`；绝对路径原样使用。

★ 为什么是 81 题：单篇范围需要一个 scope，只能取这道题 gold 的那一篇。
  85 题里有 4 题 gold 有两篇——给谁都不对（给两篇就成两次检索），所以排除并在表头写明。
★ 为什么打两张表：
  表 1 是文章级金标（命中任意一块来自 gold 篇的块即算命中）。一旦 scope 就是 gold 那一篇，
  表 1 的单篇两列**恒为 1.000**（尺子被范围定义吃掉了），只剩全库两列能看。
  表 2 换成块级锚点（锚点 = 全库×重排 top1 且它在 gold 篇内），才分得清单篇两列。
★ 四组之间只有两个开关不同（scope_slug / rerank）；探针 30 条、题库、题序全相同，
  任何一组多一条少一条，四行就不可比。
★ 判据（要不要关掉重排）在文件顶部写死，跑完不改——否则就是「看着结果定标准」。
"""

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

import asyncpg

SCRIPTS = Path(__file__).resolve().parent
ROOT = Path(__file__).resolve().parents[3]
# scripts/ 不是包；把两个目录都压进 path，从任何 cwd 跑都能 import 到 rag_eval
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(ROOT))

# isort 把 rag_eval 当第三方（scripts/ 不是包），所以排在 app 前面；不影响运行
from rag_eval import (  # noqa: E402
    PROBE_K,
    load_questions,
    resolve_eval_path,
    summarize,
)

from app.core.config import get_app_settings  # noqa: E402
from app.services.rag.retriever import Retriever  # noqa: E402

TOP_K = 5

# ---- 判据：动手前写死，跑完不改 ----
MAX_NET_LOSS = 1  # 单篇×不重排 相对 单篇×重排，净掉题数 ≤ 1
MIN_TIME_SAVING = 0.30  # 且平均耗时至少低 30%

# 名字、是否带 scope、是否开重排
GROUPS = [
    ("A 全库×重排", False, True),
    ("B 全库×不重排", False, False),
    ("C 单篇×重排", True, True),
    ("D 单篇×不重排", True, False),
]


def judge(
    rerank_ranks: list[int],
    plain_ranks: list[int],
    rerank_ms: float,
    plain_ms: float,
    top_k: int = TOP_K,
) -> dict:
    """单篇×不重排（plain）能不能取代 单篇×重排（rerank）。

    ★ 为什么看"净掉"而不是"少命中几个"：D 可能丢掉 C 命中的 2 题、
      同时捡回 C 漏掉的 1 题——净掉是 1 题而不是 2 题。
    """

    def hit(rank: int) -> bool:
        return 0 < rank <= top_k

    lost = sum(1 for a, b in zip(rerank_ranks, plain_ranks) if hit(a) and not hit(b))
    gained = sum(1 for a, b in zip(rerank_ranks, plain_ranks) if hit(b) and not hit(a))
    saving = 1 - plain_ms / rerank_ms if rerank_ms > 0 else 0.0
    net_loss = lost - gained
    return {
        "lost": lost,
        "gained": gained,
        "net_loss": net_loss,
        "saving": saving,
        "drop": net_loss <= MAX_NET_LOSS and saving >= MIN_TIME_SAVING,
    }


def avg(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def split_by_type(questions: list[dict], ranks: list[int]) -> dict[str, list[int]]:
    """按题型切开。没有 type 的老题记 legacy（和 rag_eval.py 同一口径）。"""
    out: dict[str, list[int]] = {}
    for item, rank in zip(questions, ranks):
        out.setdefault(item.get("type", "legacy"), []).append(rank)
    return out


def print_table(
    title: str,
    questions: list[dict],
    ranks: dict[str, list[int]],
    ms: dict[str, list[float]],
) -> None:
    print(f"{title}\n")
    print(f"{'组':<14}{'R@5':>7}{'R@30':>8}{'MRR@10':>9}{'平均耗时':>11}")
    for name, *_ in GROUPS:
        r5, r30, mrr = summarize(ranks[name], TOP_K)
        print(f"{name:<14}{r5:>7.3f}{r30:>8.3f}{mrr:>9.3f}{avg(ms[name]):>9.0f} ms")

    types = list(dict.fromkeys(item.get("type", "legacy") for item in questions))
    header = "".join(
        f"{t + '(' + str(sum(1 for x in questions if x.get('type', 'legacy') == t)) + ')':>14}"
        for t in types
    )
    print(f"\n按题型的 R@5：\n{'组':<14}{header}")
    for name, *_ in GROUPS:
        by_type = split_by_type(questions, ranks[name])
        cells = "".join(f"{summarize(by_type.get(t, []), TOP_K)[0]:>14.3f}" for t in types)
        print(f"{name:<14}{cells}")
    print()


async def main(dump: str) -> None:
    all_questions = load_questions()
    questions = [q for q in all_questions if len(q["gold_slugs"]) == 1]
    print(
        f"题数 {len(questions)}（{len(all_questions)} 题里 gold 只有一篇的）"
        f" | 探针 {PROBE_K} 条 | 排除 {len(all_questions) - len(questions)} 题（gold 有两篇）\n"
    )

    slug_ranks: dict[str, list[int]] = {name: [] for name, *_ in GROUPS}
    anchor_ranks: dict[str, list[int]] = {name: [] for name, *_ in GROUPS}
    ms: dict[str, list[float]] = {name: [] for name, *_ in GROUPS}
    anchor_items: list[dict] = []

    pool = await asyncpg.create_pool(
        dsn=str(get_app_settings().database_url), min_size=1, max_size=2
    )
    try:
        async with pool.acquire() as conn:
            retriever = Retriever(conn)
            for item in questions:
                q, gold = item["q"], set(item["gold_slugs"])
                scope = item["gold_slugs"][0]
                group_hits = {}
                for name, scoped, rerank in GROUPS:
                    started = time.perf_counter()
                    hits = await retriever.search(
                        q, PROBE_K, rerank=rerank, scope_slug=scope if scoped else None
                    )
                    ms[name].append((time.perf_counter() - started) * 1000)
                    group_hits[name] = hits
                    slugs = [h.slug for h in hits]
                    slug_ranks[name].append(
                        next((i + 1 for i, s in enumerate(slugs) if s in gold), 0)
                    )

                # 块级锚点：全库×重排的 top1，且它必须来自 gold 篇
                top = group_hits["A 全库×重排"][0] if group_hits["A 全库×重排"] else None
                if top is not None and top.slug in gold:
                    anchor_items.append(item)
                    for name, *_ in GROUPS:
                        ids = [h.chunk_id for h in group_hits[name]]
                        anchor_ranks[name].append(
                            ids.index(top.chunk_id) + 1 if top.chunk_id in ids else 0
                        )
    finally:
        await pool.close()

    print_table("【表 1】文章级金标（slug ∈ gold）", questions, slug_ranks, ms)
    print("⚠️ 表 1 的单篇两列恒为 1.000：scope 就是 gold 那一篇，slug 命中恒真——不能拿来下结论。\n")

    print_table(
        f"【表 2】块级锚点（锚点 = 全库×重排 top1 且来自 gold 篇；样本 {len(anchor_items)} 题）",
        anchor_items,
        anchor_ranks,
        ms,
    )
    print("⚠️ 表 2 的 A 列是定义本身（锚点就是 A 的 top1），必然 1.000——只比 B / C / D 三列。\n")

    c, d = "C 单篇×重排", "D 单篇×不重排"
    verdict = judge(anchor_ranks[c], anchor_ranks[d], avg(ms[c]), avg(ms[d]))
    print(
        f"判据（写死）：单篇×不重排 净掉 ≤{MAX_NET_LOSS} 题 且 平均耗时低 ≥{MIN_TIME_SAVING:.0%}"
        " → 关掉单篇重排"
    )
    print(
        f"C→D：丢 {verdict['lost']} 题、捡回 {verdict['gained']} 题、净掉 {verdict['net_loss']}；"
        f"耗时 {avg(ms[c]):.0f} → {avg(ms[d]):.0f} ms（低 {verdict['saving']:.0%}）"
    )
    print(f"结论：{'关掉单篇重排' if verdict['drop'] else '保留单篇重排'}")

    if dump:
        dump_path = resolve_eval_path(dump)
        dump_path.parent.mkdir(parents=True, exist_ok=True)
        dump_path.write_text(
            json.dumps(
                {
                    "questions": len(questions),
                    "excluded": len(all_questions) - len(questions),
                    "anchor_sample": len(anchor_items),
                    "verdict": verdict,
                    "slug_rows": [
                        {
                            "q": item["q"],
                            "type": item.get("type", "legacy"),
                            "ranks": {name: slug_ranks[name][i] for name, *_ in GROUPS},
                        }
                        for i, item in enumerate(questions)
                    ],
                    "anchor_rows": [
                        {
                            "q": item["q"],
                            "type": item.get("type", "legacy"),
                            "ranks": {name: anchor_ranks[name][j] for name, *_ in GROUPS},
                        }
                        for j, item in enumerate(anchor_items)
                    ],
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"\n逐题结果已写入 {dump_path}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--dump", default="", help="把 81 题四组名次写成 JSON（相对路径落到 eval_results/）"
    )
    args = ap.parse_args()
    asyncio.run(main(args.dump))
