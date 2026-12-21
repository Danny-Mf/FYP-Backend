# Supermarket Expiry System: Backend

The API for a web system that helps supermarkets track products close to expiry,
forecast sales, plan price cuts and schedule restocking.

Built with Python, FastAPI and PostgreSQL. The web pages are in the separate
`FYP-Frontend` repository. Commands are for Windows PowerShell and run from this
folder.

## First-time setup

You need Python and PostgreSQL.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python scripts\setup_database.py
.venv\Scripts\python -m alembic upgrade head
```

`setup_database.py` asks for your PostgreSQL admin password. It uses it once to
create the database and never saves it. The project gets its own user, and those
details are stored in `.env`, which Git ignores. If PostgreSQL is not on port
5432, add `--port` and the number.

The last command creates the tables. Run it again whenever new migrations are
added.

## Run

```powershell
.venv\Scripts\python -m uvicorn app.main:app --reload
```

The API documentation is at http://127.0.0.1:8000/docs.

## Database changes

The tables are defined in `app/models.py`. Each change to them needs a migration
in `migrations/versions`:

```powershell
.venv\Scripts\python -m alembic revision --autogenerate --rev-id 0002 -m "describe the change"
.venv\Scripts\python -m alembic upgrade head
```

Use the next free number for `--rev-id`, and read the generated file before
applying it. `alembic downgrade -1` undoes the latest migration, which can delete
data.

## Test

```powershell
.venv\Scripts\python -m pytest
```

The tests need the database. They use a temporary schema that is deleted
afterwards, so they never touch the real tables.

## Login

`POST /auth/signup` and `POST /auth/login` return a token that lasts 12 hours.
Send it as `Authorization: Bearer <token>`. The database stores only a hash of the
token and of each password. After 5 failed logins for an email, it is blocked for
up to 15 minutes. That count is kept in memory, so run a single backend process.

## Staff and branches

Only admins can use `/staff` and `/branches`, and only for their own organisation.
An admin gives each new person a temporary password. Until it is replaced through
`POST /auth/change-password`, that person cannot use the rest of the system.

For new endpoints, use the `ReadyUser` or `Admin` type from `app/auth.py`, and
always filter by the user's `organisation_id`.
