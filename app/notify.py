"""Alerts to the right people, by the channels they chose (FR-85 to FR-88)."""

from collections.abc import Iterable

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app import messaging
from app.models import (
    Channel,
    Notification,
    NotificationPreference,
    Severity,
    User,
    UserRole,
)

# Kinds of alert, with their label and who gets them by default.
KINDS = {
    "near_expiry": "Near-expiry stock",
    "critical": "Critical stock (7 days or fewer)",
    "expired": "Expired stock",
    "low_stock": "Low stock",
    "slow_moving": "Slow-moving stock",
    "approval": "Waiting for your approval",
    "sale_blocked": "Sale blocked: only expired stock",
    "task": "New tasks",
    "daily_summary": "Daily summary",
}
# FR-87: critical and expired alerts also go by SMS to managers and stock keepers.
SMS_BY_DEFAULT = {"critical", "expired", "daily_summary"}
EMAIL_BY_DEFAULT = {"daily_summary"}

MANAGERS = (UserRole.ADMIN, UserRole.MANAGER)
STOCK_TEAM = (UserRole.ADMIN, UserRole.MANAGER, UserRole.STOCK_KEEPER)


def recipients(
    db: Session, organisation_id: int, roles: Iterable[UserRole], branch_id: int | None
) -> list[User]:
    query = select(User).where(
        User.organisation_id == organisation_id,
        User.is_active,
        User.role.in_(list(roles)),
    )
    if branch_id is not None:
        query = query.where(or_(User.branch_id.is_(None), User.branch_id == branch_id))
    return list(db.scalars(query))


def preferences(db: Session, user_ids: list[int], kind: str) -> dict[int, tuple]:
    saved = {
        p.user_id: (p.in_app, p.email, p.sms)
        for p in db.scalars(
            select(NotificationPreference).where(
                NotificationPreference.user_id.in_(user_ids),
                NotificationPreference.kind == kind,
            )
        )
    }
    default = (True, kind in EMAIL_BY_DEFAULT, kind in SMS_BY_DEFAULT)
    return {user_id: saved.get(user_id, default) for user_id in user_ids}


def send(
    db: Session,
    organisation_id: int,
    *,
    roles: Iterable[UserRole],
    branch_id: int | None,
    kind: str,
    severity: Severity,
    title: str,
    body: str,
    link: str | None = None,
    dedupe_key: str,
    users: list[User] | None = None,
) -> int:
    """Notify everyone with these roles who covers the branch. Returns new alerts.

    The same dedupe key is never sent to the same person twice, so jobs can run
    again safely. Put the date in the key for alerts that should repeat daily.
    """
    people = users if users is not None else recipients(db, organisation_id, roles, branch_id)
    if not people:
        return 0
    chosen = preferences(db, [u.id for u in people], kind)
    sent = 0
    for user in people:
        in_app, by_email, by_sms = chosen[user.id]
        result = db.execute(
            insert(Notification)
            .values(
                organisation_id=organisation_id,
                user_id=user.id,
                kind=kind,
                severity=severity,
                title=title[:200],
                body=body,
                link=link,
                dedupe_key=dedupe_key[:120],
                # Alerts the person turned off in the app are stored as read.
                read_at=None if in_app else func.now(),
            )
            .on_conflict_do_nothing(index_elements=["user_id", "dedupe_key"])
        )
        if result.rowcount == 0:
            continue
        sent += 1
        text = f"{title}\n{body}"
        if by_email:
            messaging.queue(db, Channel.EMAIL, user.email, title, text, organisation_id)
        if by_sms and user.phone:
            messaging.queue(db, Channel.SMS, user.phone, title, text[:300], organisation_id)
    return sent
