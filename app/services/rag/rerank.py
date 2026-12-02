"""交叉编码器重排 —— 把 RRF 的 Top30 重新打分排序。

与向量检索的分工：
- 双塔（bge-small）把 query 和 doc **分别**编码再比余弦：快，但两者从不"见面"；
- 交叉编码器把 (query, doc) 拼成一个输入：慢，但能看见词与词的对应关系。

代价是线性增长：30 个候选 = 30 次前向。所以它只能重排候选，不能用来召回。
"""

from functools import lru_cache
from math import exp
from typing import Iterable

from fastembed.rerank.cross_encoder import TextCrossEncoder

# 1.04 GB（实测 size_in_GB）。想省一半体积、中文更强，换成：
#   "BAAI/bge-reranker-v2-m3-int8"（0.57 GB，多语言）
#
# ⚠️ 35 课实测过 v2-m3-int8（51 题，块 600 + jina 768）：
#     280 字档 Recall@5 0.902（+1 题）/ MRR 0.624（−0.018）/ 慢 24%
#     600 字档 MRR 0.564，掉得更多——窗口大不等于排得准
# 按"涨 ≥ 2 题才算"的判据不采用。别再重复试这一遍。
DEFAULT_MODEL = "BAAI/bge-reranker-base"

BATCH_SIZE = 32


@lru_cache(maxsize=1)
def get_reranker(model_name: str = DEFAULT_MODEL) -> TextCrossEncoder:
    """模型只加载一次。1 GB 的 ONNX 反复构造会把内存吃穿。"""
    return TextCrossEncoder(model_name=model_name)


def sigmoid(x: float) -> float:
    """把 logits 压进 (0, 1)。

    分两支写是为了数值稳定：x = -800 时 exp(800) 直接 OverflowError。
    本模型的 logits 在 ±11 内，其实不会溢出，但阈值逻辑不该依赖"模型恰好没输出大数"。
    """
    if x >= 0:
        return 1.0 / (1.0 + exp(-x))
    z = exp(x)
    return z / (1.0 + z)


def rerank_scores(
    query: str,
    documents: Iterable[str],
    *,
    model_name: str = DEFAULT_MODEL,
    normalize: bool = True,
) -> list[float]:
    """给每个文档打一个分。空输入直接返回 []，不加载模型。"""
    docs = list(documents)
    if not docs:
        return []
    raw = get_reranker(model_name).rerank(query, docs, batch_size=BATCH_SIZE)
    scores = [float(score) for score in raw]
    return [sigmoid(score) for score in scores] if normalize else scores
