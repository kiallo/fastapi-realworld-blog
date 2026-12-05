"""答案生成：检索结果 → 带引用的回答；资料不够 → 明确拒答。

三层拒答，顺序不能换（从便宜到贵）：
1. no_hit          一条都没检索到 → 不调模型
2. low_score       最高重排分低于阈值 → 不调模型
3. low_confidence  模型自己说资料撑不住 → 已经调过模型，钱花了

⚠️ 第 3 层拦不住"自信地胡说"。模型完全可能给出 confidence=0.9 的错答案，
   这种情况只能靠引用角标人工核对。面试时必须主动说这个边界。
"""

import asyncio
import json
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from math import isfinite
from typing import Any, AsyncIterator, Optional, cast

from fastapi import HTTPException, Request
from loguru import logger
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
    AsyncStream,
    RateLimitError,
)

from app.core.metrics import (
    RAG_ANSWER_TOKENS_TOTAL,
    RAG_REFUSED_TOTAL,
    RAG_SEARCH_DURATION,
)
from app.core.settings.app import AppSettings
from app.services.rag.prompt import build_messages
from app.services.rag.retriever import Hit
from app.services.rag.rewrite import (
    MAX_REWRITE_TOKENS,
    build_rewrite_messages,
    clean_rewritten,
)
from app.services.summary import extract_json

REFUSAL_TEXT = "资料库里没有能回答这个问题的内容。换个问法，或者先补一篇相关的笔记。"


class AnswerError(Exception):
    """生成失败（非超时）。"""


class AnswerTimeoutError(AnswerError):
    """生成超时。"""


@dataclass
class AnswerResult:
    answer: str
    citations: list[int]
    confidence: float
    refused: bool
    reason: str = ""  # no_hit | low_score | low_confidence | ""
    sources: list[Hit] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    cost_yuan: float = 0.0


def normalize_citations(raw: object, max_index: int) -> list[int]:
    """把模型给的编号洗成合法集合：丢越界、丢非整数、去重、升序。

    模型常见的三种脏输出：
    - 字符串 "1"（有的模型会把数字写成字符串）
    - 布尔 true（Python 里 bool 是 int 的子类，1 <= True 成立，必须先排除）
    - 编号 7（上下文只有 5 块，它凭空多编了两条）
    """
    if not isinstance(raw, list):
        return []
    out: set[int] = set()
    for item in raw:
        if isinstance(item, bool):
            continue
        if isinstance(item, str):
            text = item.strip()
            if not text.isdigit():
                continue
            item = int(text)
        if isinstance(item, int) and 1 <= item <= max_index:
            out.add(item)
    return sorted(out)


def clamp_confidence(raw: object) -> float:
    """压到 [0, 1]。非数字、NaN、inf 一律当 0——宁可拒答，也不要拿假置信度放行。"""
    try:
        value = float(str(raw))
    except (TypeError, ValueError):
        return 0.0
    if not isfinite(value):
        return 0.0
    return max(0.0, min(1.0, value))


