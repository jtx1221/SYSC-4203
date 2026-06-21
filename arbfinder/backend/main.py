"""FastAPI entrypoint: routers, static files, and the scan scheduler."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from .database import init_db
from .routers import api, pages
from .scanner import scan_once
from .settings import get_config

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s"
)
log = logging.getLogger("arbfinder")

scheduler = AsyncIOScheduler()


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg = get_config()
    init_db()
    scheduler.add_job(
        scan_once,
        "interval",
        minutes=cfg.scan_interval_min,
        id="scan",
        max_instances=1,
        coalesce=True,
    )
    scheduler.start()
    scheduler.add_job(scan_once, "date", id="scan_boot", replace_existing=True)
    log.info("scanner started: every %d min via %s", cfg.scan_interval_min, cfg.provider)
    yield
    scheduler.shutdown(wait=False)


app = FastAPI(title="arbfinder", version="0.1.0", lifespan=lifespan)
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
