"""Processo scheduler_worker. Uso: python -m app.scheduler.worker [--once | --health]"""

import logging
import os
import secrets
import signal
import socket
import sys
from datetime import timedelta

from apscheduler.schedulers.blocking import BlockingScheduler
from sqlalchemy import select

from app.config import get_settings
from app.database.connection import get_session_factory
from app.database.models import WorkerHeartbeat
from app.integrations.instagram import InstagramClient
from app.scheduler.recovery import report_pending
from app.scheduler.tasks import SchedulerTasks
from app.services.publishing_service import PublishingEngine
from app.services.storage_service import get_storage
from app.utils.datetime_utils import utcnow
from app.utils.logging import configure_logging

logger = logging.getLogger("scheduler_worker")
HEARTBEAT_SECONDS = 15


def build_tasks() -> SchedulerTasks:
    settings, sessions = get_settings(), get_session_factory()
    worker_id = f"{socket.gethostname()[:60]}:{os.getpid()}:{secrets.token_hex(3)}"
    engine = PublishingEngine(sessions, settings, get_storage(), lambda: InstagramClient(settings), worker_id)
    return SchedulerTasks(sessions, settings, engine)


def healthy() -> bool:
    """Usado pelo health check do container: este host tem um worker com batimento recente?"""
    with get_session_factory()() as db:
        return db.scalar(select(WorkerHeartbeat.worker_id).where(
            WorkerHeartbeat.hostname == socket.gethostname()[:100],
            WorkerHeartbeat.last_seen_at > utcnow() - timedelta(seconds=HEARTBEAT_SECONDS * 4)).limit(1)) is not None


def main() -> None:
    configure_logging(get_settings().log_level)
    if "--health" in sys.argv:
        sys.exit(0 if healthy() else 1)
    tasks = build_tasks()
    tasks.heartbeat()
    with tasks.sessions() as db:
        report_pending(db)
    if "--once" in sys.argv:
        tasks.tick()
        return

    # As tarefas em memória são só o relógio; os agendamentos vêm sempre do banco.
    scheduler = BlockingScheduler(timezone="UTC", job_defaults={"coalesce": True, "max_instances": 1,
                                                                "misfire_grace_time": 60})
    current = tasks.interval()

    def tick() -> None:
        nonlocal current
        tasks.tick()
        try:
            interval = tasks.interval()
        except Exception:
            logger.warning("Intervalo não consultado; mantendo o atual", exc_info=True)
            return
        if interval != current:
            current = interval
            scheduler.reschedule_job("tick", trigger="interval", seconds=interval)
            logger.info("Intervalo alterado", extra={"seconds": interval})

    now = utcnow()
    scheduler.add_job(tick, "interval", seconds=current, id="tick", next_run_time=now)
    scheduler.add_job(tasks.heartbeat, "interval", seconds=HEARTBEAT_SECONDS, id="heartbeat")
    scheduler.add_job(tasks.refresh_token, "interval", hours=6, id="token", next_run_time=now)
    scheduler.add_job(tasks.cleanup, "interval", hours=6, id="cleanup", next_run_time=now)

    def stop(*_: object) -> None:
        # Levantado na thread principal; o shutdown abaixo espera o passo atual terminar.
        raise SystemExit

    signal.signal(signal.SIGTERM, stop)
    logger.info("Scheduler iniciado", extra={"worker_id": tasks.engine.worker_id, "interval": current})
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("Encerrando; aguardando o passo atual")
        if scheduler.running:
            scheduler.shutdown(wait=True)


if __name__ == "__main__":
    main()
