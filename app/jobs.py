"""Scheduled jobs (UC-04, FR-51, FR-86, NFR-12).

06:00  expiry check, forecasts, recommendations and alerts, for every shop
07:00  daily summary to managers (each shop chooses its time)
every minute   send waiting emails and SMS
02:00  database backup, kept 30 days
"""

import logging
import os
import subprocess
from datetime import datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app import clock, forecasting, inventory, messaging, notify, strategies
from app.catalogue import apply_due_price_changes
from app.config import settings
from app.database import engine
from app.models import (
    Batch,
    BatchStatus,
    JobRun,
    Organisation,
    Product,
    Promotion,
    PromotionStatus,
    Recommendation,
    RecommendationStatus,
    Sale,
    SaleStatus,
    Severity,
)

logger = logging.getLogger("uvicorn.error")


def record_run(name: str, organisation_id: int | None, work) -> str:
    """Run one job in its own session and keep a record of it."""
    with Session(engine) as db:
        run = JobRun(name=name, organisation_id=organisation_id, status="running")
        db.add(run)
        db.commit()
        run_id = run.id
    with Session(engine) as db:
        try:
            message = work(db) or "Done."
            db.commit()
            outcome = "success"
        except Exception as error:  # noqa: BLE001 - recorded for the system admin
            db.rollback()
            logger.exception("Job %s failed", name)
            message, outcome = str(error)[:1000], "failed"
    with Session(engine) as db:
        db.execute(update(JobRun).where(JobRun.id == run_id)
                   .values(status=outcome, message=message, finished_at=clock.now()))
        db.commit()
    return outcome


def alerts(db: Session, org: Organisation) -> int:
    """Alert staff about near-expiry, critical, expired and low stock (FR-85, FR-87)."""
    today = clock.today()
    sent = 0
    rows = db.execute(
        select(Batch, Product.name).join(Product, Product.id == Batch.product_id)
        .where(Batch.organisation_id == org.id, Batch.qty_remaining > 0,
               Batch.status.in_([BatchStatus.NEAR_EXPIRY, BatchStatus.CRITICAL, BatchStatus.EXPIRED]))
    ).all()
    for batch, name in rows:
        kind = batch.status.value
        days = (batch.expiry_date - today).days
        title = {
            "near_expiry": f"{name} expires in {days} days",
            "critical": f"Critical: {name} expires in {days} day(s)",
            "expired": f"Expired: {name}",
        }[kind]
        body = (f"Batch {batch.id}: {batch.qty_remaining} units, expiry"
                f" {batch.expiry_date:%d/%m/%Y}, value {batch.qty_remaining * batch.cost_price:,} RWF at cost.")
        sent += notify.send(
            db, org.id, roles=notify.STOCK_TEAM, branch_id=batch.branch_id, kind=kind,
            severity={"near_expiry": Severity.INFO, "critical": Severity.CRITICAL,
                      "expired": Severity.CRITICAL}[kind],
            title=title, body=body,
            link="/expiry/shelf-check" if kind != "near_expiry" else "/expiry",
            # Each stage is announced once; expired stock is repeated daily until cleared.
            dedupe_key=f"{kind}:batch:{batch.id}" + (f":{today}" if kind == "expired" else ""),
        )
    stock = (select(func.coalesce(func.sum(Batch.qty_remaining), 0))
             .where(Batch.product_id == Product.id).scalar_subquery())
    for product_id, name, quantity, minimum in db.execute(
        select(Product.id, Product.name, stock, Product.min_stock)
        .where(Product.organisation_id == org.id, Product.is_active, Product.min_stock > 0,
               stock < Product.min_stock)
    ):
        sent += notify.send(
            db, org.id, roles=notify.STOCK_TEAM, branch_id=None, kind="low_stock",
            severity=Severity.WARNING, title=f"Low stock: {name}",
            body=f"{quantity} left, below the minimum of {minimum}.",
            link=f"/products/{product_id}", dedupe_key=f"low_stock:{product_id}:{today}",
        )
    slow = db.scalar(select(func.count()).where(
        Recommendation.organisation_id == org.id, Recommendation.status == RecommendationStatus.PENDING,
        Recommendation.type == "reduce_order"))
    if slow:
        sent += notify.send(
            db, org.id, roles=notify.MANAGERS, branch_id=None, kind="slow_moving",
            severity=Severity.INFO, title=f"{slow} slow-moving product(s)",
            body="Their stock would take longer than the slow-moving limit to sell.",
            link="/forecasts?flag=slow_moving",
            dedupe_key=f"slow_moving:{today.isocalendar().week}:{today.year}",
        )
    return sent


def nightly_for(org_id: int, today=None) -> str:
    """Everything UC-04 lists, for one shop."""

    def work(db: Session) -> str:
        org = db.get_one(Organisation, org_id)
        changed = inventory.refresh_statuses(db, org, today)
        prices = apply_due_price_changes(db, org.id)
        db.execute(update(Promotion).where(
            Promotion.organisation_id == org.id, Promotion.status == PromotionStatus.ACTIVE,
            Promotion.ends_at <= clock.now()).values(status=PromotionStatus.ENDED))
        forecasts = forecasting.run_forecasts(db, org, today)
        made = strategies.generate(db, org, today)
        outcomes = strategies.record_outcomes(db, org, today)
        sent = alerts(db, org)
        return (f"{changed} batch statuses changed, {prices} prices applied, {forecasts} forecasts,"
                f" {made} recommendations, {outcomes} outcomes, {sent} alerts.")

    return record_run("nightly", org_id, work)


