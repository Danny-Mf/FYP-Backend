"""The audit log (FR-94): who did what, when, with old and new values."""

from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any

from sqlalchemy.orm import Session

from app.models import AuditLog, User


def _plain(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def snapshot(row: Any, fields: list[str]) -> dict[str, Any]:
    return {field: _plain(getattr(row, field)) for field in fields}


def changes(before: dict[str, Any], after: dict[str, Any]) -> tuple[dict, dict]:
    """Keep only the fields that changed."""
    keys = [key for key in after if before.get(key) != after.get(key)]
    return {k: before.get(k) for k in keys}, {k: after.get(k) for k in keys}


def record(
    db: Session,
    user: User | None,
    action: str,
    entity_type: str,
    entity_id: Any = None,
    old: dict[str, Any] | None = None,
    new: dict[str, Any] | None = None,
    organisation_id: int | None = None,
) -> None:
    """Add an audit entry. It is saved with the rest of the request's changes."""
    db.add(
        AuditLog(
            organisation_id=organisation_id
            if organisation_id is not None
            else (user.organisation_id if user else None),
            user_id=user.id if user else None,
            action=action,
            entity_type=entity_type,
            entity_id=None if entity_id is None else str(entity_id),
            old_values=_plain(old) if old else None,
            new_values=_plain(new) if new else None,
        )
    )
