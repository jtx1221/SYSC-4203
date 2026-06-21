"""FastAPI entrypoint: wires routers, static files, and the polling scheduler."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from .database import init_db
from .poller import poll_all
from .routers import api, pages
from .settings import get_settings

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("beermoney")

scheduler = AsyncIOScheduler()


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    init_db()
    scheduler.add_job(
        poll_all,
        "interval",
        minutes=settings.poll_interval_min,
        id="poll_all",
        max_instances=1,
        coalesce=True,
        next_run_time=None,  # first run handled below
    )
    scheduler.start()
    # Kick one poll shortly after boot so the dashboard isn't empty.
    scheduler.add_job(poll_all, "date", id="poll_boot", replace_existing=True)
    log.info("scheduler started: polling every %d min", settings.poll_interval_min)
    yield
    scheduler.shutdown(wait=False)


app = FastAPI(title="beermoney orchestrator", version="0.1.0", lifespan=lifespan)
app.include_router(api.router)
app.include_router(pages.router)
app.mount(
    "/static",
    StaticFiles(directory=str(Path(__file__).resolve().parent / "static")),
    name="static",
)


@app.get("/health")
def health() -> dict:
    return {"ok": True}
