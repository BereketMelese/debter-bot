"""Add shop_helpers table, shop helper invite columns, and recorded_by_telegram_id

Revision ID: 0002_shop_helpers
Revises: 0001_initial_schema
Create Date: 2026-11-27 16:25:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0002_shop_helpers"
down_revision: Union[str, None] = "0001_initial_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("shops") as batch_op:
        batch_op.add_column(
            sa.Column("helper_invite_token", sa.String(length=64), nullable=True)
        )
        batch_op.add_column(
            sa.Column(
                "helper_invite_created_at", sa.DateTime(timezone=True), nullable=True
            )
        )
        batch_op.create_unique_constraint(
            "uq_shops_helper_invite_token", ["helper_invite_token"]
        )

    op.create_table(
        "shop_helpers",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("shop_id", sa.Integer(), nullable=False),
        sa.Column("telegram_id", sa.BigInteger(), nullable=False),
        sa.Column("display_name", sa.String(length=80), nullable=False),
        sa.Column("added_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["shop_id"], ["shops.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["telegram_id"], ["telegram_users.telegram_id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("telegram_id", name="uq_shop_helpers_telegram_id"),
    )
    op.create_index("ix_shop_helpers_shop_id", "shop_helpers", ["shop_id"])

    with op.batch_alter_table("ledger_entries") as batch_op:
        batch_op.add_column(
            sa.Column("recorded_by_telegram_id", sa.BigInteger(), nullable=True)
        )


def downgrade() -> None:
    with op.batch_alter_table("ledger_entries") as batch_op:
        batch_op.drop_column("recorded_by_telegram_id")

    op.drop_index("ix_shop_helpers_shop_id", table_name="shop_helpers")
    op.drop_table("shop_helpers")

    with op.batch_alter_table("shops") as batch_op:
        batch_op.drop_constraint("uq_shops_helper_invite_token", type_="unique")
        batch_op.drop_column("helper_invite_created_at")
        batch_op.drop_column("helper_invite_token")
