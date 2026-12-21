"""add lesson_edges

Revision ID: 22c4fe231051
Revises: d867e8f85f6a
Create Date: 2026-12-21 16:07:24.456109

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "22c4fe231051"
down_revision: Union[str, Sequence[str], None] = "d867e8f85f6a"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """课程图谱边：src→dst 有向边；relation 区分引用/课表相邻，weight 是提及次数。"""
    op.create_table(
        "lesson_edges",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("src_slug", sa.String(length=255), nullable=False),
        sa.Column("dst_slug", sa.String(length=255), nullable=False),
        sa.Column("relation", sa.String(length=32), nullable=False),
        sa.Column("weight", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("evidence", sa.String(length=500), nullable=False, server_default=""),
        sa.Column(
            "parsed_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(["src_slug"], ["articles.slug"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["dst_slug"], ["articles.slug"], ondelete="CASCADE"),
        sa.UniqueConstraint(
            "src_slug", "dst_slug", "relation", name="uq_lesson_edges_src_dst_relation"
        ),
    )
    op.create_index("ix_lesson_edges_src", "lesson_edges", ["src_slug"])
    op.create_index("ix_lesson_edges_dst", "lesson_edges", ["dst_slug"])
    op.create_index("ix_lesson_edges_relation", "lesson_edges", ["relation"])


def downgrade() -> None:
    """回滚：删索引与表（边可从教案 Markdown 重新解析）"""
    op.drop_index("ix_lesson_edges_relation", table_name="lesson_edges")
    op.drop_index("ix_lesson_edges_dst", table_name="lesson_edges")
    op.drop_index("ix_lesson_edges_src", table_name="lesson_edges")
    op.drop_table("lesson_edges")
