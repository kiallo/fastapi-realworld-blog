"""混合检索：向量 + 关键词，RRF 融合。

千级块直接在内存里算余弦；关键词走 PostgreSQL 的 tsvector。
"""

import asyncio
import time
from dataclasses import dataclass
from functools import partial
from typing import Optional

import numpy as np

from app.core.metrics import RAG_SEARCH_DURATION
from app.services.rag.chunking import to_embed_text, tokenize
from app.services.rag.embedding import embed_query
from app.services.rag.rerank import rerank_scores

RRF_K = 60  # RRF 平滑常数

# ★ 三个数各管一件事，别合并回一个：
#   RECALL_CHUNKS      —— 每路召回多少个「块」（向量/关键词各捞这么多）
#   RERANK_ARTICLES    —— 去重后留多少「篇」进重排
#   CHUNKS_PER_ARTICLE —— 同一篇最多贡献几个块（配额，防一篇刷屏）
#
# 默认值 (30, 30, 1) 精确等价于 35 课收口时的行为：30 个块最多覆盖 30 篇，
# 每篇只留 RRF 最高的那一块，实测平均进重排 6.2 篇。
# 36 课把 RECALL_CHUNKS 拉到 300 + CHUNKS_PER_ARTICLE 拉到 2 试过三档：
#   base  @280：Recall@30 0.961→1.000，MRR 0.642→0.604（扛不住 30 个候选）
#   base  @600：更差，MRR 0.562
#   v2-m3 @280：Recall@5 0.902（+1 题），MRR 0.631——仍低于基线，且慢 22%
# 三档都过不了"涨 ≥2 题且 MRR 不降"，所以默认值保持不变。
# 想再试，先确认重排器吃不吃得下 30 篇（见第 5 部分）。
RECALL_CHUNKS = 30
RERANK_ARTICLES = 30
CHUNKS_PER_ARTICLE = 1

# 两路权重。
#
# ⚠️ keyword = 0.0 不是"关掉这一路"：`scores[cid] = get(cid, 0.0) + 0.0` 仍会
# 给它命中的文章建一个 0 分条目，配额不足 30 篇时会被拿来填充，照样送重排。
# 效果是"只提名、不投票"——候选它照给，排序完全交给交叉编码器。
#
# 37 课实测（51 题，jina 768 + 块 600 + base 重排）：
#   两路 1.0/0.6  → Recall@5 0.882 | Recall@30 0.961 | MRR 0.642
#   只提名 1.0/0.0 → Recall@5 0.882 | Recall@30 0.961 | MRR 0.668  ← 采用
#   真关掉        → Recall@5 0.863 | Recall@30 0.941 | MRR 0.648
# 关键词路的召回是真贡献（关掉掉 1 题），但它的排序意见是净负（MRR 差 0.026）。
WEIGHTS = {"vector": 1.0, "keyword": 0.0}

# 关键词路总开关。
# 关掉时连 SQL 都不发（不是把权重设 0——那样仍会查库、仍会跑 jieba）。
# 默认开，是为了让"加开关"这一步不改变任何指标；要不要关，由第 3 部分的体检决定。
KEYWORD_ENABLED = True

# 喂给交叉编码器的字符上限。
#
# ⚠️ 这里曾写着"窗口只有 512 token，中文 400+ 字会被截掉尾部"——那是推断，没量过。
# 35 课用 scripts/rag/probe/rerank_window_probe.py 量了：512 token 实际能装约 800 汉字，
# 600 字的块整块都塞得进去。所以 280 不是"装不下"，是"喂多少最准"。
#
# 本机 51 题扫过三档（scripts/rag/eval/rag_rerank_sweep.py，jina 768 + 块 600）：
#   280 → MRR 0.642 | 400 → 0.630 | 600 → 0.632
# 放大反而降，因为块变长稀释了分数，不是末尾被截掉。
# 换块大小或换重排模型都要重扫，别直接搬这个数。
RERANK_MAX_CHARS = 280

_CHUNK_CACHE: Optional[list[dict]] = None


def reset_cache() -> None:
    """重建索引后调用（或直接重启服务）。"""
    global _CHUNK_CACHE
    _CHUNK_CACHE = None


