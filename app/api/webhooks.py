import logging
import secrets
import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, Header, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.deps import get_http
from app.db import get_session
from app.models import CalendarSyncState
from app.services.sync_service import sync_calendar

log = logging.getLogger(__name__)
router = APIRouter(prefix="/webhooks", tags=["webhooks"])

@router.post("/google", include_in_schema=False)
async def google_notification(
    background: BackgroundTasks,
    x_goog_channel_id: str = Header(""),
    x_goog_channel_token: str = Header(""),
    x_goog_resource_state: str = Header(""),
    session: AsyncSession = Depends(get_session),
    http: httpx.AsyncClient = Depends(get_http),
):
    state = await session.scalar(
        select(CalendarSyncState).where(CalendarSyncState.channel_id == x_goog_channel_id)
    )
    if state is None or not secrets.compare_digest(x_goog_channel_token, state.channel_token or ""):
        log.warning("ignored notification for unknown channel %r", x_goog_channel_id)
        return Response(status_code=403)

    # sync - the handshake sent by google right after the channel is created
    if x_goog_resource_state != "sync":
        background.add_task(sync_calendar, http, state.id)

    return Response(status_code=200)