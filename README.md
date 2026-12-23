# Supermarket Expiry System: Backend

The API for a web system that helps supermarkets and retail shops in Kigali stop
losing money to expired stock. It records every restock as a batch with its
shelf location and expiry date, sells first-expired-first-out, blocks expired
goods at the till, forecasts sales, recommends how to sell stock at risk, and
reports results to the manager. It implements the project's Software Requirement
Specification (SRS).

Built with Python, FastAPI and PostgreSQL. The web pages are in the separate
`FYP-Frontend` repository. Commands are for Windows PowerShell and run from this
folder.

## First-time setup

You need Python 3.12 or newer and PostgreSQL.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python scripts\setup_database.py
.venv\Scripts\python -m alembic upgrade head
```

`setup_database.py` asks for your PostgreSQL admin password. It uses it once to
create the database and never saves it. The project gets its own database user,
stored in `.env`, which Git ignores. If PostgreSQL is not on port 5432, add
`--port` and the number. Run `alembic upgrade head` again whenever new
migrations are added.

Optional:

```powershell
# The platform's System Administrator (registers shops, backups, outbox)
.venv\Scripts\python scripts\create_system_admin.py --email you@example.com --name "Your Name"

# A demo shop with 150 days of generated history (takes a few minutes)
.venv\Scripts\python scripts\generate_demo_data.py
```

The demo script prints the logins it creates. All use the password `Demo-2026!`.

## Run

```powershell
.venv\Scripts\python -m uvicorn app.main:app --reload
```

The API documentation is at http://127.0.0.1:8000/docs. Run a single backend
process: the scheduler below runs inside it.

## Scheduled jobs

Times are Central Africa Time (Africa/Kigali).

| When | What |
|---|---|
| 06:00 daily | Expiry status of every batch, prices due, forecasts, recommendations, alerts |
| Each shop's summary time (default 07:00) | Daily summary to managers |
| Every minute | Send waiting emails and SMS |
| 02:00 daily | Database backup with `pg_dump`, kept 30 days |

Managers can also run the 06:00 checks for their shop at any time (`POST
/jobs/nightly`). Set `SCHEDULER_ENABLED=false` to turn the scheduler off.

## Settings

Put these in `.env` when needed:

| Setting | Purpose |
|---|---|
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` | Email alerts and password codes |
| `SMS_API_URL`, `SMS_API_KEY`, `SMS_SENDER` | SMS gateway: receives a JSON POST of `to`, `message`, `sender` |
| `BACKUP_DIR` | Where backups are kept (default `backups`) |
| `PG_BIN_DIR` | Folder holding `pg_dump`, if it is not on the PATH |

Without email or SMS settings, messages are kept in the outbox, where the System
Administrator can read them.

## How the code is organised

| Module | SRS section |
|---|---|
| `auth.py`, `staff.py`, `branches.py`, `scope.py` | 3.1 Users, roles, permissions |
| `store_layout.py` | 3.2 Zones, rows and cells |
| `catalogue.py` | 3.3 Products, 3.4 Suppliers, 3.12 Prices |
| `stock.py`, `inventory.py` | 3.5 Restocking, 3.6 Locations and movement |
| `sales.py`, `pricing.py` | 3.7 Point of sale, returns |
| `expiry.py` | 3.8 Expiry monitoring |
| `operations.py` | 3.9 Stock counts, 3.13 Damage, disposal, supplier returns |
| `forecasting.py`, `insights.py` | 3.10 Forecasting (Appendix A) |
| `strategies.py` | 3.11 Strategies (Appendix B), 3.12 Promotions, tasks |
| `notify.py`, `messaging.py`, `notifications_api.py` | 3.14 Notifications |
| `dashboard.py`, `reports.py` | 3.15 Dashboards and reports |
| `shop_settings.py`, `audit.py`, `platform_admin.py`, `jobs.py` | 3.16 Settings, audit, backups |
| `imports.py` | Excel upload of products, stock and past sales |

Every quantity change goes through `inventory.apply`, which also records a stock
movement (BR-06). Every shop endpoint takes a `Ctx` from `scope.py`: filter by
`ctx.org_id` and check branches with `ctx.branch()` (BR-13, NFR-07).

## Database changes

The tables are defined in `app/models/`. Each change needs a migration:

```powershell
.venv\Scripts\python -m alembic revision --autogenerate --rev-id 0006 -m "describe the change"
.venv\Scripts\python -m alembic upgrade head
```

Use the next free number, and read the generated file before applying it.

## Test

```powershell
.venv\Scripts\python -m pytest
```

The tests cover the business rules and the permission matrix. They use a
temporary schema that is deleted afterwards, so they never touch the real tables.

## Backups and restore

Backups are `pg_dump` files in the backup folder. To restore one, stop the
backend and run:

```powershell
pg_restore --clean --if-exists -h localhost -U supermarket_app -d supermarket_expiry backups\backup-YYYYMMDD-HHMMSS.dump
```

The System Administrator can also download one shop's data as JSON.
