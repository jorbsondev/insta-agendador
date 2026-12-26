import uuid
from urllib.parse import unquote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from sqlalchemy.orm import Session
from starlette.requests import ClientDisconnect

from app.config import Settings
from app.database.connection import get_db
from app.database.models import Video
from app.routes.common import back, flash, preferences, render
from app.schemas.video import VideoOut
from app.services import upload_service
from app.services.errors import ServiceError, TooLarge
from app.services.storage_service import Storage, StorageError, get_storage
from app.services.video_validation_service import check_name_and_type
from app.utils.security import (
    client_key,
    require_user,
    settings_dep,
    upload_limiter,
    verify_csrf,
    verify_media,
)

router = APIRouter(dependencies=[Depends(require_user), Depends(verify_csrf)])
public = APIRouter()


@router.get("/videos")
def library(request: Request, db: Session = Depends(get_db)):
    return render(request, db, "videos.html", active="videos", videos=upload_service.list_videos(db))


@router.get("/videos/upload")
def upload_page(request: Request, db: Session = Depends(get_db)):
    return render(request, db, "upload.html", active="videos")


async def receive_upload(request: Request, db: Session, storage: Storage, settings: Settings) -> Video:
    """Corpo da requisição = bytes do vídeo; nome no cabeçalho X-Filename (codificado como URL)."""
    upload_limiter.check(client_key(request))
    filename = upload_service.clean_filename(unquote(request.headers.get("X-Filename", "")))
    mime = check_name_and_type(filename, request.headers.get("content-type"))
    max_mb = (await run_in_threadpool(preferences, db)).upload_max_size_mb
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > max_mb * 1024 * 1024:
        raise TooLarge(f"O arquivo passa do limite de {max_mb} MB.")
    try:
        source = await upload_service.receive(request.stream(), filename, settings, max_mb)
    except ClientDisconnect:
        raise ServiceError("O envio foi interrompido.") from None
    return await run_in_threadpool(upload_service.register, db, storage, source, filename, mime)


@router.post("/api/videos", status_code=201, response_model=VideoOut, tags=["API"])
async def upload(request: Request, db: Session = Depends(get_db), storage: Storage = Depends(get_storage),
                 settings: Settings = Depends(settings_dep)):
    return await receive_upload(request, db, storage, settings)


@router.get("/videos/{video_id}/thumbnail")
def thumbnail(video_id: uuid.UUID, db: Session = Depends(get_db), storage: Storage = Depends(get_storage)):
    # Continua disponível após excluir o vídeo, para o histórico.
    video = upload_service.get_video(db, video_id, include_deleted=True)
    if not video.thumbnail_path:
        raise HTTPException(404)
    headers = {"Cache-Control": "private, max-age=86400"}
    path = storage.local_path(video.thumbnail_path)
    if path:
        if not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, media_type="image/jpeg", headers=headers)
    chunks = storage.read(video.thumbnail_path)
    try:
        head = next(chunks, b"")
    except StorageError:
        raise HTTPException(404) from None

    def body():
        yield head
        yield from chunks

    return StreamingResponse(body(), media_type="image/jpeg", headers=headers)


def _send(video: Video, storage: Storage):
    path = storage.local_path(video.storage_path)
    if path is None:
        return RedirectResponse(storage.public_url(video.id, video.storage_path), 307,
                                headers={"Cache-Control": "no-store"})
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, media_type=video.mime_type, headers={"Cache-Control": "private, no-store"})


@router.get("/videos/{video_id}/file")
def preview(video_id: uuid.UUID, db: Session = Depends(get_db), storage: Storage = Depends(get_storage)):
    return _send(upload_service.get_video(db, video_id), storage)


@router.post("/videos/{video_id}/delete")
def delete(request: Request, video_id: uuid.UUID, next: str = Form("/videos"), db: Session = Depends(get_db),
           storage: Storage = Depends(get_storage)):
    try:
        upload_service.delete_video(db, storage, video_id)
        flash(request, "Vídeo excluído. O histórico foi mantido.")
    except ServiceError as exc:
        flash(request, str(exc), "error")
    return back(next, "/videos")


@public.api_route("/media/{video_id}", methods=["GET", "HEAD"], include_in_schema=False)
def signed_media(video_id: uuid.UUID, expires: int, sig: str, db: Session = Depends(get_db),
                 storage: Storage = Depends(get_storage), settings: Settings = Depends(settings_dep)):
    """Endereço temporário e assinado, usado pela Meta para baixar o vídeo."""
    if not verify_media(video_id, expires, sig, settings):
        raise HTTPException(403, "Link inválido ou expirado.")
    return _send(upload_service.get_video(db, video_id), storage)
