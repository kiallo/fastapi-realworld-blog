from app.services.rag.chunking import MAX_CHARS, _split_long, chunk_article, split_markdown
from app.services.rag.embedding import MODEL_NAME, QUERY_PREFIX
from app.services.rag.retriever import RERANK_MAX_CHARS, RRF_K, build_rerank_docs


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
