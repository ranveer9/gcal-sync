"""Google push notification channels (events.watch).

One channel only lives for a limited time, so the poller calls
ensure_channel function every cycle and it opens a new one shortly 
before the old one expires.
"""

import logging
import secrets
import uuid
from datetime import datetime, timedelta, timezone

import httpx

from app.config import get_settings
from app.db import SessionLocal
from app.errors import GoogleAPIError
from app.models import CalendarSyncState
from app.services.accounts import calendar_client

log = logging.getLogger(__name__)

CHANNEL_TTL = timedelta(days=7)
RENEW_BEFORE = timedelta(hours=6)


async def ensure_channel(http: httpx.AsyncClient, state_id: int) -> None:
    base_url = get_settings().webhook_base_url.rstrip("/")
    if not base_url:
        return  # polling only

    address = f"{base_url}/webhooks/google"

    async with SessionLocal() as session:
        state = await session.get(CalendarSyncState, state_id)
        if state is None:
            return
        now = datetime.now(timezone.utc)
        still_valid = state.channel_expires_at and state.channel_expires_at - RENEW_BEFORE > now
        if still_valid and state.channel_address == address:
            return

        client = calendar_client(http, state.account_id)
        old_channel = (state.channel_id, state.channel_resource_id)

        channel_id = str(uuid.uuid4())
        token = secrets.token_urlsafe(32)
        try:
            resp = await client.watch_events(
                state.calendar_id,
                channel_id,
                token,
                address,
                int(CHANNEL_TTL.total_seconds()),
            )
        except GoogleAPIError as exc:
            log.error("could not open push channel: %s", exc)
            return

        state.channel_id = channel_id
        state.channel_token = token
        state.channel_address = address
        state.channel_resource_id = resp["resourceId"]
        state.channel_expires_at = datetime.fromtimestamp(int(resp["expiration"]) / 1000, tz=timezone.utc)
        await session.commit()
        log.info("push channel %s open until %s", channel_id, state.channel_expires_at)

        if all(old_channel):
            try:
                await client.stop_channel(*old_channel)
            except GoogleAPIError as exc:
                log.warning("could not stop old channel %s: %s", old_channel[0], exc)