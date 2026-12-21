from alembic import context

from app.database import engine
from app.models import Base


def run_migrations(connection) -> None:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    raise SystemExit("Migrations need a database connection; --sql is not supported.")

# The tests pass in their own connection. Otherwise use the one from .env.
test_connection = context.config.attributes.get("connection")
if test_connection is not None:
    run_migrations(test_connection)
else:
    with engine.connect() as connection:
        run_migrations(connection)
