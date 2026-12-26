import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint, Enum, ForeignKey, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, TimestampMixin, UUIDMixin
from app.database.models.video import Video


class PostStatus(StrEnum):
    DRAFT = "DRAFT"
    SCHEDULED = "SCHEDULED"
    PROCESSING = "PROCESSING"
    PUBLISHING = "PUBLISHING"
    PUBLISHED = "PUBLISHED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    RETRY_PENDING = "RETRY_PENDING"


S = PostStatus
TRANSITIONS: dict[PostStatus, frozenset[PostStatus]] = {
    S.DRAFT: frozenset({S.SCHEDULED, S.CANCELLED}),
    S.SCHEDULED: frozenset({S.PROCESSING, S.CANCELLED}),
    S.PROCESSING: frozenset({S.PUBLISHING, S.PUBLISHED, S.FAILED, S.RETRY_PENDING, S.CANCELLED}),
    # De volta a PROCESSING só quando a Meta confirma que o contêiner não foi publicado.
    S.PUBLISHING: frozenset({S.PUBLISHED, S.FAILED, S.RETRY_PENDING, S.PROCESSING}),
    S.RETRY_PENDING: frozenset({S.PROCESSING, S.SCHEDULED, S.CANCELLED}),
    S.FAILED: frozenset({S.RETRY_PENDING, S.SCHEDULED, S.CANCELLED}),
    S.PUBLISHED: frozenset(),
    S.CANCELLED: frozenset(),
}
EDITABLE = frozenset({S.DRAFT, S.SCHEDULED, S.RETRY_PENDING, S.FAILED})
IN_QUEUE = frozenset({S.DRAFT, S.SCHEDULED, S.PROCESSING, S.PUBLISHING, S.RETRY_PENDING})
IN_FLIGHT = frozenset({S.PROCESSING, S.PUBLISHING})
FINAL = frozenset({S.PUBLISHED, S.FAILED, S.CANCELLED})


class InvalidTransition(Exception):
    pass


class ScheduledPost(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "scheduled_posts"
    __table_args__ = (
        CheckConstraint("status = 'DRAFT' OR status = 'CANCELLED' OR scheduled_at IS NOT NULL",
                        name="scheduled_at_required"),
        CheckConstraint("status <> 'PUBLISHED' OR published_at IS NOT NULL", name="published_at_required"),
        Index("ix_scheduled_posts_status_scheduled_at", "status", "scheduled_at"),
        Index("ix_scheduled_posts_scheduled_at", "scheduled_at"),
        Index("ix_scheduled_posts_next_action_at", "next_action_at",
              postgresql_where=text("status IN ('PROCESSING','PUBLISHING','RETRY_PENDING')")),
        Index("ix_scheduled_posts_published_at", "published_at"),
    )

    video_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("videos.id", ondelete="RESTRICT"), index=True)
    caption: Mapped[str] = mapped_column(Text, default="")
    scheduled_at: Mapped[datetime | None]
    status: Mapped[PostStatus] = mapped_column(
        Enum(PostStatus, native_enum=False, length=20, create_constraint=True, name="status"),
        default=PostStatus.DRAFT,
    )
    container_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    published_media_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    permalink: Mapped[str | None] = mapped_column(String(500))
    attempts: Mapped[int] = mapped_column(default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
    published_at: Mapped[datetime | None]

    # Evita agendamento duplicado quando o formulário é enviado duas vezes.
    idempotency_key: Mapped[uuid.UUID] = mapped_column(unique=True, default=uuid.uuid4)
    # Tentativas desde o último agendamento manual; `attempts` é o total histórico.
    retry_count: Mapped[int] = mapped_column(default=0)
    poll_count: Mapped[int] = mapped_column(default=0)
    next_action_at: Mapped[datetime | None]
    processing_started_at: Mapped[datetime | None]
    publish_requested_at: Mapped[datetime | None]
    # Contêiner anterior cuja publicação chegou a ser solicitada; conferido antes de criar outro.
    previous_container_id: Mapped[str | None] = mapped_column(String(64))
    locked_by: Mapped[str | None] = mapped_column(String(100))
    locked_until: Mapped[datetime | None]

    video: Mapped[Video] = relationship(lazy="joined", innerjoin=True)

    def can_transition(self, target: PostStatus) -> bool:
        return target in TRANSITIONS[self.status]

    def transition(self, target: PostStatus) -> None:
        if not self.can_transition(target):
            raise InvalidTransition(f"Transição não permitida: {self.status} -> {target}")
        self.status = target

    @property
    def is_editable(self) -> bool:
        return self.status in EDITABLE

    @property
    def is_cancellable(self) -> bool:
        return self.can_transition(PostStatus.CANCELLED)

    @property
    def is_retryable(self) -> bool:
        return self.status == PostStatus.FAILED and self.video.deleted_at is None
