import uuid
from datetime import datetime
from fastapi import APIRouter, Depends, Query, Response, status
from app.api.deps import CalendarContext, get_calendar_context
from app.schemas.event import EventCreate, EventList, EventOut, EventUpdate
from app.services import event_service

router = APIRouter(prefix="/events", tags=["events"])

@router.post("", response_model=EventOut, status_code=status.HTTP_201_CREATED)
async def create_event(data: EventCreate, ctx: CalendarContext = Depends(get_calendar_context)):
    # Event is created locally even if Google is down
    # sync_status=failed pushed later by the retry worker
    event = await event_service.create_event(ctx.session, ctx.client, ctx.state, data)
    return EventOut.from_model(event)

@router.get("", response_model=EventList)
async def list_events(
    start_from: datetime | None = Query(None, description="events starting at or after this time"),
    start_to: datetime | None = Query(None, description="events starting before this time"),
    include_deleted: bool = False,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    ctx: CalendarContext = Depends(get_calendar_context),
):
    events, total = await event_service.list_events(
        ctx.session,
        ctx.state,
        start_from=start_from,
        start_to=start_to,
        include_deleted=include_deleted,
        limit=limit,
        offset=offset,
    )
    return EventList(items=[EventOut.from_model(e) for e in events], total=total, limit=limit, offset=offset)

@router.get("/{event_id}", response_model=EventOut)
async def get_event(event_id: uuid.UUID, ctx: CalendarContext = Depends(get_calendar_context)):
    return EventOut.from_model(await event_service.get_event(ctx.session, ctx.state, event_id))

@router.patch("/{event_id}", response_model=EventOut)
async def update_event(
    event_id: uuid.UUID, data: EventUpdate, ctx: CalendarContext = Depends(get_calendar_context)
):
    event = await event_service.update_event(ctx.session, ctx.client, ctx.state, event_id, data)
    return EventOut.from_model(event)

@router.delete("/{event_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_event(event_id: uuid.UUID, ctx: CalendarContext = Depends(get_calendar_context)):
    await event_service.delete_event(ctx.session, ctx.client, ctx.state, event_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)