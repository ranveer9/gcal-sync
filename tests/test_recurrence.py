from datetime import date
import pytest
from pydantic import ValidationError
from app.schemas.recurrence import Recurrence

def test_weekly_rule():
    rule = Recurrence(frequency="WEEKLY", interval=2, by_weekday=["MO", "WE"], count=10)
    assert rule.to_rrule("Asia/Kolkata") == "RRULE:FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,WE;COUNT=10"

def test_until_is_converted_to_utc():
    rule = Recurrence(frequency="DAILY", until=date(2026, 12, 31))
    # 23:59:59 IST on the 31st is 18:29:59 UTC
    assert rule.to_rrule("Asia/Kolkata") == "RRULE:FREQ=DAILY;UNTIL=20261231T182959Z"

def test_round_trip():
    rule = Recurrence(frequency="MONTHLY", interval=3, until=date(2027, 6, 30))
    parsed = Recurrence.from_rules([rule.to_rrule("Asia/Kolkata")], "Asia/Kolkata")
    assert parsed == rule

def test_until_and_count_together_rejected():
    with pytest.raises(ValidationError):
        Recurrence(frequency="DAILY", count=5, until=date(2027, 1, 1))

def test_unsupported_rule_returns_none():
    assert Recurrence.from_rules(["RRULE:FREQ=MONTHLY;BYMONTHDAY=15"], "UTC") is None
    assert Recurrence.from_rules(None, "UTC") is None