"""add rag chunks

Revision ID: 02defe520873
Revises: 28ad94a24edf
Create Date: 2026-11-25 16:06:09.783481

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "02defe520873"
down_revision: Union[str, Sequence[str], None] = "28ad94a24edf"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "rag_chunks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "article_id",
            sa.Integer(),
            sa.ForeignKey("articles.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("slug", sa.String(length=255), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("author", sa.String(length=50), nullable=False),
        sa.Column("heading", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("ord", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("search_text", sa.Text(), nullable=False),
        sa.Column("embedding", postgresql.ARRAY(sa.Float()), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index("ix_rag_chunks_article", "rag_chunks", ["article_id"])
    # 中文关键词检索：对分好词的空格串建 GIN 索引
    op.execute(
        "CREATE INDEX ix_rag_chunks_fts ON rag_chunks "
        "USING GIN (to_tsvector('simple', search_text))"
    )


def downgrade() -> None:
    op.drop_index("ix_rag_chunks_fts", table_name="rag_chunks")
    op.drop_index("ix_rag_chunks_article", table_name="rag_chunks")
    op.drop_table("rag_chunks")