def quota_by_slug(
    ordered: list[tuple[int, float]],
    chunks: dict[int, dict],
    articles: int,
    per_article: int,
) -> dict[str, list[int]]:
    """按 slug 配额挑块，返回 {slug: [chunk_id, ...]}，保持 RRF 顺序。

    为什么需要配额：41 篇文章切了 3642 块（平均每篇 89 块），同一篇的块语义相近、
    会一起挤进 RRF 前排。不设配额时，top30 个块可能只覆盖 3 篇（36 课实测）。

    per_article=1 且 articles>=召回条数时，等价于"每篇只留分数最高的那块"，
    也就是 35 课的行为——三个默认值合起来必须精确复现旧行为。
    """
    buckets: dict[str, list[int]] = {}
    for cid, _score in ordered:
        chunk = chunks.get(cid)
        if chunk is None:
            continue
        bucket = buckets.setdefault(chunk["slug"], [])
        if len(bucket) >= per_article:
            continue
        bucket.append(cid)
        if len(buckets) >= articles and all(len(b) >= per_article for b in buckets.values()):
            break
    return {slug: ids[:per_article] for slug, ids in list(buckets.items())[:articles]}


def scoped_ids(
    ordered: list[tuple[int, float]],
    chunks: dict[int, dict],
    top_k: int,
    scope_slug: str,
) -> tuple[list[int], list[tuple[str, int, int]]]:
    """单篇检索取块：按 RRF 顺序，同一 heading 只留分数最高的那块。

    71 块里同一节常被切成 2~3 块，不去重的话 top5 会出现两对相同标题
    （2026-12-11 实测：5 块里 2 对重复），引用角标也会指到同一个锚点。
    """
    picked: list[int] = []
    seen: set[str] = set()
    for cid, _score in ordered:
        chunk = chunks.get(cid)
        if chunk is None or chunk["slug"] != scope_slug:
            continue
        heading = chunk["heading"]
        if heading in seen:
            continue
        seen.add(heading)
        picked.append(cid)
        if len(picked) >= top_k:
            break
    return picked, [(scope_slug, 0, len(picked))]


def rerank_text(chunk: dict) -> str:
    """喂给交叉编码器的文本：剥掉代码块，再限长。

    ⚠️ 不能直接传 content。本机 51 题实测（同一套候选，只换输入文本）：
        原始 content     → MRR 0.636（比不重排的 0.684 还差）
        to_embed_text    → MRR 0.690
        清洗 + 截 280 字 → MRR 0.715、Recall@5 0.863

    原因一条：content 里有代码围栏、表格符号、`>>>`，交叉编码器会当正文读，稀释语义。
    """
    text = to_embed_text(chunk["title"], chunk["heading"], chunk["content"])
    return text[:RERANK_MAX_CHARS]


def build_rerank_docs(chunks: dict[int, dict], ids: list[int]) -> list[str]:
    """按 id 顺序构造喂给重排的文本。

    ⚠️ 这是唯一入口。search() 里不要再写 `[chunks[cid]["content"] for cid in ids]`——
    那样做会让 MRR 从 0.715 掉回 0.636，而且不报错（2026-11-28 真实发生过一次，
    被 417580d 覆盖，两天后才发现）。
    """
    return [rerank_text(chunks[cid]) for cid in ids]


@dataclass
class Hit:
    chunk_id: int
    article_id: int
    slug: str
    title: str
    heading: str
    content: str
    score: float
    source: str  # vector | keyword | both


