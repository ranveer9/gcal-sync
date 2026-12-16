import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
import httpx
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from app.api import auth, events, webhooks
from app.config import get_settings
from app.db import engine
from app.errors import register_error_handlers
from app.logging_setup import setup_logging
from app.workers import start_workers

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parent.parent

def run_migrations() -> None:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "alembic"))
    config.attributes["app_logging"] = True
    command.upgrade(config, "head")

@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    setup_logging(settings.log_level)

    if settings.run_migrations_on_startup:
        await asyncio.to_thread(run_migrations)
        log.info("database migrations applied")

    app.state.http = httpx.AsyncClient(timeout=httpx.Timeout(15.0))
    tasks = start_workers(app.state.http) if settings.run_background_workers else []

    yield

    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await app.state.http.aclose()
    await engine.dispose()

app = FastAPI(title="Google Calendar Sync", version="1.0.0", lifespan=lifespan)
register_error_handlers(app)
app.include_router(auth.router)
app.include_router(events.router)
app.include_router(webhooks.router)

@app.get("/health", tags=["health"])
async def health():
    return {"status": "ok"}