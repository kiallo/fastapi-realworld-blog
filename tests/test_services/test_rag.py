from app.services.rag.chunking import MAX_CHARS, _split_long, chunk_article, split_markdown
from app.services.rag.embedding import MODEL_NAME, QUERY_PREFIX
from app.services.rag.rerank import DEFAULT_MODEL
from app.services.rag.retriever import (
    RERANK_MAX_CHARS,
    RRF_K,
    build_rerank_docs,
    quota_by_slug,
    rerank_text,
)


def test_split_by_heading():
    parts = split_markdown("导语内容\n\n## 第一节\n正文 A\n\n## 第二节\n正文 B")
    assert len(parts) == 3
    assert parts[0][0] == ""
    assert parts[1][0] == "第一节"


def test_no_heading_returns_single_chunk():
    parts = split_markdown("没有标题的一段话" * 5)
    assert len(parts) == 1 and parts[0][0] == ""


def test_short_piece_dropped():
    chunks = chunk_article(
        article_id=1,
        slug="s",
        title="t",
        author="a",
        body="## 空节\n太短",
    )
    assert chunks == []


def test_rrf_prefers_both_lists():
    """同一块在两路都出现，分数必须高于只出现一次。"""

    def score(rank: int) -> float:
        return 1.0 / (RRF_K + rank)

    assert score(1) + score(1) > score(1) + score(30)
    assert score(1) > score(2)


def test_rerank_docs_strip_code_and_cap_length():
    """喂给重排的文本必须剥掉代码块，且不超过上限。

    这条用例守的是 954cd5e 那个修复：一旦有人把 build_rerank_docs 改回
    直接取 content，第一条断言就会红。
    """
    chunk = {
        "title": "t",
        "heading": "h",
        "content": "```python\nprint('x')\n```\n" + "正" * 800,
    }
    docs = build_rerank_docs({1: chunk}, [1])

    assert len(docs) == 1
    assert "```" not in docs[0], "代码围栏没被剥掉，重排会退化成 0.636"
    assert len(docs[0]) <= RERANK_MAX_CHARS
    assert docs[0].startswith("t h"), "标题和小节名要拼在最前面"


def test_rerank_docs_follow_id_order():
    """顺序必须和 ids 一致，否则分数会张冠李戴。"""
    chunks = {
        1: {"title": "一", "heading": "", "content": "第一块"},
        2: {"title": "二", "heading": "", "content": "第二块"},
    }
    docs = build_rerank_docs(chunks, [2, 1])
    assert docs[0].startswith("二")
    assert docs[1].startswith("一")


def test_search_calls_build_rerank_docs():
    """守卫：search() 必须通过 build_rerank_docs 构造 docs。

    前两条只能证明"函数是对的"，证明不了"search 真的调了它"。
    2026-11-29 实际踩过：把 search 里那行改回 `[chunks[cid]["content"] ...]`，
    前两条依然全绿，等于没测。
    """
    import inspect

    from app.services.rag import retriever

    src = inspect.getsource(retriever.Retriever.search)
    assert (
        "build_rerank_docs(chunks, ids)" in src
    ), "search() 没走 build_rerank_docs，重排输入可能又变回原始 content 了"
    assert (
        'chunks[cid]["content"]' not in src
    ), "search() 里又直接取原始 content 了，MRR 会掉回 0.636"


def test_split_long_never_drops_content():
    """长内容切成几片都行，但拼回去必须等于原文。

    这条守的是 2026-11-30 修的 bug：老版本 `para[:MAX_CHARS]` 只取前 400 字，
    后面全部丢掉，本机 678 块（15%）的结尾是被截断的。
    """
    text = "正" * (MAX_CHARS * 2 + 37)
    pieces = _split_long(text)

    assert len(pieces) > 1, "超过两倍上限还不切，说明 return [content] 提前返回了"
    assert "".join(pieces) == text, "内容被丢了"
    assert all(len(p) <= MAX_CHARS for p in pieces), "有片段超上限"


def test_split_long_prefers_sentence_boundary():
    """有标点时按句子切，不要切在句子中间。"""
    text = "这是一个完整的句子。" * 80  # 每条 10 字，共 800 字
    pieces = _split_long(text)

    assert "".join(pieces) == text
    assert all(p.endswith("。") for p in pieces), "有片段没在句号处收尾"


