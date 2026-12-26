"""Fluxos completos: HTTP, PostgreSQL, FFmpeg, disco e worker reais, com a Meta simulada."""

import re
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.database.models import PostStatus, ScheduledPost, User, Video
from app.utils.datetime_utils import to_local, utcnow
from tests.conftest import PASSWORD

PAGES = ["/", "/videos", "/videos/upload", "/schedule/new", "/queue", "/calendar", "/calendar?view=week",
         "/calendar?view=day", "/history", "/settings", "/partials/health"]


def local_fields(when):
    local = to_local(when, "America/Bahia")
    return {"date": local.strftime("%Y-%m-%d"), "time": local.strftime("%H:%M")}


def test_complete_flow(browser, samples, make_engine, meta, clock, account, db, settings):
    uploaded = browser.upload(samples("moov-end.mp4"), "meu%20reel.mp4")
    assert uploaded.status_code == 201, uploaded.text
    video = uploaded.json()
    assert video["filename"] == "meu reel.mp4" and video["height"] == 320
    assert browser.get(f"/videos/{video['id']}/thumbnail").content[:2] == b"\xff\xd8"
    partial = browser.get(f"/videos/{video['id']}/file", headers={"Range": "bytes=0-99"})
    assert partial.status_code == 206 and len(partial.content) == 100
    assert not list((settings.storage_path / "tmp").iterdir())

    when = utcnow() + timedelta(hours=2)
    form = {"video_id": video["id"], "caption": "Olá <script>alert(1)</script> #teste",
            "idempotency_key": str(uuid.uuid4()), **local_fields(when)}
    page = browser.post("/schedule/new", form)
    assert "Reel agendado" in page.text and "<script>alert" not in page.text
    browser.post("/schedule/new", form)
    post = db.scalars(select(ScheduledPost)).one()
    assert abs(post.scheduled_at - when) < timedelta(minutes=1)
    assert local_fields(when)["time"] in browser.get(f"/calendar?view=day&date={local_fields(when)['date']}").text

    engine = make_engine()
    assert engine.run_once() == 0
    clock.advance(hours=2, minutes=1)
    engine.run_once()

    # A Meta baixa o vídeo pelo endereço assinado, sem sessão.
    url = next(p["video_url"] for n, _, p in meta.calls if n == "create").removeprefix("https://reels.test")
    cookies = dict(browser.client.cookies)
    browser.client.cookies.clear()
    download = browser.get(url)
    assert download.status_code == 200 and download.headers["content-type"] == "video/mp4"
    assert download.content[4:8] == b"ftyp" and browser.client.head(url).status_code == 200
    assert browser.get(re.sub(r"sig=\w{4}", "sig=0000", url)).status_code == 403
    browser.client.cookies.update(cookies)

    clock.advance(minutes=2)
    engine.run_once()
    history = browser.get("/history?status=PUBLISHED").text
    assert "https://www.instagram.com/reel/m1/" in history
    assert "Publicado no Instagram" in browser.get(f"/posts/{post.id}").text

    assert "histórico foi mantido" in browser.post(f"/videos/{video['id']}/delete").text
    assert "reel/m1" in browser.get("/history").text
    assert browser.get(f"/videos/{video['id']}/thumbnail").status_code == 200
    assert browser.get(f"/videos/{video['id']}/file").status_code == 404
    assert not list((settings.storage_path / "videos").glob(f"{uuid.UUID(video['id']).hex}*"))


def test_edit_cancel_and_retry(browser, make_post, db, reload):
    post = make_post(minutes=60)
    new = utcnow() + timedelta(days=2)
    page = browser.post(f"/posts/{post.id}/edit", {"caption": "Nova", **local_fields(new)})
    assert "Alterações salvas" in page.text and "Legenda anterior: Legenda" in page.text
    failed = browser.post(f"/posts/{post.id}/edit", {"caption": "x", "date": "2020-01-01", "time": "10:00"})
    assert failed.status_code == 422 and "já passou" in failed.text
    assert "Publicação cancelada" in browser.post(f"/posts/{post.id}/cancel").text
    assert reload(post).status == PostStatus.CANCELLED
    other = make_post(PostStatus.FAILED, last_error="Erro claro")
    assert "Erro claro" in browser.get("/history").text
    browser.post(f"/posts/{other.id}/retry")
    assert reload(other).status == PostStatus.RETRY_PENDING


