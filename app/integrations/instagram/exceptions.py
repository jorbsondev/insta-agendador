"""Erros da Meta traduzidos para decisões do sistema.

Códigos: developers.facebook.com/docs/instagram-platform/instagram-graph-api/reference/error-codes
"""

from typing import Any


class InstagramError(Exception):
    """`retryable`: outra tentativa automática pode dar certo.
    `rejected`: a Meta recusou de forma inequívoca, portanto nada foi publicado."""

    retryable = False
    rejected = False
    user_message = "O Instagram recusou a operação."

    def __init__(self, detail: str = "", *, code: int | None = None, subcode: int | None = None,
                 http_status: int | None = None, trace_id: str | None = None) -> None:
        super().__init__(detail or self.user_message)
        self.detail, self.code, self.subcode = detail, code, subcode
        self.http_status, self.trace_id = http_status, trace_id

    @property
    def message(self) -> str:
        return f"{self.user_message} Resposta da Meta: {self.detail}" if self.detail else self.user_message

    @property
    def log_data(self) -> dict[str, Any]:
        data = {"error": type(self).__name__, "code": self.code, "subcode": self.subcode,
                "http_status": self.http_status, "fbtrace_id": self.trace_id}
        return {k: v for k, v in data.items() if v is not None}


class NotConnectedError(InstagramError):
    rejected = True
    user_message = "Nenhuma conta do Instagram está conectada. Conecte em Configurações e reprocesse."


class AuthError(InstagramError):
    rejected = True
    user_message = "O token do Instagram é inválido. Conecte a conta novamente em Configurações."


class TokenExpiredError(AuthError):
    user_message = "O token do Instagram expirou. Conecte a conta novamente em Configurações."


class PermissionDeniedError(InstagramError):
    rejected = True
    user_message = "Falta permissão para publicar. Reconecte a conta e aceite a permissão de publicação."


class AccountRestrictedError(InstagramError):
    rejected = True
    user_message = "A conta está restrita. Abra o aplicativo do Instagram e resolva as pendências."


class SpamError(InstagramError):
    rejected = True
    user_message = "O Instagram classificou a ação como spam. Aguarde antes de publicar de novo."


class RateLimitError(InstagramError):
    retryable = rejected = True
    user_message = "O limite de requisições da Meta foi atingido."


class PublishLimitError(InstagramError):
    retryable = rejected = True
    user_message = "O limite de publicações do Instagram em 24 horas foi atingido."


class MediaDownloadError(InstagramError):
    retryable = True
    user_message = "A Meta não conseguiu baixar o vídeo. Confira se o endereço HTTPS está acessível."


class IncompatibleVideoError(InstagramError):
    user_message = "O formato do vídeo não é aceito pelo Instagram."


class ContainerExpiredError(InstagramError):
    retryable = True
    user_message = "O contêiner de mídia expirou ou não existe mais."


class ContainerNotReadyError(InstagramError):
    retryable = rejected = True
    user_message = "O vídeo ainda não terminou de ser processado."


class TransientError(InstagramError):
    retryable = True
    user_message = "Erro temporário na Meta."


class NetworkError(TransientError):
    user_message = "Não houve resposta da Meta (falha de rede ou tempo esgotado)."


class InvalidResponseError(TransientError):
    user_message = "A Meta respondeu em um formato inesperado."


_SUBCODES: dict[int, type[InstagramError]] = {
    2207003: MediaDownloadError, 2207052: MediaDownloadError,
    2207020: ContainerExpiredError, 2207006: ContainerExpiredError, 2207008: ContainerExpiredError,
    2207001: TransientError, 2207032: TransientError, 2207053: TransientError,
    2207051: SpamError, 2207042: PublishLimitError, 2207050: AccountRestrictedError,
    2207026: IncompatibleVideoError, 2207027: ContainerNotReadyError,
}
_CODES: dict[int, type[InstagramError]] = {
    4: RateLimitError, 17: RateLimitError, 32: RateLimitError, 613: RateLimitError,
    9: PublishLimitError, 10: PermissionDeniedError, 25: AccountRestrictedError,
    102: AuthError, 190: AuthError, 352: IncompatibleVideoError, 9004: MediaDownloadError,
    9007: ContainerNotReadyError, 1: TransientError, 2: TransientError, -1: TransientError, -2: TransientError,
}


def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def error_from_response(http_status: int, body: Any) -> InstagramError:
    error = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error, dict):
        # Formato usado por api.instagram.com/oauth/access_token.
        if isinstance(body, dict) and body.get("error_message"):
            return InstagramError(str(body["error_message"]), code=_as_int(body.get("code")),
                                  http_status=http_status)
        cls = TransientError if http_status >= 500 else RateLimitError if http_status == 429 else InstagramError
        return cls(f"HTTP {http_status}", http_status=http_status)

    code, subcode = _as_int(error.get("code")), _as_int(error.get("error_subcode"))
    cls = _SUBCODES.get(subcode or 0)
    if not cls and code == 190:
        cls = TokenExpiredError if subcode == 463 else AuthError
    if not cls and code is not None:
        cls = PermissionDeniedError if 200 <= code <= 299 else _CODES.get(code)
    if not cls:
        cls = TransientError if error.get("is_transient") or http_status >= 500 else InstagramError
    detail = str(error.get("error_user_msg") or error.get("message") or "")[:500]
    return cls(detail, code=code, subcode=subcode, http_status=http_status, trace_id=error.get("fbtrace_id"))
