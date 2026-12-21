"""Create the project's PostgreSQL user and empty database, then write the .env file.

Run once from the FYP-Backend folder:
    .venv\\Scripts\\python scripts\\setup_database.py

It asks for your PostgreSQL admin password, uses it once and never saves it.
"""

import argparse
import getpass
import secrets
import sys
from pathlib import Path

import psycopg
from psycopg import sql

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
APP_USER = "supermarket_app"
APP_DATABASE = "supermarket_expiry"


def main() -> None:
    parser = argparse.ArgumentParser(description="Set up the project database.")
    parser.add_argument("--host", default="localhost")
    parser.add_argument("--port", type=int, default=5432)
    parser.add_argument("--admin-user", default="postgres")
    args = parser.parse_args()

    if ENV_FILE.exists():
        sys.exit(f"{ENV_FILE} already exists, so nothing was changed.")

    admin_password = getpass.getpass(
        f"PostgreSQL password for '{args.admin_user}' (hidden while you type): "
    )
    try:
        connection = psycopg.connect(
            host=args.host,
            port=args.port,
            user=args.admin_user,
            password=admin_password,
            dbname="postgres",
            connect_timeout=5,
            autocommit=True,  # CREATE DATABASE cannot run inside a transaction
        )
    except psycopg.OperationalError as error:
        sys.exit(f"Could not connect to PostgreSQL. Nothing was changed.\n{error}")

    app_password = secrets.token_urlsafe(24)
    with connection:
        user_exists = connection.execute(
            "SELECT 1 FROM pg_roles WHERE rolname = %s", (APP_USER,)
        ).fetchone()
        database_exists = connection.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (APP_DATABASE,)
        ).fetchone()
        if user_exists or database_exists:
            sys.exit(
                f"The user '{APP_USER}' or database '{APP_DATABASE}' already exists, "
                "so nothing was changed."
            )
        connection.execute(
            sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(APP_USER), sql.Literal(app_password)
            )
        )
        connection.execute(
            sql.SQL("CREATE DATABASE {} OWNER {}").format(
                sql.Identifier(APP_DATABASE), sql.Identifier(APP_USER)
            )
        )

    ENV_FILE.write_text(
        f"DATABASE_URL=postgresql+psycopg://{APP_USER}:{app_password}"
        f"@{args.host}:{args.port}/{APP_DATABASE}\n",
        encoding="utf-8",
    )
    print(f"Done. Created database '{APP_DATABASE}' and saved settings to {ENV_FILE}")


if __name__ == "__main__":
    main()
