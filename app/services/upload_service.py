import errno
import logging
import re
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.database.models import PostStatus, ScheduledPost, Video
from app.services import video_validation_service as validation
from app.services.errors import Conflict, NotFound, ServiceError, TooLarge
from app.services.storage_service import Storage, StorageError
from app.utils.datetime_utils import utcnow

logger = logging.getLogger(__name__)


def clean_filename(name: str) -> str:
    name = re.sub(r"[\x00-\x1f\x7f]", "", name.replace("\\", "/").rsplit("/", 1)[-1]).strip()
    path = Path(name)
    return path.stem[: 250 - len(path.suffix)] + path.suffix if len(name) > 250 else name


async def receive(stream: AsyncIterator[bytes], filename: str, settings: Settings, max_mb: int) -> Path:
    """Grava o corpo da requisição em disco, pedaço a pedaço, aplicando o limite durante a recepção."""
    folder = settings.storage_path / "tmp"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{uuid.uuid4().hex}{Path(filename).suffix.lower()}"
    received = 0
    try:
        with target.open("wb") as file:
            async for chunk in stream:
                received += len(chunk)
                if received > max_mb * 1024 * 1024:
                    raise TooLarge(f"O arquivo passa do limite de {max_mb} MB.")
                file.write(chunk)
        if not received:
            raise ServiceError("O arquivo está vazio.")
    except BaseException as exc:  # inclui conexão interrompida e cancelamento
        target.unlink(missing_ok=True)
        if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
            raise ServiceError("O servidor está sem espaço em disco.") from exc
        raise
    return target


def register(db: Session, storage: Storage, source: Path, filename: str, mime: str) -> Video:
    """Valida o arquivo recebido, armazena e registra. Sempre remove o temporário."""
    thumbnail = source.with_suffix(".jpg")
    saved: list[str] = []
    try:
        info = validation.inspect(source)
        if not validation.moov_at_front(source):
            validation.move_moov_to_front(source)
        validation.make_thumbnail(source, thumbnail, info.duration)
        video_id = uuid.uuid4()
        stored = f"{video_id.hex}{source.suffix}"
        video = Video(
            id=video_id, filename=filename, stored_filename=stored, storage_path=f"videos/{stored}",
            thumbnail_path=f"thumbnails/{video_id.hex}.jpg", mime_type=mime, file_size=source.stat().st_size,
            duration=info.duration, width=info.width, height=info.height, fps=info.fps,
            video_codec=info.video_codec, audio_codec=info.audio_codec,
        )
        for file, key, kind in ((source, video.storage_path, mime), (thumbnail, video.thumbnail_path, "image/jpeg")):
            storage.save(file, key, kind)
            saved.append(key)
        db.add(video)
        db.commit()
    except Exception as exc:
        db.rollback()
        for key in saved:
            try:
                storage.delete(key)
            except StorageError:
                logger.exception("Arquivo órfão no armazenamento", extra={"key": key})
        if isinstance(exc, StorageError):
            raise ServiceError(str(exc)) from exc
        raise
    finally:
        source.unlink(missing_ok=True)
        thumbnail.unlink(missing_ok=True)
    logger.info("Vídeo cadastrado", extra={"video_id": str(video.id), "bytes": video.file_size})
    return video


def list_videos(db: Session) -> list[Video]:
    return list(db.scalars(select(Video).where(Video.deleted_at.is_(None)).order_by(Video.created_at.desc())))


def get_video(db: Session, video_id: uuid.UUID, include_deleted: bool = False) -> Video:
    video = db.get(Video, video_id)
    if not video or (video.deleted_at and not include_deleted):
        raise NotFound("Vídeo não encontrado.")
    return video


def delete_video(db: Session, storage: Storage, video_id: uuid.UUID) -> None:
    # O bloqueio impede criar um agendamento para o vídeo durante a exclusão.
    video = db.scalar(select(Video).where(Video.id == video_id).with_for_update())
    if not video or video.deleted_at:
        raise NotFound("Vídeo não encontrado.")
    finished = (PostStatus.PUBLISHED, PostStatus.CANCELLED, PostStatus.FAILED)
    active = db.scalar(select(func.count()).select_from(ScheduledPost).where(
        ScheduledPost.video_id == video_id, ScheduledPost.status.not_in(finished)))
    if active:
        db.rollback()
        raise Conflict(f"Este vídeo tem {active} publicação(ões) na fila. Cancele antes de excluir.")
    try:
        storage.delete(video.storage_path)
    except StorageError as exc:
        db.rollback()
        raise ServiceError(str(exc)) from exc
    video.deleted_at = utcnow()
    db.commit()
    logger.info("Vídeo excluído; histórico preservado", extra={"video_id": str(video_id)})
