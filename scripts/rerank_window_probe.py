"""量交叉编码器真正能看见多少字。

做法：把「答案句」放在第 k 字之后，k 越大答案越靠后。
分数突然掉到地板，说明答案被挤出了窗口。指数扩 + 二分夹，十几秒出结果。

用法：
    poetry run python scripts/rerank_window_probe.py
    poetry run python scripts/rerank_window_probe.py --model BAAI/bge-reranker-v2-m3-int8
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.rag.rerank import DEFAULT_MODEL, rerank_scores  # noqa: E402

QUERY = "缓存穿透是怎么解决的"
ANSWER = "缓存穿透的解决办法是缓存空值并加布隆过滤器。"
# 填充文本要和真实块"同密度"：混着中文和英文标识符，才代表本项目的块。
FILLER = (
    "本节介绍项目的目录结构，app 目录放业务代码，tests 目录放测试，"
    "scripts 目录放运维脚本，docs 目录放文档与图表。"
)
FLOOR = 0.05  # 低于这个分就当"完全没看见答案"


def score_at(k: int, model: str) -> float:
    doc = (FILLER * 400)[:k] + ANSWER
    return rerank_scores(QUERY, [doc], model_name=model)[0]


def main(model: str) -> None:
    print(f"模型 {model}")
    lo, hi = 0, 256
    while hi <= 65536 and score_at(hi, model) > FLOOR:
        lo, hi = hi, hi * 2
    while hi - lo > 8:
        mid = (lo + hi) // 2
        if score_at(mid, model) > FLOOR:
            lo = mid
        else:
            hi = mid
    print(f"可见上限约 {lo} 字：{lo} 字时答案还在窗口里，{hi} 字就看不见了")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=DEFAULT_MODEL)
    main(ap.parse_args().model)