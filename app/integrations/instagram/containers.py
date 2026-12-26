from dataclasses import dataclass
from enum import StrEnum

from app.integrations.instagram.client import InstagramClient, required
from app.integrations.instagram.exceptions import InvalidResponseError


class ContainerStatus(StrEnum):
    IN_PROGRESS = "IN_PROGRESS"
    FINISHED = "FINISHED"
    PUBLISHED = "PUBLISHED"
    ERROR = "ERROR"
    EXPIRED = "EXPIRED"


@dataclass(frozen=True)
class ContainerState:
    status: ContainerStatus
    detail: str


def create_reel(client: InstagramClient, token: str, user_id: str, video_url: str, caption: str) -> str:
    return required(client.graph("POST", f"{user_id}/media", token, media_type="REELS",
                                 video_url=video_url, caption=caption), "id")


def get_status(client: InstagramClient, token: str, container_id: str) -> ContainerState:
    body = client.graph("GET", container_id, token, fields="status_code,status")
    try:
        status = ContainerStatus(required(body, "status_code"))
    except ValueError as exc:
        raise InvalidResponseError(f"status_code desconhecido: {body.get('status_code')}") from exc
    return ContainerState(status, str(body.get("status") or "")[:500])
