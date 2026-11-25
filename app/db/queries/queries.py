import pathlib

import aiosql

# SQL 文件所在目录
_sql_dir = pathlib.Path(__file__).parent / "sql"

# 加载所有 .sql 文件中的查询（显式指定 UTF-8，避免 Windows GBK 编码问题）
#
# mandatory_parameters=False：aiosql 15 默认要求每个 -- name: 后面写参数列表，
# 而本项目 15 条 SQL 用的是省略写法（参数由 SQL 里的 :name 占位符推断）。
# 关掉这个开关即可沿用旧行为；函数签名仍由 :name 推断，不影响调用。
queries = aiosql.from_path(
    _sql_dir,
    driver_adapter="asyncpg",
    encoding="utf-8",
    mandatory_parameters=False,
)
