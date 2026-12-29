"""initial schema

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-29
"""

from alembic import op

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS api_keys (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            key_hash TEXT NOT NULL UNIQUE,
            key_prefix VARCHAR(8) NOT NULL,
            name VARCHAR(255) NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            is_active BOOLEAN NOT NULL DEFAULT true
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS connections (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            api_key_id UUID NOT NULL REFERENCES api_keys(id) ON DELETE CASCADE,
            name VARCHAR(255) NOT NULL,
            connector_type VARCHAR(50) NOT NULL,
            encrypted_config TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            is_active BOOLEAN NOT NULL DEFAULT true
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_catalog (
            connection_id UUID PRIMARY KEY
                REFERENCES connections(id) ON DELETE CASCADE,
            schema_xml TEXT NOT NULL,
            introspected_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS query_history (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            api_key_id UUID NOT NULL
                REFERENCES api_keys(id) ON DELETE CASCADE,
            connection_id UUID
                REFERENCES connections(id) ON DELETE SET NULL,
            natural_language_query TEXT NOT NULL,
            generated_sql TEXT NOT NULL,
            row_count INTEGER,
            is_saved BOOLEAN NOT NULL DEFAULT false,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS usage_events (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            api_key_id UUID NOT NULL
                REFERENCES api_keys(id) ON DELETE CASCADE,
            model VARCHAR(100) NOT NULL,
            input_tokens INTEGER NOT NULL DEFAULT 0,
            output_tokens INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_connections_api_key "
        "ON connections(api_key_id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_query_history_lookup "
        "ON query_history(api_key_id, connection_id, created_at DESC)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_usage_events_lookup "
        "ON usage_events(api_key_id, created_at)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS usage_events")
    op.execute("DROP TABLE IF EXISTS query_history")
    op.execute("DROP TABLE IF EXISTS schema_catalog")
    op.execute("DROP TABLE IF EXISTS connections")
    op.execute("DROP TABLE IF EXISTS api_keys")