def test_edit_keeps_seconds_when_time_is_unchanged(browser, make_post, reload):
    post = make_post(minutes=60)
    when = post.scheduled_at
    browser.post(f"/posts/{post.id}/edit", {"caption": "só legenda", **local_fields(when)})
    assert reload(post).scheduled_at == when and reload(post).caption == "só legenda"


def test_reorder_endpoint(browser, make_post):
    first, second = make_post(minutes=60), make_post(minutes=120)
    assert browser.api("POST", "/queue/reorder", json={"ids": [str(second.id), str(first.id)]}).status_code == 204
    assert [p["id"] for p in browser.get("/api/posts").json()] == [str(second.id), str(first.id)]
    assert browser.api("POST", "/queue/reorder", json={"ids": [str(first.id)]}).status_code == 409


def test_json_api(browser, make_video):
    video = make_video()
    body = {"video_id": str(video.id), "caption": "api", "scheduled_at": (utcnow() + timedelta(hours=1)).isoformat()}
    created = browser.api("POST", "/api/posts", json=body)
    assert created.status_code == 201
    url = f"/api/posts/{created.json()['id']}"
    assert browser.api("PUT", url, json={"caption": "b", "scheduled_at": body["scheduled_at"]}).json()["caption"] == "b"
    assert browser.api("POST", f"{url}/retry").status_code == 409
    assert browser.api("DELETE", f"/api/videos/{video.id}").status_code == 409
    assert browser.api("POST", f"{url}/cancel").json()["status"] == "CANCELLED"
    assert [e["event"] for e in browser.get(f"{url}/events").json()] == ["CREATED", "UPDATED", "CANCELLED"]
    assert browser.api("DELETE", f"/api/videos/{video.id}").status_code == 204
    naive = browser.api("POST", "/api/posts", json=body | {"scheduled_at": "2030-01-01T10:00:00"})
    assert naive.status_code == 422
    assert browser.get(f"/api/posts/{uuid.uuid4()}").status_code == 404
    assert browser.get("/api/health").json()["database"]["ok"]


@pytest.mark.parametrize("name,mime,content,status", [
    ("a.mp4", "video/mp4", b"nao e video" * 100, 422), ("a.exe", "video/mp4", b"x", 422),
    ("a.mp4", "text/html", b"x", 422), ("a.mp4", "video/mp4", b"", 422),
    ("a.mp4", "video/mp4", b"\0" * (51 * 1024 * 1024), 413),
])
def test_bad_uploads_leave_nothing_behind(browser, db, settings, name, mime, content, status):
    response = browser.api("POST", "/api/videos", content=content, headers={"X-Filename": name, "Content-Type": mime})
    assert response.status_code == status and response.json()["detail"]
    assert db.query(Video).count() == 0
    tmp = settings.storage_path / "tmp"
    assert not tmp.exists() or not list(tmp.iterdir())


def test_chunked_upload_over_limit_is_cut(browser):
    def chunks():
        for _ in range(52):
            yield b"\0" * 1024 * 1024

    response = browser.api("POST", "/api/videos", content=chunks(),
                           headers={"X-Filename": "a.mp4", "Content-Type": "video/mp4"})
    assert response.status_code == 413


@pytest.mark.parametrize("page", PAGES)
def test_pages_with_and_without_data(browser, make_post, page):
    assert browser.get(page).status_code == 200
    for status in PostStatus:
        make_post(status, minutes=None if status == PostStatus.DRAFT else 30, last_error="erro")
    assert browser.get(page).status_code == 200


def test_every_link_and_form_exists(browser, make_post):
    """Nenhum botão ou link pode apontar para rota inexistente."""
    from app.main import app

    posts = [make_post(s, minutes=30) for s in PostStatus]
    targets = {("GET", "/static/css/app.css")}
    for page in [*PAGES, *(f"/posts/{p.id}" for p in posts)]:
        html = browser.get(page).text
        targets |= {("GET", u) for u in re.findall(r'(?:href|src|hx-get)="(/[^"#]*)"', html)}
        targets |= {("POST", u) for u in re.findall(r'method="post" action="(/[^"]*)"', html)}
    for method, url in targets:
        path = url.replace("&amp;", "&")
        if method == "GET":
            expected = (404,) if path.endswith(("/thumbnail", "/file")) else (200,)
            assert browser.get(path).status_code in expected, path
        else:
            # Sem CSRF, uma rota existente responde 403; uma inexistente, 404 ou 405.
            assert browser.client.post(path).status_code == 403, path
    assert app


