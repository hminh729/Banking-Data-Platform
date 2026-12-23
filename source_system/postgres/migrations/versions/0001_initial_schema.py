"""initial schema: core, payments and sim

Revision ID: 0001
Revises:
"""

from pathlib import Path

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

SQL = Path(__file__).parents[1] / "sql" / "0001_initial_schema.sql"


def upgrade() -> None:
    op.execute(SQL.read_text())


def downgrade() -> None:
    op.execute("DROP SCHEMA sim CASCADE; DROP SCHEMA payments CASCADE; DROP SCHEMA core CASCADE;")
