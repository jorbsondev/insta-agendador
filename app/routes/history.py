from datetime import date, time, timedelta
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app.database.connection import get_db
from app.database.models import PostStatus
from app.routes.common import is_htmx, preferences, render
from app.services import history_service
from app.utils.datetime_utils import InvalidLocalTime, local_to_utc
from app.utils.security import require_user

router = APIRouter(dependencies=[Depends(require_user)])


def _date(value: str) -> date | None:
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return None
    return parsed if 2000 <= parsed.year <= 2100 else None


def _start_of(day: date | None, tz: str):
    if not day:
        return None
    try:
        return local_to_utc(day, time.min, tz)
    except InvalidLocalTime:  # meia-noite pulada pelo horário de verão
        return local_to_utc(day, time(1), tz)


@router.get("/history")
def history(request: Request, status: str = "", start: str = "", end: str = "", page: int = Query(1, ge=1, le=10000),
            db: Session = Depends(get_db)):
    prefs = preferences(db)
    chosen = PostStatus(status) if status in ("PUBLISHED", "FAILED", "CANCELLED") else None
    first, last = _date(start), _date(end)
    result = history_service.search(db, chosen, _start_of(first, prefs.timezone),
                                    _start_of(last + timedelta(1) if last else None, prefs.timezone), page)
    filters = {"status": chosen or "", "start": first or "", "end": last or ""}
    return render(request, db, "components/history_list.html" if is_htmx(request) else "history.html", prefs=prefs,
                  active="history", result=result, filters=filters,
                  query=urlencode({k: v for k, v in filters.items() if v}))
