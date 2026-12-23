"""The system administrator's console (FR-03, FR-96) and the audit log (FR-94)."""

import json
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, status
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, EmailStr
from sqlalchemy import func, select, text

from app import audit, clock, jobs
from app.auth import DatabaseSession, SignupRequest, SystemAdmin, create_shop
from app.config import settings
from app.fields import NewPassword, RowId, text_field
from app.models import (
    AuditLog,
    Base,
    Branch,
    JobRun,
    Organisation,
    OutboxMessage,
    OutboxStatus,
    Sale,
    User,
    UserRole,
    UserSession,
)
from app.scope import Managers

router = APIRouter(tags=["platform"])


class ShopRow(BaseModel):
    id: int
    name: str
    mall: str | None
    floor_unit: str | None
    tin: str | None
    phone: str | None
    contact_email: str
    is_active: bool
    branches: int
    users: int
    sales: int
    created_at: datetime


class ShopRequest(SignupRequest):
    password: NewPassword  # a temporary password the owner must change


class ShopUpdate(BaseModel):
    name: Annotated[str, text_field(200)]
    contact_email: EmailStr
    phone: Annotated[str, text_field(30)] | None = None
    mall: Annotated[str, text_field(200)] | None = None
    floor_unit: Annotated[str, text_field(50)] | None = None
    tin: Annotated[str, text_field(20)] | None = None


