from fastapi import APIRouter

from app.api.routes import authentication
from app.api.routes import benchmarks as benchmarks_routes
from app.api.routes import collections as collections_routes
from app.api.routes import graph as graph_routes
from app.api.routes import hello, items
from app.api.routes import lessons as lessons_routes
from app.api.routes import progress as progress_routes
from app.api.routes import rag as rag_routes
from app.api.routes import updates as updates_routes
from app.api.routes import users
from app.api.routes.articles import articles_summary
from app.api.routes.articles.articles_common import router as articles_common_router
from app.api.routes.articles.articles_resource import router as articles_router
from app.api.routes.comments import router as comments_router
from app.api.routes.demo import session as session_demo
from app.api.routes.demo.cache import router as demo_cache_router
from app.api.routes.demo.cache_stats import router as demo_cache_stats_router
from app.api.routes.demo.tasks import router as demo_tasks_router
from app.api.routes.demo.websocket import router as demo_websocket_router
from app.api.routes.profiles import router as profiles_router
from app.api.routes.tags import router as tags_router
from app.core.config import get_app_settings

router = APIRouter(prefix="/api")
settings = get_app_settings()

# 挂载各模块路由
router.include_router(hello.router, tags=["system"])
router.include_router(authentication.router)
router.include_router(users.router)
router.include_router(items.router)
router.include_router(articles_router, tags=["articles"], prefix="/articles")
router.include_router(articles_common_router, prefix="/articles")
router.include_router(tags_router)
router.include_router(profiles_router, tags=["profiles"], prefix="/profiles")
router.include_router(comments_router, tags=["comments"], prefix="/articles/{slug}/comments")
router.include_router(articles_summary.router, prefix="/articles", tags=["articles"])
router.include_router(rag_routes.router, prefix="/rag", tags=["rag"])
router.include_router(collections_routes.router)
router.include_router(progress_routes.router)
router.include_router(lessons_routes.router)
router.include_router(updates_routes.router)
router.include_router(benchmarks_routes.router)
router.include_router(graph_routes.router)

# ★ 能力层（第 08 课）：学习用的演示路由公网下架（DEMO_ROUTES_ENABLED=false）
if settings.demo_routes_enabled:
    router.include_router(demo_cache_stats_router, tags=["demo"], prefix="/cache")
    router.include_router(demo_cache_router, tags=["demo"], prefix="/cache")
    router.include_router(demo_tasks_router, tags=["demo"], prefix="/tasks")
    router.include_router(demo_websocket_router, tags=["demo"], prefix="/ws")
    router.include_router(session_demo.router, prefix="/demo")
