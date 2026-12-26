"""Scheduler, armazenamento, conta e cliente HTTP."""

import logging
from datetime import timedelta

import boto3
import httpx
import pytest
from alembic import command
from alembic.config import Config
from moto import mock_aws
from pydantic import SecretStr
from sqlalchemy.exc import IntegrityError

from app.config import BASE_DIR
from app.database.connection import get_engine
from app.database.models import ConnectionStatus, InstagramAccount, PostStatus, WorkerHeartbeat
from app.integrations.instagram import InstagramClient, authentication
from app.integrations.instagram.exceptions import NetworkError
from app.scheduler.recovery import release_dead_workers, report_pending
from app.scheduler.tasks import SchedulerTasks
from app.services import instagram_service
from app.services.errors import ServiceError
from app.services.storage_service import LocalStorage, S3Storage, StorageError
from app.utils.datetime_utils import utcnow
from app.utils.security import TokenCipher


def test_migration_matches_models():
    command.check(Config(BASE_DIR / "alembic.ini"))


def test_migration_is_reversible():
    config = Config(BASE_DIR / "alembic.ini")
    get_engine().dispose()
    command.downgrade(config, "base")
    command.upgrade(config, "head")


# --- Scheduler ---

def test_tick_publishes_and_heartbeat(make_engine, make_post, account, sessions, settings, reload, clock, db):
    tasks = SchedulerTasks(sessions, settings, make_engine())
    post = make_post()
    tasks.heartbeat()
    tasks.tick()
    clock.advance(minutes=2)
    tasks.tick()
    tasks.heartbeat()
    beat = db.query(WorkerHeartbeat).one()
    assert reload(post).status == PostStatus.PUBLISHED and beat.last_tick_at and not beat.last_error


def test_tick_survives_database_failure(make_engine, sessions, settings, monkeypatch):
    tasks = SchedulerTasks(sessions, settings, make_engine())
    monkeypatch.setattr(tasks.engine, "run_once", lambda: 1 / 0)
    assert tasks.tick() == 0 and tasks.last_error == "ZeroDivisionError"


def test_dead_worker_is_released_and_live_is_kept(make_post, db, reload):
    until = utcnow() + timedelta(minutes=10)
    dead = make_post(PostStatus.PROCESSING, locked_by="morto", locked_until=until)
    live = make_post(PostStatus.PUBLISHING, locked_by="vivo", locked_until=until)
    now = utcnow()
    db.add_all([WorkerHeartbeat(worker_id="morto", hostname="h", started_at=now, last_seen_at=now - timedelta(hours=1)),
                WorkerHeartbeat(worker_id="vivo", hostname="h", started_at=now, last_seen_at=now)])
    db.commit()
    assert release_dead_workers(db) == 1
    assert reload(dead).locked_by is None and reload(dead).status == PostStatus.PROCESSING
    assert reload(live).locked_by == "vivo"


def test_startup_report(make_post, db):
    make_post(), make_post(PostStatus.PUBLISHING), make_post(minutes=60)
    assert report_pending(db) == {"vencidas": 1, "em_processamento": 0, "resultado_a_confirmar": 1,
                                  "aguardando_tentativa": 0}


# --- Armazenamento ---

def test_local_storage(settings, tmp_path):
    storage = LocalStorage(settings.model_copy(update={"storage_path": tmp_path / "s"}))
    source = tmp_path / "a.mp4"
    source.write_bytes(b"conteudo")
    storage.check()
    storage.save(source, "videos/a.mp4", "video/mp4")
    assert b"".join(storage.read("videos/a.mp4")) == b"conteudo" and not source.exists()
    storage.delete("videos/a.mp4")
    with pytest.raises(StorageError):
        next(storage.read("videos/a.mp4"))
    for key in ("../fora", "videos/../../fora"):
        with pytest.raises(StorageError):
            storage.delete(key)


def test_s3_storage(settings, tmp_path):
    import uuid

    with mock_aws():
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket="reels")
        storage = S3Storage(settings.model_copy(update={
            "s3_bucket": "reels", "s3_region": "us-east-1", "s3_access_key": SecretStr("chave"),
            "s3_secret_key": SecretStr("segredo")}))
        source = tmp_path / "a.mp4"
        source.write_bytes(b"conteudo")
        storage.check()
        storage.save(source, "videos/a.mp4", "video/mp4")
        assert b"".join(storage.read("videos/a.mp4")) == b"conteudo"
        url = storage.public_url(uuid.uuid4(), "videos/a.mp4")
        assert url.startswith("https://") and "X-Amz-Expires=21600" in url and "segredo" not in url
        storage.delete("videos/a.mp4")
        with pytest.raises(StorageError):
            next(storage.read("videos/a.mp4"))


# --- Conta ---

def client(settings, meta):
    return InstagramClient(settings, transport=meta.transport)


def test_connect_encrypts_token(db, settings, meta):
    row = instagram_service.connect_with_code(db, settings, client(settings, meta), "codigo#_")
    assert "longo" not in row.access_token_encrypted
    assert instagram_service.get_credentials(db, settings).token == "longo"
    assert next(p for n, _, p in meta.calls if n == "code")["code"] == "codigo"
    assert row.token_expires_at > utcnow() + timedelta(days=59)
    instagram_service.connect_with_code(db, settings, client(settings, meta), "outro")
    assert db.query(InstagramAccount).count() == 1


def test_only_one_account(db, account):
    db.add(InstagramAccount(instagram_user_id="2", account_name="b", connection_status=ConnectionStatus.CONNECTED))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


@pytest.mark.parametrize("age,left,expected", [(25, 10, True), (25, 40, False), (2, 10, False), (25, None, True)])
def test_token_refresh_rules(db, settings, meta, account, age, left, expected):
    account.token_refreshed_at = utcnow() - timedelta(hours=age)
    account.token_expires_at = utcnow() + timedelta(days=left) if left else None
    db.commit()
    assert instagram_service.refresh_if_needed(db, settings, client(settings, meta)) is expected
    token = instagram_service.get_credentials(db, settings).token
    assert token == ("renovado" if expected else "token-secreto")


def test_network_failure_does_not_disconnect(db, settings, meta, account):
    meta.next("me", httpx.ConnectTimeout("x"))
    with pytest.raises(ServiceError, match="agora"):
        instagram_service.verify(db, settings, client(settings, meta))
    db.refresh(account)
    assert account.connection_status == ConnectionStatus.CONNECTED


def test_changed_encryption_key_is_explained(db, settings, account):
    from cryptography.fernet import Fernet

    other = settings.model_copy(update={"token_encryption_key": SecretStr(Fernet.generate_key().decode())})
    with pytest.raises(Exception, match="TOKEN_ENCRYPTION_KEY"):
        instagram_service.get_credentials(db, other)
    assert TokenCipher(other)


def test_client_timeout_hides_token(settings, meta, caplog):
    meta.next("me", httpx.ReadTimeout("https://graph.instagram.com/me?access_token=SEGREDO"))
    with caplog.at_level(logging.DEBUG), pytest.raises(NetworkError) as error:
        authentication.get_profile(client(settings, meta), "SEGREDO")
    assert "SEGREDO" not in str(error.value) + caplog.text
    assert "SEGREDO" not in "".join(str(r.__dict__) for r in caplog.records)