class Retriever:
    def __init__(self, conn) -> None:
        self._conn = conn

    async def _load(self) -> list[dict]:
        global _CHUNK_CACHE
        if _CHUNK_CACHE is None:
            rows = await self._conn.fetch(
                "SELECT id, article_id, slug, title, heading, content, embedding FROM rag_chunks"
            )
            _CHUNK_CACHE = [
                {**dict(r), "vec": np.asarray(r["embedding"], dtype=np.float32)} for r in rows
            ]
        return _CHUNK_CACHE

    async def _vector_recall(
        self, query: str, n: int, scope_slug: Optional[str] = None
    ) -> list[tuple[int, float]]:
        chunks = await self._load()
        # 单篇检索：先把搜索空间换成"这一篇的块"，再算相似度。
        if scope_slug:
            chunks = [c for c in chunks if c["slug"] == scope_slug]
        if not chunks:
            return []
        q = embed_query(query)
        mat = np.stack([c["vec"] for c in chunks])  # (N, 768)，已归一化
        sims = mat @ q  # 点积即余弦
        top = np.argsort(-sims)[:n]
        return [(chunks[i]["id"], float(sims[i])) for i in top]

    async def _keyword_recall(
        self, query: str, n: int, scope_slug: Optional[str] = None
    ) -> list[tuple[int, float]]:
        tokens = tokenize(query)  # ★ 必须与入库用同一个分词器
        if not tokens:
            return []
        rows = await self._conn.fetch(
            """
            SELECT id, ts_rank_cd(to_tsvector('simple', search_text),
                                  plainto_tsquery('simple', $1), 32) AS rank
            FROM rag_chunks
            WHERE to_tsvector('simple', search_text) @@ plainto_tsquery('simple', $1)
              AND ($3::text IS NULL OR slug = $3)
            ORDER BY rank DESC
            LIMIT $2
            """,
            tokens,
            n,
            scope_slug,
        )
        return [(r["id"], float(r["rank"])) for r in rows]

    async def search(
        self,
        query: str,
        top_k: int = 5,
        dedupe: bool = True,
        rerank: bool = False,
        scope_slug: Optional[str] = None,
    ) -> list[Hit]:
        """混合召回 → RRF → 按篇配额 → （可选）重排 → 每篇取最高分 → top_k。

        dedupe 参数保留是为了兼容旧调用方；配额逻辑本身已经保证了"每篇最多 K 块"，
        所以传 False 也只影响非重排分支的截断方式。

        scope_slug 不是 None 时走单篇模式：换搜索空间、跳过配额、按 heading 去重。
        """
        started = time.perf_counter()
        recall_k = max(RECALL_CHUNKS, top_k)

        vec = await self._vector_recall(query, recall_k, scope_slug=scope_slug)
        kw = (
            await self._keyword_recall(query, recall_k, scope_slug=scope_slug)
            if KEYWORD_ENABLED
            else []
        )

        scores: dict[int, float] = {}
        sources: dict[int, set[str]] = {}
        for name, hits in (("vector", vec), ("keyword", kw)):
            for rank, (cid, _score) in enumerate(hits, start=1):
                scores[cid] = scores.get(cid, 0.0) + WEIGHTS[name] / (RRF_K + rank)
                sources.setdefault(cid, set()).add(name)

        chunks = {c["id"]: c for c in await self._load()}
        ordered = sorted(scores.items(), key=lambda kv: -kv[1])

        # 拍平：同一篇的块必须连续存放，重排后才能按区间取 max
        ids: list[int] = []
        spans: list[tuple[str, int, int]] = []
        if scope_slug:
            # 单篇检索跳过配额：候选全来自同一篇，配额只会留 1 块，
            # 重排拿到 1 条就等于没重排。
            ids, spans = scoped_ids(ordered, chunks, top_k, scope_slug)
        else:
            buckets = quota_by_slug(ordered, chunks, RERANK_ARTICLES, CHUNKS_PER_ARTICLE)
            for slug, cids in buckets.items():
                spans.append((slug, len(ids), len(ids) + len(cids)))
                ids.extend(cids)

        RAG_SEARCH_DURATION.labels(stage="retrieve").observe(time.perf_counter() - started)

        if rerank and len(ids) > 1:
            rerank_started = time.perf_counter()
            docs = build_rerank_docs(chunks, ids)
            flat: list[float] = await asyncio.to_thread(partial(rerank_scores, query, docs))
            RAG_SEARCH_DURATION.labels(stage="rerank").observe(time.perf_counter() - rerank_started)
            if scope_slug:
                # 单篇里所有块同属一篇，"每篇取最高"只会剩 1 条，直接按分数排
                ranked = sorted(zip(ids, flat), key=lambda kv: -kv[1])[:top_k]
            else:
                # ★ 每篇的代表块 = 该篇里重排分最高的那一块（不是 RRF 头名那块）
                best: list[tuple[int, float]] = []
                for _slug, lo, hi in spans:
                    local = flat[lo:hi]
                    offset = max(range(len(local)), key=lambda i: local[i])
                    best.append((ids[lo + offset], local[offset]))
                ranked = sorted(best, key=lambda kv: -kv[1])[:top_k]
        elif scope_slug:
            ranked = [(cid, scores[cid]) for cid in ids]
        else:
            # 不重排时按 RRF 顺序取每篇的第一块
            ranked = [(cids[0], scores[cids[0]]) for cids in list(buckets.values())[:top_k]]

        out: list[Hit] = []
        for cid, s in ranked:
            c = chunks.get(cid)
            if not c:
                continue
            src = sources.get(cid, set())
            out.append(
                Hit(
                    chunk_id=cid,
                    article_id=c["article_id"],
                    slug=c["slug"],
                    title=c["title"],
                    heading=c["heading"],
                    content=c["content"],
                    score=s,
                    source="both" if len(src) == 2 else next(iter(src), "vector"),
                )
            )
        return out
