import secrets
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app import auth
from app.config import settings
from app.database import engine as app_engine
from app.database import get_session
from app.main import app
from app.security import LoginLimiter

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


@pytest.fixture
def client(session, monkeypatch):
    """The API, using the temporary schema and a fresh login limiter."""

    def use_test_database():
        with Session(session.get_bind()) as db:
            yield db

    monkeypatch.setattr(auth, "login_limiter", LoginLimiter(5, 900))
    app.dependency_overrides[get_session] = use_test_database
    yield TestClient(app)
    app.dependency_overrides.clear()
