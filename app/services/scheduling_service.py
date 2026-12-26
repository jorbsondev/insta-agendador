import re
import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database.models import EventType, PostStatus, ScheduledPost, Video
from app.database.models.scheduled_post import IN_QUEUE
from app.services.errors import Conflict, NotFound, ServiceError
from app.services.history_service import record
from app.utils.datetime_utils import utcnow

MAX_CAPTION, MAX_HASHTAGS, MAX_MENTIONS = 2200, 30, 20


def validate_caption(caption: str) -> str:
    caption = caption.replace("\r\n", "\n").strip()
    if len(caption) > MAX_CAPTION:
        raise ServiceError(f"A legenda tem {len(caption)} caracteres; o Instagram aceita até {MAX_CAPTION}.")
    if len(re.findall(r"(?<!\w)#\w+", caption)) > MAX_HASHTAGS:
        raise ServiceError(f"O Instagram aceita até {MAX_HASHTAGS} hashtags por legenda.")
    if len(re.findall(r"(?<!\w)@\w+", caption)) > MAX_MENTIONS:
        raise ServiceError(f"O Instagram aceita até {MAX_MENTIONS} menções por legenda.")
    return caption


def validate_schedule(scheduled_at: datetime) -> datetime:
    if scheduled_at.tzinfo is None:
        raise ServiceError("A data precisa informar o fuso horário.")
    if scheduled_at <= utcnow():
        raise ServiceError("Esse horário já passou. Escolha uma data e hora no futuro.")
    return scheduled_at


def _lock_post(db: Session, post_id: uuid.UUID) -> ScheduledPost:
    post = db.scalar(select(ScheduledPost).where(ScheduledPost.id == post_id)
                     .with_for_update(of=ScheduledPost).execution_options(populate_existing=True))
    if not post:
        raise NotFound("Publicação não encontrada.")
    return post


def _lock_available_video(db: Session, video_id: uuid.UUID) -> Video:
    video = db.scalar(select(Video).where(Video.id == video_id, Video.deleted_at.is_(None))
                      .with_for_update(read=True))
    if not video:
        raise NotFound("O vídeo não está mais na biblioteca.")
    return video


def get_post(db: Session, post_id: uuid.UUID) -> ScheduledPost:
    post = db.get(ScheduledPost, post_id)
    if not post:
        raise NotFound("Publicação não encontrada.")
    return post


def create_post(db: Session, video_id: uuid.UUID, caption: str = "", scheduled_at: datetime | None = None,
                idempotency_key: uuid.UUID | None = None) -> ScheduledPost:
    """Sem data, cria um rascunho. Repetir a mesma `idempotency_key` devolve o registro já criado."""
    key = idempotency_key or uuid.uuid4()
    find = select(ScheduledPost).where(ScheduledPost.idempotency_key == key)
    if existing := db.scalar(find):
        return existing
    caption = validate_caption(caption)
    if scheduled_at:
        validate_schedule(scheduled_at)
    video = _lock_available_video(db, video_id)
    post = ScheduledPost(id=uuid.uuid4(), video=video, caption=caption, scheduled_at=scheduled_at,
                         idempotency_key=key,
                         status=PostStatus.SCHEDULED if scheduled_at else PostStatus.DRAFT)
    db.add(post)
    try:
        db.flush()
    except IntegrityError:  # envio duplo simultâneo
        db.rollback()
        if existing := db.scalar(find):
            return existing
        raise
    record(db, post, EventType.CREATED, "Publicação agendada" if scheduled_at else "Rascunho criado",
           scheduled_at=scheduled_at.isoformat() if scheduled_at else None)
    db.commit()
    return post


def update_post(db: Session, post_id: uuid.UUID, caption: str, scheduled_at: datetime | None) -> ScheduledPost:
    post = _lock_post(db, post_id)
    try:
        if not post.is_editable:
            raise Conflict("Esta publicação não pode mais ser editada. Se ainda estiver em processamento, "
                           "cancele e crie outra.")
        caption = validate_caption(caption)
        changes: dict[str, dict[str, str | None]] = {}
        if caption != post.caption:
            changes["caption"] = {"de": post.caption, "para": caption}
        if scheduled_at != post.scheduled_at:
            if scheduled_at is None:
                raise ServiceError("Informe a data e o horário. Para desistir, cancele o agendamento.")
            validate_schedule(scheduled_at)
            changes["scheduled_at"] = {
                "de": post.scheduled_at.isoformat() if post.scheduled_at else None,
                "para": scheduled_at.isoformat(),
            }
        if "scheduled_at" in changes:
            _lock_available_video(db, post.video_id)
            post.scheduled_at = scheduled_at
            if post.status != PostStatus.SCHEDULED:
                post.transition(PostStatus.SCHEDULED)
                post.retry_count, post.next_action_at, post.last_error = 0, None, None
        post.caption = caption
        if changes:
            labels = {"caption": "legenda", "scheduled_at": "data e horário"}
            event = EventType.RESCHEDULED if "scheduled_at" in changes else EventType.UPDATED
            record(db, post, event, "Alterado: " + " e ".join(labels[k] for k in changes), changes=changes)
    except Exception:
        db.rollback()
        raise
    db.commit()
    return post


