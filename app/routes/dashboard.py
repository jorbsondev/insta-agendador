from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.database.connection import get_db, ping
from app.database.models import PostStatus, Video
from app.database.models.scheduled_post import IN_QUEUE
from app.routes.common import render
from app.services import scheduling_service
from app.services.health_service import get_health
from app.services.storage_service import Storage, get_storage
from app.utils.security import require_user

router = APIRouter(dependencies=[Depends(require_user)])
public = APIRouter()


@router.get("/")
def dashboard(request: Request, db: Session = Depends(get_db)):
    counts = scheduling_service.count_by_status(db)
    return render(
        request, db, "dashboard.html", active="dashboard",
        total_videos=db.scalar(select(func.count()).select_from(Video).where(Video.deleted_at.is_(None))),
        queued=sum(counts[s] for s in IN_QUEUE if s != PostStatus.DRAFT), drafts=counts[PostStatus.DRAFT],
        published=counts[PostStatus.PUBLISHED], failed=counts[PostStatus.FAILED],
        upcoming=scheduling_service.upcoming(db, 8), recent=scheduling_service.recently_published(db, 5),
    )


@router.get("/partials/health")
def health_panel(request: Request, db: Session = Depends(get_db), storage: Storage = Depends(get_storage)):
    return render(request, db, "components/health.html", health=get_health(db, storage))


@public.get("/healthz")
def live():
    return {"status": "ok"}


@public.get("/readyz")
def ready(db: Session = Depends(get_db)):
    try:
        ping(db)
    except SQLAlchemyError:
        return JSONResponse({"status": "unavailable"}, status_code=503)
    return {"status": "ok"}
