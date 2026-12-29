"""add observability fields

Revision ID: 0002_observability
Revises: 0001_initial
Create Date: 2026-12-29
"""

from alembic import op

revision = "0002_observability"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # query_history：可观测字段
    op.execute(
        "ALTER TABLE query_history "
        "ADD COLUMN IF NOT EXISTS trace_id TEXT"
    )
    op.execute(
        "ALTER TABLE query_history "
        "ADD COLUMN IF NOT EXISTS latency_ms INTEGER"
    )
    op.execute(
        "ALTER TABLE query_history "
        "ADD COLUMN IF NOT EXISTS error_type VARCHAR(50)"
    )
    op.execute(
        "ALTER TABLE query_history "
        "ADD COLUMN IF NOT EXISTS status VARCHAR(20)"
    )
    op.execute(
        "ALTER TABLE query_history "
        "ADD COLUMN IF NOT EXISTS tool_calls INTEGER NOT NULL DEFAULT 0"
    )
    # generated_sql 允许为空：失败（无 SQL 生成）时也能记录
    op.execute(
        "ALTER TABLE query_history "
        "ALTER COLUMN generated_sql DROP NOT NULL"
    )

    # usage_events：可观测字段
    op.execute(
        "ALTER TABLE usage_events "
        "ADD COLUMN IF NOT EXISTS trace_id TEXT"
    )
    op.execute(
        "ALTER TABLE usage_events "
        "ADD COLUMN IF NOT EXISTS latency_ms INTEGER"
    )
    op.execute(
        "ALTER TABLE usage_events "
        "ADD COLUMN IF NOT EXISTS error_type VARCHAR(50)"
    )

    # trace_id 索引：按 trace 查询完整链路
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_query_history_trace_id "
        "ON query_history(trace_id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_usage_events_trace_id "
        "ON usage_events(trace_id)"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE query_history "
        "DROP COLUMN IF EXISTS tool_calls"
    )
    op.execute(
        "ALTER TABLE query_history "
        "DROP COLUMN IF EXISTS status"
    )
    op.execute(
        "ALTER TABLE query_history "
        "DROP COLUMN IF EXISTS error_type"
    )
    op.execute(
        "ALTER TABLE query_history "
        "DROP COLUMN IF EXISTS latency_ms"
    )
    op.execute(
        "ALTER TABLE query_history "
        "DROP COLUMN IF EXISTS trace_id"
    )
    op.execute(
        "ALTER TABLE usage_events "
        "DROP COLUMN IF EXISTS error_type"
    )
    op.execute(
        "ALTER TABLE usage_events "
        "DROP COLUMN IF EXISTS latency_ms"
    )
    op.execute(
        "ALTER TABLE usage_events "
        "DROP COLUMN IF EXISTS trace_id"
    )