def cancel_post(db: Session, post_id: uuid.UUID) -> ScheduledPost:
    """Permitido em PROCESSING: o worker revalida o estado, sob bloqueio, antes de pedir a publicação."""
    post = _lock_post(db, post_id)
    if post.status == PostStatus.CANCELLED:
        db.rollback()
        return post
    if not post.is_cancellable:
        status = post.status
        db.rollback()
        raise Conflict("Esta publicação já foi ao ar." if status == PostStatus.PUBLISHED else
                       "O envio ao Instagram já começou e não pode mais ser cancelado.")
    was = post.status
    post.transition(PostStatus.CANCELLED)
    post.locked_by = post.locked_until = post.next_action_at = None
    record(db, post, EventType.CANCELLED, "Publicação cancelada", de=was)
    db.commit()
    return post


def retry_post(db: Session, post_id: uuid.UUID) -> ScheduledPost:
    post = _lock_post(db, post_id)
    try:
        if post.status != PostStatus.FAILED:
            raise Conflict("Só é possível reprocessar publicações com falha.")
        _lock_available_video(db, post.video_id)
    except Exception:
        db.rollback()
        raise
    post.transition(PostStatus.RETRY_PENDING)
    post.retry_count, post.next_action_at = 0, utcnow()
    record(db, post, EventType.RETRY_REQUESTED, "Reprocessamento solicitado")
    db.commit()
    return post


def reorder(db: Session, ordered_ids: list[uuid.UUID]) -> None:
    """Redistribui os horários existentes entre os conteúdos: o primeiro da lista fica com o mais cedo."""
    posts = list(db.scalars(
        select(ScheduledPost).where(ScheduledPost.status == PostStatus.SCHEDULED)
        .order_by(ScheduledPost.scheduled_at, ScheduledPost.created_at)
        .with_for_update(of=ScheduledPost).execution_options(populate_existing=True)))
    if len(ordered_ids) != len(posts) or set(ordered_ids) != {p.id for p in posts}:
        db.rollback()
        raise Conflict("A fila mudou enquanto você reordenava. Confira a ordem atual e tente de novo.")
    slots = [p.scheduled_at for p in posts]
    if slots and slots[0] <= utcnow():
        db.rollback()
        raise Conflict("Uma publicação da fila está prestes a sair. Tente de novo em instantes.")
    by_id = {p.id: p for p in posts}
    for post_id, slot in zip(ordered_ids, slots, strict=True):
        post = by_id[post_id]
        if post.scheduled_at != slot:
            record(db, post, EventType.RESCHEDULED, "Horário trocado ao reordenar a fila",
                   changes={"scheduled_at": {"de": post.scheduled_at.isoformat(), "para": slot.isoformat()}})
            post.scheduled_at = slot
    db.commit()


def list_queue(db: Session) -> list[ScheduledPost]:
    return list(db.scalars(select(ScheduledPost).where(ScheduledPost.status.in_(IN_QUEUE)).order_by(
        ScheduledPost.scheduled_at.asc().nulls_last(), ScheduledPost.created_at)))


def list_between(db: Session, start: datetime, end: datetime) -> list[ScheduledPost]:
    return list(db.scalars(select(ScheduledPost).where(
        ScheduledPost.scheduled_at >= start, ScheduledPost.scheduled_at < end,
        ScheduledPost.status != PostStatus.CANCELLED,
    ).order_by(ScheduledPost.scheduled_at, ScheduledPost.created_at)))


def upcoming(db: Session, limit: int) -> list[ScheduledPost]:
    return list(db.scalars(select(ScheduledPost).where(ScheduledPost.status == PostStatus.SCHEDULED)
                           .order_by(ScheduledPost.scheduled_at, ScheduledPost.created_at).limit(limit)))


def recently_published(db: Session, limit: int) -> list[ScheduledPost]:
    return list(db.scalars(select(ScheduledPost).where(ScheduledPost.status == PostStatus.PUBLISHED)
                           .order_by(ScheduledPost.published_at.desc()).limit(limit)))


def count_by_status(db: Session) -> dict[PostStatus, int]:
    rows = db.execute(select(ScheduledPost.status, func.count()).group_by(ScheduledPost.status)).tuples().all()
    return {status: 0 for status in PostStatus} | dict(rows)
