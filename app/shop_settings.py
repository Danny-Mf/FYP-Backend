"""Shop settings (FR-93) and special days for forecasts (FR-68)."""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, ConfigDict, EmailStr, Field, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app import audit
from app.fields import RowId, text_field
from app.models import SpecialDay
from app.scope import AnyStaff, Managers

router = APIRouter(tags=["settings"])

SETTING_FIELDS = [
    "name", "contact_email", "phone", "mall", "floor_unit", "tin",
    "default_alert_days", "critical_days", "slow_moving_days", "max_discount_pct",
    "opening_hours", "receipt_text", "language", "summary_time",
]


class SettingsRequest(BaseModel):
    name: Annotated[str, text_field(200)]
    contact_email: EmailStr
    phone: Annotated[str, text_field(30)] | None = None
    mall: Annotated[str, text_field(200)] | None = None
    floor_unit: Annotated[str, text_field(50)] | None = None
    tin: Annotated[str, text_field(20)] | None = None
    default_alert_days: int = Field(ge=1, le=365)
    critical_days: int = Field(ge=0, le=365)
    slow_moving_days: int = Field(ge=1, le=3650)
    max_discount_pct: int = Field(ge=0, le=100)
    opening_hours: Annotated[str, text_field(100)] | None = None
    receipt_text: Annotated[str, text_field(500)] | None = None
    language: str = Field(pattern="^(en|rw)$")
    summary_time: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")

    @model_validator(mode="after")
    def critical_within_alert(self):
        if self.critical_days > self.default_alert_days:
            raise ValueError("The critical threshold must be within the alert window.")
        return self


class SettingsResponse(SettingsRequest):
    model_config = ConfigDict(from_attributes=True)
    id: int


class SpecialDayRequest(BaseModel):
    day: date
    name: Annotated[str, text_field(100)]


class SpecialDayResponse(SpecialDayRequest):
    model_config = ConfigDict(from_attributes=True)
    id: int


@router.get("/settings")
def get_settings(ctx: AnyStaff) -> SettingsResponse:
    return SettingsResponse.model_validate(ctx.org)


@router.put("/settings")
def update_settings(data: SettingsRequest, ctx: Managers) -> SettingsResponse:
    """Owners and managers who cover every branch change shop settings."""
    if not ctx.covers_all_branches:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Only managers who cover every branch can change shop settings.",
        )
    before = audit.snapshot(ctx.org, SETTING_FIELDS)
    for name, value in data.model_dump().items():
        setattr(ctx.org, name, value)
    old, new = audit.changes(before, audit.snapshot(ctx.org, SETTING_FIELDS))
    audit.record(ctx.db, ctx.user, "settings_changed", "organisation", ctx.org_id, old, new)
    ctx.db.commit()
    return SettingsResponse.model_validate(ctx.org)


@router.get("/special-days")
def list_special_days(ctx: AnyStaff) -> list[SpecialDayResponse]:
    return ctx.db.scalars(
        select(SpecialDay)
        .where(SpecialDay.organisation_id == ctx.org_id)
        .order_by(SpecialDay.day)
    ).all()


@router.post("/special-days", status_code=status.HTTP_201_CREATED)
def add_special_day(data: SpecialDayRequest, ctx: Managers) -> SpecialDayResponse:
    day = SpecialDay(organisation_id=ctx.org_id, **data.model_dump())
    ctx.db.add(day)
    try:
        ctx.db.flush()
    except IntegrityError as error:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "This date is already a special day."
        ) from error
    audit.record(ctx.db, ctx.user, "special_day_added", "special_day", day.id,
                 new=data.model_dump())
    ctx.db.commit()
    return day


@router.delete("/special-days/{day_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_special_day(day_id: RowId, ctx: Managers) -> None:
    day = ctx.db.scalar(
        select(SpecialDay).where(
            SpecialDay.id == day_id, SpecialDay.organisation_id == ctx.org_id
        )
    )
    if day is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Special day not found.")
    audit.record(ctx.db, ctx.user, "special_day_deleted", "special_day", day.id,
                 old={"day": day.day, "name": day.name})
    ctx.db.delete(day)
    ctx.db.commit()
