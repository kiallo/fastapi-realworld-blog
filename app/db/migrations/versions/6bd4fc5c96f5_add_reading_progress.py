"""add reading_progress

Revision ID: 6bd4fc5c96f5
Revises: 4778d1e2a2d8
Create Date: 2026-12-15 16:29:11.325858

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "6bd4fc5c96f5"
down_revision: Union[str, Sequence[str], None] = "4778d1e2a2d8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """一人一篇一行；复合主键 = 天生幂等，不需要再给 id

    ★ 照 favorites 表抄的：`(user_id, article_id)` 做复合主键，
      好处有三个——
      ① 不需要额外的 id 列，也不会有重复行；
      ② `ON CONFLICT (user_id, article_id)` 直接就是 upsert；
      ③ 主键自带索引，"查某人所有进度"不用再建索引。
    """
    op.create_table(
        "reading_progress",
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("article_id", sa.Integer(), nullable=False),
        sa.Column("heading", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["article_id"], ["articles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "article_id"),
    )


def downgrade() -> None:
    """回滚：只有一张表，直接删

    数据会丢——进度是可再生的（重读一遍就有），所以这里不需要备份判断。
    """
    op.drop_table("reading_progress")
