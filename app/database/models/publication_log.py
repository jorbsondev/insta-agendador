import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import ForeignKey, Index, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, UUIDMixin


class EventType(StrEnum):
    CREATED = "CREATED"
    UPDATED = "UPDATED"
    RESCHEDULED = "RESCHEDULED"
    CANCELLED = "CANCELLED"
    CLAIMED = "CLAIMED"
    CONTAINER_CREATED = "CONTAINER_CREATED"
    CONTAINER_STATUS = "CONTAINER_STATUS"
    PUBLISH_REQUESTED = "PUBLISH_REQUESTED"
    PUBLISHED = "PUBLISHED"
    RESULT_UNKNOWN = "RESULT_UNKNOWN"
    RECONCILED = "RECONCILED"
    RETRY_SCHEDULED = "RETRY_SCHEDULED"
    RETRY_REQUESTED = "RETRY_REQUESTED"
    FAILED = "FAILED"


class PublicationLog(UUIDMixin, Base):
    __tablename__ = "publication_logs"
    __table_args__ = (Index("ix_publication_logs_post_created", "post_id", "created_at"),)

    post_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("scheduled_posts.id", ondelete="RESTRICT"))
    event: Mapped[str] = mapped_column(String(40))
    message: Mapped[str] = mapped_column(Text)
    # `metadata` é nome reservado no SQLAlchemy; a coluna mantém o nome especificado.
    event_metadata: Mapped[dict[str, Any]] = mapped_column("metadata", JSONB, default=dict)
    # clock_timestamp preserva a ordem de eventos gravados na mesma transação.
    created_at: Mapped[datetime] = mapped_column(server_default=func.clock_timestamp(), index=True)
