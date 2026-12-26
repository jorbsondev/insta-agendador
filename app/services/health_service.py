from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.database.connection import ping
from app.database.models import ConnectionStatus, WorkerHeartbeat
from app.schemas.publication import ComponentHealth, HealthOut
from app.services.instagram_service import get_account
from app.services.storage_service import Storage, StorageError
from app.utils.datetime_utils import utcnow

SCHEDULER_STALE = timedelta(seconds=60)


def _scheduler(db: Session) -> ComponentHealth:
    beat = db.scalar(select(WorkerHeartbeat).order_by(WorkerHeartbeat.last_seen_at.desc()).limit(1))
    if not beat:
        return ComponentHealth(ok=False, label="Nunca iniciado", detail="Inicie o processo scheduler_worker.")
    if utcnow() - beat.last_seen_at > SCHEDULER_STALE:
        return ComponentHealth(ok=False, label="Parado", detail="Sem sinal do worker; nada será publicado.")
    if beat.last_error:
        return ComponentHealth(ok=False, label="Com erro", detail=f"Último ciclo falhou: {beat.last_error}")
    return ComponentHealth(ok=True, label="Em execução", detail="Verificando a fila")


def _instagram(db: Session) -> ComponentHealth:
    account = get_account(db)
    if not account or account.connection_status == ConnectionStatus.DISCONNECTED:
        return ComponentHealth(ok=False, label="Não conectado", detail="Conecte a conta em Configurações.")
    if account.token_expires_at and account.token_expires_at <= utcnow():
        return ComponentHealth(ok=False, label="Token expirado", detail="Conecte a conta novamente.")
    if account.connection_status != ConnectionStatus.CONNECTED:
        return ComponentHealth(ok=False, label="Com erro", detail=account.last_error or "Verifique a conexão.")
    return ComponentHealth(ok=True, label="Conectado", detail=f"@{account.account_name}")


def get_health(db: Session, storage: Storage) -> HealthOut:
    try:
        storage.check()
        storage_health = ComponentHealth(ok=True, label="Disponível", detail="Leitura e escrita funcionando")
    except StorageError as exc:
        storage_health = ComponentHealth(ok=False, label="Indisponível", detail=str(exc))
    try:
        ping(db)
        return HealthOut(database=ComponentHealth(ok=True, label="Conectado", detail="PostgreSQL respondendo"),
                         scheduler=_scheduler(db), instagram=_instagram(db), storage=storage_health)
    except SQLAlchemyError:
        db.rollback()
        unknown = ComponentHealth(ok=False, label="Desconhecido", detail="Depende do banco de dados.")
        return HealthOut(database=ComponentHealth(ok=False, label="Sem conexão", detail="PostgreSQL não respondeu."),
                         scheduler=unknown, instagram=unknown, storage=storage_health)