# 各向量模型的维度契约。换模型时这张表要先改。
MODEL_DIMS = {
    "BAAI/bge-small-zh-v1.5": 512,
    "jinaai/jina-embeddings-v2-base-zh": 768,
}


def test_embedding_model_contract():
    """模型必须在维度表里；jina 版不需要查询前缀。

    ⚠️ 故意不调用 embed_query：那会加载 0.64 GB 模型，CI 里等于每次重新下载。
    真实维度用 `psql` 查 `array_length(embedding,1)` 验，见教案 1.3。
    """
    assert MODEL_NAME in MODEL_DIMS, f"{MODEL_NAME} 不在维度表里，先补上再改索引"
    assert MODEL_DIMS[MODEL_NAME] == 768
    assert QUERY_PREFIX == "", "jina-v2 不需要查询前缀，带着会拉低相似度"


def test_rerank_text_truncates_and_strips_fences():
    """重排输入：标题在最前、代码围栏剥掉、长度不超上限。

    这条守的是 33 课那三个数（原始 content 0.636 / to_embed_text 0.690 /
    清洗截断 0.715）背后的动作。谁把 to_embed_text 换回 content，
    MRR 会掉回 0.636 而且不报错。
    """
    chunk = {
        "title": "缓存",
        "heading": "穿透",
        "content": "```python\nprint(1)\n```\n" + "正文说明" * 200,
    }
    text = rerank_text(chunk)

    assert text.startswith("缓存 穿透"), "标题和小节名必须排最前，它是唯一的位置信号"
    assert "```" not in text, "代码围栏没剥掉，交叉编码器会把符号当正文读"
    assert len(text) <= RERANK_MAX_CHARS, f"超了上限：{len(text)} > {RERANK_MAX_CHARS}"


# 重排模型 → 实测可见字数（scripts/rag/probe/rerank_window_probe.py 量的，字符口径）。
# 换模型或换填充文本都要重测再填：上限设到模型看不见的地方 = 静默截断 = 白喂。
RERANK_CHAR_CAPACITY = {
    "BAAI/bge-reranker-base": 780,
}


def test_rerank_limit_within_model_capacity():
    """喂给重排的字数，不能超过模型实际能看的字数。"""
    assert DEFAULT_MODEL in RERANK_CHAR_CAPACITY, f"{DEFAULT_MODEL} 没登记可见字数，先跑探针"
    cap = RERANK_CHAR_CAPACITY[DEFAULT_MODEL]
    assert RERANK_MAX_CHARS <= cap, f"上限 {RERANK_MAX_CHARS} 超过模型可见的 {cap} 字，等于白喂"


def _fake_chunks(per_slug: dict[str, int]) -> dict[int, dict]:
    """造一份 {chunk_id: {"slug": ...}}，块 id 按顺序递增。"""
    chunks: dict[int, dict] = {}
    cid = 0
    for slug, n in per_slug.items():
        for _ in range(n):
            chunks[cid] = {"slug": slug}
            cid += 1
    return chunks


def test_quota_by_slug_respects_both_limits():
    """篇数上限和每篇块数上限，一个都不能破。"""
    chunks = _fake_chunks({"a": 5, "b": 5, "c": 5})
    ordered = [(cid, 0.0) for cid in chunks]

    got = quota_by_slug(ordered, chunks, articles=2, per_article=2)

    assert list(got) == ["a", "b"], "篇数上限没生效"
    assert all(len(ids) == 2 for ids in got.values()), "每篇块数上限没生效"


def test_quota_by_slug_keeps_rrf_order():
    """同一篇里的块，必须按传进来的 RRF 顺序保留。

    重排后是按区间取 max 的，顺序错一位，分数就会安到别的块头上。
    """
    chunks = _fake_chunks({"a": 4})
    ordered = [(3, 0.9), (1, 0.5), (2, 0.3), (0, 0.1)]

    got = quota_by_slug(ordered, chunks, articles=1, per_article=3)

    assert got["a"] == [3, 1, 2], "没有按 RRF 顺序保留"