def test_icons_exist(browser, make_post):
    sprite = browser.get("/static/images/icons.svg").text
    for status in PostStatus:
        make_post(status, minutes=30)
    names = set()
    for page in PAGES:
        names |= set(re.findall(r"icons\.svg#([\w-]+)", browser.get(page).text))
    assert names and all(f'id="{name}"' in sprite for name in names)


# --- Segurança ---

@pytest.mark.parametrize("path", ["/", "/videos", "/queue", "/settings", "/history", "/calendar"])
def test_pages_require_login(anonymous, path):
    response = anonymous.get(path, follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"].startswith("/login")


def test_api_requires_login(anonymous):
    assert anonymous.get("/api/posts").status_code == 401
    assert anonymous.client.post("/api/videos", content=b"x").status_code == 401


def test_csrf_is_required(browser, make_post, reload):
    post = make_post(minutes=60)
    assert browser.client.post(f"/posts/{post.id}/cancel").status_code == 403
    assert browser.client.post(f"/posts/{post.id}/cancel", data={"csrf_token": "errado"}).status_code == 403
    assert browser.client.post("/api/videos", content=b"x").status_code == 403
    assert reload(post).status == PostStatus.SCHEDULED


def test_login_failures_are_limited(browser):
    browser.post("/logout")
    codes = [browser.post("/login", {"username": "admin", "password": "errada"}).status_code for _ in range(11)]
    assert codes[0] == 401 and codes[-1] == 429


def test_password_change_ends_sessions(browser, db):
    db.query(User).one().session_version += 1
    db.commit()
    assert browser.get("/", follow_redirects=False).status_code == 303


def test_security_headers_and_cookie(browser):
    response = browser.post("/login", {"username": "admin", "password": PASSWORD}, follow_redirects=False)
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=lax" in cookie
    page = browser.get("/")
    assert "script-src 'self'" in page.headers["content-security-policy"]
    assert not re.search(r"<script(?![^>]*src=)|\son\w+=|\sstyle=", page.text)
    assert page.headers["x-frame-options"] == "DENY"


def test_unknown_host_and_origin(anonymous):
    assert anonymous.get("/healthz", headers={"Host": "mal.com"}).status_code == 400
    response = anonymous.get("/healthz", headers={"Origin": "https://mal.com"})
    assert "access-control-allow-origin" not in response.headers


def test_oauth_flow(browser, db):
    started = browser.post("/instagram/connect", follow_redirects=False)
    location = started.headers["location"]
    assert location.startswith("https://www.instagram.com/oauth/authorize?") and "app-secret" not in location
    state = re.search(r"state=([^&]+)", location).group(1)
    assert "expirou" in browser.get("/instagram/callback?code=x&state=errado").text
    assert "expirou" in browser.get(f"/instagram/callback?code=x&state={state}").text  # uso único
    location = browser.post("/instagram/connect", follow_redirects=False).headers["location"]
    page = browser.get(f"/instagram/callback?code=abc&state={re.search(r'state=([^&]+)', location).group(1)}")
    assert "Conta conectada" in page.text and "@conta_teste" in page.text and "longo" not in page.text
    assert "Conexão verificada" in browser.post("/instagram/verify").text
    assert "Conta desconectada" in browser.post("/instagram/disconnect").text


def test_preferences(browser):
    data = {"timezone": "America/Sao_Paulo", "upload_max_size_mb": "1", "scheduler_interval_seconds": "45"}
    assert "Preferências salvas" in browser.post("/settings", data).text
    big = browser.api("POST", "/api/videos", content=b"\0" * (2 * 1024 * 1024),
                      headers={"X-Filename": "a.mp4", "Content-Type": "video/mp4"})
    assert big.status_code == 413
    for bad in ({"timezone": "Marte/Base"}, {"upload_max_size_mb": "999"}, {"scheduler_interval_seconds": "1"}):
        assert "notice error" in browser.post("/settings", data | bad).text
