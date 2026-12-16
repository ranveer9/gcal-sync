import json
import httpx
from sqlalchemy import select
from app.db import SessionLocal
from app.models import Event, SyncStatus
from app.services.sync_service import sync_calendar
from app.workers import retry_once
from tests.conftest import google_event

NEW_EVENT = {
    "title": "Planning",
    "start_at": "2026-12-20T15:00:00",
    "end_at": "2026-12-20T16:00:00",
    "timezone": "Asia/Kolkata",
}

def echo_insert(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    return httpx.Response(200, json={**body, "etag": '"e1"', "updated": "2026-12-16T10:00:00Z"})

def echo_patch(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    event_id = request.url.path.rsplit("/", 1)[1]
    return httpx.Response(200, json={**body, "id": event_id, "etag": '"e2"', "updated": "2026-12-16T11:00:00Z"})

async def test_create_event_goes_to_google(api, google, sync_state):
    insert = google.post("/calendars/primary/events").mock(side_effect=echo_insert)

    resp = await api.post("/events", json=NEW_EVENT)

    assert resp.status_code == 201
    data = resp.json()
    assert data["sync_status"] == "synced"
    assert data["google_event_id"] == data["id"].replace("-", "")
    sent = json.loads(insert.calls.last.request.content)
    assert sent["start"] == {"dateTime": "2026-12-20T15:00:00+05:30", "timeZone": "Asia/Kolkata"}


async def test_create_recurring_event(api, google, sync_state):
    insert = google.post("/calendars/primary/events").mock(side_effect=echo_insert)

    resp = await api.post(
        "/events", json={**NEW_EVENT, "recurrence": {"frequency": "WEEKLY", "count": 5}}
    )

    assert resp.status_code == 201
    assert json.loads(insert.calls.last.request.content)["recurrence"] == ["RRULE:FREQ=WEEKLY;COUNT=5"]
    assert resp.json()["recurrence"]["count"] == 5


async def test_google_down_keeps_event_for_retry(api, google, sync_state):
    google.post("/calendars/primary/events").mock(return_value=httpx.Response(503))

    resp = await api.post("/events", json=NEW_EVENT)

    assert resp.status_code == 201
    assert resp.json()["sync_status"] == "failed"
    assert resp.json()["google_event_id"] is None

async def test_retried_insert_does_not_duplicate(api, google, sync_state):
    # first attempt actually reached Google but we never saw the answer
    google.post("/calendars/primary/events").mock(
        return_value=httpx.Response(409, json={"error": {"message": "duplicate"}})
    )
    google.get(url__regex=r"/calendars/primary/events/\w+$").mock(
        side_effect=lambda req: httpx.Response(200, json=google_event(req.url.path.rsplit("/", 1)[1]))
    )

    resp = await api.post("/events", json=NEW_EVENT)

    assert resp.json()["sync_status"] == "synced"

async def test_validation(api, sync_state):
    resp = await api.post("/events", json={**NEW_EVENT, "end_at": "2026-12-20T14:00:00"})
    assert resp.status_code == 422
    resp = await api.post("/events", json={**NEW_EVENT, "timezone": "Mars/Base"})
    assert resp.status_code == 422

async def test_update_and_delete(api, google, sync_state):
    google.post("/calendars/primary/events").mock(side_effect=echo_insert)
    created = (await api.post("/events", json=NEW_EVENT)).json()
    gid = created["google_event_id"]

    patch = google.patch(f"/calendars/primary/events/{gid}").mock(side_effect=echo_patch)
    resp = await api.patch(f"/events/{created['id']}", json={"title": "Planning v2"})
    assert resp.status_code == 200
    assert resp.json()["title"] == "Planning v2"
    assert patch.calls.last.request.headers["If-Match"] == '"e1"'

    delete = google.delete(f"/calendars/primary/events/{gid}").mock(return_value=httpx.Response(204))
    assert (await api.delete(f"/events/{created['id']}")).status_code == 204
    assert delete.called
    assert (await api.get(f"/events/{created['id']}")).status_code == 404


async def test_update_conflict_keeps_google_version(api, google, sync_state):
    google.post("/calendars/primary/events").mock(side_effect=echo_insert)
    created = (await api.post("/events", json=NEW_EVENT)).json()
    gid = created["google_event_id"]

    google.patch(f"/calendars/primary/events/{gid}").mock(
        return_value=httpx.Response(412, json={"error": {"message": "Precondition Failed"}})
    )
    google.get(f"/calendars/primary/events/{gid}").mock(
        return_value=httpx.Response(200, json=google_event(gid, summary="Changed in Google", etag='"e2"'))
    )

    resp = await api.patch(f"/events/{created['id']}", json={"title": "My change"})

    assert resp.status_code == 409
    event = (await api.get(f"/events/{created['id']}")).json()
    assert event["title"] == "Changed in Google"

async def test_own_change_echo_is_ignored(api, google, http, sync_state):
    google.post("/calendars/primary/events").mock(side_effect=echo_insert)
    created = (await api.post("/events", json=NEW_EVENT)).json()

    echo = google_event(created["google_event_id"], etag='"e1"', summary="Planning")
    google.get("/calendars/primary/events").mock(
        return_value=httpx.Response(200, json={"items": [echo], "nextSyncToken": "t"})
    )
    assert await sync_calendar(http, sync_state.id) == 0

    async with SessionLocal() as session:
        rows = list(await session.scalars(select(Event)))
    assert len(rows) == 1
    assert rows[0].sync_status == SyncStatus.SYNCED

async def test_list_with_pagination(api, google, sync_state):
    google.post("/calendars/primary/events").mock(side_effect=echo_insert)
    for day in (20, 21, 22):
        await api.post(
            "/events",
            json={**NEW_EVENT, "start_at": f"2026-12-{day}T15:00:00", "end_at": f"2026-12-{day}T16:00:00"},
        )

    page = (await api.get("/events", params={"limit": 2})).json()
    assert page["total"] == 3
    assert len(page["items"]) == 2

    filtered = (await api.get("/events", params={"start_from": "2026-12-21T00:00:00+05:30"})).json()
    assert filtered["total"] == 2

async def test_retry_worker_pushes_failed_event(api, google, http, sync_state):
    route = google.post("/calendars/primary/events")
    route.mock(return_value=httpx.Response(503))
    created = (await api.post("/events", json=NEW_EVENT)).json()
    assert created["sync_status"] == "failed"

    route.mock(side_effect=echo_insert)  # Google is back
    await retry_once(http)

    event = (await api.get(f"/events/{created['id']}")).json()
    assert event["sync_status"] == "synced"
    assert event["google_event_id"] == created["id"].replace("-", "")