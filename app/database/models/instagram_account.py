from datetime import datetime
from enum import StrEnum

from sqlalchemy import Enum, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, TimestampMixin, UUIDMixin


class ConnectionStatus(StrEnum):
    CONNECTED = "CONNECTED"
    EXPIRED = "EXPIRED"
    ERROR = "ERROR"
    DISCONNECTED = "DISCONNECTED"


class InstagramAccount(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "instagram_accounts"
    # O sistema administra uma única conta; o banco garante isso.
    __table_args__ = (Index("uq_instagram_accounts_singleton", text("(true)"), unique=True),)

    instagram_user_id: Mapped[str] = mapped_column(String(64))
    account_name: Mapped[str] = mapped_column(String(100))
    access_token_encrypted: Mapped[str | None] = mapped_column(Text)
    token_expires_at: Mapped[datetime | None]
    token_refreshed_at: Mapped[datetime | None]
    connection_status: Mapped[ConnectionStatus] = mapped_column(
        Enum(ConnectionStatus, native_enum=False, length=20, create_constraint=True, name="connection_status")
    )
    last_checked_at: Mapped[datetime | None]
    last_error: Mapped[str | None] = mapped_column(Text)
