"""Add is_opening_balance flag to ledger_entries

Revision ID: 0003_opening_balance_flag
Revises: 0002_shop_helpers
Create Date: 2026-11-28 08:22:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0003_opening_balance_flag"
down_revision: Union[str, None] = "0002_shop_helpers"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("ledger_entries") as batch_op:
        batch_op.add_column(
            sa.Column(
                "is_opening_balance",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("ledger_entries") as batch_op:
        batch_op.drop_column("is_opening_balance")
