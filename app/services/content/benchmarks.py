"""评测指标口径与分层汇总（项目演进 03）。

和 scripts/rag/eval/rag_eval.py 的 summarize() 是同一套公式：
- rank=0 表示前 30 名里没有，三项指标都记 0（不能跳过样本、不能当成第 30 名）
- Recall@5：rank 在 1..5；Recall@30：rank 在 1..30；MRR@10：rank<=10 记 1/rank
"""

from __future__ import annotations

from dataclasses import dataclass

TOP_K = 5
PROBE_K = 30
MRR_K = 10
GROUP_ORDER = ("legacy", "term", "desc")


@dataclass(frozen=True)
class GroupMetrics:
    """一个题型分组的指标与题数。"""

    group: str
    count: int
    recall_at_5: float
    recall_at_30: float
    mrr_at_10: float


def summarize_ranks(ranks: list[int]) -> tuple[float, float, float]:
    """一组名次 → (Recall@5, Recall@30, MRR@10)；空列表返回 (0.0, 0.0, 0.0)。"""
    n = len(ranks)
    if n == 0:
        return 0.0, 0.0, 0.0
    recall_5 = sum(1 for rank in ranks if 0 < rank <= TOP_K) / n
    recall_30 = sum(1 for rank in ranks if 0 < rank <= PROBE_K) / n
    mrr_10 = sum((1.0 / rank) if 0 < rank <= MRR_K else 0.0 for rank in ranks) / n
    return recall_5, recall_30, mrr_10


def group_metrics(items: list[tuple[str, int]]) -> list[GroupMetrics]:
    """[(q_type, rank)] → 按题型分层：legacy / term / desc 在前，其余按字母序。"""
    buckets: dict[str, list[int]] = {}
    for q_type, rank in items:
        buckets.setdefault(q_type, []).append(rank)
    keys = [k for k in GROUP_ORDER if k in buckets] + sorted(
        k for k in buckets if k not in GROUP_ORDER
    )
    result: list[GroupMetrics] = []
    for key in keys:
        recall_5, recall_30, mrr_10 = summarize_ranks(buckets[key])
        result.append(
            GroupMetrics(
                group=key,
                count=len(buckets[key]),
                recall_at_5=recall_5,
                recall_at_30=recall_30,
                mrr_at_10=mrr_10,
            )
        )
    return result
