"""越界指路：这一篇没讲的时候，指到讲过的那一课。

三种"没有"必须分开说话（第 05 课）：

    no_index   这一篇还没建索引（32–41 课）→ 别装成"没讲"，直说没有索引
    escape     这一篇没讲，但别的课讲过    → 给课号 + 那一节的标题
    no_hit     这一篇没讲，全库也没有      → 明说没有，不硬凑

★ 为什么不放进 answer.py 的 _precheck：
   那里只判断"分数够不够、要不要调模型"，它手里没有 conn，做不了第二跳。
   第二跳要连库查"别的课有什么"，所以放在路由能拿到 conn 的地方。
"""

import json
import logging
from typing import Any, Optional

from app.core.metrics import RAG_REFUSED_TOTAL
from app.services.rag.retriever import Hit, Retriever

logger = logging.getLogger(__name__)

NO_INDEX_TEXT = "这一篇还没有建立索引，暂时问不了。目前已建索引的是第 1–31 课。"
NO_HIT_TEXT = "这一篇没讲，库里其他课也没有找到相关内容。"


def needs_escape(hits: list[Hit], min_score: float) -> bool:
    """第一跳的分数够不够直接作答。

    ★ 0 条也算"不够"：那不是"检索坏了"，是"这篇里真的没有"。
    """
    return not hits or hits[0].score < min_score


async def find_elsewhere(
    conn, query: str, *, current_slug: str, min_score: float, top_k: int = 5
) -> Optional[dict[str, Any]]:
    """第二跳：全库找，排除当前篇和"不是课"的文章。

    ★ 为什么要排除 `lesson_no is None`：复盘（`00-新增内容复盘-26-30`）分数经常最高，
    但它不是"课"，指过去用户看不到课号，也不知道自己在哪一课。
    ★ 为什么按顺序逐个看而不是只取 top1：top1 可能正是复盘，第二名才是要指的课。
    """
    hits = await Retriever(conn).search(query, top_k, rerank=True)
    candidates = [h for h in hits if h.slug != current_slug]
    if not candidates:
        return None

    rows = await conn.fetch(
        "SELECT slug, title, lesson_no, lesson_sub FROM articles WHERE slug = ANY($1::text[])",
        [h.slug for h in candidates],
    )
    lessons = {row["slug"]: row for row in rows}

    for hit in candidates:  # 已按分数降序
        if hit.score < min_score:
            break
        row = lessons.get(hit.slug)
        if row is None or row["lesson_no"] is None:
            continue  # 复盘 / 没有课号的文章：不是"课"，不指
        return {
            "slug": row["slug"],
            "title": row["title"],
            "heading": hit.heading,
            "lesson_no": row["lesson_no"],
            "lesson_sub": row["lesson_sub"],
            "score": round(hit.score, 3),
        }
    return None


def escape_events(reason: str, candidate: Optional[dict[str, Any]] = None) -> list[tuple[str, str]]:
    """指路**不调模型**，直接发三段事件：citations → delta → done。

    ★ 为什么文案在后端拼：三个前端（面板 / `/ask` / 以后的小程序）不该各写一份。
    ★ 为什么 delta 也发：前端不用为"没有答案"再写一套渲染，正文区照常显示一句话。
    """
    if reason == "escape" and candidate:
        heading = candidate["heading"] or "（开头那段）"
        lesson = candidate["lesson_no"]
        if candidate["lesson_sub"]:
            lesson = f"{lesson}-{candidate['lesson_sub']}"
        text = f"这一篇没讲。第 {lesson} 课里可能讲过相关的那一节：{heading}。"
        payload: dict[str, Any] = {
            "sources": [],
            "refused": True,
            "reason": "escape",
            "escape": candidate,
        }
    elif reason == "no_index":
        text = NO_INDEX_TEXT
        payload = {"sources": [], "refused": True, "reason": "no_index"}
    else:
        text = NO_HIT_TEXT
        payload = {"sources": [], "refused": True, "reason": "no_hit"}

    RAG_REFUSED_TOTAL.labels(reason=reason).inc()

    # 日志与 answer.py 的两处拒答同一个格式，方便一条 grep 收全
    detail = ""
    if reason == "escape" and candidate:
        detail = f" lesson={candidate['lesson_no']} score={candidate['score']:.3f}"
    logger.info(f"RAG 拒答 reason={reason}{detail}")

    return [
        ("citations", json.dumps(payload, ensure_ascii=False)),
        ("delta", json.dumps({"text": text}, ensure_ascii=False)),
        ("done", json.dumps({"refused": True}, ensure_ascii=False)),
    ]


async def plan_escape(
    conn,
    query: str,
    scope: str,
    hits: list[Hit],
    *,
    scope_min: float,
    global_min: float,
) -> Optional[list[tuple[str, str]]]:
    """scoped 问答的前置判断。返回 None = 按原路调模型。

    三条分支对应三种"没有"，都在这里定，路由只负责把事件吐出去。
    """
    if not needs_escape(hits, scope_min):
        return None

    # 有索引但分数不够 → "没讲"；没索引 → 别把"没建索引"说成"没讲"
    indexed = await conn.fetchval("SELECT 1 FROM rag_chunks WHERE slug = $1 LIMIT 1", scope)
    if not indexed:
        return escape_events("no_index")

    candidate = await find_elsewhere(conn, query, current_slug=scope, min_score=global_min)
    if candidate:
        return escape_events("escape", candidate)
    return escape_events("no_hit")
