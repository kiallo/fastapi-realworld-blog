"""add collections

Revision ID: 4778d1e2a2d8
Revises: 02defe520873
Create Date: 2026-12-10 20:01:22.663646

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "4778d1e2a2d8"
down_revision: Union[str, Sequence[str], None] = "02defe520873"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """建系列表，并给 articles 加三个归位字段"""
    op.create_table(
        "collections",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("slug", sa.String(length=64), nullable=False, unique=True),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("intro", sa.Text(), nullable=False, server_default=""),
        sa.Column("ord", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("articles", sa.Column("collection_id", sa.Integer(), nullable=True))
    op.add_column("articles", sa.Column("lesson_no", sa.Integer(), nullable=True))
    op.add_column(
        "articles",
        sa.Column("lesson_sub", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_foreign_key(
        "fk_articles_collection",
        "articles",
        "collections",
        ["collection_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_articles_collection", "articles", ["collection_id"])

    op.execute("""
        INSERT INTO collections (slug, title, intro, ord) VALUES
        ('fullstack', '全栈开发与计算机基础', '从 FastAPI 到 Vue3，再到 Linux 部署与计算机基础', 0),
        ('ai-eng', 'AI 应用工程', '流式输出、结构化输出、Embedding、RAG', 1),
        ('project-ext', '项目扩展', '压测、RBAC、异步任务，以及对应的复盘', 2),
        ('rag', 'RAG 检索与生成', '从检索层写到描述题归因', 3);
        """)


def downgrade() -> None:
    """回滚：先拆索引和外键，再删列，最后删表（顺序反了会报依赖错误）"""
    op.drop_index("ix_articles_collection", table_name="articles")
    op.drop_constraint("fk_articles_collection", "articles", type_="foreignkey")
    op.drop_column("articles", "lesson_sub")
    op.drop_column("articles", "lesson_no")
    op.drop_column("articles", "collection_id")
    op.drop_table("collections")
