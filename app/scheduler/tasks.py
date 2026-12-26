import logging
import socket
import time
from datetime import timedelta

from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.database.models import WorkerHeartbeat
from app.scheduler.recovery import release_dead_workers
from app.services import instagram_service
from app.services.publishing_service import PublishingEngine
from app.services.settings_service import get_preferences
from app.utils.datetime_utils import utcnow

logger = logging.getLogger(__name__)


class SchedulerTasks:
    """Tarefas periódicas do worker. Toda a verdade está no PostgreSQL; nada depende desta memória."""

    def __init__(self, sessions: sessionmaker[Session], settings: Settings, engine: PublishingEngine) -> None:
        self.sessions, self.settings, self.engine = sessions, settings, engine
        self.started_at = utcnow()
        self.last_tick_at = None
        self.last_error: str | None = None

    def heartbeat(self) -> None:
        values = {"worker_id": self.engine.worker_id, "hostname": socket.gethostname()[:100],
                  "started_at": self.started_at, "last_seen_at": utcnow(), "last_tick_at": self.last_tick_at,
                  "last_error": self.last_error}
        with self.sessions.begin() as db:
            statement = insert(WorkerHeartbeat).values(values)
            db.execute(statement.on_conflict_do_update(index_elements=["worker_id"], set_=values))

    def tick(self) -> int:
        try:
            with self.sessions() as db:
                release_dead_workers(db)
            steps = self.engine.run_once()
        except Exception as exc:
            # Banco fora do ar, por exemplo: registra e tenta de novo no próximo ciclo.
            self.last_error = type(exc).__name__
            logger.exception("Ciclo do scheduler falhou")
            return 0
        self.last_tick_at, self.last_error = utcnow(), None
        logger.debug("Ciclo concluído", extra={"steps": steps})
        return steps

    def interval(self) -> int:
        with self.sessions() as db:
            return get_preferences(db, self.settings).scheduler_interval_seconds

    def refresh_token(self) -> None:
        with self.sessions() as db, self.engine.client_factory() as client:
            instagram_service.refresh_if_needed(db, self.settings, client)

    def cleanup(self) -> None:
        with self.sessions.begin() as db:
            db.execute(delete(WorkerHeartbeat).where(WorkerHeartbeat.last_seen_at < utcnow() - timedelta(days=7)))
        folder = self.settings.storage_path / "tmp"
        for file in folder.glob("*") if folder.exists() else ():
            try:
                if time.time() - file.stat().st_mtime > 86400:
                    file.unlink()
            except OSError:
                logger.warning("Temporário não removido", extra={"file": file.name})
