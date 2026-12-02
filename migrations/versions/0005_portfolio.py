"""Valued portfolio: previous close and investment event history.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-02
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0005"
down_revision: Union[str, None] = "0004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    insp = sa.inspect(op.get_bind())
    if "previous_price" not in {c["name"] for c in insp.get_columns("investments")}:
        with op.batch_alter_table("investments") as b:
            b.add_column(sa.Column("previous_price", sa.Numeric(20, 8), nullable=True))
    if "investment_events" not in insp.get_table_names():
        op.create_table(
            "investment_events",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("broker", sa.String(30), nullable=False, index=True),
            sa.Column("date", sa.Date(), nullable=False, index=True),
            sa.Column("kind", sa.String(20), nullable=False, index=True),
            sa.Column("isin", sa.String(20), nullable=True),
            sa.Column("name", sa.String(200), nullable=True),
            sa.Column("units", sa.Numeric(20, 8), nullable=True),
            sa.Column("price", sa.Numeric(20, 8), nullable=True),
            sa.Column("amount", sa.Numeric(14, 2), nullable=False, server_default="0"),
            sa.Column("fee", sa.Numeric(14, 2), nullable=False, server_default="0"),
            sa.Column("origin", sa.String(20), nullable=False, server_default="statement"),
            sa.Column("key", sa.String(160), nullable=False, unique=True),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
        )


def downgrade() -> None:
    op.drop_table("investment_events")
    with op.batch_alter_table("investments") as b:
        b.drop_column("previous_price")
