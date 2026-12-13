"""越界指路的三个分支：判定、文案、事件格式。都不连库。

为什么只测纯函数：测试库是空的（没有 articles、没有 rag_chunks），
"31 课问 Grafana 该指到第 27 课"这种断言只能在开发库上用探针验。
"""

import json

from app.services.rag.escape import (
    NO_HIT_TEXT,
    NO_INDEX_TEXT,
    escape_events,
    needs_escape,
)


class FakeHit:
    """只需要 .score，检索返回的 Hit 还带一堆字段，这里不关心。"""

    def __init__(self, score: float) -> None:
        self.score = score


def test_needs_escape_on_empty_and_low_score() -> None:
    assert needs_escape([], 0.1) is True
    assert needs_escape([FakeHit(0.008)], 0.1) is True  # type: ignore
    assert needs_escape([FakeHit(0.423)], 0.1) is False  # type: ignore


def test_escape_events_redirect_carries_candidate() -> None:
    candidate = {
        "slug": "27-ke-guan-ce-xing-yu-ya-ce",
        "title": "27：可观测性与压测",
        "heading": "第 3 部分：压测指标",
        "lesson_no": 27,
        "lesson_sub": 0,
        "score": 0.881,
    }
    events = escape_events("escape", candidate)
    assert [name for name, _ in events] == ["citations", "delta", "done"]

    payload = json.loads(events[0][1])
    assert payload["refused"] is True
    assert payload["reason"] == "escape"
    assert payload["escape"]["slug"] == "27-ke-guan-ce-xing-yu-ya-ce"

    text = json.loads(events[1][1])["text"]
    assert "第 27 课" in text
    assert "第 3 部分：压测指标" in text


def test_escape_events_no_index_does_not_blame_the_lesson() -> None:
    """没建索引 ≠ 没讲。文案不能说"这一篇没讲"。"""
    events = escape_events("no_index")
    payload = json.loads(events[0][1])
    assert payload["reason"] == "no_index"
    assert json.loads(events[1][1])["text"] == NO_INDEX_TEXT
    assert "没讲" not in NO_INDEX_TEXT


def test_escape_events_no_hit_says_so() -> None:
    events = escape_events("no_hit")
    payload = json.loads(events[0][1])
    assert payload["reason"] == "no_hit"
    assert json.loads(events[1][1])["text"] == NO_HIT_TEXT
