"""In-app notifications and each person's alert choices (FR-85, FR-88)."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from app import clock
from app.auth import CurrentUser, DatabaseSession
from app.fields import RowId
from app.models import Notification, NotificationPreference, Severity
from app.notify import EMAIL_BY_DEFAULT, KINDS, SMS_BY_DEFAULT

router = APIRouter(prefix="/notifications", tags=["notifications"])


class NotificationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    kind: str
    severity: Severity
    title: str
    body: str
    link: str | None
    read_at: datetime | None
    created_at: datetime


class NotificationPage(BaseModel):
    items: list[NotificationOut]
    unread: int


class Preference(BaseModel):
    kind: str
    label: str = ""
    in_app: bool
    email: bool
    sms: bool


class PreferencesRequest(BaseModel):
    preferences: list[Preference] = Field(max_length=50)


@router.get("")
def list_notifications(
    user: CurrentUser, db: DatabaseSession, unread_only: bool = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> NotificationPage:
    query = select(Notification).where(Notification.user_id == user.id)
    if unread_only:
        query = query.where(Notification.read_at.is_(None))
    items = db.scalars(query.order_by(Notification.id.desc()).limit(limit)).all()
    unread = db.scalar(
        select(func.count()).where(Notification.user_id == user.id, Notification.read_at.is_(None))
    )
    return NotificationPage(items=items, unread=unread)


@router.post("/{notification_id}/read", status_code=status.HTTP_204_NO_CONTENT)
def mark_read(notification_id: RowId, user: CurrentUser, db: DatabaseSession) -> None:
    db.execute(
        update(Notification)
        .where(Notification.id == notification_id, Notification.user_id == user.id,
               Notification.read_at.is_(None))
        .values(read_at=clock.now())
    )
    db.commit()


@router.post("/read-all", status_code=status.HTTP_204_NO_CONTENT)
def mark_all_read(user: CurrentUser, db: DatabaseSession) -> None:
    db.execute(
        update(Notification)
        .where(Notification.user_id == user.id, Notification.read_at.is_(None))
        .values(read_at=clock.now())
    )
    db.commit()


@router.get("/preferences")
def get_preferences(user: CurrentUser, db: DatabaseSession) -> list[Preference]:
    saved = {
        p.kind: p
        for p in db.scalars(
            select(NotificationPreference).where(NotificationPreference.user_id == user.id)
        )
    }
    return [
        Preference(
            kind=kind, label=label,
            in_app=saved[kind].in_app if kind in saved else True,
            email=saved[kind].email if kind in saved else kind in EMAIL_BY_DEFAULT,
            sms=saved[kind].sms if kind in saved else kind in SMS_BY_DEFAULT,
        )
        for kind, label in KINDS.items()
    ]


@router.put("/preferences")
def save_preferences(
    data: PreferencesRequest, user: CurrentUser, db: DatabaseSession
) -> list[Preference]:
    for preference in data.preferences:
        if preference.kind not in KINDS:
            continue
        db.execute(
            insert(NotificationPreference)
            .values(user_id=user.id, kind=preference.kind, in_app=preference.in_app,
                    email=preference.email, sms=preference.sms)
            .on_conflict_do_update(
                index_elements=["user_id", "kind"],
                set_={"in_app": preference.in_app, "email": preference.email,
                      "sms": preference.sms},
            )
        )
    db.commit()
    return get_preferences(user, db)
