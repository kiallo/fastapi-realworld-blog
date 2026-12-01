"""向量化封装 —— 全局只加载一次模型。

fastembed 的 embed() 是同步阻塞的，在 async 代码里必须丢到线程池，
否则一次上千块的批量会卡住整个事件循环。
"""

from functools import lru_cache
from typing import Iterable

import numpy as np
from fastembed import TextEmbedding

# 768 维，0.64 GB，8192 token 上下文，中英混合。
# 换它的理由：512 token 的窗口逼得单块只能设 400 字，而 512 维的表达能力也不够——
# 33 课那 4 道 MISS 在 top50 里都找不到。
MODEL_NAME = "jinaai/jina-embeddings-v2-base-zh"
BATCH_SIZE = 64


@lru_cache(maxsize=1)
def get_embedder() -> TextEmbedding:
    """模型只加载一次；lru_cache 保证进程内单例。"""
    return TextEmbedding(model_name=MODEL_NAME)


def embed_texts(texts: Iterable[str]) -> np.ndarray:
    """把文本列表变成 (n, 768) 的 float32 矩阵。

    normalize 之后，余弦相似度就等价于点积，检索时省一次除法。
    """
    vectors = list(get_embedder().embed(list(texts), batch_size=BATCH_SIZE))
    matrix = np.asarray(vectors, dtype=np.float32)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return matrix / norms


# jina-embeddings-v2 不需要查询指令前缀（只有按 bge 那套训练时才需要）。
# 带着 bge 的前缀去查 jina 的向量，查询会偏离文档，指标反而下降。
QUERY_PREFIX = ""


def embed_query(text: str) -> np.ndarray:
    """单条查询向量，形状 (768,)。

    bge 系列是"非对称检索"模型：查询要带指令前缀，文档不带。
    两边都不加前缀时，短查询的排序会明显变差（实测"缓存穿透"会命中无关文章）。
    """
    vector: np.ndarray = embed_texts([QUERY_PREFIX + text])[0]
    return vector
