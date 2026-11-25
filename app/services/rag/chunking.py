"""Markdown 切块 + 中文分词。

两件事放一个文件，是因为它们必须成对使用：
入库时用 tokenize() 生成 search_text，查询时必须用同一个 tokenize()。
"""

import re
from typing import Iterable

import jieba

MAX_CHARS = 400        # 单块上限：超过就按段落再切
MIN_CHARS = 30         # 太短的块（只有标题或一句话）丢掉，避免噪声

STOPWORDS = set(
    "的 了 是 在 我 有 和 就 不 人 都 一 一个 上 也 很 到 说 要 去 你 会 着 没有 看 好 这 那".split()
)

_HEADING = re.compile(r"^##\s+(.*)$", re.MULTILINE)


def tokenize(text: str) -> str:
    """中文分词后用空格拼起来，交给 PostgreSQL 的 simple 词典。

    simple 词典只按空格切词，所以必须由我们先把中文分好。
    """
    words = [w.strip() for w in jieba.cut_for_search(text)]
    return " ".join(w for w in words if len(w) > 1 and w not in STOPWORDS)


def split_markdown(text: str) -> list[tuple[str, str]]:
    """返回 [(heading, content), ...]；第一个 ## 之前的内容 heading 为空串。"""
    matches = list(_HEADING.finditer(text))
    if not matches:
        return [("", text.strip())] if text.strip() else []

    parts: list[tuple[str, str]] = []
    head = text[: matches[0].start()].strip()
    if head:
        parts.append(("", head))

    for i, m in enumerate(matches):
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        parts.append((m.group(1).strip(), text[start:end].strip()))
    return parts


def _split_long(content: str) -> list[str]:
    """超长段落按空行二次切，仍超长就硬切（兜底）。"""
    if len(content) <= MAX_CHARS:
        return [content]
    out, buf = [], ""
    for para in content.split("\n\n"):
        if len(buf) + len(para) <= MAX_CHARS:
            buf = f"{buf}\n\n{para}" if buf else para
        else:
            if buf:
                out.append(buf)
            buf = para if len(para) <= MAX_CHARS else para[:MAX_CHARS]
    if buf:
        out.append(buf)
    return out


def chunk_article(
    *, article_id: int, slug: str, title: str, author: str, body: str
) -> list[dict]:
    """把一篇文章拆成若干块，每块带定位用的元数据。"""
    chunks: list[dict] = []
    ord_ = 0
    for heading, content in split_markdown(body):
        for piece in _split_long(content):
            piece = piece.strip()
            if len(piece) < MIN_CHARS:
                continue
            chunks.append(
                {
                    "article_id": article_id,
                    "slug": slug,
                    "title": title,
                    "author": author,
                    "heading": heading,
                    "ord": ord_,
                    "content": piece,
                }
            )
            ord_ += 1
    return chunks


def chunk_many(articles: Iterable[dict]) -> list[dict]:
    out: list[dict] = []
    for a in articles:
        out.extend(
            chunk_article(
                article_id=a["id"],
                slug=a["slug"],
                title=a["title"],
                author=a["author"],
                body=a["body"],
            )
        )
    return out