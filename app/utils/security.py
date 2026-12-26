import hashlib
import hmac
import secrets
import threading
import time
import uuid
from collections import defaultdict, deque

from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error, InvalidHashError
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database.connection import get_db
from app.database.models import User

_hasher = PasswordHasher()
# Verificado quando o usuário não existe, para o tempo de resposta não revelar isso.
_DUMMY_HASH = _hasher.hash(secrets.token_hex(16))


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (Argon2Error, InvalidHashError):
        return False


class CipherError(Exception):
    pass


class TokenCipher:
    def __init__(self, settings: Settings) -> None:
        if not settings.token_encryption_key:
            raise CipherError("Defina TOKEN_ENCRYPTION_KEY para guardar o token do Instagram.")
        keys = settings.token_encryption_key.get_secret_value().split(",")
        self._fernet = MultiFernet([Fernet(k.strip()) for k in keys])

    def encrypt(self, value: str) -> str:
        return self._fernet.encrypt(value.encode()).decode()

    def decrypt(self, value: str) -> str:
        try:
            return self._fernet.decrypt(value.encode()).decode()
        except InvalidToken as exc:
            raise CipherError(
                "O token guardado não pode ser lido: TOKEN_ENCRYPTION_KEY mudou. Conecte a conta novamente."
            ) from exc


def sign_media(video_id: uuid.UUID, expires: int, settings: Settings) -> str:
    key = settings.app_secret_key.get_secret_value().encode()
    return hmac.new(key, f"media:{video_id}:{expires}".encode(), hashlib.sha256).hexdigest()


def verify_media(video_id: uuid.UUID, expires: int, signature: str, settings: Settings) -> bool:
    expected = sign_media(video_id, expires, settings)
    return hmac.compare_digest(expected.encode(), signature.encode()) and expires > time.time()


class RateLimiter:
    """Janela deslizante em memória; adequada porque o web roda em um único processo."""

    def __init__(self, limit: int, window_seconds: int) -> None:
        self.limit, self.window = limit, window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            for stale in [k for k, h in self._hits.items() if not h or h[-1] <= now - self.window]:
                del self._hits[stale]
            hits = self._hits[key]
            while hits and hits[0] <= now - self.window:
                hits.popleft()
            if len(hits) >= self.limit:
                wait = int(hits[0] + self.window - now) + 1
                raise HTTPException(429, f"Muitas tentativas. Aguarde {wait} segundos.",
                                    headers={"Retry-After": str(wait)})
            hits.append(now)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


login_limiter = RateLimiter(10, 300)
upload_limiter = RateLimiter(60, 3600)
connect_limiter = RateLimiter(20, 600)


def client_key(request: Request) -> str:
    return request.client.host if request.client else "desconhecido"


class LoginRequired(Exception):
    pass


def require_user(request: Request, db: Session = Depends(get_db)) -> User:
    try:
        user = db.get(User, uuid.UUID(request.session["user_id"]))
    except (KeyError, ValueError):
        user = None
    if not user or user.session_version != request.session.get("session_version"):
        raise LoginRequired
    request.state.user = user
    return user


def csrf_token(request: Request) -> str:
    return request.session.setdefault("csrf", secrets.token_urlsafe(32))


async def verify_csrf(request: Request) -> None:
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    expected = request.session.get("csrf", "")
    received = request.headers.get("X-CSRF-Token", "")
    if not received and "form" in request.headers.get("content-type", ""):
        received = str((await request.form()).get("csrf_token", ""))
    if not expected or not hmac.compare_digest(expected.encode(), received.encode()):
        raise HTTPException(403, "A página expirou. Recarregue e tente de novo.")


def settings_dep() -> Settings:
    return get_settings()
