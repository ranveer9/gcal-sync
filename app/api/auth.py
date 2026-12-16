import logging
import secrets
import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.deps import get_http
from app.config import get_settings
from app.db import get_session
from app.errors import InvalidRequestError
from app.google import oauth
from app.google.client import GoogleCalendarClient
from app.services.accounts import ensure_sync_state, get_current_state, save_account
from app.services.channel_service import ensure_channel
from app.services.sync_service import sync_calendar

log = logging.getLogger(__name__)
router = APIRouter(prefix="/auth/google", tags=["auth"])

STATE_COOKIE = "oauth_state"


@router.get("/login")
async def login():
    # CSRF protection - random state in a cookie checked on the callback.
    state = secrets.token_urlsafe(24)
    response = RedirectResponse(oauth.build_auth_url(state))
    response.set_cookie(STATE_COOKIE, state, max_age=600, httponly=True, samesite="lax")
    return response

@router.get("/callback")
async def callback(
    request: Request,
    background: BackgroundTasks,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    session: AsyncSession = Depends(get_session),
    http: httpx.AsyncClient = Depends(get_http),
):
    if error:
        raise InvalidRequestError(f"Google returned an error: {error}")
    expected = request.cookies.get(STATE_COOKIE)
    if not code or not state or not expected or not secrets.compare_digest(state, expected):
        raise InvalidRequestError("invalid OAuth state, start again from /auth/google/login")

    tokens = await oauth.exchange_code(http, code)

    async def static_token(_: bool) -> str:
        return tokens.access_token

    # the primary calendar ID is the account email
    google = GoogleCalendarClient(http, static_token)
    primary = await google.get_calendar("primary")
    calendar_id = get_settings().google_calendar_id
    calendar = primary if calendar_id == "primary" else await google.get_calendar(calendar_id)

    account = await save_account(session, primary["id"], tokens)
    sync_state = await ensure_sync_state(session, account, calendar.get("timeZone", "UTC"))
    await session.commit()
    log.info("connected %s, calendar %s", account.email, sync_state.calendar_id)

    # first full sync and push channed, without making the browser wait
    background.add_task(sync_calendar, http, sync_state.id)
    background.add_task(ensure_channel, http, sync_state.id)

    response = RedirectResponse("/auth/google/status")
    response.delete_cookie(STATE_COOKIE)
    return response

@router.get("/status")
async def status(session: AsyncSession = Depends(get_session)):
    state = await get_current_state(session)
    return {
        "calendar_id": state.calendar_id,
        "calendar_timezone": state.calendar_timezone,
        "last_synced_at": state.last_synced_at,
        "push_channel_expires_at": state.channel_expires_at,
        "push_enabled": state.channel_id is not None,
    }