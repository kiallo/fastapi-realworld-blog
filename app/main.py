from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncGenerator

import asyncpg
from fastapi import FastAPI, HTTPException, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from loguru import logger
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from app.api.routes.api import router as api_router
from app.core.config import get_app_settings
from app.core.middleware import LoggingMiddleware, TimingMiddleware
from app.core.observability import ObservabilityMiddleware
from app.core.responses import UTF8JSONResponse
from app.services.rag.answer import build_answer_service
from app.services.summary import build_summary_service


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """
    应用生命周期管理（替代已弃用的 on_event）

    yield 之前 = 启动逻辑（startup）
    yield 之后 = 关闭逻辑（shutdown）
    """
    # --- 启动 ---
    settings = app.state.settings
    logger.info("正在连接数据库...")
    try:
        pool = await asyncpg.create_pool(
            dsn=str(settings.database_url),
            min_size=2,
            max_size=10,
        )
        app.state.pool = pool
        logger.info("数据库连接池已就绪")
    except Exception as e:
        # ★ 生产环境 fail fast：宁可启动失败让编排系统重启，
        #   也不要带着一个坏掉的依赖假装健康（问题 ⑤）
        if settings.db_fail_fast:
            logger.error(f"数据库连接失败，启动中止: {e}")
            raise
        logger.warning(f"数据库连接失败，跳过（开发模式，仅 /health 会报 down）: {e}")
        app.state.pool = None

    summary_service = build_summary_service(settings)
    app.state.summary_service = summary_service

    answer_service = build_answer_service(settings)
    app.state.answer_service = answer_service

    yield  # 应用在此处运行，处理请求

    if summary_service is not None:
        await summary_service.aclose()

    if answer_service is not None:
        await answer_service.aclose()

    # --- 关闭 ---
    logger.info("正在关闭数据库连接...")
    if hasattr(app.state, "pool") and app.state.pool is not None:
        await app.state.pool.close()
    logger.info("数据库连接已关闭")


def get_application() -> FastAPI:
    """
    应用工厂函数

    为什么用工厂函数？
    1. 测试隔离：每个测试用例获得全新的 App 实例
    2. 多环境：dev/prod/test 自然切换
    3. 延迟初始化：不是导入时立即创建，而是显式调用时才创建
    """
    from fastapi.exceptions import RequestValidationError
    from starlette.exceptions import HTTPException as StarletteHTTPException

    from app.api.errors.http_error import http_error_handler
    from app.api.errors.validation_error import http422_error_handler

    # ① 获取配置
    settings = get_app_settings()

    # ② 配置日志
    settings.configure_logging()

    # ③ 创建 FastAPI 实例（绑定生命周期）
    # ★ 显式声明 charset：Windows 的 PS 5.1 只有看到 charset 才会按 UTF-8 解码
    application = FastAPI(
        lifespan=lifespan,
        default_response_class=UTF8JSONResponse,
        **settings.fastapi_kwargs,
    )

    # 把配置挂到 app.state 上（方便各模块访问）
    application.state.settings = settings

    # ④ 添加中间件
    #
    # ⚠️ Starlette 的 add_middleware 是 insert(0)：**后加的在最外层**。
    #    执行顺序 = 注册顺序的倒序。
    #
    #    所以 Observability 必须**最后**注册，它才能在最外层：
    #      请求 → [Observability] → [Logging] → [Timing] → [CORS] → 路由
    #
    #    代价说清楚：它在 CORS 外面，所以 500 响应不会带 CORS 头。
    #    浏览器本来也读不到 500 的响应体，这个取舍是划算的。
    application.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],  # 开发阶段允许所有来源
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    application.add_middleware(TimingMiddleware)
    application.add_middleware(LoggingMiddleware)
    application.add_middleware(ObservabilityMiddleware)  # ← 最后加 = 最外层

    # ⑤ /metrics —— 给 Prometheus 抓的
    #
    # 不用 app.mount("/metrics", make_asgi_app())：
    #   1. mount 会多一层路由匹配，且 make_asgi_app 拿的是全局默认 REGISTRY，
    #      将来做多进程（PROMETHEUS_MULTIPROC_DIR）时要换 registry，mount 的写法改不动；
    #   2. 一个普通 GET 路由更好测（tests 里 client.get 就行）。
    @application.get("/metrics", include_in_schema=False)
    async def metrics() -> Response:
        return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)

    # ⑥ 挂载路由
    application.include_router(api_router)

    # ⑥.5 托管前端构建产物（第 08 课）：公网只开 18000 一个端口，一条隧道就够
    if settings.frontend_dist_dir:
        dist = Path(settings.frontend_dist_dir)
        if (dist / "index.html").is_file():
            assets = dist / "assets"
            if assets.is_dir():
                application.mount("/assets", StaticFiles(directory=assets), name="assets")

            @application.get("/{full_path:path}", include_in_schema=False)
            async def serve_spa(full_path: str) -> FileResponse:
                # /api、/docs、/metrics 有各自的路由；没匹配到就是真 404，不能回 index.html
                first = full_path.split("/", 1)[0]
                if first in {"api", "docs", "redoc", "openapi.json", "metrics"}:
                    raise HTTPException(status_code=404, detail="Not Found")
                candidate = (dist / full_path).resolve()
                if full_path and candidate.is_file() and dist.resolve() in candidate.parents:
                    return FileResponse(candidate)
                return FileResponse(dist / "index.html", headers={"Cache-Control": "no-cache"})

    # ⑦ 注册异常处理器
    application.add_exception_handler(StarletteHTTPException, http_error_handler)  # type: ignore
    application.add_exception_handler(RequestValidationError, http422_error_handler)  # type: ignore

    return application


# uvicorn 入口：uvicorn app.main:app
app = get_application()
