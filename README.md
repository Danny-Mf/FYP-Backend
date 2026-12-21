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
```

`setup_database.py` asks for your PostgreSQL admin password. It uses it once to
create the database and never saves it. The project gets its own user, and those
details are stored in `.env`, which Git ignores. If PostgreSQL is not on port
5432, add `--port` and the number.

## Run

```powershell
.venv\Scripts\python -m uvicorn app.main:app --reload
```

The API documentation is at http://127.0.0.1:8000/docs.

## Test

```powershell
.venv\Scripts\python -m pytest
```
