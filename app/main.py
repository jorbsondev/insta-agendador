import logging
import time
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.cors import CORSMiddleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.config import BASE_DIR, Settings, get_settings
from app.routes import api, auth, calendar, dashboard, history, queue, settings, videos
from app.routes.common import templates
from app.services.errors import ServiceError
from app.utils.logging import configure_logging
from app.utils.security import LoginRequired

logger = logging.getLogger("app.http")


def content_security_policy(config: Settings) -> str:
    media = "'self' blob:"
    if config.storage_type == "s3":
        # A prévia do vídeo é um redirecionamento para a URL pré-assinada.
        endpoint = urlsplit(config.s3_endpoint or "")
        media += f" {endpoint.scheme}://{endpoint.netloc}" if endpoint.netloc else " https://*.amazonaws.com"
        if endpoint.netloc:
            media += f" {endpoint.scheme}://{config.s3_bucket}.{endpoint.netloc}"
    return ("default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; connect-src 'self'; "
            f"img-src 'self' data:; media-src {media}; base-uri 'none'; frame-ancestors 'none'; "
            "form-action 'self' https://www.instagram.com")


def _wants_json(request: Request) -> bool:
    return request.url.path.startswith("/api/") or request.url.path == "/queue/reorder"


def _error(request: Request, status: int, message: str, headers: dict[str, str] | None = None) -> Response:
    if _wants_json(request) or request.headers.get("HX-Request"):
        return JSONResponse({"detail": message}, status, headers)
    return templates.TemplateResponse(request, "error.html", {"status": status, "message": message}, status, headers)


def create_app() -> FastAPI:
    config = get_settings()
    configure_logging(config.log_level)
    docs = not config.is_production
    app = FastAPI(title="Reel Scheduler", version="1.0.0", docs_url=None, redoc_url=None,
                  openapi_url="/api/openapi.json" if docs else None)

    csp = content_security_policy(config)

    @app.middleware("http")
    async def headers_and_log(request: Request, call_next):
        started = time.monotonic()
        response = await call_next(request)
        response.headers.setdefault("Content-Security-Policy", csp)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        if config.is_production:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        path = request.url.path
        if path.startswith("/static/"):
            # Revalida por ETag: um deploy novo aparece sem limpar o cache.
            response.headers["Cache-Control"] = "no-cache"
        else:
            response.headers.setdefault("Cache-Control", "no-store")
            if path not in ("/healthz", "/readyz"):
                # Sem query string: ela pode conter code, state ou assinatura.
                logger.info("Requisição", extra={"method": request.method, "path": path,
                                                 "http_status": response.status_code,
                                                 "ms": round((time.monotonic() - started) * 1000)})
        return response

    app.add_middleware(SessionMiddleware, secret_key=config.app_secret_key.get_secret_value(),
                       session_cookie="reels_session", max_age=7 * 86400, same_site="lax",
                       https_only=config.app_base_url.startswith("https://"))
    app.add_middleware(CORSMiddleware, allow_origins=[config.app_base_url], allow_credentials=False,
                       allow_methods=["GET"], allow_headers=[])
    app.add_middleware(TrustedHostMiddleware,
                       allowed_hosts=[urlsplit(config.app_base_url).hostname or "localhost", "localhost", "127.0.0.1"])

    @app.exception_handler(LoginRequired)
    async def login_required(request: Request, _: LoginRequired) -> Response:
        if _wants_json(request):
            return JSONResponse({"detail": "Entre para continuar."}, 401)
        if request.headers.get("HX-Request"):
            return HTMLResponse("", headers={"HX-Redirect": "/login"})
        target = request.url.path if request.method == "GET" else "/"
        return RedirectResponse(f"/login?next={quote(target)}", 303)

    @app.exception_handler(ServiceError)
    async def service_error(request: Request, exc: ServiceError) -> Response:
        return _error(request, exc.status_code, str(exc))

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: HTTPException) -> Response:
        message = "Página não encontrada." if exc.status_code == 404 and exc.detail == "Not Found" else str(exc.detail)
        return _error(request, exc.status_code, message, exc.headers)

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError) -> Response:
        if _wants_json(request):
            fields = [{"campo": ".".join(map(str, e["loc"][1:])), "erro": e["msg"]} for e in exc.errors()]
            return JSONResponse({"detail": "Dados inválidos.", "errors": fields}, 422)
        return _error(request, 422, "Os dados enviados são inválidos.")

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception) -> Response:
        logger.error("Erro não tratado", exc_info=exc, extra={"path": request.url.path})
        return _error(request, 500, "Erro interno. Consulte os logs do servidor.")

    app.mount("/static", StaticFiles(directory=BASE_DIR / "app" / "static"), name="static")
    for router in (dashboard.public, videos.public, auth.router, dashboard.router, videos.router, queue.router,
                   calendar.router, history.router, settings.router, api.router):
        app.include_router(router)
    return app


app = create_app()
