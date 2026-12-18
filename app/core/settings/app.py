import logging
import sys
from typing import Optional

from loguru import logger
from pydantic import PostgresDsn, SecretStr
from pydantic_settings import SettingsConfigDict

from app.core.logging import setup_logging
from app.core.settings.base import AppEnvTypes, BaseAppSettings


class AppSettings(BaseAppSettings):
    """应用配置 — 所有环境通用 + 各自覆盖"""

    # ===== FastAPI 基础配置 =====
    debug: bool = True
    docs_url: str = "/docs"
    openapi_prefix: str = ""
    openapi_url: str = "/openapi.json"
    redoc_url: str = "/redoc"
    title: str = "RealWorld Blog API"
    version: str = "0.1.0"

    # ===== 数据库配置 =====
    database_url: PostgresDsn = "postgresql://postgres:postgres@localhost:5432/postgres"  # type: ignore

    # 启动时连不上数据库怎么办？
    # False（开发）：打条警告照样启动 —— 数据库没开也能看 Swagger
    # True （生产）：直接抛异常退出（fail fast）—— 宁可起不来，
    #               也不要带着一个坏掉的依赖假装健康（见第 9 部分问题 ⑤）
    db_fail_fast: bool = False

    # ===== Redis 配置 =====
    redis_host: str = "localhost"
    redis_port: int = 6379
    redis_db: int = 0
    redis_password: Optional[str] = None  # 如果 Redis 设置了密码

    # ===== JWT 认证配置 =====
    secret_key: SecretStr = SecretStr("dev-secret-key-change-in-production")
    jwt_token_prefix: str = "Token"
    access_token_expire_minutes: int = 60 * 24 * 7  # 一周

    # ===== LLM 配置 =====
    # 没有配 key 时，摘要接口返回 503，不影响其他接口启动
    llm_api_key: Optional[SecretStr] = None
    llm_base_url: str = "https://api.deepseek.com"
    llm_model: str = "deepseek-flash"
    llm_timeout_seconds: float = 20.0
    llm_max_input_chars: int = 6000
    # ===== RAG 生成层（第 32 课新增）=====
    # 重排开关：接口不传 rerank 参数时用这个默认值。
    # ⚠️ 别随手翻成 False：05 的越界判定把重排分数当"像不像"的尺子
    #    （rag_escape_scope_min_score 0.10 / rag_escape_global_min_score 0.25）；
    #    关掉后分数退回 RRF 的 0.0164，on-topic 与 off-topic 都是它，面板会全判「没讲」。
    #    评测证明重排净收益 0（docs/rag-eval-conclusion.md）——要关，先按那份文档换尺子。
    rag_rerank_enabled: bool = True
    # 拒答阈值。0.0 = 不过滤（只拦"无命中"）。
    rag_rerank_min_score: float = 0.0  # 本机实测两组重叠，保持 0.0（第 2 层不过滤）
    # ===== 越界指路（第 05 课新增）=====
    # 关掉就回到 04 的行为：分数再低也把块喂给模型，让它自己说"没有"。
    rag_escape_enabled: bool = True
    # 第一跳（单篇）低于它 → 判「这一篇没讲」。空档在 0.066 / 0.213 之间。
    rag_escape_scope_min_score: float = 0.10
    # 第二跳（全库）低于它 → 判「全库也没有」，不给指路按钮。空档在 0.014 / 0.322 之间。
    rag_escape_global_min_score: float = 0.25
    rag_answer_min_confidence: float = 0.4
    # 塞进 prompt 的上下文字符上限。1 个汉字 ≈ 1 token，4000 字约 4000 token。
    rag_answer_max_context_chars: int = 4000
    # 单价：元 / 百万 token。填 0 时成本只算 token、不算钱（避免打印一个假金额）。
    # 具体数字去模型官网的定价页查，别抄别人的博客。
    rag_cost_input_per_mtok: float = 0.0
    rag_cost_output_per_mtok: float = 0.0

    # ===== 问答兜底（第 09 课新增）=====
    # 每个 IP 每分钟最多问多少次（三个 RAG 接口共用一个桶）；0 = 不限流
    rag_rate_limit_per_minute: int = 10
    # 全站每天最多进门生成多少次（/rag/answer 与 /rag/answer/stream）；0 = 不限额
    rag_daily_quota: int = 200

    # ===== 公网只读站（第 08 课新增）=====
    # 学习用的演示路由（/api/cache、/api/tasks、/api/ws、/api/demo）。
    # 公网部署时在 .env 里设 false：它们没有业务价值，其中 /api/cache/clear 还会 flushdb
    demo_routes_enabled: bool = True

    # 前端 `npm run build` 的产物目录（vite 的 dist）。留空 = 不托管前端。
    # 配了之后：/api 等后端路由不变，/assets 走静态文件，其余 GET 回 index.html（SPA）
    frontend_dist_dir: Optional[str] = None

    # ===== 日志配置 =====
    logging_level: int = logging.INFO
    loggers: tuple[str, ...] = ("uvicorn", "uvicorn.error", "uvicorn.access")

    # ===== 可观测性（本课新增）=====
    # 结构化日志落哪个文件。设成 None 就不落盘（比如跑测试时）。
    log_json_path: Optional[str] = "logs/app.jsonl"

    # ===== 组合属性 — 不存 .env，由其他字段计算得出 =====

    @property
    def fastapi_kwargs(self) -> dict:
        """生成 FastAPI() 初始化参数，实现环境和框架解耦"""
        return {
            "debug": self.debug,
            "docs_url": self.docs_url,
            "title": self.title,
            "version": self.version,
        }

    def configure_logging(self) -> None:
        """配置日志 — 使用 InterceptHandler 统一接管"""
        setup_logging(
            log_level=self.logging_level,
            loggers=self.loggers,
            json_log_path=self.log_json_path,
        )


class DevAppSettings(AppSettings):
    """开发环境配置"""

    debug: bool = True
    title: str = "RealWorld Blog API [DEV]"
    logging_level: int = logging.DEBUG


class ProdAppSettings(AppSettings):
    """生产环境配置"""

    debug: bool = False
    title: str = "RealWorld Blog API"
    logging_level: int = logging.WARNING
    # 生产环境必须通过环境变量设置 secret_key 和 database_url！
    db_fail_fast: bool = True  # 连不上数据库就别启动，交给编排系统重启


class TestAppSettings(AppSettings):
    """测试环境配置：独立库 + 独立 Redis DB，且不吃 .env"""

    debug: bool = True
    title: str = "RealWorld Blog API [TEST]"
    database_url: PostgresDsn = "postgresql://postgres:testpass@127.0.0.1:15433/realworld_test"  # type: ignore
    # Windows 上 localhost 会先解析到 ::1，而 Docker 只映射了 127.0.0.1；
    # redis-py 在 ::1 上超时后不会回退，所以测试必须显式写 IPv4。
    redis_host: str = "127.0.0.1"
    # ★ 宿主端口 16379，和 docker-compose.yml / override 的映射一致（避开 Windows 保留段）
    redis_port: int = 16379
    redis_db: int = 15
    secret_key: SecretStr = SecretStr("test-secret-key")
    logging_level: int = logging.DEBUG
    log_json_path: Optional[str] = None

    # .env 里有 DATABASE_URL，会覆盖上面的默认值 —— 测试配置必须自洽
    model_config = SettingsConfigDict(env_file=None, extra="ignore")
