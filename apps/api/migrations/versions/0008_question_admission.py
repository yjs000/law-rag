"""Bound anonymous question starts across workers without retaining client identities.

Revision ID: 0008
Revises: 0007
"""

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE retrieval.question_admission (
            singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
            next_allowed_at timestamptz NOT NULL
        )
    """)
    op.execute("""
        CREATE TABLE retrieval.question_leases (
            request_id uuid PRIMARY KEY,
            expires_at timestamptz NOT NULL
        )
    """)
    for table in ("question_admission", "question_leases"):
        op.execute(f"ALTER TABLE retrieval.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON retrieval.{table} FROM PUBLIC")
        op.execute(f"""
            DO $$ BEGIN
                IF EXISTS (SELECT FROM pg_roles WHERE rolname='anon') THEN
                    REVOKE ALL ON retrieval.{table} FROM anon;
                END IF;
                IF EXISTS (SELECT FROM pg_roles WHERE rolname='authenticated') THEN
                    REVOKE ALL ON retrieval.{table} FROM authenticated;
                END IF;
            END $$
        """)


def downgrade() -> None:
    op.execute("DROP TABLE retrieval.question_leases")
    op.execute("DROP TABLE retrieval.question_admission")
