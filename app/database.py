from collections.abc import Iterator

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.config import settings

engine = create_engine(
    settings.database_url,
    pool_pre_ping=True,
    connect_args={"connect_timeout": 3},
)


def get_session() -> Iterator[Session]:
    """Give each request its own database session."""
    with Session(engine) as session:
        yield session


def check_connection() -> None:
    """Raise an error if the database cannot be reached."""
    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))
