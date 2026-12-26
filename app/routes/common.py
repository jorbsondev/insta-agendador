from datetime import date, datetime, time
from typing import Any
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.config import BASE_DIR, get_settings
from app.database.models import PostStatus
from app.services.errors import ServiceError
from app.services.settings_service import Preferences, get_preferences
from app.utils.datetime_utils import InvalidLocalTime, local_to_utc, to_local
from app.utils.security import csrf_token

templates = Jinja2Templates(directory=BASE_DIR / "app" / "templates")
WEEKDAYS = ("segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo")
MONTHS = ("janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro",
          "novembro", "dezembro")
STATUS = {
    PostStatus.DRAFT: ("Rascunho", "pencil-line"),
    PostStatus.SCHEDULED: ("Agendado", "clock"),
    PostStatus.PROCESSING: ("Processando", "loader"),
    PostStatus.PUBLISHING: ("Publicando", "send"),
    PostStatus.PUBLISHED: ("Publicado", "circle-check"),
    PostStatus.FAILED: ("Falhou", "circle-alert"),
    PostStatus.CANCELLED: ("Cancelado", "ban"),
    PostStatus.RETRY_PENDING: ("Nova tentativa", "rotate-cw"),
}


def filesize(value: int) -> str:
    if value < 1024 * 1024:
        return f"{value / 1024:.0f} KB"
    return f"{value / 1024 / 1024:.1f} MB".replace(".", ",")


def duration(value: float) -> str:
    minutes, seconds = divmod(round(value), 60)
    return f"{minutes}:{seconds:02d}"


def day_label(value: date) -> str:
    return f"{WEEKDAYS[value.weekday()]}, {value.day} de {MONTHS[value.month - 1]}"


def iso_stamp(value: str | None, tz: str) -> str:
    return to_local(datetime.fromisoformat(value), tz).strftime("%d/%m/%Y às %H:%M") if value else "sem data"


templates.env.filters |= {
    "local": to_local,
    "date": lambda v, tz: to_local(v, tz).strftime("%d/%m/%Y"),
    "time": lambda v, tz: to_local(v, tz).strftime("%H:%M"),
    "stamp": lambda v, tz: to_local(v, tz).strftime("%d/%m/%Y às %H:%M"),
    "iso_stamp": iso_stamp,
    "filesize": filesize, "duration": duration, "day_label": day_label,
}
templates.env.globals |= {"STATUS": STATUS, "MONTHS": MONTHS, "WEEKDAYS": WEEKDAYS}


def preferences(db: Session) -> Preferences:
    return get_preferences(db, get_settings())


def is_htmx(request: Request) -> bool:
    return request.headers.get("HX-Request") == "true"


def flash(request: Request, message: str, kind: str = "success") -> None:
    request.session["flash"] = {"message": message[:600], "kind": kind}


def render(request: Request, db: Session, template: str, status_code: int = 200, **context: Any) -> HTMLResponse:
    prefs = context.pop("prefs", None) or preferences(db)
    # Fragmentos não consomem o aviso: ele é da próxima página completa.
    message = None if is_htmx(request) else request.session.pop("flash", None)
    return templates.TemplateResponse(request, template, context | {
        "user": getattr(request.state, "user", None), "csrf_token": csrf_token(request), "tz": prefs.timezone,
        "prefs": prefs, "flash": message,
    }, status_code=status_code)


def back(target: str | None, default: str) -> RedirectResponse:
    """Redireciona só para caminhos deste site."""
    safe = bool(target) and target.startswith("/") and not target.startswith("//") and "\\" not in target
    if safe:
        parts = urlsplit(target)
        safe = not parts.netloc and not parts.scheme and target.isprintable()
    return RedirectResponse(target if safe else default, status_code=303)


def parse_schedule(day: str, clock: str, tz: str) -> datetime | None:
    """Devolve None quando os dois campos estão vazios (rascunho)."""
    if not day and not clock:
        return None
    if not day or not clock:
        raise ServiceError("Informe a data e o horário, ou deixe os dois vazios para salvar como rascunho.")
    try:
        return local_to_utc(date.fromisoformat(day), time.fromisoformat(clock), tz)
    except InvalidLocalTime as exc:
        raise ServiceError(str(exc)) from exc
    except (ValueError, OverflowError) as exc:
        raise ServiceError("Data ou horário inválido.") from exc
