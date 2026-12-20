"""add article_revisions

Revision ID: 48f313da9efc
Revises: 5b7f986795ea
Create Date: 2026-12-20 10:12:09.140594

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "48f313da9efc"
down_revision: Union[str, Sequence[str], None] = "5b7f986795ea"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """教案版本快照：只追加、不覆盖；一篇文章一版本一行。"""
    op.create_table(
        "article_revisions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("article_id", sa.Integer(), nullable=False),
        sa.Column("slug", sa.String(length=255), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("description", sa.String(length=500), nullable=False, server_default=""),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("char_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("added_lines", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("removed_lines", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("note", sa.String(length=255), nullable=False, server_default=""),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(["article_id"], ["articles.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("article_id", "version", name="uq_article_revisions_article_version"),
    )
    op.create_index("ix_article_revisions_slug", "article_revisions", ["slug"])
    op.create_index("ix_article_revisions_created_at", "article_revisions", ["created_at"])


def downgrade() -> None:
    """回滚：先删两个索引，再删表（版本历史会丢，属于派生态可重建）"""
    op.drop_index("ix_article_revisions_created_at", table_name="article_revisions")
    op.drop_index("ix_article_revisions_slug", table_name="article_revisions")
    op.drop_table("article_revisions")
