"""Ambiente de testes: PostgreSQL e FFmpeg reais, Meta sempre simulada.

Usa TEST_DATABASE_URL se definida (o banco é APAGADO); senão, sobe o PostgreSQL embarcado do pgserver.
"""

import os
import socket
import subprocess
import tempfile
from pathlib import Path

from cryptography.fernet import Fernet

_tmp = tempfile.TemporaryDirectory(prefix="reels-test-", ignore_cleanup_errors=True)
_embedded = None
if not os.environ.get("TEST_DATABASE_URL"):
    from scripts import dev_postgres

    # Servidor próprio por processo: permite rodar partes da suíte em paralelo.
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    _embedded = Path(_tmp.name) / "postgres"
    dev_postgres.start(_embedded, port=port, database="reels_test", options="-c fsync=off")
    os.environ["TEST_DATABASE_URL"] = f"postgresql+psycopg://postgres@127.0.0.1:{port}/reels_test"

os.environ |= {
    "APP_ENV": "test", "APP_SECRET_KEY": "chave-de-teste-" * 4, "APP_BASE_URL": "https://reels.test",
    "APP_TIMEZONE": "America/Bahia", "DATABASE_URL": os.environ["TEST_DATABASE_URL"],
    "TOKEN_ENCRYPTION_KEY": Fernet.generate_key().decode(), "STORAGE_TYPE": "local", "STORAGE_PATH": f"{_tmp.name}/storage",
    "INSTAGRAM_APP_ID": "app-id", "INSTAGRAM_APP_SECRET": "app-secret", "INSTAGRAM_ACCESS_TOKEN": "",
    "INSTAGRAM_USER_ID": "", "INSTAGRAM_API_VERSION": "v27.0", "UPLOAD_MAX_SIZE_MB": "50",
    "SCHEDULER_INTERVAL_SECONDS": "30", "PUBLISH_MAX_ATTEMPTS": "3", "INSTAGRAM_POLL_INITIAL_SECONDS": "60",
    "INSTAGRAM_POLL_MAX_SECONDS": "300", "INSTAGRAM_PROCESSING_TIMEOUT_SECONDS": "1800",
    "SCHEDULER_LEASE_SECONDS": "600", "LOG_LEVEL": "WARNING",
}

import re  # noqa: E402
import uuid  # noqa: E402
from datetime import timedelta  # noqa: E402

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.config import BASE_DIR, get_settings  # noqa: E402
from app.database.base import Base  # noqa: E402
from app.database.connection import get_engine, get_session_factory  # noqa: E402
from app.database.models import (  # noqa: E402
    ConnectionStatus,
    InstagramAccount,
    PostStatus,
    ScheduledPost,
    User,
    Video,
)
from app.integrations.instagram import InstagramClient  # noqa: E402
from app.services.publishing_service import PublishingEngine  # noqa: E402
from app.services.storage_service import get_storage  # noqa: E402
from app.utils.datetime_utils import utcnow  # noqa: E402
from app.utils.security import (  # noqa: E402
    TokenCipher,
    connect_limiter,
    hash_password,
    login_limiter,
    upload_limiter,
)
from tests.fake_meta import FakeMeta  # noqa: E402

PASSWORD = "senha-de-teste-123"
PASSWORD_HASH = hash_password(PASSWORD)


@pytest.fixture(scope="session")
def schema():
    with get_engine().begin() as connection:
        connection.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
    command.upgrade(Config(BASE_DIR / "alembic.ini"), "head")


@pytest.fixture(scope="session", autouse=True)
def stop_embedded_server():
    yield
    if _embedded:
        get_engine().dispose()
        dev_postgres.stop(_embedded)


@pytest.fixture(autouse=True)
def clean(request):
    if "unit" in request.path.parts:  # regras puras, sem banco
        return
    request.getfixturevalue("schema")
    with get_engine().begin() as connection:
        for table in reversed(Base.metadata.sorted_tables):  # mais rápido que TRUNCATE em tabelas pequenas
            connection.execute(table.delete())
    for limiter in (login_limiter, upload_limiter, connect_limiter):
        limiter.reset()


@pytest.fixture
def settings():
    return get_settings()


@pytest.fixture
def sessions():
    return get_session_factory()


@pytest.fixture
def db(sessions):
    with sessions() as session:
        yield session


