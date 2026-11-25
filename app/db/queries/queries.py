import pathlib

import aiosql

# SQL 文件所在目录
_sql_dir = pathlib.Path(__file__).parent / "sql"

# 加载所有 .sql 文件中的查询（显式指定 UTF-8，避免 Windows GBK 编码问题）
#
# ⚠️ aiosql 必须锁在 <14（pyproject 已约束），原因：
#   ① 14.x 起，多行查询（SELECT）从"协程返回 list"改成"异步生成器"，
#      本仓库所有调用点都是 `rows = await queries.xxx(...)`，会直接抛
#      TypeError: 'async_generator' object can't be awaited。
#   ② 15.0 又加了 mandatory_parameters=True，要求 `-- name:` 后写参数列表，
#      而本项目 15 条 SQL 都是 `-- name: xxx^` 的省略写法。
# 停 13.4 是这两个断点的共同上游。
queries = aiosql.from_path(_sql_dir, driver_adapter="asyncpg", encoding="utf-8")
