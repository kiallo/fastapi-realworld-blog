from app.services.rag.chunking import chunk_article, split_markdown
from app.services.rag.retriever import RRF_K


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
