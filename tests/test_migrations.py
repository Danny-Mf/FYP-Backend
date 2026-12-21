from alembic import command
from sqlalchemy import inspect

TABLES = {"organisations", "branches", "users", "sessions"}


def test_migrations_can_be_applied_undone_and_repeated(empty_schema, migrate):
    migrate(empty_schema, command.upgrade, "head")
    assert TABLES <= set(inspect(empty_schema).get_table_names())

    migrate(empty_schema, command.downgrade, "base")
    assert TABLES.isdisjoint(inspect(empty_schema).get_table_names())

    migrate(empty_schema, command.upgrade, "head")
    assert TABLES <= set(inspect(empty_schema).get_table_names())


def test_migrations_match_the_models(empty_schema, migrate):
    migrate(empty_schema, command.upgrade, "head")
    migrate(empty_schema, command.check)  # raises an error if they differ
