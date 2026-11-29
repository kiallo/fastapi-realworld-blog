"""RAG 生成层的单元测试。

全部不连数据库、不连 LLM：FakeClient 只实现 chat.completions.create。
setup.cfg 里 asyncio_mode = auto，所以 async 用例不用加 marker。
"""

import json
from types import SimpleNamespace
from typing import Any, cast

import pytest
from openai import AsyncOpenAI

from app.services.rag.answer import (
    REFUSAL_TEXT,
    AnswerService,
    clamp_confidence,
    normalize_citations,
)
from app.services.rag.prompt import build_context
from app.services.rag.rerank import sigmoid
from app.services.rag.retriever import Hit


def make_hit(index: int, content: str = "x" * 100, score: float = 0.9) -> Hit:
    return Hit(
        chunk_id=index,
        article_id=index,
        slug=f"slug-{index}",
        title="t",
        heading="h",
        content=content,
        score=score,
        source="vector",
    )


class FakeClient:
    """最小替身：只实现 chat.completions.create。"""

    def __init__(self, payload: str) -> None:
        self.calls = 0
        self._payload = payload
        self.chat = SimpleNamespace(completions=self)

    async def create(self, **kwargs: Any) -> Any:
        self.calls += 1
        if kwargs.get("stream"):

            async def chunks():
                for text in ("你", "好"):
                    yield SimpleNamespace(
                        choices=[SimpleNamespace(delta=SimpleNamespace(content=text))]
                    )

            return chunks()
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=self._payload))],
            usage=SimpleNamespace(prompt_tokens=100, completion_tokens=20),
        )

    async def close(self) -> None:
        return None


def make_service(client: FakeClient, *, max_chars: int = 4000) -> AnswerService:
    return AnswerService(
        client=cast(AsyncOpenAI, client),
        model="fake",
        timeout=5.0,
        max_context_chars=max_chars,
        min_confidence=0.4,
        cost_input_per_mtok=0.0,
        cost_output_per_mtok=0.0,
    )


# ---------------------------------------------------------------- 纯函数


def test_sigmoid_is_monotonic_and_bounded():
    assert sigmoid(0) == pytest.approx(0.5)
    assert sigmoid(-1000) < 1e-6      # 走 else 分支，不溢出
    assert sigmoid(1000) > 0.999
    assert sigmoid(-1) < sigmoid(1)


def test_normalize_citations_drops_invalid():
    assert normalize_citations([1, "2", True, 9, 2, 0, "x"], 5) == [1, 2]
    assert normalize_citations("1", 5) == []
    assert normalize_citations(None, 5) == []


def test_clamp_confidence():
    assert clamp_confidence("0.85") == pytest.approx(0.85)
    assert clamp_confidence(3) == 1.0
    assert clamp_confidence(-1) == 0.0
    assert clamp_confidence(None) == 0.0
    assert clamp_confidence("nan") == 0.0


def test_build_context_truncates_and_keeps_numbering():
    hits = [make_hit(1, "a" * 400), make_hit(2, "b" * 400), make_hit(3, "c" * 400)]
    text, used = build_context(hits, max_chars=900)
    assert used == 2
    assert text.startswith("[1] slug-1#h")
    assert "[3]" not in text


# ---------------------------------------------------------------- 拒答


async def test_no_hit_refuses_without_calling_llm():
    client = FakeClient("{}")
    result = await make_service(client).answer("q", [])
    assert result.refused is True
    assert result.reason == "no_hit"
    assert result.answer == REFUSAL_TEXT
    assert client.calls == 0          # 关键：没花钱


async def test_low_score_refuses_without_calling_llm():
    client = FakeClient("{}")
    result = await make_service(client).answer("q", [make_hit(1, score=0.2)], min_score=0.5)
    assert result.refused is True
    assert result.reason == "low_score"
    assert client.calls == 0


async def test_low_confidence_becomes_refusal():
    client = FakeClient('{"answer": "不确定的答案", "citations": [1], "confidence": 0.2}')
    result = await make_service(client).answer("q", [make_hit(1)])
    assert result.refused is True
    assert result.reason == "low_confidence"
    assert result.answer == REFUSAL_TEXT
    assert result.citations == []


# ---------------------------------------------------------------- 正常路径


async def test_answer_keeps_only_valid_citations():
    client = FakeClient('{"answer": "见资料（[1]）", "citations": [1, 7, "1"], "confidence": 0.88}')
    result = await make_service(client).answer("q", [make_hit(1), make_hit(2)])
    assert result.refused is False
    assert result.citations == [1]     # 7 越界被丢，重复的 1 去重
    assert result.input_tokens == 100
    assert result.cost_yuan == 0.0     # 单价填 0，成本必须报 0 而不是假数


async def test_citations_bounded_by_context_not_by_hits():
    """命中 5 块、但字符上限只装下 2 块时，模型编出来的 [4] 必须被丢掉。

    这是"引用校验上界用 used 而不是 len(hits)"的回归测试：
    上界写错时，这条用例会返回 [4] 而不是 []，而接口看起来一切正常。
    """
    client = FakeClient('{"answer": "x", "citations": [4], "confidence": 0.9}')
    hits = [make_hit(i, "y" * 100) for i in range(1, 6)]
    result = await make_service(client, max_chars=300).answer("q", hits)
    assert result.citations == []


# ---------------------------------------------------------------- 流式


async def test_stream_event_order():
    client = FakeClient('{"answer": "x"}')
    events = [item async for item in make_service(client).answer_stream("q", [make_hit(1)])]
    names = [name for name, _ in events]
    assert names[0] == "citations"
    assert names[-1] == "done"
    assert names.count("delta") == 2


async def test_stream_refusal_still_emits_three_events():
    client = FakeClient("{}")
    events = [item async for item in make_service(client).answer_stream("q", [])]
    assert [name for name, _ in events] == ["citations", "delta", "done"]
    assert json.loads(events[1][1])["text"] == REFUSAL_TEXT
    assert client.calls == 0