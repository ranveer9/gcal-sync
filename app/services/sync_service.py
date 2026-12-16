"""Google Calendar to database.

Google never sends the changed data by itself. A webhook only tells us 
"something has changed", and we then ask events.list for everything
that changed since our last syncToken. The token is saved in the same
transaction as rows, so a crash half way just means the same batch is
processed again next time - which is safe because applying an item twice
gives the same result.
"""

import asyncio
import logging
import uuid
from collections import defaultdict
from datetime import datetime, timezone

import httpx
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import SessionLocal
from app.errors import SyncTokenExpiredError
from app.google.mapper import from_google
from app.models import CalendarSyncState, Event, SyncStatus
from app.services.accounts import calendar_client

log = logging.getLogger(__name__)

# webhooks arrive in bursts, run one sync per calendar at one time
_sync_locks: defaultdict[int, asyncio.Lock] = defaultdict(asyncio.Lock)

async def sync_calendar(http: httpx.AsyncClient, state_id: int) -> int:
    async with _sync_locks[state_id]:
        async with SessionLocal() as session:
            try:
                return await _sync(session, http, state_id)
            except Exception:
                await session.rollback()
                raise


async def _sync(session: AsyncSession, http: httpx.AsyncClient, state_id: int) -> int:
    state = await session.get(CalendarSyncState, state_id)
    if state is None:
        return 0
    client = calendar_client(http, state.account_id)

    full_sync = state.sync_token is None
    try:
        items, next_token = await client.list_changes(state.calendar_id, state.sync_token)
    except SyncTokenExpiredError:
        log.warning("sync token for %s expired, doing a full sync", state.calendar_id)
        full_sync = True
        items, next_token = await client.list_changes(state.calendar_id, None)

    # series before occurences, so an occurence can find its parent row
    items.sort(key=lambda item: "recurringEventId" in item)

    changed = 0
    for item in items:
        if await _apply_item(session, state, item):
            changed += 1

    if full_sync:
        changed += await _mark_missing_as_deleted(session, state, {i["id"] for i in items})

    state.sync_token = next_token
    state.last_synced_at = datetime.now(timezone.utc)
    await session.commit()

    if changed or full_sync:
        log.info(
            "%s sync of %s: %d items from Google, %d rows changed",
            "full" if full_sync else "incremental",
            state.calendar_id,
            len(items),
            changed,
        )
    return changed

async def _find_local(session: AsyncSession, state: CalendarSyncState, google_id: str) -> Event | None:
    event = await session.scalar(
        select(Event).where(
            Event.account_id == state.account_id,
            Event.calendar_id == state.calendar_id,
            Event.google_event_id == google_id,
        )
    )
    if event is not None:
        return event

    # Events created get uuid as their google ID. If the webhooks beats
    # the commit after insert, google_event_id is still empty locally -
    # match on the uuid so we don't create a second row.
    try:
        local_id = uuid.UUID(hex=google_id)
    except ValueError:
        return None
    event = await session.get(Event, local_id)
    if event is not None and event.account_id == state.account_id:
        return event
    return None


async def _apply_item(session: AsyncSession, state: CalendarSyncState, item: dict) -> bool:
    """Insert/update/delete the row for one item on Google. Returns True if row has changed."""
    google_id = item["id"]
    event = await _find_local(session, state, google_id)

    if item.get("status") == "cancelled":
        if event is None or event.is_deleted:
            return False
        event.is_deleted = True
        event.deleted_at = datetime.now(timezone.utc)
        event.sync_status = SyncStatus.SYNCED
        event.google_event_id = google_id
        return True

    if event is not None:
        if event.google_etag == item.get("etag") and not event.is_deleted:
            return False
        if event.sync_status != SyncStatus.SYNCED:
            log.info("skipping Google update for %s, local change pending", event.id)
            return False

    fields = from_google(item, state.calendar_timezone)

    parent_id = None
    if item.get("recurringEventId"):
        parent = await _find_local(session, state, item["recurringEventId"])
        parent_id = parent.id if parent else None

    if event is None:
        event = Event(
            id=uuid.uuid4(),
            account_id=state.account_id,
            calendar_id=state.calendar_id,
        )
        session.add(event)

    for field, value in fields.items():
        setattr(event, field, value)
    event.google_event_id = google_id
    event.recurring_event_id = parent_id
    event.is_deleted = False
    event.deleted_at = None
    event.sync_status = SyncStatus.SYNCED
    event.last_sync_error = None
    await session.flush()
    return True


async def _mark_missing_as_deleted(
    session: AsyncSession, state: CalendarSyncState, seen_ids: set[str]
) -> int:
    """After a full sync: anything we had from Google that is no longer listed was deleted."""
    query = (
        update(Event)
        .where(
            Event.account_id == state.account_id,
            Event.calendar_id == state.calendar_id,
            Event.google_event_id.is_not(None),
            Event.is_deleted.is_(False),
            Event.sync_status == SyncStatus.SYNCED,
        )
        .values(is_deleted=True, deleted_at=datetime.now(timezone.utc))
    )
    if seen_ids:
        query = query.where(Event.google_event_id.not_in(seen_ids))
    result = await session.execute(query)
    return result.rowcount or 0