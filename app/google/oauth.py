from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
import httpx
from app.config import get_settings
from app.errors import GoogleAuthError

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPES = ["https://www.googleapis.com/auth/calendar"]

@dataclass
class TokenData:
    access_token: str
    refresh_token: str | None  # Google only sends this on the first consent
    expires_at: datetime
    scope: str

def build_auth_url(state: str) -> str:
    settings = get_settings()
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": settings.google_redirect_uri,
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "access_type": "offline",  # A refresh token is needed for background sync
        "prompt": "consent",  # forces Google to return the refresh token again on reconnect
        "include_granted_scopes": "true",
        "state": state,
    }
    return f"{AUTH_URL}?{urlencode(params)}"

async def _token_request(http: httpx.AsyncClient, data: dict) -> TokenData:
    settings = get_settings()
    data = {
        **data,
        "client_id": settings.google_client_id,
        "client_secret": settings.google_client_secret,
    }
    resp = await http.post(TOKEN_URL, data=data)
    if resp.status_code != 200:
        body = resp.json() if resp.content else {}
        raise GoogleAuthError(body.get("error_description") or body.get("error") or resp.text)

    body = resp.json()
    return TokenData(
        access_token=body["access_token"],
        refresh_token=body.get("refresh_token"),
        expires_at=datetime.now(timezone.utc) + timedelta(seconds=int(body["expires_in"])),
        scope=body.get("scope", ""),
    )

async def exchange_code(http: httpx.AsyncClient, code: str) -> TokenData:
    return await _token_request(
        http,
        {
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": get_settings().google_redirect_uri,
        },
    )

async def refresh_access_token(http: httpx.AsyncClient, refresh_token: str) -> TokenData:
    return await _token_request(
        http, {"refresh_token": refresh_token, "grant_type": "refresh_token"}
    )