import calendar as cal
from collections import defaultdict
from datetime import date, time, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.database.connection import get_db
from app.routes.common import MONTHS, day_label, is_htmx, preferences, render
from app.services import scheduling_service
from app.services.errors import ServiceError
from app.utils.datetime_utils import local_to_utc, to_local, utcnow
from app.utils.security import require_user

router = APIRouter(dependencies=[Depends(require_user)])


def period(view: str, day: date) -> tuple[list[date], date, date, str]:
    """Dias exibidos, dia do período anterior, dia do seguinte e título."""
    if view == "day":
        return [day], day - timedelta(1), day + timedelta(1), f"{day_label(day)} de {day.year}"
    if view == "week":
        start = day - timedelta(day.weekday())
        days = [start + timedelta(i) for i in range(7)]
        end = days[-1]
        title = f"{start.day} de {MONTHS[start.month - 1]} a {end.day} de {MONTHS[end.month - 1]} de {end.year}"
        return days, start - timedelta(7), start + timedelta(7), title
    days = [d for week in cal.Calendar().monthdatescalendar(day.year, day.month) for d in week]
    first = day.replace(day=1)
    return days, (first - timedelta(1)).replace(day=1), (first + timedelta(32)).replace(day=1), \
        f"{MONTHS[day.month - 1]} de {day.year}"


@router.get("/calendar")
def calendar(request: Request, view: Literal["month", "week", "day"] = "month", date: date | None = None,
             db: Session = Depends(get_db)):
    prefs = preferences(db)
    today = to_local(utcnow(), prefs.timezone).date()
    day = date or today
    if not 2000 <= day.year <= 2100:
        raise ServiceError("Data fora do intervalo do calendário.")
    days, previous, following, title = period(view, day)
    start = local_to_utc(days[0], time(12), prefs.timezone) - timedelta(days=1)
    end = local_to_utc(days[-1], time(12), prefs.timezone) + timedelta(days=1)
    posts = defaultdict(list)
    # Busca com folga e agrupa pelo dia local: imune a dias de 23 ou 25 horas.
    for post in scheduling_service.list_between(db, start, end):
        posts[to_local(post.scheduled_at, prefs.timezone).date()].append(post)
    return render(request, db, "components/calendar_grid.html" if is_htmx(request) else "calendar.html",
                  prefs=prefs, active="calendar", view=view, day=day, days=days, previous=previous,
                  following=following, title=title, today=today, posts=posts)
