from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class TelegramUser(Base):
    __tablename__ = "telegram_users"

    telegram_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False
    )
    language: Mapped[str] = mapped_column(String(5), nullable=False, default="am")
    privacy_accepted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    privacy_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    shop: Mapped["Shop | None"] = relationship(
        back_populates="owner", uselist=False, lazy="selectin"
    )

    __table_args__ = (
        CheckConstraint("language IN ('am', 'en')", name="ck_telegram_users_lang"),
    )


class Shop(Base):
    __tablename__ = "shops"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    owner_telegram_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("telegram_users.telegram_id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    daily_summary_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    summary_hour_eat: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=20
    )
    summary_minute_eat: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=30
    )
    last_summary_eat_date: Mapped[str | None] = mapped_column(String(10), nullable=True)
    helper_invite_token: Mapped[str | None] = mapped_column(
        String(64), unique=True, nullable=True
    )
    helper_invite_created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    owner: Mapped["TelegramUser"] = relationship(back_populates="shop")
    customers: Mapped[list["Customer"]] = relationship(
        back_populates="shop", cascade="all, delete-orphan"
    )
    helpers: Mapped[list["ShopHelper"]] = relationship(
        back_populates="shop", cascade="all, delete-orphan"
    )

    __table_args__ = (
        Index(
            "ix_shops_summary_scan",
            "daily_summary_enabled",
            "last_summary_eat_date",
        ),
    )


class ShopHelper(Base):
    """Add-only counter staff (spouse / sibling / clerk) linked to a shop."""

    __tablename__ = "shop_helpers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("shops.id", ondelete="CASCADE"), nullable=False
    )
    telegram_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("telegram_users.telegram_id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
    )
    display_name: Mapped[str] = mapped_column(String(80), nullable=False)
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    shop: Mapped["Shop"] = relationship(back_populates="helpers")

    __table_args__ = (Index("ix_shop_helpers_shop_id", "shop_id"),)


class Customer(Base):
    __tablename__ = "customers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("shops.id", ondelete="CASCADE"), nullable=False
    )
    display_name: Mapped[str] = mapped_column(String(80), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(80), nullable=False)
    phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    linked_telegram_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("telegram_users.telegram_id", ondelete="SET NULL"),
        nullable=True,
    )
    linked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    invite_token: Mapped[str | None] = mapped_column(
        String(64), unique=True, nullable=True
    )
    invite_token_created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    cached_balance_santim: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0
    )
    oldest_unpaid_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_reminded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    shop: Mapped["Shop"] = relationship(back_populates="customers")
    entries: Mapped[list["LedgerEntry"]] = relationship(
        back_populates="customer", cascade="all, delete-orphan"
    )

    __table_args__ = (
        Index("ix_customers_shop_norm_name", "shop_id", "normalized_name"),
        Index("ix_customers_linked_tg", "linked_telegram_id"),
        Index("ix_customers_shop_balance", "shop_id", "cached_balance_santim"),
        Index("ix_customers_shop_oldest", "shop_id", "oldest_unpaid_at"),
    )


class LedgerEntry(Base):
    __tablename__ = "ledger_entries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("shops.id", ondelete="CASCADE"), nullable=False
    )
    customer_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("customers.id", ondelete="CASCADE"), nullable=False
    )
    entry_type: Mapped[str] = mapped_column(String(16), nullable=False)
    amount_santim: Mapped[int] = mapped_column(BigInteger, nullable=False)
    balance_after_santim: Mapped[int] = mapped_column(BigInteger, nullable=False)
    note: Mapped[str | None] = mapped_column(String(160), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(
        String(96), unique=True, nullable=False
    )
    confirmation_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="unlinked"
    )
    confirmed_or_disputed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    is_voided: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_opening_balance: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    voided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    void_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    customer_notif_msg_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    recorded_by_telegram_id: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    customer: Mapped["Customer"] = relationship(back_populates="entries")

    __table_args__ = (
        CheckConstraint(
            "entry_type IN ('credit', 'payment')", name="ck_ledger_entry_type"
        ),
        CheckConstraint("amount_santim > 0", name="ck_ledger_amount_positive"),
        CheckConstraint(
            "confirmation_status IN ('unlinked', 'pending', 'confirmed', 'disputed')",
            name="ck_ledger_conf_status",
        ),
        Index(
            "ix_ledger_customer_active_chron",
            "customer_id",
            "is_voided",
            "created_at",
            "id",
        ),
        Index("ix_ledger_shop_active_created", "shop_id", "is_voided", "created_at"),
    )


class BotFSMState(Base):
    """Lightweight DB-backed aiogram FSM state storage so multi-step flows survive restarts."""

    __tablename__ = "bot_fsm_states"

    storage_key: Mapped[str] = mapped_column(String(160), primary_key=True)
    state: Mapped[str | None] = mapped_column(String(120), nullable=True)
    data_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )
