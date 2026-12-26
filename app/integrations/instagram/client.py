import logging
import time
from typing import Any

import httpx

from app.config import Settings
from app.integrations.instagram.exceptions import InvalidResponseError, NetworkError, error_from_response

logger = logging.getLogger(__name__)
GRAPH_HOST = "https://graph.instagram.com"


class InstagramClient:
    """Transporte HTTP: timeouts, erros e logs. Nunca repete chamadas; quem decide isso é o serviço."""

    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None) -> None:
        self.settings = settings
        self._http = httpx.Client(timeout=httpx.Timeout(settings.instagram_timeout_seconds, connect=10),
                                  transport=transport, follow_redirects=False)

    def __enter__(self) -> "InstagramClient":
        return self

    def __exit__(self, *_: object) -> None:
        self._http.close()

    def graph(self, method: str, path: str, token: str, **params: Any) -> dict[str, Any]:
        url = f"{GRAPH_HOST}/{self.settings.instagram_api_version}/{path}"
        data = {k: v for k, v in params.items() if v is not None} | {"access_token": token}
        return self.request(method, url, operation=path, **{"params" if method == "GET" else "data": data})

    def request(self, method: str, url: str, *, operation: str, **kwargs: Any) -> dict[str, Any]:
        started = time.monotonic()
        extra: dict[str, Any] = {"operation": operation, "method": method}
        try:
            response = self._http.request(method, url, **kwargs)
        except httpx.HTTPError as exc:
            # O texto da exceção pode trazer a URL com token; registramos só o tipo.
            logger.warning("Falha de rede na chamada à Meta", extra=extra | {"error": type(exc).__name__})
            raise NetworkError(type(exc).__name__) from None
        extra |= {"http_status": response.status_code, "ms": round((time.monotonic() - started) * 1000)}
        try:
            body = response.json()
        except ValueError:
            body = None
        if response.is_error or (isinstance(body, dict) and "error" in body):
            error = error_from_response(response.status_code, body)
            logger.warning("A Meta recusou a chamada", extra=extra | error.log_data)
            raise error
        if not isinstance(body, dict):
            raise InvalidResponseError(http_status=response.status_code)
        logger.info("Chamada à Meta concluída", extra=extra)
        return body


def first(body: dict[str, Any]) -> dict[str, Any]:
    """A documentação mostra algumas respostas dentro de `data: [...]`; aceita os dois formatos."""
    data = body.get("data")
    if isinstance(data, list):
        return data[0] if data and isinstance(data[0], dict) else {}
    return body


def required(body: dict[str, Any], key: str) -> str:
    value = body.get(key)
    if not value:
        raise InvalidResponseError(f"campo {key} ausente")
    return str(value)
