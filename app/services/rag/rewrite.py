"""指代消解：把「那它过期了怎么办」改写成能拿去检索的独立问题。

为什么必须单独一步，而不是把历史一起塞进检索 query：
向量只认语义，把上一轮的问题拼进来会引入无关语义（35 课量过：无关文本变多 = 稀释）。
所以两件事分开——**检索只看改写后的 query，生成才看 history**。

这个文件只有纯函数，不碰网络。调用在 answer.py，方便单测。
"""

from collections.abc import Sequence

from app.services.rag.prompt import trim_history

# 改写结果的上限。超过 200 字就不是"一句问题"了，说明模型在解释而不是改写。
MAX_QUERY_CHARS = 200

# 输出的 token 预算。
#
# ⚠️ 实测（2026-12-05，deepseek-flash 是推理模型）：max_tokens=120 时，
# 4 个样本里 3 个返回**空串**、1 个返回**半句话**
# （"本地进程内 LRU 和 Redis 两级缓存过期"——句子在"过期"就断了）。
# 原因是推理 token 先把预算吃光，content 就是空——而 finish_reason 仍可能是 stop，
# 不看内容根本发现不了。600 才稳定；别按"改写只要几十字"去设 max_tokens。
MAX_REWRITE_TOKENS = 600

REWRITE_SYSTEM = """你在帮一个检索系统改写用户提问。
把【最后一问】改写成一个不依赖对话历史、单独看也能检索的完整问题。

规则：
1. 只输出改写后的问题本身，不要解释、不要加引号、不要加“改写：”前缀。
2. 补全代词和省略：把“它”“那篇”“上面说的”替换成历史里明确出现的事物。
3. 不要改变原问题的意图，不要添加历史里没有的新信息。
4. 如果最后一问本身已经完整，原样输出。
"""


def build_rewrite_messages(
    question: str, history: Sequence[dict[str, str]]
) -> list[dict[str, str]] | None:
    """拼 messages；返回 None 表示不用改写，调用方直接拿原问题去检索。

    返回 None 的两种情况，都不花一分钱：
    - 没有可用历史（单轮）：没有东西可消解；
    - 历史最后一条就是当前问题（调用方把它一起塞进来了）：本轮没有上文。

    第二种情况是防守式的：接口约定 history 不含本次问题，但调用方会写错。
    多这三行，换来的是"错了也不会让模型把问题当成历史的一部分再改一遍"。
    """
    turns = trim_history(history)
    if turns and turns[-1]["role"] == "user" and turns[-1]["content"] == question:
        turns = turns[:-1]
    if not turns:
        return None
    messages: list[dict[str, str]] = [{"role": "system", "content": REWRITE_SYSTEM}]
    messages.extend(turns)
    messages.append({"role": "user", "content": f"【最后一问】\n{question}"})
    return messages


def clean_rewritten(raw: str, original: str) -> str:
    """洗模型输出。任何一步不放心就退回原问题——改写是锦上添花，不能把主流程搞挂。

    要处理四种脏输出：
    - 空串 / 全空白（推理 token 吃光预算时就是这样，见 MAX_REWRITE_TOKENS）
    - 加了“改写：”“问题：”“好的，”前缀
    - 套了引号（中英文都见过）
    - 回了多行（第一行是问题，后面在解释）
    """
    text = raw.strip()
    for prefix in ("改写：", "改写:", "问题：", "问题:", "好的，"):
        if text.startswith(prefix):
            text = text[len(prefix) :].strip()
    text = text.strip("“”\"'")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return original
    text = lines[0].strip("“”\"' ")
    if not text:
        return original
    return text[:MAX_QUERY_CHARS]
