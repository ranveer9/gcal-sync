"""Background loops started with the app.

- poller:       safety net for webhooks (missed notification, no public url,
                expired channel). Also keeps the push channel renewed.
- retry worker: pushes local changes that failed to reach Google.
"""

import asyncio
import logging
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import or_, select

from app.config import get_settings
from app.db import SessionLocal
from app.errors import AppError, GoogleAuthError
from app.models import CalendarSyncState, Event, SyncStatus
from app.services.accounts import calendar_client
from app.services.channel_service import ensure_channel
from app.services.event_service import push_event
from app.services.sync_service import sync_calendar

log = logging.getLogger(__name__)

# pending row older than this was probably left behind by a crash in the middle of a request
STUCK_PENDING_AFTER = timedelta(minutes=2)
RETRY_BATCH = 50


async def _state_ids() -> list[int]:
    async with SessionLocal() as session:
        return list(await session.scalars(select(CalendarSyncState.id)))


async def poll_once(http: httpx.AsyncClient) -> None:
    for state_id in await _state_ids():
        try:
            await ensure_channel(http, state_id)
            await sync_calendar(http, state_id)
        except GoogleAuthError as exc:
            log.error("sync of calendar %s stopped, reconnect needed: %s", state_id, exc)
        except Exception:
            log.exception("sync of calendar %s failed", state_id)


async def retry_once(http: httpx.AsyncClient) -> None:
    stuck_before = datetime.now(timezone.utc) - STUCK_PENDING_AFTER
    async with SessionLocal() as session:
        events = list(
            await session.scalars(
                select(Event)
                .where(
                    or_(
                        Event.sync_status == SyncStatus.FAILED,
                        (Event.sync_status == SyncStatus.PENDING) & (Event.updated_at < stuck_before),
                    )
                )
                .order_by(Event.updated_at)
                .limit(RETRY_BATCH)
            )
        )
        for event in events:
            log.info("retrying push of event %s", event.id)
            try:
                await push_event(session, calendar_client(http, event.account_id), event)
            except AppError as exc:  # e.g. conflict, already resolved inside push_event
                log.info("retry of %s: %s", event.id, exc.message)
            except GoogleAuthError as exc:
                log.error("retry stopped, reconnect needed: %s", exc)
                return
            except Exception:
                log.exception("retry of %s failed", event.id)
                await session.rollback()


async def _loop(name: str, interval: int, job, http: httpx.AsyncClient) -> None:
    log.info("%s started, every %ss", name, interval)
    while True:
        try:
            await job(http)
        except Exception:
            log.exception("%s iteration failed", name)
        await asyncio.sleep(interval)


def start_workers(http: httpx.AsyncClient) -> list[asyncio.Task]:
    settings = get_settings()
    return [
        asyncio.create_task(_loop("poller", settings.poll_interval_seconds, poll_once, http)),
        asyncio.create_task(_loop("retry worker", settings.retry_interval_seconds, retry_once, http)),
    ]