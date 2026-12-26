"""Preferências editáveis na tela de Configurações; na falta delas, vale a variável de ambiente."""

from dataclasses import dataclass
from zoneinfo import available_timezones

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import META_MAX_FILE_MB, Settings
from app.database.models import AppSetting
from app.services.errors import ServiceError


@dataclass(frozen=True)
class Preferences:
    timezone: str
    upload_max_size_mb: int
    scheduler_interval_seconds: int


def get_preferences(db: Session, settings: Settings) -> Preferences:
    stored = dict(db.execute(select(AppSetting.key, AppSetting.value)).tuples().all())
    return Preferences(
        timezone=stored.get("timezone", settings.app_timezone),
        upload_max_size_mb=int(stored.get("upload_max_size_mb", settings.upload_max_size_mb)),
        scheduler_interval_seconds=int(
            stored.get("scheduler_interval_seconds", settings.scheduler_interval_seconds)),
    )


def save_preferences(db: Session, timezone: str, upload_max_size_mb: int, scheduler_interval_seconds: int) -> None:
    if timezone not in available_timezones():
        raise ServiceError("Escolha um fuso horário da lista, como America/Bahia.")
    if not 1 <= upload_max_size_mb <= META_MAX_FILE_MB:
        raise ServiceError(f"O limite de upload vai de 1 a {META_MAX_FILE_MB} MB, o máximo aceito pela Meta.")
    if not 5 <= scheduler_interval_seconds <= 3600:
        raise ServiceError("O intervalo do scheduler vai de 5 a 3600 segundos.")
    values = {"timezone": timezone, "upload_max_size_mb": upload_max_size_mb,
              "scheduler_interval_seconds": scheduler_interval_seconds}
    statement = insert(AppSetting).values([{"key": k, "value": str(v)} for k, v in values.items()])
    db.execute(statement.on_conflict_do_update(index_elements=["key"], set_={"value": statement.excluded.value}))
    db.commit()