class AnswerService:
    def __init__(
        self,
        client: AsyncOpenAI,
        model: str,
        timeout: float,
        max_context_chars: int,
        min_confidence: float,
        cost_input_per_mtok: float,
        cost_output_per_mtok: float,
    ) -> None:
        self._client = client
        self._model = model
        self._timeout = timeout
        self._max_context_chars = max_context_chars
        self._min_confidence = min_confidence
        self._cost_in = cost_input_per_mtok
        self._cost_out = cost_output_per_mtok

    async def aclose(self) -> None:
        await self._client.close()

    # ------------------------------------------------------------ 指代消解

    async def rewrite(self, question: str, history: Sequence[dict[str, str]]) -> str:
        """把最后一问改写成独立问题，**只用于检索**，不含任何资料。

        三处硬约束：
        - 没有历史就不调模型（build_rewrite_messages 返回 None）——单轮成本不变；
        - 超时 5 秒封顶，比作答的 20 秒短得多：改写的价值在快，慢的改写不如不改；
        - 任何异常都退回原问题。重写失败让整个问答 500，是最亏的失败方式。
        """
        messages = build_rewrite_messages(question, history)
        if messages is None:
            return question
        try:
            response = await asyncio.wait_for(
                self._client.chat.completions.create(
                    model=self._model,
                    messages=messages,  # type: ignore[arg-type]
                    temperature=0,
                    max_tokens=MAX_REWRITE_TOKENS,
                ),
                timeout=min(self._timeout, 5.0),
            )
        except (asyncio.TimeoutError, APITimeoutError):
            logger.warning("查询改写超时，退回原问题")
            return question
        except (RateLimitError, APIStatusError, APIConnectionError) as exc:
            logger.warning(f"查询改写失败，退回原问题: {exc}")
            return question
        return clean_rewritten(response.choices[0].message.content or "", question)

    # ------------------------------------------------------------ 同步

    async def answer(
        self,
        question: str,
        hits: list[Hit],
        *,
        min_score: float = 0.0,
        history: Optional[Sequence[dict[str, str]]] = None,
    ) -> AnswerResult:
        refused = self._precheck(hits, min_score)
        if refused is not None:
            return refused

        messages, used = build_messages(
            question, hits, stream=False, max_chars=self._max_context_chars, history=history
        )
        raw, tokens_in, tokens_out = await self._complete(messages)
        cost = self._cost(tokens_in, tokens_out)

        try:
            data = json.loads(extract_json(raw))
        except (ValueError, json.JSONDecodeError) as exc:
            raise AnswerError(f"输出不是合法 JSON: {exc}") from exc

        text = str(data.get("answer") or "").strip()
        if not text:
            raise AnswerError("模型返回了空答案")

        confidence = clamp_confidence(data.get("confidence"))
        # ★ 上界是 used（真正进了上下文的块数），不是 len(hits)
        citations = normalize_citations(data.get("citations"), used)

        if confidence < self._min_confidence:
            RAG_REFUSED_TOTAL.labels(reason="low_confidence").inc()
            logger.info(f"RAG 拒答 reason=low_confidence confidence={confidence:.3f}")
            return AnswerResult(
                answer=REFUSAL_TEXT,
                citations=[],
                confidence=confidence,
                refused=True,
                reason="low_confidence",
                input_tokens=tokens_in,
                output_tokens=tokens_out,
                cost_yuan=cost,
            )

        RAG_ANSWER_TOKENS_TOTAL.labels(direction="input").inc(tokens_in)
        RAG_ANSWER_TOKENS_TOTAL.labels(direction="output").inc(tokens_out)

        return AnswerResult(
            answer=text,
            citations=citations,
            confidence=confidence,
            refused=False,
            sources=hits[:used],
            input_tokens=tokens_in,
            output_tokens=tokens_out,
            cost_yuan=cost,
        )

    # ------------------------------------------------------------ 流式

    async def answer_stream(
        self,
        question: str,
        hits: list[Hit],
        *,
        min_score: float = 0.0,
        history: Optional[Sequence[dict[str, str]]] = None,
    ) -> AsyncIterator[tuple[str, str]]:
        """产出 (event, data) 二元组，data 是已序列化的 JSON 字符串。

        事件顺序固定：citations → delta × n → done。
        这里的 citations 是"候选来源列表"，不是"模型实际引用了哪几条"——
        流式没有结构化输出，拿不到模型的选择，只能把来源先发出去。
        """
        refused = self._precheck(hits, min_score)
        if refused is not None:
            yield "citations", json.dumps(
                {"sources": [], "refused": True, "reason": refused.reason},
                ensure_ascii=False,
            )
            yield "delta", json.dumps({"text": REFUSAL_TEXT}, ensure_ascii=False)
            yield "done", json.dumps({"refused": True}, ensure_ascii=False)
            return

        messages, used = build_messages(
            question, hits, stream=True, max_chars=self._max_context_chars, history=history
        )
        # 只发真正进了上下文的块：否则前端会显示一个模型根本没看到的来源
        sources = [
            {"index": i, "slug": h.slug, "title": h.title, "heading": h.heading}
            for i, h in enumerate(hits[:used], start=1)
        ]
        yield "citations", json.dumps({"sources": sources, "refused": False}, ensure_ascii=False)

        try:
            stream = await self._client.chat.completions.create(
                model=self._model,
                messages=messages,  # type: ignore[arg-type]
                temperature=0,
                stream=True,
            )
            async for chunk in cast("AsyncStream[Any]", stream):
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta.content
                if delta:
                    yield "delta", json.dumps({"text": delta}, ensure_ascii=False)
        except (asyncio.TimeoutError, APITimeoutError):
            yield "error", json.dumps({"message": "生成超时"}, ensure_ascii=False)
            return
        except (RateLimitError, APIStatusError, APIConnectionError) as exc:
            yield "error", json.dumps({"message": f"生成失败: {exc}"}, ensure_ascii=False)
            return

        yield "done", json.dumps({"refused": False}, ensure_ascii=False)

    # ------------------------------------------------------------ 内部

    def _precheck(self, hits: list[Hit], min_score: float) -> Optional[AnswerResult]:
        """两层不花钱的拒答。返回 None 表示可以继续。

        ⚠️ min_score 只在"重排开"时有效：关掉重排时 Hit.score 是 RRF 分（0.01 量级），
           拿 0.3 当阈值会把所有问题都拒掉。调用方负责判断，见 4.4 的路由。
        """
        if not hits:
            RAG_REFUSED_TOTAL.labels(reason="no_hit").inc()
            logger.info("RAG 拒答 reason=no_hit")
            return AnswerResult(
                answer=REFUSAL_TEXT,
                citations=[],
                confidence=0.0,
                refused=True,
                reason="no_hit",
            )
        if min_score > 0.0 and hits[0].score < min_score:
            RAG_REFUSED_TOTAL.labels(reason="low_score").inc()
            logger.info(f"RAG 拒答 reason=low_score score={hits[0].score:.3f}")
            return AnswerResult(
                answer=REFUSAL_TEXT,
                citations=[],
                confidence=hits[0].score,
                refused=True,
                reason="low_score",
            )
        return None

    async def _complete(self, messages: list[dict[str, str]]) -> tuple[str, int, int]:
        """非流式调用，返回 (正文, input_tokens, output_tokens)。"""
        started = time.perf_counter()
        try:
            response = await asyncio.wait_for(
                self._client.chat.completions.create(
                    model=self._model,
                    messages=messages,  # type: ignore[arg-type]
                    temperature=0,
                ),
                timeout=self._timeout,
            )
        except (asyncio.TimeoutError, APITimeoutError) as exc:
            raise AnswerTimeoutError("答案生成超时") from exc
        except RateLimitError as exc:
            raise AnswerError("LLM 限流") from exc
        except APIStatusError as exc:
            raise AnswerError(f"LLM 调用失败: {exc.status_code}") from exc
        except APIConnectionError as exc:
            raise AnswerError("LLM 连接失败") from exc

        RAG_SEARCH_DURATION.labels(stage="generate").observe(time.perf_counter() - started)

        usage = response.usage
        return (
            response.choices[0].message.content or "",
            usage.prompt_tokens if usage else 0,
            usage.completion_tokens if usage else 0,
        )

    def _cost(self, input_tokens: int, output_tokens: int) -> float:
        """元。单价配 0 时返回 0.0——宁可报 0，也不要报一个用假单价算出来的金额。"""
        return input_tokens / 1_000_000 * self._cost_in + output_tokens / 1_000_000 * self._cost_out


def build_answer_service(settings: AppSettings) -> Optional[AnswerService]:
    """启动时构建；没有 key 返回 None，接口层再返回 503。"""
    if not settings.llm_api_key or not settings.llm_api_key.get_secret_value():
        logger.warning("LLM_API_KEY 未配置，RAG 问答接口将返回 503")
        return None

    client = AsyncOpenAI(
        api_key=settings.llm_api_key.get_secret_value(),
        base_url=settings.llm_base_url,
        timeout=settings.llm_timeout_seconds,
        max_retries=0,
    )
    return AnswerService(
        client=client,
        model=settings.llm_model,
        timeout=settings.llm_timeout_seconds,
        max_context_chars=settings.rag_answer_max_context_chars,
        min_confidence=settings.rag_answer_min_confidence,
        cost_input_per_mtok=settings.rag_cost_input_per_mtok,
        cost_output_per_mtok=settings.rag_cost_output_per_mtok,
    )


def get_answer_service(request: Request) -> AnswerService:
    """FastAPI 依赖：拿不到服务就 503，而不是 500。"""
    service = getattr(request.app.state, "answer_service", None)
    if service is None:
        raise HTTPException(status_code=503, detail="LLM 未配置，问答功能不可用")
    return cast("AnswerService", service)
