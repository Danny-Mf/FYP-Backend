import os

os.environ["SCHEDULER_ENABLED"] = "false"  # no background jobs in tests

import secrets  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from argon2 import PasswordHasher  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app import auth, database, security  # noqa: E402
from app.config import settings  # noqa: E402
from app.database import engine as app_engine  # noqa: E402
from app.database import get_session  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Base  # noqa: E402
from app.security import LoginLimiter  # noqa: E402

ALEMBIC_INI = Path(__file__).resolve().parent.parent / "alembic.ini"

# Fast password hashing in tests only. Production uses the library defaults.
security._hasher = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)


def schema_engine(schema: str):
    return create_engine(
        settings.database_url,
        connect_args={"connect_timeout": 3, "options": f"-csearch_path={schema}"},
    )


@pytest.fixture
def empty_schema():
    """An engine that only sees a new, empty schema, never the real tables."""
    schema = f"test_{secrets.token_hex(6)}"
    with app_engine.begin() as connection:
        connection.execute(text(f"CREATE SCHEMA {schema}"))
    test_engine = schema_engine(schema)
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


@pytest.fixture(scope="session")
def migrated_engine():
    """One schema with every table, shared by the tests and emptied between them."""
    schema = f"test_{secrets.token_hex(6)}"
    with app_engine.begin() as connection:
        connection.execute(text(f"CREATE SCHEMA {schema}"))
    test_engine = schema_engine(schema)
    config = Config(ALEMBIC_INI)
    with test_engine.connect() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
    try:
        yield test_engine
    finally:
        test_engine.dispose()
        with app_engine.begin() as connection:
            connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))


TABLES = ", ".join(t.name for t in Base.metadata.sorted_tables)


@pytest.fixture
def session(migrated_engine, monkeypatch):
    """A database session over empty tables."""
    with migrated_engine.begin() as connection:
        # The audit log refuses TRUNCATE; tests may empty it between runs.
        connection.execute(text("ALTER TABLE audit_log DISABLE TRIGGER audit_log_read_only"))
        connection.execute(text(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE"))
        connection.execute(text("ALTER TABLE audit_log ENABLE TRIGGER audit_log_read_only"))
    # Jobs open their own sessions on the app's engine: point it at the test schema.
    monkeypatch.setattr(database, "engine", migrated_engine)
    from app import jobs

    monkeypatch.setattr(jobs, "engine", migrated_engine)
    with Session(migrated_engine) as db_session:
        yield db_session


@pytest.fixture
def client(session, monkeypatch):
    """The API, using the test schema and a fresh login limiter."""

    def use_test_database():
        with Session(session.get_bind()) as db:
            yield db

    monkeypatch.setattr(auth, "login_limiter", LoginLimiter(3, 900))
    app.dependency_overrides[get_session] = use_test_database
    yield TestClient(app)
    app.dependency_overrides.clear()
