from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.integrations.instagram.client import InstagramClient, first, required


@dataclass(frozen=True)
class Media:
    id: str
    caption: str
    permalink: str | None
    timestamp: datetime | None
    is_reel: bool


_FIELDS = "id,caption,permalink,timestamp,media_product_type"


def _media(body: dict[str, Any]) -> Media:
    try:
        timestamp = datetime.fromisoformat(body["timestamp"])
    except (KeyError, TypeError, ValueError):
        timestamp = None
    link = body.get("permalink")
    return Media(
        id=required(body, "id"), caption=body.get("caption") or "",
        permalink=link if isinstance(link, str) and link.startswith("https://www.instagram.com/") else None,
        timestamp=timestamp if timestamp and timestamp.tzinfo else None,
        is_reel=body.get("media_product_type") == "REELS",
    )


def publish(client: InstagramClient, token: str, user_id: str, container_id: str) -> str:
    return required(client.graph("POST", f"{user_id}/media_publish", token, creation_id=container_id), "id")


def get_media(client: InstagramClient, token: str, media_id: str) -> Media:
    return _media(client.graph("GET", media_id, token, fields=_FIELDS))


def list_recent(client: InstagramClient, token: str, user_id: str, limit: int = 25) -> list[Media]:
    body = client.graph("GET", f"{user_id}/media", token, fields=_FIELDS, limit=limit)
    return [_media(item) for item in body.get("data", [])]


def quota_available(client: InstagramClient, token: str, user_id: str) -> bool:
    body = first(client.graph("GET", f"{user_id}/content_publishing_limit", token, fields="quota_usage,config"))
    total = (body.get("config") or {}).get("quota_total")
    usage = body.get("quota_usage")
    return not (isinstance(total, int) and isinstance(usage, int) and usage >= total)