def nightly_all() -> None:
    with Session(engine) as db:
        ids = list(db.scalars(select(Organisation.id).where(Organisation.is_active)))
    for org_id in ids:
        nightly_for(org_id)


def daily_summary_for(org_id: int) -> str:
    """The manager's daily summary by SMS or email (FR-86)."""

    def work(db: Session) -> str:
        org = db.get_one(Organisation, org_id)
        today = clock.today()
        yesterday = today - timedelta(days=1)
        day = clock.local_date(Sale.sold_at)
        total, count = db.execute(
            select(func.coalesce(func.sum(Sale.total), 0), func.count())
            .where(Sale.organisation_id == org.id, Sale.status != SaleStatus.VOIDED, day == yesterday)
        ).one()
        statuses = dict(db.execute(
            select(Batch.status, func.count()).where(Batch.organisation_id == org.id, Batch.qty_remaining > 0)
            .group_by(Batch.status)).all())
        pending = db.scalar(select(func.count()).where(
            Recommendation.organisation_id == org.id, Recommendation.status == RecommendationStatus.PENDING))
        body = (
            f"Yesterday ({yesterday:%d/%m/%Y}): {count} sales, {int(total):,} RWF.\n"
            f"Expired: {statuses.get(BatchStatus.EXPIRED, 0)}, critical: {statuses.get(BatchStatus.CRITICAL, 0)},"
            f" near expiry: {statuses.get(BatchStatus.NEAR_EXPIRY, 0)} batches.\n"
            f"Recommendations waiting: {pending}."
        )
        sent = notify.send(
            db, org.id, roles=notify.MANAGERS, branch_id=None, kind="daily_summary",
            severity=Severity.INFO, title=f"{org.name}: daily summary {today:%d/%m/%Y}",
            body=body, link="/", dedupe_key=f"daily_summary:{today}",
        )
        return f"Summary sent to {sent} manager(s)."

    return record_run("daily_summary", org_id, work)


def summaries_due() -> None:
    """Send each shop's summary once its chosen time has passed today."""
    now = clock.local(clock.now())
    with Session(engine) as db:
        due = [
            org.id for org in db.scalars(select(Organisation).where(Organisation.is_active))
            if now.strftime("%H:%M") >= org.summary_time
            and db.scalar(select(func.count()).where(
                JobRun.name == "daily_summary", JobRun.organisation_id == org.id,
                clock.local_date(JobRun.created_at) == now.date())) == 0
        ]
    for org_id in due:
        daily_summary_for(org_id)


def deliver_messages() -> None:
    with Session(engine) as db:
        messaging.deliver_pending(db)


def apply_prices() -> None:
    with Session(engine) as db:
        apply_due_price_changes(db)
        db.commit()


def pg_tool(name: str) -> str:
    if settings.pg_bin_dir:
        return str(settings.pg_bin_dir / name)
    return name


def backup() -> str:
    """A full database backup with pg_dump; older than 30 days are deleted."""

    def work(db: Session) -> str:
        from sqlalchemy.engine import make_url

        folder = settings.backup_dir
        folder.mkdir(parents=True, exist_ok=True)
        url = make_url(settings.database_url)
        target = folder / f"backup-{clock.local(clock.now()):%Y%m%d-%H%M%S}.dump"
        subprocess.run(
            [pg_tool("pg_dump"), "-Fc", "-h", url.host or "localhost", "-p", str(url.port or 5432),
             "-U", url.username, "-f", str(target), url.database],
            env={**os.environ, "PGPASSWORD": url.password or ""},
            check=True, capture_output=True, timeout=1800,
        )
        cutoff = datetime.now().timestamp() - settings.backup_keep_days * 86400
        removed = 0
        for old in folder.glob("backup-*.dump"):
            if old.stat().st_mtime < cutoff:
                old.unlink()
                removed += 1
        return f"Saved {target.name} ({target.stat().st_size // 1024} KB); removed {removed} old backup(s)."

    return record_run("backup", None, work)


def start_scheduler():
    from apscheduler.schedulers.background import BackgroundScheduler

    scheduler = BackgroundScheduler(timezone="Africa/Kigali")
    scheduler.add_job(nightly_all, "cron", hour=6, minute=0, id="nightly", misfire_grace_time=3600)
    scheduler.add_job(summaries_due, "interval", minutes=5, id="summaries")
    scheduler.add_job(deliver_messages, "interval", minutes=1, id="outbox")
    scheduler.add_job(apply_prices, "interval", minutes=5, id="prices")
    scheduler.add_job(backup, "cron", hour=2, minute=0, id="backup", misfire_grace_time=3600)
    scheduler.start()
    return scheduler
