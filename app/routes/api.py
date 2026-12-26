"""API JSON interna. Usa a mesma sessão e o mesmo CSRF da interface."""

import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.database.connection import get_db
from app.schemas.publication import EventOut, HealthOut
from app.schemas.scheduled_post import PostCreate, PostOut, PostUpdate
from app.schemas.video import VideoOut
from app.services import history_service, scheduling_service, upload_service
from app.services.health_service import get_health
from app.services.storage_service import Storage, get_storage
from app.utils.security import require_user, verify_csrf

router = APIRouter(prefix="/api", tags=["API"], dependencies=[Depends(require_user), Depends(verify_csrf)])


@router.get("/health", response_model=HealthOut)
def health(db: Session = Depends(get_db), storage: Storage = Depends(get_storage)):
    return get_health(db, storage)


@router.get("/videos", response_model=list[VideoOut])
def videos(db: Session = Depends(get_db)):
    return upload_service.list_videos(db)


@router.get("/videos/{video_id}", response_model=VideoOut)
def video(video_id: uuid.UUID, db: Session = Depends(get_db)):
    return upload_service.get_video(db, video_id)


@router.delete("/videos/{video_id}", status_code=204)
def delete_video(video_id: uuid.UUID, db: Session = Depends(get_db), storage: Storage = Depends(get_storage)):
    upload_service.delete_video(db, storage, video_id)


@router.get("/posts", response_model=list[PostOut])
def queue(db: Session = Depends(get_db)):
    return scheduling_service.list_queue(db)


@router.post("/posts", response_model=PostOut, status_code=201)
def create(payload: PostCreate, db: Session = Depends(get_db)):
    return scheduling_service.create_post(db, payload.video_id, payload.caption, payload.scheduled_at,
                                          payload.idempotency_key)


@router.get("/posts/{post_id}", response_model=PostOut)
def post(post_id: uuid.UUID, db: Session = Depends(get_db)):
    return scheduling_service.get_post(db, post_id)


@router.put("/posts/{post_id}", response_model=PostOut)
def update(post_id: uuid.UUID, payload: PostUpdate, db: Session = Depends(get_db)):
    return scheduling_service.update_post(db, post_id, payload.caption, payload.scheduled_at)


@router.post("/posts/{post_id}/cancel", response_model=PostOut)
def cancel(post_id: uuid.UUID, db: Session = Depends(get_db)):
    return scheduling_service.cancel_post(db, post_id)


@router.post("/posts/{post_id}/retry", response_model=PostOut)
def retry(post_id: uuid.UUID, db: Session = Depends(get_db)):
    return scheduling_service.retry_post(db, post_id)


@router.get("/posts/{post_id}/events", response_model=list[EventOut])
def events(post_id: uuid.UUID, db: Session = Depends(get_db)):
    scheduling_service.get_post(db, post_id)
    return history_service.events(db, post_id)
