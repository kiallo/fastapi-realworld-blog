"""add lesson structure

Revision ID: 5b7f986795ea
Revises: a1ccf3ebd00d
Create Date: 2026-12-19 20:08:06.314296

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "5b7f986795ea"
down_revision: Union[str, Sequence[str], None] = "a1ccf3ebd00d"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """教案结构化底座：lesson_meta（1 篇 1 行）+ lesson_checkpoints（1 个复选框 1 行）"""
    op.create_table(
        "lesson_meta",
        sa.Column("article_id", sa.Integer(), nullable=False),
        sa.Column("slug", sa.String(length=255), nullable=False),
        sa.Column("char_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("section_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("checkpoint_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reference_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("source_path", sa.String(length=512), nullable=False, server_default=""),
        sa.Column("content_hash", sa.String(length=64), nullable=False, server_default=""),
        sa.Column(
            "parsed_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(["article_id"], ["articles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("article_id"),
        sa.UniqueConstraint("slug", name="uq_lesson_meta_slug"),
    )
    op.create_table(
        "lesson_checkpoints",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("article_id", sa.Integer(), nullable=False),
        sa.Column("slug", sa.String(length=255), nullable=False),
        sa.Column("checkpoint_key", sa.String(length=24), nullable=False),
        sa.Column("section", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("text", sa.String(length=500), nullable=False),
        sa.ForeignKeyConstraint(["article_id"], ["articles.id"], ondelete="CASCADE"),
        sa.UniqueConstraint(
            "article_id", "checkpoint_key", name="uq_lesson_checkpoints_article_key"
        ),
        sa.UniqueConstraint("article_id", "ordinal", name="uq_lesson_checkpoints_article_ordinal"),
    )
    op.create_index("ix_lesson_checkpoints_slug", "lesson_checkpoints", ["slug"])


def downgrade() -> None:
    """回滚：先删检查点表（连同它的 slug 索引），再删元数据表"""
    op.drop_index("ix_lesson_checkpoints_slug", table_name="lesson_checkpoints")
    op.drop_table("lesson_checkpoints")
    op.drop_table("lesson_meta")
