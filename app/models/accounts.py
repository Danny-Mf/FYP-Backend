from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CommonColumns, choice


class UserRole(StrEnum):
    ADMIN = "admin"  # the shop owner: everything in their own shop
    MANAGER = "manager"
    STOCK_KEEPER = "stock_keeper"
    CASHIER = "cashier"
    SYSTEM_ADMIN = "system_admin"  # runs the platform: shops, backups, settings


class Organisation(CommonColumns, Base):
    """A shop or supermarket business. Each one sees only its own data."""

    __tablename__ = "organisations"

    name: Mapped[str] = mapped_column(String(200))
    contact_email: Mapped[str] = mapped_column(String(254))
    phone: Mapped[str | None] = mapped_column(String(30))
    mall: Mapped[str | None] = mapped_column(String(200))
    floor_unit: Mapped[str | None] = mapped_column(String(50))
    tin: Mapped[str | None] = mapped_column(String(20))
    is_active: Mapped[bool] = mapped_column(server_default=text("true"))

    # Shop settings (FR-93). Days are counted before the expiry date.
    default_alert_days: Mapped[int] = mapped_column(server_default=text("30"))
    critical_days: Mapped[int] = mapped_column(server_default=text("7"))
    slow_moving_days: Mapped[int] = mapped_column(server_default=text("90"))
    max_discount_pct: Mapped[int] = mapped_column(server_default=text("50"))
    opening_hours: Mapped[str | None] = mapped_column(String(100))
    receipt_text: Mapped[str | None] = mapped_column(String(500))
    language: Mapped[str] = mapped_column(String(2), server_default=text("'en'"))
    summary_time: Mapped[str] = mapped_column(String(5), server_default=text("'07:00'"))

    __table_args__ = (
        CheckConstraint(
            "default_alert_days BETWEEN 1 AND 365"
            " AND critical_days BETWEEN 0 AND default_alert_days"
            " AND slow_moving_days BETWEEN 1 AND 3650"
            " AND max_discount_pct BETWEEN 0 AND 100",
            name="settings_in_range",
        ),
        CheckConstraint("language IN ('en', 'rw')", name="language"),
    )


class Branch(CommonColumns, Base):
    """One shop belonging to an organisation."""

    __tablename__ = "branches"
    __table_args__ = (
        # Lets users refer to a branch together with its organisation.
        UniqueConstraint("organisation_id", "id"),
    )

    organisation_id: Mapped[int] = mapped_column(ForeignKey("organisations.id"))
    name: Mapped[str] = mapped_column(String(200))
    location: Mapped[str | None] = mapped_column(String(300))
    is_active: Mapped[bool] = mapped_column(server_default=text("true"))


class User(CommonColumns, Base):
    """A person who can log in. Accounts are deactivated, not deleted."""

    __tablename__ = "users"
    __table_args__ = (
        # The branch must belong to the same organisation as the user.
        ForeignKeyConstraint(
            ["organisation_id", "branch_id"],
            ["branches.organisation_id", "branches.id"],
        ),
        # System admins belong to no shop. Owners cover every branch. A manager
        # may cover one branch or all. Stock keepers and cashiers have one.
        CheckConstraint(
            "(role = 'system_admin' AND organisation_id IS NULL AND branch_id IS NULL)"
            " OR (role <> 'system_admin' AND organisation_id IS NOT NULL AND ("
            "(role = 'admin' AND branch_id IS NULL)"
            " OR role = 'manager'"
            " OR (role IN ('stock_keeper', 'cashier') AND branch_id IS NOT NULL)))",
            name="branch_matches_role",
        ),
        CheckConstraint("language IN ('en', 'rw')", name="language"),
        # Ana@shop.rw and ana@shop.rw count as the same email.
        Index("uq_users_email_lower", text("lower(email)"), unique=True),
        Index("uq_users_username_lower", text("lower(username)"), unique=True),
        Index(None, "phone", unique=True),
        Index(None, "organisation_id", "branch_id"),
    )

    organisation_id: Mapped[int | None] = mapped_column(ForeignKey("organisations.id"))
    branch_id: Mapped[int | None] = mapped_column(BigInteger)
    full_name: Mapped[str] = mapped_column(String(200))
    email: Mapped[str] = mapped_column(String(254))
    username: Mapped[str | None] = mapped_column(String(50))
    phone: Mapped[str | None] = mapped_column(String(30))  # stored as digits only
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[UserRole] = mapped_column(choice(UserRole, "role", length=20))
    language: Mapped[str] = mapped_column(String(2), server_default=text("'en'"))
    # True while the user still has a temporary password set by a manager.
    must_change_password: Mapped[bool] = mapped_column(server_default=text("false"))
    is_active: Mapped[bool] = mapped_column(server_default=text("true"))
    # Three wrong passwords in a row lock the account for 15 minutes (FR-05).
    failed_logins: Mapped[int] = mapped_column(server_default=text("0"))
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class UserSession(CommonColumns, Base):
    """One login. Deleting the row logs that person out."""

    __tablename__ = "sessions"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Used for the 30 minutes of inactivity rule (NFR-06).
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class PasswordResetCode(CommonColumns, Base):
    """A one-time code for a forgotten password (FR-06)."""

    __tablename__ = "password_reset_codes"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    code_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
