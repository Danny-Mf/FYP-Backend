import secrets
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.config import settings
from app.database import engine as app_engine

ALEMBIC_INI = Path(__file__).resolve().parent.parent / "alembic.ini"


@pytest.fixture
def empty_schema():
    """An engine that only sees a temporary schema, never the real tables."""
    schema = f"test_{secrets.token_hex(6)}"
    with app_engine.begin() as connection:
        connection.execute(text(f"CREATE SCHEMA {schema}"))
    test_engine = create_engine(
        settings.database_url,
        connect_args={"connect_timeout": 3, "options": f"-csearch_path={schema}"},
    )
    try:
        yield test_engine
    finally:
        test_engine.dispose()
        with app_engine.begin() as connection:
            connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))


@pytest.fixture
def migrate():
    """Run an Alembic command on the given test engine."""

    def run(test_engine, action, *args):
        config = Config(ALEMBIC_INI)
        with test_engine.connect() as connection:
            config.attributes["connection"] = connection
            action(config, *args)

    return run


@pytest.fixture
def session(empty_schema, migrate):
    """A database session with every table created and no rows."""
    migrate(empty_schema, command.upgrade, "head")
    with Session(empty_schema) as db_session:
        yield db_session