class OutboxRow(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    organisation_id: int | None
    channel: str
    recipient: str
    subject: str
    body: str
    status: OutboxStatus
    error: str | None
    created_at: datetime
    sent_at: datetime | None


class JobRow(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    organisation_id: int | None
    status: str
    message: str | None
    created_at: datetime
    finished_at: datetime | None


class BackupFile(BaseModel):
    name: str
    size_kb: int
    created_at: datetime


class SystemStatus(BaseModel):
    email_configured: bool
    sms_configured: bool
    scheduler_enabled: bool
    backup_folder: str
    shops: int
    users: int
    database_size_mb: float


class AuditRow(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    created_at: datetime
    organisation_id: int | None
    user_name: str | None = None
    action: str
    entity_type: str
    entity_id: str | None
    old_values: dict | None
    new_values: dict | None


class AuditPage(BaseModel):
    items: list[AuditRow]
    total: int


# ---------------------------------------------------------------- shops


@router.get("/platform/status")
def system_status(admin: SystemAdmin, db: DatabaseSession) -> SystemStatus:
    return SystemStatus(
        email_configured=bool(settings.smtp_host),
        sms_configured=bool(settings.sms_api_url),
        scheduler_enabled=settings.scheduler_enabled,
        backup_folder=str(settings.backup_dir),
        shops=db.scalar(select(func.count()).select_from(Organisation)),
        users=db.scalar(select(func.count()).select_from(User)),
        database_size_mb=round(db.scalar(text("SELECT pg_database_size(current_database())")) / 1048576, 1),
    )


@router.get("/platform/shops")
def list_shops(admin: SystemAdmin, db: DatabaseSession) -> list[ShopRow]:
    def counts(column):
        return dict(db.execute(select(column, func.count()).group_by(column)).all())

    branches, users, sales = counts(Branch.organisation_id), counts(User.organisation_id), counts(Sale.organisation_id)
    return [
        ShopRow(id=o.id, name=o.name, mall=o.mall, floor_unit=o.floor_unit, tin=o.tin, phone=o.phone,
                contact_email=o.contact_email, is_active=o.is_active, branches=branches.get(o.id, 0),
                users=users.get(o.id, 0), sales=sales.get(o.id, 0), created_at=o.created_at)
        for o in db.scalars(select(Organisation).order_by(Organisation.name))
    ]


@router.post("/platform/shops", status_code=status.HTTP_201_CREATED)
def register_shop(data: ShopRequest, admin: SystemAdmin, db: DatabaseSession) -> ShopRow:
    """Register a shop and its owner, who must change the temporary password (FR-03)."""
    owner = create_shop(db, data, data.password)
    owner.must_change_password = True
    audit.record(db, admin, "shop_registered", "organisation", owner.organisation_id,
                 new=data.model_dump(exclude={"password"}), organisation_id=owner.organisation_id)
    db.commit()
    return next(s for s in list_shops(admin, db) if s.id == owner.organisation_id)


def find_shop(db, shop_id: int) -> Organisation:
    shop = db.get(Organisation, shop_id)
    if shop is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Shop not found.")
    return shop


@router.put("/platform/shops/{shop_id}")
def edit_shop(shop_id: RowId, data: ShopUpdate, admin: SystemAdmin, db: DatabaseSession) -> ShopRow:
    shop = find_shop(db, shop_id)
    for name, value in data.model_dump().items():
        setattr(shop, name, value)
    audit.record(db, admin, "shop_edited", "organisation", shop.id, new=data.model_dump(),
                 organisation_id=shop.id)
    db.commit()
    return next(s for s in list_shops(admin, db) if s.id == shop.id)


@router.put("/platform/shops/{shop_id}/active")
def set_shop_active(shop_id: RowId, is_active: bool, admin: SystemAdmin, db: DatabaseSession) -> ShopRow:
    """Suspend a shop: its staff are logged out and cannot log in."""
    shop = find_shop(db, shop_id)
    shop.is_active = is_active
    if not is_active:
        db.execute(UserSession.__table__.delete().where(
            UserSession.user_id.in_(select(User.id).where(User.organisation_id == shop.id))))
    audit.record(db, admin, "shop_activated" if is_active else "shop_suspended", "organisation",
                 shop.id, organisation_id=shop.id)
    db.commit()
    return next(s for s in list_shops(admin, db) if s.id == shop.id)


def plain(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if hasattr(value, "value"):
        return value.value
    return value


@router.get("/platform/shops/{shop_id}/export")
def export_shop(shop_id: RowId, admin: SystemAdmin, db: DatabaseSession) -> StreamingResponse:
    """Every row that belongs to one shop, as JSON, for its own records."""
    shop = find_shop(db, shop_id)
    data: dict[str, list] = {}
    for table in Base.metadata.sorted_tables:
        if "organisation_id" in table.c:
            rows = db.execute(select(table).where(table.c.organisation_id == shop.id)).mappings()
        elif table.name == "organisations":
            rows = db.execute(select(table).where(table.c.id == shop.id)).mappings()
        else:
            continue
        data[table.name] = [
            {k: plain(v) for k, v in row.items() if k != "password_hash"} for row in rows
        ]
    audit.record(db, admin, "shop_exported", "organisation", shop.id, organisation_id=shop.id)
    db.commit()
    content = json.dumps({"shop": shop.name, "exported_at": clock.now().isoformat(), "tables": data},
                         indent=1, default=str).encode()
    return StreamingResponse(iter([content]), media_type="application/json", headers={
        "Content-Disposition": f'attachment; filename="shop-{shop.id}-{clock.today():%Y%m%d}.json"'})


# ---------------------------------------------------------------- outbox and jobs


@router.get("/platform/outbox")
def outbox(admin: SystemAdmin, db: DatabaseSession, status_filter: Annotated[OutboxStatus | None, Query(alias="status")] = None,
           limit: Annotated[int, Query(ge=1, le=500)] = 100) -> list[OutboxRow]:
    query = select(OutboxMessage)
    if status_filter:
        query = query.where(OutboxMessage.status == status_filter)
    return db.scalars(query.order_by(OutboxMessage.id.desc()).limit(limit)).all()


@router.post("/platform/outbox/{message_id}/retry")
def retry_message(message_id: RowId, admin: SystemAdmin, db: DatabaseSession) -> OutboxRow:
    message = db.get(OutboxMessage, message_id)
    if message is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Message not found.")
    message.status = OutboxStatus.PENDING
    message.error = None
    db.commit()
    return message


@router.get("/platform/jobs")
def job_runs(admin: SystemAdmin, db: DatabaseSession) -> list[JobRow]:
    return db.scalars(select(JobRun).order_by(JobRun.id.desc()).limit(200)).all()


@router.post("/platform/jobs/{name}", status_code=status.HTTP_202_ACCEPTED)
def run_job(name: str, admin: SystemAdmin, background: BackgroundTasks) -> dict:
    work = {"nightly": jobs.nightly_all, "daily_summary": jobs.summaries_due,
            "backup": jobs.backup, "outbox": jobs.deliver_messages}.get(name)
    if work is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown job.")
    background.add_task(work)
    return {"message": f"The {name} job has started. Check the job list for the result."}


@router.post("/jobs/nightly", status_code=status.HTTP_200_OK)
def run_my_nightly(ctx: Managers) -> dict:
    """Run the 06:00 checks for your own shop now: statuses, forecasts and strategies."""
    outcome = jobs.nightly_for(ctx.org_id)
    if outcome != "success":
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "The checks failed. See the job list.")
    return {"message": "Expiry statuses, forecasts and recommendations are up to date."}


# ---------------------------------------------------------------- backups


@router.get("/platform/backups")
def list_backups(admin: SystemAdmin) -> list[BackupFile]:
    folder = settings.backup_dir
    if not folder.exists():
        return []
    return [
        BackupFile(name=f.name, size_kb=f.stat().st_size // 1024,
                   created_at=datetime.fromtimestamp(f.stat().st_mtime, clock.KIGALI))
        for f in sorted(folder.glob("backup-*.dump"), reverse=True)
    ]


@router.post("/platform/backups", status_code=status.HTTP_202_ACCEPTED)
def make_backup(admin: SystemAdmin, background: BackgroundTasks) -> dict:
    background.add_task(jobs.backup)
    return {"message": "The backup has started. It appears in the list when finished."}


@router.get("/platform/backups/{name}")
def download_backup(name: str, admin: SystemAdmin) -> FileResponse:
    path = settings.backup_dir / Path(name).name
    if not (path.name.startswith("backup-") and path.suffix == ".dump" and path.exists()):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Backup not found.")
    return FileResponse(path, filename=path.name, media_type="application/octet-stream")


# ---------------------------------------------------------------- audit log


def audit_page(db, organisation_id, user_id, action, entity_type, date_from, date_to, page) -> AuditPage:
    query = select(AuditLog)
    if organisation_id is not None:
        query = query.where(AuditLog.organisation_id == organisation_id)
    if user_id:
        query = query.where(AuditLog.user_id == user_id)
    if action:
        query = query.where(AuditLog.action.ilike(f"%{action}%"))
    if entity_type:
        query = query.where(AuditLog.entity_type == entity_type)
    day = clock.local_date(AuditLog.created_at)
    if date_from:
        query = query.where(day >= date_from)
    if date_to:
        query = query.where(day <= date_to)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(query.order_by(AuditLog.id.desc()).offset((page - 1) * 100).limit(100)).all()
    names = dict(db.execute(select(User.id, User.full_name).where(User.id.in_({r.user_id for r in rows if r.user_id}))).all())
    return AuditPage(total=total, items=[
        AuditRow.model_validate(r).model_copy(update={"user_name": names.get(r.user_id)}) for r in rows])


@router.get("/audit")
def shop_audit(ctx: Managers, user_id: Annotated[int | None, Query(ge=1)] = None,
               action: Annotated[str | None, Query(max_length=60)] = None,
               entity_type: Annotated[str | None, Query(max_length=40)] = None,
               date_from: date | None = None, date_to: date | None = None,
               page: Annotated[int, Query(ge=1, le=100_000)] = 1) -> AuditPage:
    """The shop's audit log. It can be read but never changed (FR-94, FR-95)."""
    return audit_page(ctx.db, ctx.org_id, user_id, action, entity_type, date_from, date_to, page)


@router.get("/platform/audit")
def platform_audit(admin: SystemAdmin, db: DatabaseSession,
                   organisation_id: Annotated[int | None, Query(ge=1)] = None,
                   action: Annotated[str | None, Query(max_length=60)] = None,
                   date_from: date | None = None, date_to: date | None = None,
                   page: Annotated[int, Query(ge=1, le=100_000)] = 1) -> AuditPage:
    return audit_page(db, organisation_id, None, action, None, date_from, date_to, page)
