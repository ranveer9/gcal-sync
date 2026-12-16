import asyncio
import logging
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.config import get_settings
from app.db import SessionLocal
from app.errors import GoogleAuthError, NotConnectedError
from app.google import oauth
from app.google.client import GoogleCalendarClient
from app.models import CalendarSyncState, GoogleAccount
from app.security import decrypt, encrypt

log = logging.getLogger(__name__)

# bit refresh before the real expiry -> request should not fail half way
EXPIRY_MARGIN = timedelta(seconds=60)

# one time refresh per account, otherwise API and poller can both refresh at the same time
_refresh_locks: defaultdict[int, asyncio.Lock] = defaultdict(asyncio.Lock)


async def get_access_token(http: httpx.AsyncClient, account_id: int, force_refresh: bool) -> str:
    async with _refresh_locks[account_id]:
        # new token in committed in own session even if the caller rolls back
        async with SessionLocal() as session:
            account = await session.get(GoogleAccount, account_id)
            if account is None:
                raise GoogleAuthError("account no longer exists")

            if not force_refresh and account.token_expires_at > datetime.now(timezone.utc) + EXPIRY_MARGIN:
                return decrypt(account.access_token)

            log.info("refreshing access token for %s", account.email)
            tokens = await oauth.refresh_access_token(http, decrypt(account.refresh_token))
            account.access_token = encrypt(tokens.access_token)
            account.token_expires_at = tokens.expires_at
            if tokens.refresh_token:
                account.refresh_token = encrypt(tokens.refresh_token)
            await session.commit()
            return tokens.access_token

def calendar_client(http: httpx.AsyncClient, account_id: int) -> GoogleCalendarClient:
    async def token_getter(force_refresh: bool) -> str:
        return await get_access_token(http, account_id, force_refresh)

    return GoogleCalendarClient(http, token_getter)

async def save_account(session: AsyncSession, email: str, tokens: oauth.TokenData) -> GoogleAccount:
    account = await session.scalar(select(GoogleAccount).where(GoogleAccount.email == email))
    if account is None:
        if not tokens.refresh_token:
            raise GoogleAuthError("Google did not return a refresh token, try connecting again")
        account = GoogleAccount(email=email, refresh_token=encrypt(tokens.refresh_token))
        session.add(account)
    elif tokens.refresh_token:
        account.refresh_token = encrypt(tokens.refresh_token)

    account.access_token = encrypt(tokens.access_token)
    account.token_expires_at = tokens.expires_at
    account.scopes = tokens.scope
    await session.flush()
    return account

async def ensure_sync_state(
    session: AsyncSession, account: GoogleAccount, calendar_timezone: str
) -> CalendarSyncState:
    calendar_id = get_settings().google_calendar_id
    state = await session.scalar(
        select(CalendarSyncState).where(
            CalendarSyncState.account_id == account.id,
            CalendarSyncState.calendar_id == calendar_id,
        )
    )
    if state is None:
        state = CalendarSyncState(account_id=account.id, calendar_id=calendar_id)
        session.add(state)
    state.calendar_timezone = calendar_timezone
    await session.flush()
    return state

async def get_current_state(session: AsyncSession) -> CalendarSyncState:
    """Calendar on which the REST API works on.

    several accounts are supported by the schema, the API currently uses the
    first connected one. see limitations in README for more information
    """
    state = await session.scalar(
        select(CalendarSyncState).order_by(CalendarSyncState.id).limit(1)
    )
    if state is None:
        raise NotConnectedError("no Google account connected yet, open /auth/google/login first")
    return state