import hmac
import secrets
from collections.abc import Callable
from zoneinfo import available_timezones

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.config import Settings
from app.database.connection import get_db
from app.integrations.instagram import InstagramClient, authentication
from app.routes.common import back, flash, render
from app.services import instagram_service, settings_service
from app.services.errors import ServiceError
from app.services.instagram_service import ClientFactory
from app.utils.security import client_key, connect_limiter, require_user, settings_dep, verify_csrf

router = APIRouter(dependencies=[Depends(require_user), Depends(verify_csrf)])


def client_factory(settings: Settings = Depends(settings_dep)) -> ClientFactory:
    return lambda: InstagramClient(settings)


@router.get("/settings")
def page(request: Request, db: Session = Depends(get_db), settings: Settings = Depends(settings_dep)):
    return render(request, db, "settings.html", active="settings", account=instagram_service.get_account(db),
                  oauth_ready=settings.oauth_configured, redirect_uri=settings.oauth_redirect_uri,
                  env_token=bool(settings.instagram_access_token and settings.token_encryption_key),
                  https_ready=settings.storage_type == "s3" or settings.app_base_url.startswith("https://"),
                  api_version=settings.instagram_api_version, storage_type=settings.storage_type,
                  timezones=sorted(available_timezones()))


@router.post("/settings")
def save(request: Request, timezone: str = Form(""), upload_max_size_mb: int = Form(0),
         scheduler_interval_seconds: int = Form(0), db: Session = Depends(get_db)):
    try:
        settings_service.save_preferences(db, timezone, upload_max_size_mb, scheduler_interval_seconds)
        flash(request, "Preferências salvas.")
    except ServiceError as exc:
        flash(request, str(exc), "error")
    return back("/settings", "/settings")


@router.post("/instagram/connect")
def connect(request: Request, settings: Settings = Depends(settings_dep)):
    if not settings.oauth_configured:
        flash(request, "Defina INSTAGRAM_APP_ID, INSTAGRAM_APP_SECRET e TOKEN_ENCRYPTION_KEY no servidor.", "error")
        return back("/settings", "/settings")
    state = secrets.token_urlsafe(32)
    request.session["oauth_state"] = state
    return RedirectResponse(authentication.authorization_url(settings, state), status_code=303)


@router.get("/instagram/callback")
def callback(request: Request, code: str = "", state: str = "", error: str = "", db: Session = Depends(get_db),
             settings: Settings = Depends(settings_dep), clients: ClientFactory = Depends(client_factory)):
    expected = request.session.pop("oauth_state", "")
    if not expected or not hmac.compare_digest(expected.encode(), state.encode()):
        flash(request, "A autorização expirou ou não foi iniciada aqui. Clique em Conectar conta de novo.", "error")
    elif error or not code:
        flash(request, "A autorização foi cancelada no Instagram.", "error")
    else:
        _run(request, clients, lambda client: instagram_service.connect_with_code(db, settings, client, code),
             "Conta conectada.")
    return back("/settings", "/settings")


def _run(request: Request, clients: ClientFactory, action: Callable[[InstagramClient], object], success: str) -> None:
    try:
        connect_limiter.check(client_key(request))
        with clients() as client:
            action(client)
        flash(request, success)
    except HTTPException as exc:
        flash(request, str(exc.detail), "error")
    except ServiceError as exc:
        flash(request, str(exc), "error")


@router.post("/instagram/import")
def import_token(request: Request, db: Session = Depends(get_db), settings: Settings = Depends(settings_dep),
                 clients: ClientFactory = Depends(client_factory)):
    _run(request, clients, lambda client: instagram_service.import_env_token(db, settings, client),
         "Conta conectada com o token do servidor.")
    return back("/settings", "/settings")


@router.post("/instagram/verify")
def verify(request: Request, db: Session = Depends(get_db), settings: Settings = Depends(settings_dep),
           clients: ClientFactory = Depends(client_factory)):
    _run(request, clients, lambda client: instagram_service.verify(db, settings, client),
         "Conexão verificada: o Instagram aceitou o token.")
    return back("/settings", "/settings")


@router.post("/instagram/disconnect")
def disconnect(request: Request, db: Session = Depends(get_db)):
    try:
        instagram_service.disconnect(db)
        flash(request, "Conta desconectada e token apagado.")
    except ServiceError as exc:
        flash(request, str(exc), "error")
    return back("/settings", "/settings")
