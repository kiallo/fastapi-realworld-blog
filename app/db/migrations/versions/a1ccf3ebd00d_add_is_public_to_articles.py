"""add is_public to articles

Revision ID: a1ccf3ebd00d
Revises: 6bd4fc5c96f5
Create Date: 2026-12-17 15:12:00.297478

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a1ccf3ebd00d"
down_revision: Union[str, Sequence[str], None] = "6bd4fc5c96f5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """内容层开关：默认 True = 现有文章全部公开，迁移本身不改变可见性"""
    op.add_column(
        "articles",
        sa.Column("is_public", sa.Boolean(), nullable=False, server_default=sa.text("true")),
    )


def downgrade() -> None:
    """回滚：删掉列（哪些文章被标过私密的信息会丢）"""
    op.drop_column("articles", "is_public")
