"""Persist Experimental Paper assessments without changing existing account state."""
import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "experimental_assessments",
        sa.Column("account_id", sa.Integer, primary_key=True),
        sa.Column("symbol", sa.String(32), primary_key=True),
        sa.Column("bar_ms", sa.BigInteger, primary_key=True),
        sa.Column("observed_ms", sa.BigInteger, nullable=False),
        sa.Column("direction", sa.Integer, nullable=False),
        sa.Column("disposition", sa.String(16), nullable=False),
        sa.Column("reason", sa.Text, nullable=False),
        sa.Column("detail", sa.JSON, nullable=False),
        sa.Column("due_ms", sa.BigInteger, nullable=True),
        sa.Column("reference", sa.Float, nullable=True),
        sa.Column("outcome", sa.Float, nullable=True),
    )
    op.create_index("ix_experimental_assessments_observed_ms", "experimental_assessments", ["observed_ms"])


def downgrade() -> None:
    op.drop_table("experimental_assessments")
