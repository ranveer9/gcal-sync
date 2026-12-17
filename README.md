# gcal-sync

A FastAPI service that keeps a PostgreSQL database and a Google Calendar in sync, both ways.

- Create, update or delete an event through the API, and it's saved in Postgres and pushed to Google Calendar.
- Create, edit or delete an event directly in Google Calendar, and the change shows up in Postgres on its own, recurring events included.

Built with Python 3.12, FastAPI, SQLAlchemy 2 (async, asyncpg), Alembic, Pydantic v2, httpx and the Google Calendar API v3 with OAuth 2.0.

Demo video: https://youtu.be/HJig3Aj1VbA

---

## Setup

### 1. Google Cloud (one time)

1. Create a project at https://console.cloud.google.com
2. Enable the **Google Calendar API** for it.
3. Open **Google Auth Platform** and set it up: audience *External*, your email as support and contact email.
4. Under **Audience → Test users**, add the Google account you'll connect.
5. Under **Data Access**, add the scope `https://www.googleapis.com/auth/calendar`.
6. Under **Clients**, create a *Web application* client with this redirect URI:
   `http://localhost:8000/auth/google/callback`
7. Copy the client ID and secret into `.env` (next step).

I'd recommend making a separate calendar for testing and putting its ID in `GOOGLE_CALENDAR_ID`. That way the first sync doesn't pull in your whole personal calendar.

### 2. Environment

```bash
cp .env.example .env
```

Fill in `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` and `GOOGLE_CALENDAR_ID`. For `TOKEN_ENCRYPTION_KEY`, generate one with:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

### 3. Run

With Docker:

```bash
docker compose up --build
```

Or locally (you need Postgres running and the database from `DATABASE_URL` created):

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --reload
```

You don't need to run migrations by hand. The app runs `alembic upgrade head` on startup, so it works against an empty database.

### 4. Connect your Google account

Open http://localhost:8000/auth/google/login and allow access. Google will warn that the app isn't verified, which is expected for an app in testing mode, so click *Continue*. Afterwards you're redirected to `/auth/google/status`, and the first full sync starts in the background.

### 5. Push notifications (optional)

Without this, changes made in Google are picked up by polling every 60 seconds. With it, they arrive within a few seconds.

Google can only send notifications to a public HTTPS URL, so locally I use ngrok:

```bash
ngrok http 8000
```

Put the HTTPS URL in `.env` as `WEBHOOK_BASE_URL` and restart the app. On its next run the poller opens the watch channel, and `/auth/google/status` shows `push_enabled: true`.

---

## API

Swagger UI is at http://localhost:8000/docs

| Method | Endpoint | What it does |
|---|---|---|
| POST | `/events` | create a normal or recurring event |
| GET | `/events` | list events (filters: `start_from`, `start_to`, `include_deleted`, plus `limit` / `offset`) |
| GET | `/events/{id}` | get one event |
| PATCH | `/events/{id}` | update the fields you send; on a recurring event it updates the whole series |
| DELETE | `/events/{id}` | delete; on a recurring event it deletes the whole series |

Example request:

```json
POST /events
{
  "title": "Team sync",
  "start_at": "2026-12-21T10:00:00",
  "end_at": "2026-12-21T10:30:00",
  "timezone": "Asia/Kolkata",
  "location": "Room 2",
  "recurrence": {
    "frequency": "WEEKLY",
    "by_weekday": ["MO", "TH"],
    "count": 8
  }
}
```

For `recurrence`, `frequency` can be `DAILY`, `WEEKLY`, `MONTHLY` or `YEARLY`. `interval` means every N days, weeks or months, and the series ends either at an `until` date or after `count` occurrences (not both). A datetime without an offset is read in the event's own `timezone`.

The response includes a `sync_status` field (`synced`, `pending` or `failed`), so you can see whether the change actually reached Google.

---

## Tests

```bash
pytest
```

The tests use a real Postgres database (`gcal_test`; docker compose creates it) and mock Google's API with respx. They cover create, update and delete in both directions, recurring series, processing the same sync data twice, an expired sync token, Google being down, the retry worker, etag conflicts and pagination.

---

## Project structure

```
app/
  main.py              app startup: migrations, shared http client, background loops
  config.py            settings from .env
  db.py                async engine and session
  security.py          encrypts OAuth tokens before they're stored
  errors.py            custom exceptions and how they map to HTTP codes
  workers.py           the poller and the retry loop
  models/              SQLAlchemy models
  schemas/             Pydantic request/response models
  google/
    oauth.py           OAuth login and token refresh
    client.py          Google Calendar API calls, with retries
    mapper.py          converts between Google's JSON and our models
  services/
    event_service.py   API → database + Google
    sync_service.py    Google → database
    channel_service.py push notification channels
    accounts.py        stored tokens and the connected calendar
  api/                 routes: events, auth, webhooks
