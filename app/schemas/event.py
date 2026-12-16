import uuid
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, field_validator, model_validator

from app.models.event import Event, SyncStatus
from app.schemas.recurrence import Recurrence


def _check_timezone(value: str) -> str:
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(f"unknown timezone '{value}', use an IANA name like 'Asia/Kolkata'")
    return value


def _localize(dt: datetime, tz: str) -> datetime:
    # a datetime without any offset is read as local time 
    return dt.replace(tzinfo=ZoneInfo(tz)) if dt.tzinfo is None else dt


class EventCreate(BaseModel):
    title: str = Field(min_length=1, max_length=500)
    description: str | None = Field(None, max_length=8000)
    location: str | None = Field(None, max_length=1024)
    start_at: datetime
    end_at: datetime
    timezone: str = Field(examples=["Asia/Kolkata"])
    recurrence: Recurrence | None = None

    check_tz = field_validator("timezone")(_check_timezone)

    @model_validator(mode="after")
    def check_times(self) -> "EventCreate":
        self.start_at = _localize(self.start_at, self.timezone)
        self.end_at = _localize(self.end_at, self.timezone)
        if self.end_at <= self.start_at:
            raise ValueError("end_at must be after start_at")
        return self


class EventUpdate(BaseModel):
    """PATCH. Only the fields that are sent get changed."""

    title: str | None = Field(None, min_length=1, max_length=500)
    description: str | None = Field(None, max_length=8000)
    location: str | None = Field(None, max_length=1024)
    start_at: datetime | None = None
    end_at: datetime | None = None
    timezone: str | None = None
    recurrence: Recurrence | None = None

    @field_validator("title", "start_at", "end_at", "timezone")
    @classmethod
    def not_null(cls, value):
        # can be left out but can't be set to null
        if value is None:
            raise ValueError("cannot be null")
        return value

    @field_validator("timezone")
    @classmethod
    def check_tz(cls, value: str) -> str:
        return _check_timezone(value)


class EventOut(BaseModel):
    id: uuid.UUID
    google_event_id: str | None
    title: str
    description: str | None
    location: str | None
    start_at: datetime
    end_at: datetime
    timezone: str
    is_all_day: bool
    recurrence: Recurrence | None
    recurrence_rules: list[str] | None
    recurring_event_id: uuid.UUID | None
    is_deleted: bool
    sync_status: SyncStatus
    last_sync_error: str | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_model(cls, event: Event) -> "EventOut":
        return cls(
            id=event.id,
            google_event_id=event.google_event_id,
            title=event.title,
            description=event.description,
            location=event.location,
            start_at=event.start_at,
            end_at=event.end_at,
            timezone=event.timezone,
            is_all_day=event.is_all_day,
            recurrence=Recurrence.from_rules(event.recurrence_rules, event.timezone),
            recurrence_rules=event.recurrence_rules,
            recurring_event_id=event.recurring_event_id,
            is_deleted=event.is_deleted,
            sync_status=event.sync_status,
            last_sync_error=event.last_sync_error,
            created_at=event.created_at,
            updated_at=event.updated_at,
        )


class EventList(BaseModel):
    items: list[EventOut]
    total: int
    limit: int
    offset: int