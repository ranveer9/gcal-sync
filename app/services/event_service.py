"""REST API -> database + Google Calendar.

Every write follows the same steps:
  1. saves the change on local disk with sync_status=pending and commit
  2. push to Google (push_event)
  3. marking it synced, or failed so that the retry worker picks it up later.

Committing first means the change is never lost when Google is down.
"""

import logging
import uuid
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from app.errors import (
    ConflictError,
    EtagMismatchError,
    GoogleAPIError,
    GoogleNotFoundError,
    InvalidRequestError,
    NotFoundError,
)
from app.google.client import GoogleCalendarClient
from app.google.mapper import from_google, to_google_body
from app.models import CalendarSyncState, Event, SyncStatus
from app.schemas.event import EventCreate, EventUpdate

log = logging.getLogger(__name__)

def google_id_for(event: Event) -> str:
    # Google lets us choose the ID on insert
    # Using own uuid makes insert safe to retry
    # 409 returned instead of a duplicate.
    return event.id.hex

def _apply_google_item(event: Event, item: dict) -> None:
    event.google_event_id = item["id"]
    event.google_etag = item.get("etag")
    event.google_updated_at = from_google(item, event.timezone)["google_updated_at"]
    event.sync_status = SyncStatus.SYNCED
    event.last_sync_error = None

async def push_event(session: AsyncSession, client: GoogleCalendarClient, event: Event) -> None:
    """Send the current local state of one event to Google. Used by the API and the retry worker."""
    cal = event.calendar_id
    try:
        if event.is_deleted:
            if event.google_event_id:
                await client.delete_event(cal, event.google_event_id)
            event.sync_status = SyncStatus.SYNCED
            event.last_sync_error = None

        elif event.google_event_id is None:
            body = {**to_google_body(event), "id": google_id_for(event)}
            try:
                item = await client.insert_event(cal, body)
            except GoogleAPIError as exc:
                if exc.status != 409:
                    raise
                # earlier attempt already created this
                item = await client.get_event(cal, google_id_for(event))
            _apply_google_item(event, item)

        else:
            item = await client.patch_event(
                cal, event.google_event_id, to_google_body(event), etag=event.google_etag
            )
            _apply_google_item(event, item)

    except EtagMismatchError:
        # Someone changed the event in Google since it was last synced.
        log.warning("conflict on event %s, keeping the Google version", event.id)
        await _reload_from_google(client, event)
        await session.commit()
        raise ConflictError(
            "the event was changed in Google Calendar in the meantime; "
            "the latest version was loaded, apply your change again"
        )

    except GoogleNotFoundError:
        # Deleted in Google which updation tries happen
        log.warning("event %s no longer exists in Google, marking deleted", event.id)
        event.is_deleted = True
        event.deleted_at = datetime.now(timezone.utc)
        event.sync_status = SyncStatus.SYNCED

    except GoogleAPIError as exc:
        log.warning("push of event %s failed: %s", event.id, exc)
        event.sync_status = SyncStatus.FAILED
        event.last_sync_error = str(exc)[:1000]

    await session.commit()

async def _reload_from_google(client: GoogleCalendarClient, event: Event) -> None:
    item = await client.get_event(event.calendar_id, event.google_event_id)
    for field, value in from_google(item, event.timezone).items():
        setattr(event, field, value)
    _apply_google_item(event, item)

async def get_event(session: AsyncSession, state: CalendarSyncState, event_id: uuid.UUID) -> Event:
    event = await session.get(Event, event_id)
    if event is None or event.is_deleted or event.account_id != state.account_id:
        raise NotFoundError(f"event {event_id} not found")
    return event

async def list_events(
    session: AsyncSession,
    state: CalendarSyncState,
    *,
    start_from: datetime | None,
    start_to: datetime | None,
    include_deleted: bool,
    limit: int,
    offset: int,
) -> tuple[list[Event], int]:
    query = select(Event).where(
        Event.account_id == state.account_id, Event.calendar_id == state.calendar_id
    )
    if not include_deleted:
        query = query.where(Event.is_deleted.is_(False))
    if start_from:
        query = query.where(Event.start_at >= start_from)
    if start_to:
        query = query.where(Event.start_at < start_to)

    total = await session.scalar(select(func.count()).select_from(query.subquery()))
    rows = await session.scalars(query.order_by(Event.start_at, Event.id).limit(limit).offset(offset))
    return list(rows), total

async def create_event(
    session: AsyncSession, client: GoogleCalendarClient, state: CalendarSyncState, data: EventCreate
) -> Event:
    event = Event(
        id=uuid.uuid4(),
        account_id=state.account_id,
        calendar_id=state.calendar_id,
        title=data.title,
        description=data.description,
        location=data.location,
        start_at=data.start_at,
        end_at=data.end_at,
        timezone=data.timezone,
        recurrence_rules=[data.recurrence.to_rrule(data.timezone)] if data.recurrence else None,
        sync_status=SyncStatus.PENDING,
    )
    session.add(event)
    await session.commit()

    await push_event(session, client, event)
    # served side values reload
    await session.refresh(event)
    return event

async def update_event(
    session: AsyncSession,
    client: GoogleCalendarClient,
    state: CalendarSyncState,
    event_id: uuid.UUID,
    data: EventUpdate,
) -> Event:
    event = await get_event(session, state, event_id)
    changes = data.model_dump(exclude_unset=True)

    if "recurrence" in changes:
        if event.recurring_event_id is not None:
            raise InvalidRequestError("this is a single occurrence, update the series to change recurrence")
        if data.recurrence is None and event.recurrence_rules:
            raise InvalidRequestError(
                "a recurring series can't be turned into a single event, delete it and create a new one"
            )

    for field in ("title", "description", "location", "timezone"):
        if field in changes:
            setattr(event, field, changes[field])

    tz = event.timezone
    for field in ("start_at", "end_at"):
        if field in changes:
            value = getattr(data, field)
            if value.tzinfo is None:
                value = value.replace(tzinfo=ZoneInfo(tz))
            setattr(event, field, value)

    if event.end_at <= event.start_at:
        raise InvalidRequestError("end_at must be after start_at")

    if data.recurrence is not None:
        # keep EXDATE / RDATE lines Google may have added, replace only the rule
        others = [r for r in event.recurrence_rules or [] if not r.startswith("RRULE:")]
        event.recurrence_rules = [data.recurrence.to_rrule(tz), *others]

    event.sync_status = SyncStatus.PENDING
    await session.commit()

    await push_event(session, client, event)
    # served side values reload, so that response can be built
    await session.refresh(event)
    return event

async def delete_event(
    session: AsyncSession, client: GoogleCalendarClient, state: CalendarSyncState, event_id: uuid.UUID
) -> None:
    event = await get_event(session, state, event_id)
    now = datetime.now(timezone.utc)

    event.is_deleted = True
    event.deleted_at = now
    event.sync_status = SyncStatus.PENDING

    # deleting a series removes modified occurences too
    await session.execute(
        update(Event)
        .where(Event.recurring_event_id == event.id, Event.is_deleted.is_(False))
        .values(is_deleted=True, deleted_at=now, sync_status=SyncStatus.SYNCED)
    )
    await session.commit()

    await push_event(session, client, event)