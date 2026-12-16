import json
from datetime import datetime, timedelta, timezone

import httpx

from app.config import get_settings
from app.services.channel_service import ensure_channel


def watch_response(request: httpx.Request) -> httpx.Response:
    channel_id = json.loads(request.content)["id"]
    expires = datetime.now(timezone.utc) + timedelta(days=7)
    return httpx.Response(
        200, json={"resourceId": f"res-{channel_id}", "expiration": str(int(expires.timestamp() * 1000))}
    )


async def test_new_channel_when_webhook_url_changes(google, http, sync_state, monkeypatch):
    settings = get_settings()
    watch = google.post("/calendars/primary/events/watch").mock(side_effect=watch_response)
    stop = google.post("/channels/stop").mock(return_value=httpx.Response(204))

    monkeypatch.setattr(settings, "webhook_base_url", "https://first.example")
    await ensure_channel(http, sync_state.id)
    await ensure_channel(http, sync_state.id)  # same url, channel still valid
    assert watch.call_count == 1

    # e.g. ngrok restarted with a new url
    monkeypatch.setattr(settings, "webhook_base_url", "https://second.example")
    await ensure_channel(http, sync_state.id)

    assert watch.call_count == 2
    assert json.loads(watch.calls.last.request.content)["address"] == "https://second.example/webhooks/google"
    assert stop.called