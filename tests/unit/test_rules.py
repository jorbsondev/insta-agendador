import json
import logging
from datetime import UTC, date, datetime, time

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.database.models import PostStatus, ScheduledPost
from app.database.models.scheduled_post import TRANSITIONS, InvalidTransition
from app.integrations.instagram import exceptions as ig
from app.routes.calendar import period
from app.routes.common import back, parse_schedule
from app.services.errors import ServiceError
from app.services.scheduling_service import validate_caption, validate_schedule
from app.services.upload_service import clean_filename
from app.utils.datetime_utils import InvalidLocalTime, local_to_utc, to_local, utcnow
from app.utils.logging import JsonFormatter, redact
from app.utils.security import RateLimiter, TokenCipher, hash_password, sign_media, verify_media, verify_password


def test_bahia_converts_to_utc_and_back():
    utc = local_to_utc(date(2027, 1, 10), time(22, 30), "America/Bahia")
    assert utc == datetime(2027, 1, 11, 1, 30, tzinfo=UTC)
    assert to_local(utc, "America/Bahia").strftime("%d %H:%M") == "10 22:30"


def test_nonexistent_dst_time_is_refused():
    with pytest.raises(InvalidLocalTime):
        local_to_utc(date(2027, 3, 14), time(2, 30), "America/New_York")


def test_naive_datetime_is_refused():
    with pytest.raises(ValueError):
        to_local(datetime(2027, 1, 1), "America/Bahia")  # noqa: DTZ001


@pytest.mark.parametrize("day,clock", [("2027-01-01", ""), ("", "10:00"), ("xx", "10:00"), ("2027-02-30", "10:00")])
def test_invalid_form_schedule(day, clock):
    with pytest.raises(ServiceError):
        parse_schedule(day, clock, "America/Bahia")


def test_empty_form_schedule_is_draft():
    assert parse_schedule("", "", "America/Bahia") is None


def test_past_schedule_is_refused():
    with pytest.raises(ServiceError, match="já passou"):
        validate_schedule(utcnow())


@pytest.mark.parametrize("source", list(PostStatus))
@pytest.mark.parametrize("target", list(PostStatus))
def test_every_transition_follows_the_table(source, target):
    post = ScheduledPost(status=source)
    if target in TRANSITIONS[source]:
        post.transition(target)
        assert post.status == target
    else:
        with pytest.raises(InvalidTransition):
            post.transition(target)


def test_published_is_final():
    assert not TRANSITIONS[PostStatus.PUBLISHED]


@pytest.mark.parametrize("caption", ["a" * 2201, "#a " * 31, "@a " * 21])
def test_caption_limits(caption):
    with pytest.raises(ServiceError):
        validate_caption(caption)


def test_caption_at_the_limit():
    assert len(validate_caption("a" * 2200)) == 2200
    validate_caption("#a " * 30 + "@b " * 20 + "email@site.com")


@pytest.mark.parametrize("code,subcode,status,expected", [
    (190, 463, 400, ig.TokenExpiredError), (190, None, 401, ig.AuthError), (10, None, 403, ig.PermissionDeniedError),
    (200, None, 403, ig.PermissionDeniedError), (4, None, 400, ig.RateLimitError), (4, 2207051, 400, ig.SpamError),
    (9, 2207042, 400, ig.PublishLimitError), (9004, 2207052, 400, ig.MediaDownloadError),
    (352, 2207026, 400, ig.IncompatibleVideoError), (24, 2207008, 400, ig.ContainerExpiredError),
    (9007, 2207027, 400, ig.ContainerNotReadyError), (-1, 2207001, 400, ig.TransientError),
    (25, 2207050, 400, ig.AccountRestrictedError), (100, None, 400, ig.InstagramError),
])
def test_meta_error_mapping(code, subcode, status, expected):
    error = ig.error_from_response(status, {"error": {"code": code, "error_subcode": subcode, "message": "x"}})
    assert type(error) is expected


def test_server_error_without_json_is_transient():
    assert type(ig.error_from_response(502, None)) is ig.TransientError


def test_logs_hide_credentials():
    record = logging.makeLogRecord({"name": "x", "levelname": "INFO", "url": "https://a/?access_token=SEGREDO&b=1",
                                    "msg": "client_secret=SEGREDO code=SEGREDO {'access_token': 'SEGREDO'}"})
    output = JsonFormatter().format(record)
    assert "SEGREDO" not in output and json.loads(output)["url"].endswith("&b=1")
    assert "SEGREDO" not in redact("Authorization: Bearer SEGREDO")
    assert "IGAA" not in redact("falhou com IGAA" + "x" * 60)


def test_password_hash():
    hashed = hash_password("uma senha longa")
    assert hashed.startswith("$argon2id$")
    assert verify_password(hashed, "uma senha longa")
    assert not verify_password(hashed, "outra") and not verify_password(None, "x")


def test_token_cipher_roundtrip_and_rotation(settings):
    from cryptography.fernet import Fernet
    from pydantic import SecretStr

    encrypted = TokenCipher(settings).encrypt("token")
    assert "token" not in encrypted
    old = settings.token_encryption_key.get_secret_value()
    rotated = settings.model_copy(update={"token_encryption_key": SecretStr(f"{Fernet.generate_key().decode()},{old}")})
    assert TokenCipher(rotated).decrypt(encrypted) == "token"


def test_media_signature(settings):
    import time as clock
    import uuid

    video, expires = uuid.uuid4(), int(clock.time()) + 60
    signature = sign_media(video, expires, settings)
    assert verify_media(video, expires, signature, settings)
    assert not verify_media(video, expires + 1, signature, settings)
    assert not verify_media(uuid.uuid4(), expires, signature, settings)
    assert not verify_media(video, 1, sign_media(video, 1, settings), settings)


def test_rate_limiter():
    from fastapi import HTTPException

    limiter = RateLimiter(2, 60)
    limiter.check("a"), limiter.check("a"), limiter.check("b")
    with pytest.raises(HTTPException) as error:
        limiter.check("a")
    assert error.value.status_code == 429


@pytest.mark.parametrize("target", ["//mal.com", "https://mal.com", "/\\mal.com", "", None, "javascript:x"])
def test_open_redirect_is_blocked(target):
    assert back(target, "/queue").headers["location"] == "/queue"


def test_filename_is_cleaned():
    assert clean_filename("..\\..\\a/b\x00c.mp4") == "bc.mp4"
    assert len(clean_filename("a" * 400 + ".mp4")) <= 255


def test_calendar_periods():
    days, previous, following, title = period("month", date(2026, 12, 26))
    assert days[0] == date(2026, 11, 30) and previous == date(2026, 11, 1) and following == date(2027, 1, 1)
    assert title == "dezembro de 2026"
    assert len(period("week", date(2026, 12, 26))[0]) == 7


def base(**values):
    return {"app_secret_key": "x" * 40, "database_url": "postgresql+psycopg://x/y", "_env_file": None} | values


def test_production_requires_https():
    with pytest.raises(ValidationError, match="https"):
        Settings(**base(app_env="production", app_base_url="http://site.com"))


def test_upload_limit_cannot_exceed_meta():
    with pytest.raises(ValidationError):
        Settings(**base(upload_max_size_mb=301))


def test_secrets_do_not_appear_in_repr(settings):
    assert "app-secret" not in repr(settings) and "chave-de-teste" not in repr(settings)
