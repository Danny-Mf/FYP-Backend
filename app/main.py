import logging

from fastapi import FastAPI
from sqlalchemy.exc import SQLAlchemyError

from app import auth, database

logger = logging.getLogger("uvicorn.error")

app = FastAPI(title="Supermarket Expiry System API")
app.include_router(auth.router)


@app.get("/health")
def health() -> dict[str, str]:
    """Report whether the backend and the database are working."""
    try:
        database.check_connection()
    except SQLAlchemyError as error:
        logger.error("Database check failed: %s", error)
        return {"backend": "connected", "database": "disconnected"}
    return {"backend": "connected", "database": "connected"}
