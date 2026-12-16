import os
from cryptography.fernet import Fernet

# must be set before anything is imported from app/
os.environ["DATABASE_URL"] = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://postgres:postgres@localhost:5432/gcal_test"
)
os.environ.setdefault("GOOGLE_CLIENT_ID", "test-client")
os.environ.setdefault("GOOGLE_CLIENT_SECRET", "test-secret")
os.environ.setdefault("TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())
os.environ["WEBHOOK_BASE_URL"] = ""

from datetime import datetime, timedelta, timezone  

import httpx  
import pytest  
import respx  
from sqlalchemy import text  

from app.db import SessionLocal 
from app.google.client import GoogleCalendarClient
from app.main import app, run_migrations  
from app.models import CalendarSyncState, GoogleAccount  
from app.security import encrypt

GOOGLE = "https://www.googleapis.com/calendar/v3"


@pytest.fixture(scope="session", autouse=True)
def migrated_db():
    run_migrations()


@pytest.fixture(autouse=True)
async def clean_db(monkeypatch):
    async with SessionLocal() as session:
        await session.execute(
            text("TRUNCATE events, calendar_sync_states, google_accounts RESTART IDENTITY CASCADE")
        )
        await session.commit()

    async def no_wait(self, attempt, why):
        pass

    monkeypatch.setattr(GoogleCalendarClient, "_backoff", no_wait)

@pytest.fixture
async def sync_state() -> CalendarSyncState:
    async with SessionLocal() as session:
        account = GoogleAccount(
            email="me@example.com",
            access_token=encrypt("access-123"),
            refresh_token=encrypt("refresh-123"),
            token_expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            scopes="calendar",
        )
        session.add(account)
        await session.flush()
        state = CalendarSyncState(account_id=account.id, calendar_id="primary", calendar_timezone="Asia/Kolkata")
        session.add(state)
        await session.commit()
        return state

@pytest.fixture
def google():
    with respx.mock(base_url=GOOGLE, assert_all_called=False) as mock:
        yield mock

@pytest.fixture
async def http():
    async with httpx.AsyncClient() as client:
        yield client

@pytest.fixture
async def api(http):
    app.state.http = http
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client

def google_event(event_id: str, **overrides) -> dict:
    item = {
        "id": event_id,
        "status": "confirmed",
        "etag": f'"etag-{event_id}-1"',
        "updated": "2026-12-16T10:00:00.000Z",
        "summary": "Standup",
        "start": {"dateTime": "2026-12-20T10:00:00+05:30", "timeZone": "Asia/Kolkata"},
        "end": {"dateTime": "2026-12-20T10:30:00+05:30", "timeZone": "Asia/Kolkata"},
    }
    item.update(overrides)
    return item