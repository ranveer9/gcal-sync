import httpx
from sqlalchemy import func, select
from app.db import SessionLocal
from app.models import CalendarSyncState, Event
from app.services.sync_service import sync_calendar
from tests.conftest import google_event

def events_page(items, sync_token="token-1"):
    return httpx.Response(200, json={"items": items, "nextSyncToken": sync_token})

async def all_events() -> list[Event]:
    async with SessionLocal() as session:
        return list(await session.scalars(select(Event).order_by(Event.start_at)))

async def test_full_sync_creates_events(google, http, sync_state):
    google.get("/calendars/primary/events").mock(return_value=events_page([google_event("abc")]))

    assert await sync_calendar(http, sync_state.id) == 1

    [event] = await all_events()
    assert event.google_event_id == "abc"
    assert event.title == "Standup"
    async with SessionLocal() as session:
        state = await session.get(CalendarSyncState, sync_state.id)
        assert state.sync_token == "token-1"

async def test_same_data_twice_gives_no_duplicates(google, http, sync_state):
    google.get("/calendars/primary/events").mock(return_value=events_page([google_event("abc")]))

    await sync_calendar(http, sync_state.id)
    assert await sync_calendar(http, sync_state.id) == 0

    async with SessionLocal() as session:
        assert await session.scalar(select(func.count(Event.id))) == 1

async def test_update_and_delete_from_google(google, http, sync_state):
    route = google.get("/calendars/primary/events")
    route.mock(return_value=events_page([google_event("abc")]))
    await sync_calendar(http, sync_state.id)

    route.mock(return_value=events_page([google_event("abc", summary="Renamed", etag='"etag-2"')], "token-2"))
    await sync_calendar(http, sync_state.id)
    [event] = await all_events()
    assert event.title == "Renamed"
    assert route.calls.last.request.url.params["syncToken"] == "token-1"

    route.mock(return_value=events_page([{"id": "abc", "status": "cancelled"}], "token-3"))
    await sync_calendar(http, sync_state.id)
    [event] = await all_events()
    assert event.is_deleted

async def test_expired_sync_token_triggers_full_sync(google, http, sync_state):
    route = google.get("/calendars/primary/events")
    route.mock(return_value=events_page([google_event("abc"), google_event("def")]))
    await sync_calendar(http, sync_state.id)

    route.mock(
        side_effect=[
            httpx.Response(410, json={"error": {"message": "Sync token is no longer valid"}}),
            events_page([google_event("abc")], "token-new"),
        ]
    )
    await sync_calendar(http, sync_state.id)

    events = {e.google_event_id: e for e in await all_events()}
    assert not events["abc"].is_deleted
    assert events["def"].is_deleted

async def test_recurring_series_with_modified_occurrence(google, http, sync_state):
    series = google_event("series1", recurrence=["RRULE:FREQ=WEEKLY;COUNT=4"])
    occurrence = google_event(
        "series1_20261227T043000Z",
        summary="Standup (moved)",
        recurringEventId="series1",
        originalStartTime={"dateTime": "2026-12-27T10:00:00+05:30", "timeZone": "Asia/Kolkata"},
    )
    # listed first on purpose
    google.get("/calendars/primary/events").mock(return_value=events_page([occurrence, series]))

    await sync_calendar(http, sync_state.id)

    events = {e.google_event_id: e for e in await all_events()}
    assert events["series1"].recurrence_rules == ["RRULE:FREQ=WEEKLY;COUNT=4"]
    assert events["series1_20261227T043000Z"].recurring_event_id == events["series1"].id