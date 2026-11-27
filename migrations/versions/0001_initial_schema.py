"""Initial schema for ደብተር Bot MVP

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-11-27 10:00:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0001_initial_schema"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "telegram_users",
        sa.Column("telegram_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("language", sa.String(length=5), nullable=False),
        sa.Column("privacy_accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("privacy_version", sa.String(length=32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("language IN ('am', 'en')", name="ck_telegram_users_lang"),
        sa.PrimaryKeyConstraint("telegram_id"),
    )

    op.create_table(
        "shops",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("owner_telegram_id", sa.BigInteger(), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("daily_summary_enabled", sa.Boolean(), nullable=False),
        sa.Column("summary_hour_eat", sa.SmallInteger(), nullable=False),
        sa.Column("summary_minute_eat", sa.SmallInteger(), nullable=False),
        sa.Column("last_summary_eat_date", sa.String(length=10), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["owner_telegram_id"],
            ["telegram_users.telegram_id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_telegram_id"),
    )
    op.create_index(
        "ix_shops_summary_scan",
        "shops",
        ["daily_summary_enabled", "last_summary_eat_date"],
    )

    op.create_table(
        "customers",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("shop_id", sa.Integer(), nullable=False),
        sa.Column("display_name", sa.String(length=80), nullable=False),
        sa.Column("normalized_name", sa.String(length=80), nullable=False),
        sa.Column("phone", sa.String(length=32), nullable=True),
        sa.Column("linked_telegram_id", sa.BigInteger(), nullable=True),
        sa.Column("linked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("invite_token", sa.String(length=64), nullable=True),
        sa.Column("invite_token_created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cached_balance_santim", sa.BigInteger(), nullable=False),
        sa.Column("oldest_unpaid_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_reminded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["shop_id"], ["shops.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["linked_telegram_id"],
            ["telegram_users.telegram_id"],
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("invite_token"),
    )
    op.create_index(
        "ix_customers_shop_norm_name", "customers", ["shop_id", "normalized_name"]
    )
    op.create_index("ix_customers_linked_tg", "customers", ["linked_telegram_id"])
    op.create_index(
        "ix_customers_shop_balance", "customers", ["shop_id", "cached_balance_santim"]
    )
    op.create_index(
        "ix_customers_shop_oldest", "customers", ["shop_id", "oldest_unpaid_at"]
    )

    op.create_table(
        "ledger_entries",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("shop_id", sa.Integer(), nullable=False),
        sa.Column("customer_id", sa.Integer(), nullable=False),
        sa.Column("entry_type", sa.String(length=16), nullable=False),
        sa.Column("amount_santim", sa.BigInteger(), nullable=False),
        sa.Column("balance_after_santim", sa.BigInteger(), nullable=False),
        sa.Column("note", sa.String(length=160), nullable=True),
        sa.Column("idempotency_key", sa.String(length=96), nullable=False),
        sa.Column("confirmation_status", sa.String(length=16), nullable=False),
        sa.Column(
            "confirmed_or_disputed_at", sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column("is_voided", sa.Boolean(), nullable=False),
        sa.Column("voided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("void_reason", sa.String(length=32), nullable=True),
        sa.Column("customer_notif_msg_id", sa.BigInteger(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "entry_type IN ('credit', 'payment')", name="ck_ledger_entry_type"
        ),
        sa.CheckConstraint("amount_santim > 0", name="ck_ledger_amount_positive"),
        sa.CheckConstraint(
            "confirmation_status IN ('unlinked', 'pending', 'confirmed', 'disputed')",
            name="ck_ledger_conf_status",
        ),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["shop_id"], ["shops.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key"),
    )
    op.create_index(
        "ix_ledger_customer_active_chron",
        "ledger_entries",
        ["customer_id", "is_voided", "created_at", "id"],
    )
    op.create_index(
        "ix_ledger_shop_active_created",
        "ledger_entries",
        ["shop_id", "is_voided", "created_at"],
    )

    op.create_table(
        "bot_fsm_states",
        sa.Column("storage_key", sa.String(length=160), nullable=False),
        sa.Column("state", sa.String(length=120), nullable=True),
        sa.Column("data_json", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("storage_key"),
    )


def downgrade() -> None:
    op.drop_table("bot_fsm_states")
    op.drop_index("ix_ledger_shop_active_created", table_name="ledger_entries")
    op.drop_index("ix_ledger_customer_active_chron", table_name="ledger_entries")
    op.drop_table("ledger_entries")
    op.drop_index("ix_customers_shop_oldest", table_name="customers")
    op.drop_index("ix_customers_shop_balance", table_name="customers")
    op.drop_index("ix_customers_linked_tg", table_name="customers")
    op.drop_index("ix_customers_shop_norm_name", table_name="customers")
    op.drop_table("customers")
    op.drop_index("ix_shops_summary_scan", table_name="shops")
    op.drop_table("shops")
    op.drop_table("telegram_users")
