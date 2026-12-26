import uuid
from datetime import date

from fastapi import APIRouter, Depends, Form, Query, Request
from sqlalchemy.orm import Session

from app.database.connection import get_db
from app.database.models import PostStatus, ScheduledPost
from app.routes.common import back, flash, is_htmx, parse_schedule, preferences, render
from app.schemas.scheduled_post import ReorderIn
from app.services import history_service, scheduling_service, upload_service
from app.services.errors import ServiceError
from app.utils.datetime_utils import to_local
from app.utils.security import require_user, verify_csrf

router = APIRouter(dependencies=[Depends(require_user), Depends(verify_csrf)])


@router.get("/queue")
def queue(request: Request, db: Session = Depends(get_db)):
    posts = scheduling_service.list_queue(db)
    return render(
        request, db, "components/queue_list.html" if is_htmx(request) else "queue.html", active="queue",
        posts=[p for p in posts if p.status != PostStatus.DRAFT],
        drafts=[p for p in posts if p.status == PostStatus.DRAFT],
        failed=scheduling_service.count_by_status(db)[PostStatus.FAILED],
    )


@router.post("/queue/reorder", status_code=204)
def reorder(payload: ReorderIn, db: Session = Depends(get_db)):
    scheduling_service.reorder(db, payload.ids)


def _form(request: Request, db: Session, post: ScheduledPost | None, values: dict, error: str | None = None):
    return render(request, db, "schedule_form.html", 422 if error else 200, active="new" if not post else "queue",
                  post=post, values=values, error=error, videos=[] if post else upload_service.list_videos(db))


@router.get("/schedule/new")
def new_page(request: Request, video_id: uuid.UUID | None = None, day: date | None = Query(None, alias="date"),
             db: Session = Depends(get_db)):
    return _form(request, db, None, {"video_id": str(video_id or ""), "date": day.isoformat() if day else "",
                                     "time": "", "caption": "", "idempotency_key": str(uuid.uuid4())})


@router.post("/schedule/new")
def create(request: Request, video_id: str = Form(""), caption: str = Form("", max_length=5000),
           day: str = Form("", alias="date"), clock: str = Form("", alias="time"),
           idempotency_key: uuid.UUID = Form(...), db: Session = Depends(get_db)):
    try:
        try:
            video = uuid.UUID(video_id)
        except ValueError:
            raise ServiceError("Escolha um vídeo.") from None
        post = scheduling_service.create_post(db, video, caption, parse_schedule(day, clock, preferences(db).timezone),
                                              idempotency_key)
    except ServiceError as exc:
        return _form(request, db, None, {"video_id": video_id, "date": day, "time": clock, "caption": caption,
                                         "idempotency_key": str(idempotency_key)}, str(exc))
    flash(request, "Reel agendado." if post.status == PostStatus.SCHEDULED else "Rascunho salvo.")
    return back("/queue", "/queue")


@router.get("/posts/{post_id}")
def detail(request: Request, post_id: uuid.UUID, db: Session = Depends(get_db)):
    post = scheduling_service.get_post(db, post_id)
    return render(request, db, "components/post_detail.html" if is_htmx(request) else "post.html", post=post,
                  active="queue", events=history_service.events(db, post_id))


@router.get("/posts/{post_id}/edit")
def edit_page(request: Request, post_id: uuid.UUID, db: Session = Depends(get_db)):
    post = scheduling_service.get_post(db, post_id)
    if not post.is_editable:
        flash(request, "Esta publicação não pode mais ser editada.", "error")
        return back(f"/posts/{post_id}", "/queue")
    tz = preferences(db).timezone
    local = to_local(post.scheduled_at, tz) if post.scheduled_at else None
    return _form(request, db, post, {"caption": post.caption, "date": local.strftime("%Y-%m-%d") if local else "",
                                     "time": local.strftime("%H:%M") if local else ""})


@router.post("/posts/{post_id}/edit")
def edit(request: Request, post_id: uuid.UUID, caption: str = Form("", max_length=5000),
         day: str = Form("", alias="date"), clock: str = Form("", alias="time"), db: Session = Depends(get_db)):
    post = scheduling_service.get_post(db, post_id)
    try:
        tz = preferences(db).timezone
        when = parse_schedule(day, clock, tz)
        # O formulário só tem minutos: se eles não mudaram, preserva o instante original.
        if when and post.scheduled_at and when == post.scheduled_at.replace(second=0, microsecond=0):
            when = post.scheduled_at
        scheduling_service.update_post(db, post_id, caption, when)
    except ServiceError as exc:
        return _form(request, db, post, {"caption": caption, "date": day, "time": clock}, str(exc))
    flash(request, "Alterações salvas.")
    return back(f"/posts/{post_id}", "/queue")


@router.post("/posts/{post_id}/cancel")
def cancel(request: Request, post_id: uuid.UUID, next: str = Form("/queue"), db: Session = Depends(get_db)):
    try:
        scheduling_service.cancel_post(db, post_id)
        flash(request, "Publicação cancelada.")
    except ServiceError as exc:
        flash(request, str(exc), "error")
    return back(next, "/queue")


@router.post("/posts/{post_id}/retry")
def retry(request: Request, post_id: uuid.UUID, next: str = Form("/queue"), db: Session = Depends(get_db)):
    try:
        scheduling_service.retry_post(db, post_id)
        flash(request, "Reprocessamento iniciado. O scheduler fará nova tentativa em instantes.")
    except ServiceError as exc:
        flash(request, str(exc), "error")
    return back(next, "/queue")
