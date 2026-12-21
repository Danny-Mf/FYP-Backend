from sqlalchemy import create_engine, text

from app.config import settings

engine = create_engine(
    settings.database_url,
    pool_pre_ping=True,
    connect_args={"connect_timeout": 3},
)


def check_connection() -> None:
    """Raise an error if the database cannot be reached."""
    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))
