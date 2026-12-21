# scripts/ 目录索引

按用途分目录。**新增脚本请放进对应目录**，并在本表登记一行。
运行方式都是 `poetry run python scripts/<目录>/<文件>.py`（在仓库根执行）。

| 目录 | 放什么 | 什么时候用 |
|---|---|---|
| `dev/` | 日常开发命令（bash / bat 包装） | 跑测试、格式化、本地起服务 |
| `data/` | 内容与数据维护（会写库的脚本） | 导入笔记、归位课程、回填标签、标公开/私密 |
| `rag/` | RAG 入口：建索引 + 冒烟 | 切块建索引、不启服务跑一次检索 |
| `rag/eval/` | 评测、对比实验、报告 | 85 题评测、多轮 / 拒答评测、重排 A/B、扫参数 |
| `rag/probe/` | 只读探针与体检（查归因、定阈值用） | 指标变了找原因、给阈值找数据 |
| `load/` | k6 压测（`baseline.js` + `results/`） | 性能基线（报告见 `docs/loadtest-report.md`） |

## dev/ —— 日常命令

| 文件 | 用途 |
|---|---|
| `test` | `poetry run pytest tests/ -v` |
| `format` | black + isort + autoflake（只作用于 `app` / `tests`） |
| `run_dev.bat` | `uvicorn --reload --host 0.0.0.0 --port 18000` |

## data/ —— 内容与数据维护

| 文件 | 用途 |
|---|---|
| `import_notes.py` | 把 Markdown 笔记导入 `articles`（简介读 `data/article_descriptions.json`、标签读 `data/article_tags.json`）；导入时写 article_revisions 版本快照（内容不变不建新版） |
| `classify_lessons.py` | 按 slug 前缀把文章归位到系列（`collection_id` / `lesson_no` / `lesson_sub`） |
| `backfill_tags.py` | 按 `data/article_tags.json` 回填 `tags` / `articles_to_tags`，并清 `articles:*` 缓存 |
| `set_visibility.py` | 按 slug 标公开 / 仅登录可见（`is_public`），并清文章缓存 |
| `parse_lesson_structure.py` | 解析教案 Markdown 的元数据/小节/引用与检查点，写入 `lesson_meta` / `lesson_checkpoints`，并抽 `lesson_edges` 引用边与课表相邻边 |
| `import_benchmarks.py` | 把 `eval_results/*.json` 与 `scripts/load/results/*.json` 导入 `eval_runs` / `eval_items` / `loadtest_runs`（幂等；失败压测跳过） |

## rag/ —— 建索引与冒烟

| 文件 | 用途 |
|---|---|
| `rag_index.py` | 切块 + 向量化写入 `rag_chunks`（SQL 里排除 `seed-%` / `test-page-%`） |
| `rag_smoke.py` | 不启服务，直接跑一次混合检索 |

## rag/eval/ —— 评测、对比实验与报告

| 文件 | 用途 |
|---|---|
| `rag_eval.py` | 85 题分层评测（R@5 / R@30 / MRR@10；`--rerank` 开重排；`--dump` / `--baseline` 逐题对比） |
| `rag_eval_matrix.py` | 四组对比：全库 / 单篇 × 重排 开 / 关 |
| `rag_multi_eval.py` | 多轮评测：不重写 vs 重写 |
| `rag_refusal_eval.py` | 拒答评测（15 道拒答 + 85 道有答案） |
| `eval_check.py` | 校验评测集（slug 存在、无重复、多轮 history 合法） |
| `rag_report.py` | 一条命令打出检索层关键数字 |
| `rag_rerank_ab.py` | 重排 A/B：同一批候选，只换喂给重排的文本 |
| `rag_rerank_sweep.py` | 扫 `RERANK_MAX_CHARS`：同一套题改喂重排的字数 |

> 评测 dump 的相对路径统一落在仓库根 `eval_results/`（已在 `.gitignore`）；`--baseline` 相对路径也按该目录解析；绝对路径原样使用。
> 这些 dump 由 `scripts/data/import_benchmarks.py` 汇总进 `eval_runs` / `eval_items`，供 `/api/benchmarks` 与 `/lab/benchmarks` 读取。

## rag/probe/ —— 只读探针与体检

| 文件 | 用途 |
|---|---|
| `rag_probe_route.py` | 探针 ①：两路召回各自在哪一路掉 |
| `rag_probe_cosine.py` | 探针 ②：问题离正确答案多远（只看向量） |
| `rag_probe_granularity.py` | 探针 ③：离「块」近还是离「块里的某句」近 |
| `rag_candidate_check.py` | 体检：每道题有几篇不同文章进了重排 |
| `rag_route_check.py` | 体检：两路召回各贡献了什么 |
| `rag_escape_probe.py` | 越界指路：分数分布与第二跳会指到哪一课 |
| `rag_scope_probe.py` | 单篇检索探针（配额 vs 单篇） |
| `rag_chat_check.py` | 三种 query 的检索对比（多轮改写） |
| `rag_score_dist.py` | top1 重排分分布（给 `rag_rerank_min_score` 定值用） |
| `rerank_window_probe.py` | 量交叉编码器真正能看见多少字 |

## load/ —— 压测

`baseline.js`（k6；`WORKLOAD=list_anon|list_auth|detail|mix`）＋ `results/`（逐轮 JSON，已 gitignore）。
报告：`docs/loadtest-report.md`。结果 JSON 由 scripts/data/import_benchmarks.py 汇总进 loadtest_runs。