alembic/               migrations
tests/
```

---

## Database

**google_accounts** holds the connected account: the email (unique), the access and refresh tokens (encrypted), and when the access token expires.

**calendar_sync_states** has one row per synced calendar. It keeps the last `syncToken` from Google, when the last sync ran, and the details of the push notification channel. It's unique on (account, calendar).

**events**
- `id` is our UUID and `google_event_id` is Google's ID. There's a unique constraint on (account, calendar, google_event_id). That's the local ↔ Google ID mapping, and it's also what stops duplicates.
- title, description, location, `start_at` / `end_at` (timestamptz) and `timezone` (IANA name)
- `recurrence_rules` (jsonb): Google's recurrence lines exactly as Google has them (RRULE, EXDATE…)
- `recurring_event_id` (a self foreign key) and `original_start_at`: set when a single occurrence of a series was changed or cancelled in Google
- `is_deleted` / `deleted_at`: deletes are soft
- `sync_status`, `last_sync_error`, `google_etag`, `google_updated_at`: sync bookkeeping
- a check constraint `end_at >= start_at`, and indexes on (account_id, start_at), sync_status and recurring_event_id

To change the schema: edit the model, run `alembic revision --autogenerate -m "..."`, check the generated file, and commit it. New columns get server defaults, so existing rows don't break.

---

## How sync works

### API → Google

Every write goes through the same three steps:

1. Save the change in Postgres with `sync_status = pending`, and commit.
2. Send it to Google.
3. Mark it `synced`, or `failed` with the error message.

I commit before calling Google on purpose. If Google is down, the change isn't lost: the API still returns 201, with `sync_status: "failed"`, and a retry worker pushes failed rows every 30 seconds. A row stuck in `pending` (for example, if the app crashed mid-request) is retried after 2 minutes.

Some details:

- **No duplicate events in Google.** I set the Google event ID myself, using our UUID as hex. If a retry sends an insert that already went through, Google answers 409, and I just fetch the existing event.
- **Conflicts.** Updates send `If-Match` with the last known etag. If someone changed the event in Google in the meantime, Google answers 412. I then load Google's version and return 409 to the client. Google wins on conflicts.
- **Retries.** Network errors, 429s, 5xx responses and rate-limit 403s are retried with exponential backoff. A 401 triggers one token refresh and one retry.

### Google → database

Two things trigger a sync, and both run the same code:

- **Push notifications.** Google calls `/webhooks/google` when something changes. The notification carries no event data, only "something changed". I check the channel ID and secret token, answer 200 straight away, and run the sync in the background.
- **Polling every 60 seconds.** This is the safety net for missed notifications, an expired channel, or no public URL at all. The poller also renews the push channel before it expires.

The sync itself is an incremental `events.list` call with a `syncToken`. Google returns only what changed since the last call, deletions included (as `status: cancelled`). I keep `singleEvents=false`, so a recurring event comes back as one series, plus separate items for any occurrence that was edited or cancelled.

For each item, I find the matching row and insert, update or soft-delete it. Two cases are skipped:
- **Same etag as stored.** That's our own change coming back to us, so skipping it is how sync loops are avoided.
- **The row has a local change that hasn't been pushed yet.** Overwriting it would lose that change; the push sorts it out through the etag check.

The changed rows and the new `syncToken` are committed in one transaction. If anything fails halfway, it all rolls back, and the next run processes the same batch again. That's safe, because applying the same item twice gives the same result.

If the sync token has expired (Google returns 410), I do a full sync, and mark as deleted any local events Google no longer has.

### Expected delay

- **Google → DB with push notifications:** usually a few seconds. Google doesn't guarantee a delivery time.
- **Google → DB with polling only:** up to 60 seconds (`POLL_INTERVAL_SECONDS`).
- **API → Google:** immediate, as part of the request. If that fails, it's retried within 30 seconds (`RETRY_INTERVAL_SECONDS`) once Google is reachable again.

### OAuth tokens

Both tokens are encrypted with Fernet (using `TOKEN_ENCRYPTION_KEY`) before they go into the database. The access token is refreshed 60 seconds before it expires. A lock makes sure the API and the poller don't both refresh at the same time. If the refresh token is revoked, the API returns 401 and tells you to reconnect.

---

## Limitations and assumptions

- The API works with one connected account and calendar (the first one connected), although the tables are already per account and calendar.
- The background loops assume one app process. Running several replicas would need a lock (such as a Postgres advisory lock) or a real job queue.
- While the Google OAuth app is in Testing mode, refresh tokens expire after 7 days, and you have to reconnect at `/auth/google/login`.
- Push notifications need a public HTTPS URL (ngrok for local runs).
- Through the API, recurrence changes apply to the whole series. Occurrences that were edited in Google are synced in as their own rows, linked to the series, and can be updated or deleted through the API. An occurrence that was never edited can't be targeted on its own.
- Recurrence rules my model doesn't cover (like "monthly on the 15th" or "first Monday") are still stored and synced as raw `recurrence_rules`, but the structured `recurrence` field is `null` for them.
- You can't turn a recurring series into a single event with PATCH. Delete it and create a new one instead.
- All-day events created in Google are synced, but the API itself only creates timed events.
- Attendees, reminders and colours aren't modelled. PATCH only sends the fields I manage, so those stay untouched in Google.
- Failed pushes are retried at a fixed interval, with no maximum number of attempts.