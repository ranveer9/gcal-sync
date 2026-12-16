from dataclasses import dataclass
import httpx
from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession
from app.db import get_session
from app.google.client import GoogleCalendarClient
from app.models import CalendarSyncState
from app.services.accounts import calendar_client, get_current_state

def get_http(request: Request) -> httpx.AsyncClient:
    return request.app.state.http

@dataclass
class CalendarContext:
    session: AsyncSession
    state: CalendarSyncState
    client: GoogleCalendarClient

async def get_calendar_context(
    session: AsyncSession = Depends(get_session),
    http: httpx.AsyncClient = Depends(get_http),
) -> CalendarContext:
    state = await get_current_state(session)
    return CalendarContext(session, state, calendar_client(http, state.account_id))