from datetime import date, datetime, time, timezone
from enum import Enum
from typing import Literal
from zoneinfo import ZoneInfo
from pydantic import BaseModel, Field, model_validator

Weekday = Literal["MO", "TU", "WE", "TH", "FR", "SA", "SU"]

class Frequency(str, Enum):
    DAILY = "DAILY"
    WEEKLY = "WEEKLY"
    MONTHLY = "MONTHLY"
    YEARLY = "YEARLY"

class Recurrence(BaseModel):
    frequency: Frequency
    interval: int = Field(1, ge=1, le=999, description="repeat every N days/weeks/months")
    until: date | None = Field(None, description="last day of the series (inclusive)")
    count: int | None = Field(None, ge=1, le=1000, description="number of occurrences")
    by_weekday: list[Weekday] | None = Field(None, description="weekly only, e.g. ['MO', 'WE']")

    @model_validator(mode="after")
    def check_combination(self) -> "Recurrence":
        if self.until and self.count:
            raise ValueError("use either 'until' or 'count', not both")
        if self.by_weekday and self.frequency != Frequency.WEEKLY:
            raise ValueError("'by_weekday' is only supported for weekly events")
        return self

    def to_rrule(self, tz: str) -> str:
        parts = [f"FREQ={self.frequency.value}"]
        if self.interval > 1:
            parts.append(f"INTERVAL={self.interval}")
        if self.by_weekday:
            parts.append("BYDAY=" + ",".join(self.by_weekday))
        if self.count:
            parts.append(f"COUNT={self.count}")
        if self.until:
            # Taking the end of that day in the event's own timezone.
            local_end = datetime.combine(self.until, time(23, 59, 59), tzinfo=ZoneInfo(tz))
            parts.append("UNTIL=" + local_end.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
        return "RRULE:" + ";".join(parts)

    @classmethod
    def from_rules(cls, rules: list[str] | None, tz: str) -> "Recurrence | None":
        """Parse the RRule line from the recurrent list of Google.

        It will return None when there is no rule or it uses parts for which we did
        not model (Like BYMONTHDAY< BYSETPOS etc). The raw rules are still returned 
        to the client in that case.
        """
        rrule = next((r for r in rules or [] if r.startswith("RRULE:")), None)
        if not rrule:
            return None

        values = dict(p.split("=", 1) for p in rrule[len("RRULE:"):].split(";") if "=" in p)
        values.pop("WKST", None)
        if set(values) - {"FREQ", "INTERVAL", "COUNT", "UNTIL", "BYDAY"}:
            return None

        try:
            until = None
            if "UNTIL" in values:
                raw = values["UNTIL"]
                if "T" in raw:
                    dt = datetime.strptime(raw.rstrip("Z"), "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)
                    until = dt.astimezone(ZoneInfo(tz)).date()
                else:
                    until = datetime.strptime(raw, "%Y%m%d").date()

            return cls(
                frequency=Frequency(values["FREQ"]),
                interval=int(values.get("INTERVAL", 1)),
                count=int(values["COUNT"]) if "COUNT" in values else None,
                until=until,
                by_weekday=values["BYDAY"].split(",") if "BYDAY" in values else None,
            )
        except (KeyError, ValueError):
            return None