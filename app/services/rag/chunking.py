"""Markdown 切块 + 中文分词。

两件事放一个文件，是因为它们必须成对使用：
入库时用 tokenize() 生成 search_text，查询时必须用同一个 tokenize()。
"""

import re
from typing import Iterable

import jieba  # type: ignore[import-untyped]

MAX_CHARS = 400  # 单块上限：超过就按段落再切
MIN_CHARS = 30  # 太短的块（只有标题或一句话）丢掉，避免噪声

# 这些开头的块是"操作步骤"，不是知识，入库只会污染检索。
# 加新规则就往这里加，别在循环里写 if。
SKIP_PREFIXES = (
    "> ✋ **提交 Git",
    "> ✋ **步骤",
)

STOPWORDS = set(
    "的 了 是 在 我 有 和 就 不 人 都 一 一个 上 也 很 到 说 要 去 你 会 着 没有 看 好 这 那 "
    "怎么 怎样 如何 为什么 为何 什么 哪些 哪个 是否 可以 需要 应该 以及 或者 还是 "
    "这个 那个 这些 那些 我们 他们 你们 自己 如果 因为 所以 但是 而且 然后 现在 "
    "介绍 说明 解释 请问 告诉 一下 一般 通常 主要".split()
)

_HEADING = re.compile(r"^##\s+(.*)$", re.MULTILINE)


def tokenize(text: str) -> str:
    """中文分词后用空格拼起来，交给 PostgreSQL 的 simple 词典。

    simple 词典只按空格切词，所以必须由我们先把中文分好。
    """
    words = [w.strip() for w in jieba.cut_for_search(text)]
    return " ".join(w for w in words if len(w) > 1 and w not in STOPWORDS)


def split_markdown(text: str) -> list[tuple[str, str]]:
    """返回 [(heading, content), ...]；第一个 ## 之前的内容 heading 为空串。

    ⚠️ 必须跳过代码块：教案里有 git status / diff 的输出，
    其中会出现以 "## " 开头的行（如 "## main...origin/main"）。
    按正则直接匹配会把代码里的注释当成标题，整块内容被错误归组。
    """
    parts: list[tuple[str, str]] = []
    heading = ""
    sub = ""
    buf: list[str] = []
    in_fence = False

    def current_heading() -> str:
        """块级标题 + 最近的小节名。两者都有时用 ` · ` 连起来。"""
        if heading and sub:
            return f"{heading} · {sub}"
        return heading or sub

    for line in text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            buf.append(line)
            continue

        if not in_fence and line.startswith("## "):
            if "".join(buf).strip():
                parts.append((current_heading(), "\n".join(buf).strip()))
            heading = line[3:].strip()
            sub = ""
            buf = []
            continue

        if not in_fence and line.startswith("### "):
            # `###` 不切块，只更新"当前小节名"；块仍然按 `##` 切。
            sub = line[4:].strip()
            buf.append(line)
            continue

        buf.append(line)

    if "".join(buf).strip():
        parts.append((current_heading(), "\n".join(buf).strip()))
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


_CODE_FENCE = re.compile(r"```.*?```", re.DOTALL)


def to_embed_text(title: str, heading: str, content: str) -> str:
    """给向量化用的文本：标题 + 小节名 + 剥掉代码后的正文。

    教案/技术文里代码块占比很高，直接把原文拿去 embedding，
    语义会被 ``` 和符号稀释——实测"缓存穿透"会排到 README 的代码片段上。
    代码仍保留在 content 里（生成时要引用），只是不参与向量化。
    """
    plain = _CODE_FENCE.sub(" ", content)
    plain = re.sub(r"[#>|`*_\-]{2,}", " ", plain)
    plain = re.sub(r"\s+", " ", plain).strip()
    head = f"{title} {heading}".strip()
    return f"{head}\n{plain}" if head else plain


def chunk_article(*, article_id: int, slug: str, title: str, author: str, body: str) -> list[dict]:
    """把一篇文章拆成若干块，每块带定位用的元数据。"""
    chunks: list[dict] = []
    ord_ = 0
    for heading, content in split_markdown(body):
        for piece in _split_long(content):
            piece = piece.strip()
            if len(piece) < MIN_CHARS:
                continue
            if piece.startswith(SKIP_PREFIXES):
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
                    "embed_text": to_embed_text(title, heading, piece),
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
