import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy.exc import SQLAlchemyError

from app import (
    auth,
    branches,
    catalogue,
    dashboard,
    database,
    expiry,
    imports,
    insights,
    notifications_api,
    operations,
    platform_admin,
    reports,
    sales,
    shop_settings,
    staff,
    stock,
    store_layout,
    strategies,
)
from app.config import settings

logger = logging.getLogger("uvicorn.error")


@asynccontextmanager
async def lifespan(_: FastAPI):
    scheduler = None
    if settings.scheduler_enabled:
        from app.jobs import start_scheduler

        scheduler = start_scheduler()
        logger.info("Scheduler started: nightly checks at 06:00 Africa/Kigali.")
    yield
    if scheduler is not None:
        scheduler.shutdown(wait=False)


app = FastAPI(title="Supermarket Expiry System API", lifespan=lifespan)
for module in (
    auth, branches, staff, shop_settings, store_layout, catalogue, stock, expiry, sales,
    operations, insights, strategies, notifications_api, dashboard, reports, imports,
    platform_admin,
):
    app.include_router(module.router)


@app.get("/health")
def health() -> dict[str, str]:
    """Report whether the backend and the database are working."""
    try:
        database.check_connection()
    except SQLAlchemyError as error:
        logger.error("Database check failed: %s", error)
        return {"backend": "connected", "database": "disconnected"}
    return {"backend": "connected", "database": "connected"}
