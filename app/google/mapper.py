"""Converting between our Event rows and Google Calendar event JSON."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.models.event import Event


def to_google_body(event: Event) -> dict:
    tz = event.timezone
    if event.is_all_day:
        # Google's end date is exclusive (1-day event on the 20th ends on the 21st).
        # We store that end as midnight of the 21st, so step back a tick before taking the date.
        start = {"date": event.start_at.astimezone(ZoneInfo(tz)).date().isoformat()}
        end_day = (event.end_at - timedelta(microseconds=1)).astimezone(ZoneInfo(tz)).date()
        end = {"date": (end_day + timedelta(days=1)).isoformat()}
    else:
        start = {"dateTime": event.start_at.astimezone(ZoneInfo(tz)).isoformat(), "timeZone": tz}
        end = {"dateTime": event.end_at.astimezone(ZoneInfo(tz)).isoformat(), "timeZone": tz}

    body = {
        "summary": event.title,
        "description": event.description,
        "location": event.location,
        "start": start,
        "end": end,
    }
    # own occurences can't be carried by occurences of a series
    if event.recurring_event_id is None and event.recurrence_rules:
        body["recurrence"] = event.recurrence_rules
    return body

def parse_google_time(value: dict, fallback_tz: str) -> tuple[datetime, str, bool]:
    """Returns (aware datetime, timezone name, is_all_day)."""
    tz = value.get("timeZone") or fallback_tz
    if "dateTime" in value:
        dt = datetime.fromisoformat(value["dateTime"].replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=ZoneInfo(tz))
        return dt, tz, False
    day = date.fromisoformat(value["date"])
    return datetime.combine(day, time.min, tzinfo=ZoneInfo(tz)), tz, True

def parse_google_updated(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))

def from_google(item: dict, fallback_tz: str) -> dict:
    """Event row fields to write for a non cancelled Google event."""
    start_at, tz, all_day = parse_google_time(item["start"], fallback_tz)
    end_at, _, _ = parse_google_time(item["end"], tz)

    original_start_at = None
    if "originalStartTime" in item:
        original_start_at, _, _ = parse_google_time(item["originalStartTime"], tz)

    return {
        "title": item.get("summary") or "(no title)",
        "description": item.get("description"),
        "location": item.get("location"),
        "start_at": start_at,
        "end_at": end_at,
        "timezone": tz,
        "is_all_day": all_day,
        "recurrence_rules": item.get("recurrence"),
        "original_start_at": original_start_at,
        "google_etag": item.get("etag"),
        "google_updated_at": parse_google_updated(item.get("updated")),
    }