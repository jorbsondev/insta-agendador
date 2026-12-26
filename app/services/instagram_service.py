"""Conta conectada: autorização, verificação e renovação do token."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.database.models import ConnectionStatus, InstagramAccount, ScheduledPost
from app.database.models.scheduled_post import IN_FLIGHT
from app.integrations.instagram import InstagramClient, authentication
from app.integrations.instagram.exceptions import (
    AuthError,
    InstagramError,
    NotConnectedError,
    PermissionDeniedError,
    TokenExpiredError,
)
from app.services.errors import Conflict, ServiceError
from app.utils.datetime_utils import utcnow
from app.utils.security import CipherError, TokenCipher

logger = logging.getLogger(__name__)
ClientFactory = Callable[[], InstagramClient]
REFRESH_WHEN_LEFT = timedelta(days=15)
MIN_TOKEN_AGE = timedelta(hours=24)


@dataclass(frozen=True)
class Credentials:
    user_id: str
    token: str

    def __repr__(self) -> str:
        return f"Credentials(user_id={self.user_id})"


def get_account(db: Session) -> InstagramAccount | None:
    return db.scalar(select(InstagramAccount))


def get_credentials(db: Session, settings: Settings) -> Credentials:
    account = get_account(db)
    if not account or not account.access_token_encrypted:
        raise NotConnectedError
    if account.connection_status == ConnectionStatus.EXPIRED or (
            account.token_expires_at and account.token_expires_at <= utcnow()):
        raise TokenExpiredError
    try:
        return Credentials(account.instagram_user_id, TokenCipher(settings).decrypt(account.access_token_encrypted))
    except CipherError as exc:
        raise AuthError(str(exc)) from exc


def _save(db: Session, settings: Settings, profile: authentication.Profile, token: str,
          expires_in: int | None) -> InstagramAccount:
    account = db.scalar(select(InstagramAccount).with_for_update())
    if account and account.instagram_user_id != profile.user_id and db.scalar(
            select(func.count()).select_from(ScheduledPost).where(ScheduledPost.status.in_(IN_FLIGHT))):
        db.rollback()
        raise Conflict("Há uma publicação em andamento na conta atual. Aguarde o término para trocar de conta.")
    now = utcnow()
    if not account:
        account = InstagramAccount(instagram_user_id=profile.user_id)
        db.add(account)
    account.instagram_user_id = profile.user_id
    account.account_name = profile.username
    account.access_token_encrypted = TokenCipher(settings).encrypt(token)
    account.token_expires_at = now + timedelta(seconds=expires_in) if expires_in else None
    account.token_refreshed_at = now
    account.connection_status = ConnectionStatus.CONNECTED
    account.last_checked_at, account.last_error = now, None
    db.commit()
    logger.info("Conta do Instagram conectada", extra={"instagram_user_id": profile.user_id})
    return account


def connect_with_code(db: Session, settings: Settings, client: InstagramClient, code: str) -> InstagramAccount:
    try:
        short = authentication.exchange_code(client, code)
        token = authentication.exchange_long_lived(client, short)
        profile = authentication.get_profile(client, token.value)
        return _save(db, settings, profile, token.value, token.expires_in)
    except InstagramError as exc:
        raise ServiceError(f"Não foi possível conectar a conta. {exc.message}") from exc
    except CipherError as exc:
        raise ServiceError(str(exc)) from exc


def import_env_token(db: Session, settings: Settings, client: InstagramClient) -> InstagramAccount:
    """Usa INSTAGRAM_ACCESS_TOKEN, gerado no painel da Meta. A validade só é conhecida após a 1ª renovação."""
    if not settings.instagram_access_token:
        raise ServiceError("INSTAGRAM_ACCESS_TOKEN não está definido no servidor.")
    token = settings.instagram_access_token.get_secret_value()
    try:
        profile = authentication.get_profile(client, token)
        if settings.instagram_user_id and settings.instagram_user_id != profile.user_id:
            raise ServiceError(f"O token pertence à conta {profile.user_id}, diferente de INSTAGRAM_USER_ID.")
        return _save(db, settings, profile, token, None)
    except InstagramError as exc:
        raise ServiceError(f"O token do servidor não foi aceito. {exc.message}") from exc
    except CipherError as exc:
        raise ServiceError(str(exc)) from exc


def mark_auth_failure(db: Session, error: InstagramError) -> None:
    if account := get_account(db):
        account.connection_status = (
            ConnectionStatus.EXPIRED if isinstance(error, TokenExpiredError) else ConnectionStatus.ERROR)
        account.last_error, account.last_checked_at = error.message, utcnow()
        db.commit()


def verify(db: Session, settings: Settings, client: InstagramClient) -> InstagramAccount:
    try:
        credentials = get_credentials(db, settings)
        profile = authentication.get_profile(client, credentials.token)
    except (AuthError, PermissionDeniedError) as exc:
        mark_auth_failure(db, exc)
        raise ServiceError(exc.message) from exc
    except InstagramError as exc:  # rede ou instabilidade: não prova que a conexão caiu
        raise ServiceError(f"Não foi possível verificar agora. {exc.message}") from exc
    account = get_account(db)
    if not account:
        raise ServiceError("A conta foi desconectada durante a verificação.")
    account.account_name = profile.username
    account.connection_status = ConnectionStatus.CONNECTED
    account.last_checked_at, account.last_error = utcnow(), None
    db.commit()
    return account


def disconnect(db: Session) -> None:
    account = db.scalar(select(InstagramAccount).with_for_update())
    if not account:
        return
    if db.scalar(select(func.count()).select_from(ScheduledPost).where(ScheduledPost.status.in_(IN_FLIGHT))):
        db.rollback()
        raise Conflict("Há uma publicação em andamento. Aguarde o término para desconectar.")
    account.access_token_encrypted = account.token_expires_at = account.last_error = None
    account.connection_status = ConnectionStatus.DISCONNECTED
    db.commit()


def refresh_if_needed(db: Session, settings: Settings, client: InstagramClient) -> bool:
    """Renova tokens com 24 h ou mais, quando faltam 15 dias ou a validade é desconhecida."""
    account = get_account(db)
    if not account or not account.access_token_encrypted or account.connection_status != ConnectionStatus.CONNECTED:
        return False
    now = utcnow()
    if account.token_refreshed_at and now - account.token_refreshed_at < MIN_TOKEN_AGE:
        return False
    if account.token_expires_at and account.token_expires_at - now > REFRESH_WHEN_LEFT:
        return False
    previous = account.access_token_encrypted
    try:
        token = authentication.refresh(client, get_credentials(db, settings).token)
    except AuthError as exc:
        mark_auth_failure(db, exc)
        logger.error("O token não pôde ser renovado", extra=exc.log_data)
        return False
    except InstagramError as exc:
        logger.warning("Renovação do token adiada", extra=exc.log_data)
        return False
    current = db.scalar(select(InstagramAccount).with_for_update().execution_options(populate_existing=True))
    if not current or current.access_token_encrypted != previous:  # reconectada nesse meio-tempo
        db.rollback()
        return False
    current.access_token_encrypted = TokenCipher(settings).encrypt(token.value)
    current.token_expires_at = now + timedelta(seconds=token.expires_in)
    current.token_refreshed_at = now
    db.commit()
    logger.info("Token do Instagram renovado")
    return True