def ffmpeg(output: Path, *extra: str, seconds: float = 4, size: str = "180x320", rate: int = 30) -> Path:
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s={size}:r={rate}:d={seconds}",
                    "-f", "lavfi", "-i", f"sine=d={seconds}", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", *extra, str(output)], check=True)
    return output


@pytest.fixture(scope="session")
def samples(tmp_path_factory):
    """Fábrica de vídeos com cache por nome."""
    folder = tmp_path_factory.mktemp("videos")

    def get(name: str, *extra: str, **options) -> Path:
        path = folder / name
        return path if path.exists() else ffmpeg(path, *extra, **options)

    return get


@pytest.fixture
def make_video(db):
    def make(**values) -> Video:
        key = uuid.uuid4().hex
        video = Video(**{"filename": "reel.mp4", "stored_filename": f"{key}.mp4", "storage_path": f"videos/{key}.mp4",
                         "thumbnail_path": None, "mime_type": "video/mp4", "file_size": 1000, "duration": 10.0,
                         "width": 1080, "height": 1920, "fps": 30.0, "video_codec": "h264", "audio_codec": "aac"}
                      | values)
        db.add(video)
        db.commit()
        return video

    return make


@pytest.fixture
def make_post(db, make_video):
    def make(status=PostStatus.SCHEDULED, minutes=-1, **values) -> ScheduledPost:
        video = values.pop("video", None) or make_video()
        when = utcnow() + timedelta(minutes=minutes) if minutes is not None else None
        if status == PostStatus.PUBLISHED:
            values.setdefault("published_at", utcnow())
        post = ScheduledPost(video_id=video.id, status=status, scheduled_at=when,
                             **{"caption": "Legenda", **values})
        db.add(post)
        db.commit()
        return post

    return make


@pytest.fixture
def account(db, settings):
    row = InstagramAccount(instagram_user_id="17840000", account_name="conta_teste",
                           access_token_encrypted=TokenCipher(settings).encrypt("token-secreto"),
                           token_expires_at=utcnow() + timedelta(days=50), token_refreshed_at=utcnow(),
                           connection_status=ConnectionStatus.CONNECTED)
    db.add(row)
    db.commit()
    return row


@pytest.fixture
def meta(clock):
    return FakeMeta(clock)


class Clock:
    def __init__(self):
        self.offset = timedelta()

    def __call__(self):
        return utcnow() + self.offset

    def advance(self, **delta):
        self.offset += timedelta(**delta)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def make_engine(sessions, settings, meta, clock):
    def make(worker_id="worker-1", **options) -> PublishingEngine:
        return PublishingEngine(sessions, settings, get_storage(),
                                lambda: InstagramClient(settings, transport=meta.transport), worker_id, clock)

    return make


@pytest.fixture
def reload(db):
    def fetch(post) -> ScheduledPost:
        db.rollback()
        db.expire_all()
        return db.get(ScheduledPost, post.id)

    return fetch


class Browser:
    """TestClient com CSRF automático."""

    def __init__(self, client: TestClient):
        self.client = client

    def token(self) -> str:
        page = self.client.get("/settings").text
        found = re.search(r'csrf-token" content="([^"]+)"', page) or re.search(r'csrf_token" value="([^"]+)"', page)
        return found.group(1)

    def get(self, *args, **kwargs):
        return self.client.get(*args, **kwargs)

    def post(self, url, data=None, **kwargs):
        return self.client.post(url, data={"csrf_token": self.token(), **(data or {})}, **kwargs)

    def api(self, method, url, **kwargs):
        headers = {"X-CSRF-Token": self.token(), **kwargs.pop("headers", {})}
        return self.client.request(method, url, headers=headers, **kwargs)

    def upload(self, path: Path, name: str | None = None, mime="video/mp4"):
        return self.api("POST", "/api/videos", content=path.read_bytes(),
                        headers={"X-Filename": name or path.name, "Content-Type": mime})


@pytest.fixture
def anonymous(meta, settings):
    from app.main import app
    from app.routes.settings import client_factory

    app.dependency_overrides[client_factory] = lambda: lambda: InstagramClient(settings, transport=meta.transport)
    with TestClient(app, base_url="https://reels.test", raise_server_exceptions=False) as client:
        yield Browser(client)
    app.dependency_overrides.clear()


@pytest.fixture
def browser(anonymous, db):
    db.add(User(username="admin", password_hash=PASSWORD_HASH))
    db.commit()
    response = anonymous.post("/login", {"username": "admin", "password": PASSWORD})
    assert response.status_code == 200 and "Dashboard" in response.text
    return anonymous
