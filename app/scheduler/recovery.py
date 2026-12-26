"""Retomada de execuções interrompidas por queda ou reinício do worker."""

import logging
from datetime import timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.database.models import PostStatus, ScheduledPost, WorkerHeartbeat
from app.utils.datetime_utils import utcnow

logger = logging.getLogger(__name__)
DEAD_AFTER = timedelta(minutes=2)


def release_dead_workers(db: Session) -> int:
    """Libera reservas de workers sem batimento, sem esperar a validade da reserva.

    O estado não muda: PROCESSING continua do contêiner salvo e PUBLISHING passa pela consulta à Meta.
    """
    alive = select(WorkerHeartbeat.worker_id).where(WorkerHeartbeat.last_seen_at > utcnow() - DEAD_AFTER)
    result = db.execute(update(ScheduledPost).where(
        ScheduledPost.locked_by.is_not(None), ScheduledPost.locked_by.not_in(alive)
    ).values(locked_by=None, locked_until=None).execution_options(synchronize_session=False))
    db.commit()
    if result.rowcount:
        logger.warning("Execuções interrompidas liberadas", extra={"count": result.rowcount})
    return result.rowcount


def report_pending(db: Session) -> dict[str, int]:
    """Registra no log o que o worker encontrou ao iniciar."""
    overdue = db.scalar(select(func.count()).select_from(ScheduledPost).where(
        ScheduledPost.status == PostStatus.SCHEDULED, ScheduledPost.scheduled_at <= utcnow())) or 0
    rows = dict(db.execute(select(ScheduledPost.status, func.count()).where(ScheduledPost.status.in_(
        (PostStatus.PROCESSING, PostStatus.PUBLISHING, PostStatus.RETRY_PENDING)
    )).group_by(ScheduledPost.status)).tuples().all())
    summary = {"vencidas": overdue, "em_processamento": rows.get(PostStatus.PROCESSING, 0),
               "resultado_a_confirmar": rows.get(PostStatus.PUBLISHING, 0),
               "aguardando_tentativa": rows.get(PostStatus.RETRY_PENDING, 0)}
    logger.info("Recuperação ao iniciar", extra=summary)
    return summary
