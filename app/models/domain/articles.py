import datetime
from typing import List, Optional

from app.models.common import DateTimeModelMixin, IDModelMixin
from app.models.domain.rwmodel import RWModel


class Article(IDModelMixin, DateTimeModelMixin, RWModel):
    """文章 Domain 模型"""

    slug: str
    title: str
    description: str
    body: str
    tags: List[str] = []
    author: "Profile"  # 前向引用，定义在 profiles.py 中
    favorited: bool = False
    favorites_count: int = 0
    # 内容层开关：False = 仅登录可见（匿名 404）。默认 True，兼容旧缓存/旧测试数据
    is_public: bool = True


# 解决循环引用
from app.models.domain.profiles import Profile  # noqa: E402

Article.model_rebuild()
