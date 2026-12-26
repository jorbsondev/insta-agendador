import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database.models import EventType, PostStatus, PublicationLog, ScheduledPost
from app.database.models.scheduled_post import FINAL

PAGE_SIZE = 25


def record(db: Session, post: ScheduledPost, event: EventType, message: str, **metadata: Any) -> None:
    """Acrescenta um evento à transação atual. Nunca inclua credenciais em `metadata`."""
    db.add(PublicationLog(post_id=post.id, event=event, message=message, event_metadata=metadata))


def events(db: Session, post_id: uuid.UUID) -> list[PublicationLog]:
    return list(db.scalars(select(PublicationLog).where(PublicationLog.post_id == post_id)
                           .order_by(PublicationLog.created_at, PublicationLog.id)))


@dataclass(frozen=True)
class Page:
    items: list[ScheduledPost]
    total: int
    number: int

    @property
    def pages(self) -> int:
        return max(1, -(-self.total // PAGE_SIZE))


def search(db: Session, status: PostStatus | None = None, start: datetime | None = None,
           end: datetime | None = None, page: int = 1) -> Page:
    """Período `[start, end)`, pela data de publicação ou, se não houve, pela data agendada."""
    moment = func.coalesce(ScheduledPost.published_at, ScheduledPost.scheduled_at, ScheduledPost.updated_at)
    where = [ScheduledPost.status == status if status else ScheduledPost.status.in_(FINAL)]
    if start:
        where.append(moment >= start)
    if end:
        where.append(moment < end)
    total = db.scalar(select(func.count()).select_from(ScheduledPost).where(*where)) or 0
    items = db.scalars(select(ScheduledPost).where(*where).order_by(moment.desc(), ScheduledPost.id)
                       .limit(PAGE_SIZE).offset((page - 1) * PAGE_SIZE))
    return Page(list(items), total, page)
