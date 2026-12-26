"""Simulação com estado dos endpoints da Meta usados pelo sistema."""

import json
from datetime import UTC, datetime
from urllib.parse import parse_qs

import httpx


def api_error(code: int, subcode: int | None = None, status: int = 400, message: str = "erro", **extra):
    return httpx.Response(status, json={"error": {"message": message, "code": code, "error_subcode": subcode,
                                                  "fbtrace_id": "trace", **extra}})


class FakeMeta:
    def __init__(self, clock=lambda: datetime.now(UTC)):
        self.clock = clock
        self.containers: dict[str, dict] = {}
        self.media: list[dict] = []
        self.calls: list[tuple[str, str, dict]] = []
        self.queued: dict[str, list] = {}
        self.new_container_status = "FINISHED"
        self.quota = (0, 50)
        self.transport = httpx.MockTransport(self.handle)

    def next(self, operation: str, *responses) -> None:
        """Enfileira respostas. Uma exceção é levantada; "lost" executa a ação e perde a resposta."""
        self.queued.setdefault(operation, []).extend(responses)

    def count(self, operation: str) -> int:
        return sum(1 for name, _, _ in self.calls if name == operation)

    @property
    def published(self) -> int:
        return len(self.media)

    def _operation(self, request: httpx.Request) -> str:
        path = request.url.path
        if request.url.host == "api.instagram.com":
            return "code"
        if path == "/access_token":
            return "long_lived"
        if path == "/refresh_access_token":
            return "refresh"
        assert request.url.host == "graph.instagram.com" and path.startswith("/v27.0/")
        tail = path.removeprefix("/v27.0/")
        if tail == "me":
            return "me"
        if tail.endswith("/media_publish"):
            return "publish"
        if tail.endswith("/content_publishing_limit"):
            return "limit"
        if tail.endswith("/media"):
            return "create" if request.method == "POST" else "list"
        return "status" if tail in self.containers else "media"

    def handle(self, request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params) | {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        operation = self._operation(request)
        self.calls.append((operation, request.url.path, params))
        outcome = self.queued.get(operation, [])
        planned = outcome.pop(0) if outcome else None
        if isinstance(planned, httpx.Response):
            return planned
        if isinstance(planned, Exception):
            raise planned
        response = getattr(self, f"_{operation}")(request.url.path.rsplit("/", 1)[-1], params)
        if planned == "lost":
            raise httpx.ReadTimeout("resposta perdida")
        return response

    @staticmethod
    def _json(body) -> httpx.Response:
        return httpx.Response(200, content=json.dumps(body))

    def _code(self, _, params):
        return self._json({"data": [{"access_token": "curto", "user_id": "1", "permissions": ""}]})

    def _long_lived(self, _, params):
        return self._json({"access_token": "longo", "token_type": "bearer", "expires_in": 5184000})

    def _refresh(self, _, params):
        return self._json({"access_token": "renovado", "token_type": "bearer", "expires_in": 5184000})

    def _me(self, _, params):
        return self._json({"data": [{"user_id": "17840000", "username": "conta_teste"}]})

    def _limit(self, _, params):
        return self._json({"data": [{"quota_usage": self.quota[0],
                                     "config": {"quota_total": self.quota[1], "quota_duration": 86400}}]})

    def _create(self, _, params):
        container = f"c{len(self.containers) + 1}"
        self.containers[container] = {"status": self.new_container_status, "caption": params.get("caption", "")}
        return self._json({"id": container})

    def _status(self, container, params):
        state = self.containers[container]
        return self._json({"id": container, "status_code": state["status"], "status": state.get("detail", "")})

    def _publish(self, _, params):
        container = self.containers[params["creation_id"]]
        if container["status"] == "PUBLISHED":
            return api_error(24, 2207008)
        if container["status"] != "FINISHED":
            return api_error(9007, 2207027)
        container["status"] = "PUBLISHED"
        media_id = f"m{len(self.media) + 1}"
        self.media.append({"id": media_id, "caption": container["caption"], "media_product_type": "REELS",
                           "permalink": f"https://www.instagram.com/reel/{media_id}/",
                           "timestamp": self.clock().strftime("%Y-%m-%dT%H:%M:%S+0000")})
        return self._json({"id": media_id})

    def _media(self, media_id, params):
        found = [m for m in self.media if m["id"] == media_id]
        return self._json(found[0]) if found else api_error(100)

    def _list(self, _, params):
        return self._json({"data": self.media[::-1]})
