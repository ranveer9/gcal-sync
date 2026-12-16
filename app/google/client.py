import asyncio
import logging
import random
from collections.abc import Awaitable, Callable
from urllib.parse import quote
import httpx
from app.errors import (
    EtagMismatchError,
    GoogleAPIError,
    GoogleNotFoundError,
    GoogleUnavailableError,
    SyncTokenExpiredError,
)

log = logging.getLogger(__name__)

BASE_URL = "https://www.googleapis.com/calendar/v3"
MAX_ATTEMPTS = 4
RETRYABLE_STATUS = {429, 500, 502, 503, 504}

# After a 401, called with force_refresh=True
TokenGetter = Callable[[bool], Awaitable[str]]

def _error_message(resp: httpx.Response) -> tuple[str, str]:
    try:
        error = resp.json()["error"]
        reason = (error.get("errors") or [{}])[0].get("reason", "")
        return error.get("message", resp.text), reason
    except (ValueError, KeyError, TypeError):
        return resp.text, ""


class GoogleCalendarClient:
    def __init__(self, http: httpx.AsyncClient, get_token: TokenGetter):
        self.http = http
        self.get_token = get_token

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json: dict | None = None,
        headers: dict | None = None,
    ) -> dict | None:
        force_refresh = False

        for attempt in range(1, MAX_ATTEMPTS + 1):
            token = await self.get_token(force_refresh)
            req_headers = {"Authorization": f"Bearer {token}", **(headers or {})}

            try:
                resp = await self.http.request(
                    method, BASE_URL + path, params=params, json=json, headers=req_headers
                )
            except httpx.TransportError as exc:
                if attempt == MAX_ATTEMPTS:
                    raise GoogleUnavailableError(0, f"network error: {exc}") from exc
                await self._backoff(attempt, f"network error: {exc}")
                continue

            if resp.status_code == 401 and not force_refresh:
                # access token was revoked or expired early, one time refresh and retry
                force_refresh = True
                continue

            if resp.status_code < 400:
                return resp.json() if resp.content else None

            message, reason = _error_message(resp)
            rate_limited = resp.status_code == 403 and reason in (
                "rateLimitExceeded",
                "userRateLimitExceeded",
            )
            if resp.status_code in RETRYABLE_STATUS or rate_limited:
                if attempt == MAX_ATTEMPTS:
                    raise GoogleUnavailableError(resp.status_code, message)
                await self._backoff(attempt, f"{resp.status_code} {message}")
                continue

            if resp.status_code == 404:
                raise GoogleNotFoundError(404, message)
            if resp.status_code == 410 and params and "syncToken" in params:
                raise SyncTokenExpiredError(410, message)
            if resp.status_code == 410:
                # resource deleted like deleting an event twice
                raise GoogleNotFoundError(410, message)
            if resp.status_code == 412:
                raise EtagMismatchError(412, message)
            raise GoogleAPIError(resp.status_code, message)

        raise GoogleUnavailableError(0, "retries exhausted")

    async def _backoff(self, attempt: int, why: str) -> None:
        delay = 0.5 * 2 ** (attempt - 1) + random.uniform(0, 0.3)
        log.warning("google call failed (%s), retry %d in %.1fs", why, attempt, delay)
        await asyncio.sleep(delay)

    @staticmethod
    def _cal(calendar_id: str) -> str:
        return quote(calendar_id, safe="")

    async def get_calendar(self, calendar_id: str) -> dict:
        return await self._request("GET", f"/calendars/{self._cal(calendar_id)}")

    async def get_event(self, calendar_id: str, event_id: str) -> dict:
        return await self._request("GET", f"/calendars/{self._cal(calendar_id)}/events/{event_id}")

    async def insert_event(self, calendar_id: str, body: dict) -> dict:
        return await self._request("POST", f"/calendars/{self._cal(calendar_id)}/events", json=body)

    async def patch_event(
        self, calendar_id: str, event_id: str, body: dict, etag: str | None = None
    ) -> dict:
        headers = {"If-Match": etag} if etag else None
        return await self._request(
            "PATCH",
            f"/calendars/{self._cal(calendar_id)}/events/{event_id}",
            json=body,
            headers=headers,
        )

    async def delete_event(self, calendar_id: str, event_id: str) -> None:
        try:
            await self._request("DELETE", f"/calendars/{self._cal(calendar_id)}/events/{event_id}")
        except GoogleNotFoundError:
            log.info("event %s already gone from Google", event_id)

    async def list_changes(
        self, calendar_id: str, sync_token: str | None
    ) -> tuple[list[dict], str]:
        """when sync_token is none, the full list is present, otherwise only what changed since that token.

        singleEvents stays False, so recurring events come back as single series
        (plus separate items for modified/cancelled occurences)

        """
        params: dict = {"maxResults": 250, "singleEvents": "false"}
        if sync_token:
            params["syncToken"] = sync_token

        items: list[dict] = []
        while True:
            page = await self._request(
                "GET", f"/calendars/{self._cal(calendar_id)}/events", params=params
            )
            items.extend(page.get("items", []))
            if "nextPageToken" in page:
                params["pageToken"] = page["nextPageToken"]
                continue
            return items, page["nextSyncToken"]

    async def watch_events(
        self, calendar_id: str, channel_id: str, token: str, address: str, ttl_seconds: int
    ) -> dict:
        body = {
            "id": channel_id,
            "type": "web_hook",
            "address": address,
            "token": token,
            "params": {"ttl": str(ttl_seconds)},
        }
        return await self._request(
            "POST", f"/calendars/{self._cal(calendar_id)}/events/watch", json=body
        )

    async def stop_channel(self, channel_id: str, resource_id: str) -> None:
        await self._request(
            "POST", "/channels/stop", json={"id": channel_id, "resourceId": resource_id}
        )