"""Share conservative NVIDIA account pacing across embedding and generation.

Revision ID: 0005
Revises: 0004
"""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE retrieval.provider_budget (
            provider text PRIMARY KEY CHECK (provider = 'nvidia-nim'),
            next_allowed_at timestamptz NOT NULL
        )
    """)
    op.execute("ALTER TABLE retrieval.provider_budget ENABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON retrieval.provider_budget FROM PUBLIC")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'anon') THEN
                REVOKE ALL ON retrieval.provider_budget FROM anon;
            END IF;
            IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'authenticated') THEN
                REVOKE ALL ON retrieval.provider_budget FROM authenticated;
            END IF;
        END $$
    """)


def downgrade() -> None:
    op.execute("DROP TABLE retrieval.provider_budget")
