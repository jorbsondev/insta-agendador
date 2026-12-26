"""Business Login for Instagram: autorização, troca e renovação de tokens."""

from dataclasses import dataclass
from urllib.parse import urlencode

from app.config import Settings
from app.integrations.instagram.client import GRAPH_HOST, InstagramClient, first, required

AUTHORIZE_URL = "https://www.instagram.com/oauth/authorize"
CODE_EXCHANGE_URL = "https://api.instagram.com/oauth/access_token"
SCOPES = ("instagram_business_basic", "instagram_business_content_publish")


@dataclass(frozen=True)
class Token:
    value: str
    expires_in: int


@dataclass(frozen=True)
class Profile:
    user_id: str
    username: str


def authorization_url(settings: Settings, state: str) -> str:
    return f"{AUTHORIZE_URL}?" + urlencode({
        "client_id": settings.instagram_app_id, "redirect_uri": settings.oauth_redirect_uri,
        "response_type": "code", "scope": ",".join(SCOPES), "state": state,
    })


def exchange_code(client: InstagramClient, code: str) -> str:
    settings = client.settings
    assert settings.instagram_app_secret  # noqa: S101  (garantido por oauth_configured)
    body = client.request("POST", CODE_EXCHANGE_URL, operation="oauth/code", data={
        "client_id": settings.instagram_app_id,
        "client_secret": settings.instagram_app_secret.get_secret_value(),
        "grant_type": "authorization_code", "redirect_uri": settings.oauth_redirect_uri,
        "code": code.removesuffix("#_"),
    })
    return required(first(body), "access_token")


def _token(body: dict) -> Token:
    return Token(required(body, "access_token"), int(required(body, "expires_in")))


def exchange_long_lived(client: InstagramClient, short_token: str) -> Token:
    secret = client.settings.instagram_app_secret
    assert secret  # noqa: S101
    return _token(client.request("GET", f"{GRAPH_HOST}/access_token", operation="oauth/long-lived", params={
        "grant_type": "ig_exchange_token", "client_secret": secret.get_secret_value(),
        "access_token": short_token}))


def refresh(client: InstagramClient, token: str) -> Token:
    """Só funciona com token de longa duração, com 24 h ou mais e ainda válido."""
    return _token(client.request("GET", f"{GRAPH_HOST}/refresh_access_token", operation="oauth/refresh",
                                 params={"grant_type": "ig_refresh_token", "access_token": token}))


def get_profile(client: InstagramClient, token: str) -> Profile:
    body = first(client.graph("GET", "me", token, fields="user_id,username"))
    return Profile(required(body, "user_id"), required(body, "username"))
