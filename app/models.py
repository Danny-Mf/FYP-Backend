from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    MetaData,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    # Fixed name patterns, so migrations can refer to each rule by name.
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_N_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


class CommonColumns:
    """Columns that every table has."""

    id: Mapped[int] = mapped_column(
        BigInteger, Identity(always=True), primary_key=True, sort_order=-1
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), sort_order=1
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        sort_order=2,
    )


class UserRole(StrEnum):
    ADMIN = "admin"
    MANAGER = "manager"
    STOCK_KEEPER = "stock_keeper"
    CASHIER = "cashier"


class Organisation(CommonColumns, Base):
    """A supermarket business."""

    __tablename__ = "organisations"

    name: Mapped[str] = mapped_column(String(200))
    contact_email: Mapped[str] = mapped_column(String(254))
    phone: Mapped[str | None] = mapped_column(String(30))
    is_active: Mapped[bool] = mapped_column(server_default=text("true"))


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
        # Admins cover every branch. A manager may cover one branch or all.
        CheckConstraint(
            "(role = 'admin' AND branch_id IS NULL)"
            " OR role = 'manager'"
            " OR (role IN ('stock_keeper', 'cashier') AND branch_id IS NOT NULL)",
            name="branch_matches_role",
        ),
        # Ana@shop.rw and ana@shop.rw count as the same email.
        Index("uq_users_email_lower", text("lower(email)"), unique=True),
        Index(None, "organisation_id", "branch_id"),
    )

    organisation_id: Mapped[int] = mapped_column(ForeignKey("organisations.id"))
    branch_id: Mapped[int | None] = mapped_column(BigInteger)
    full_name: Mapped[str] = mapped_column(String(200))
    email: Mapped[str] = mapped_column(String(254))
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[UserRole] = mapped_column(
        Enum(
            UserRole,
            name="role",
            native_enum=False,
            create_constraint=True,
            length=20,
            values_callable=lambda roles: [role.value for role in roles],
        )
    )
    # True while the user still has a temporary password set by an admin.
    must_change_password: Mapped[bool] = mapped_column(server_default=text("false"))
    is_active: Mapped[bool] = mapped_column(server_default=text("true"))


class UserSession(CommonColumns, Base):
    """One login. Deleting the row logs that person out."""

    __tablename__ = "sessions"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
