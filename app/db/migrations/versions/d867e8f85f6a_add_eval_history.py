"""add eval history

Revision ID: d867e8f85f6a
Revises: 48f313da9efc
Create Date: 2026-12-20 20:27:11.938655

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d867e8f85f6a"
down_revision: Union[str, Sequence[str], None] = "48f313da9efc"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """评测与压测历史：eval_runs 一次跑一行、eval_items 一题一行、loadtest_runs 一次压测一行。"""
    op.create_table(
        "eval_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("source_file", sa.String(length=255), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("question_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("recall_at_5", sa.Float(), nullable=False, server_default="0"),
        sa.Column("recall_at_30", sa.Float(), nullable=False, server_default="0"),
        sa.Column("mrr_at_10", sa.Float(), nullable=False, server_default="0"),
        sa.Column("source_hash", sa.String(length=64), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "imported_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint("source_file", name="uq_eval_runs_source_file"),
    )
    op.create_index("ix_eval_runs_recorded_at", "eval_runs", ["recorded_at"])

    op.create_table(
        "eval_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("run_id", sa.Integer(), nullable=False),
        sa.Column("q", sa.Text(), nullable=False),
        sa.Column("q_type", sa.String(length=16), nullable=False, server_default="legacy"),
        sa.Column("rank", sa.Integer(), nullable=False, server_default="0"),
        sa.ForeignKeyConstraint(["run_id"], ["eval_runs.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("run_id", "q", name="uq_eval_items_run_q"),
    )
    op.create_index("ix_eval_items_run_type", "eval_items", ["run_id", "q_type"])

    op.create_table(
        "loadtest_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("source_file", sa.String(length=255), nullable=False),
        sa.Column("workload", sa.String(length=32), nullable=False),
        sa.Column("vus", sa.Integer(), nullable=False),
        sa.Column("think_time", sa.Float(), nullable=False, server_default="0"),
        sa.Column("page_limit", sa.Integer(), nullable=False, server_default="20"),
        sa.Column("qps", sa.Float(), nullable=False, server_default="0"),
        sa.Column("failed_rate", sa.Float(), nullable=False, server_default="0"),
        sa.Column("p50_ms", sa.Float(), nullable=False, server_default="0"),
        sa.Column("p95_ms", sa.Float(), nullable=False, server_default="0"),
        sa.Column("p99_ms", sa.Float(), nullable=False, server_default="0"),
        sa.Column("max_ms", sa.Float(), nullable=False, server_default="0"),
        sa.Column("total_requests", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("source_hash", sa.String(length=64), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "imported_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint("source_file", name="uq_loadtest_runs_source_file"),
    )
    op.create_index("ix_loadtest_runs_recorded_at", "loadtest_runs", ["recorded_at"])
    op.create_index("ix_loadtest_runs_workload", "loadtest_runs", ["workload"])


def downgrade() -> None:
    """回滚：先删子表 eval_items，再删两张 run 表（历史可从 JSON 重新导入）"""
    op.drop_index("ix_loadtest_runs_workload", table_name="loadtest_runs")
    op.drop_index("ix_loadtest_runs_recorded_at", table_name="loadtest_runs")
    op.drop_table("loadtest_runs")
    op.drop_index("ix_eval_items_run_type", table_name="eval_items")
    op.drop_table("eval_items")
    op.drop_index("ix_eval_runs_recorded_at", table_name="eval_runs")
    op.drop_table("eval_runs")
