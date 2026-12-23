"""Staff accounts (FR-04). Owners and managers manage them.

Managers cannot create or change owners, and a manager with one branch manages
only that branch's staff.
"""

from typing import Annotated

from fastapi import APIRouter, HTTPException, status
from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    ValidationInfo,
    field_validator,
)
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app import audit, auth
from app.auth import flush_user
from app.branches import ActiveRequest, find_branch, lock_organisation
from app.fields import NewPassword, Phone, RowId, Username, text_field
from app.models import User, UserRole, UserSession
from app.scope import Ctx, Managers
from app.security import hash_password

router = APIRouter(prefix="/staff", tags=["staff"])

SHOP_ROLES = (UserRole.ADMIN, UserRole.MANAGER, UserRole.STOCK_KEEPER, UserRole.CASHIER)
AUDITED = ["full_name", "email", "username", "phone", "role", "branch_id", "is_active"]


class StaffRequest(BaseModel):
    full_name: Annotated[str, text_field(200)]
    email: EmailStr
    username: Username | None = None
    phone: Phone | None = None
    role: UserRole
    branch_id: RowId | None = Field(default=None, validate_default=True)

    @field_validator("role")
    @classmethod
    def shop_role(cls, role: UserRole) -> UserRole:
        if role not in SHOP_ROLES:
            raise ValueError("Choose a shop role.")
        return role

    @field_validator("branch_id")
    @classmethod
    def branch_matches_role(cls, branch_id: int | None, info: ValidationInfo):
        role = info.data.get("role")
        if role is UserRole.ADMIN and branch_id is not None:
            raise ValueError("Owners cover every branch.")
        if role in (UserRole.STOCK_KEEPER, UserRole.CASHIER) and branch_id is None:
            raise ValueError("This role needs a branch.")
        return branch_id


class NewStaffRequest(StaffRequest):
    password: NewPassword


class TemporaryPasswordRequest(BaseModel):
    password: NewPassword


class StaffResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    full_name: str
    email: str
    username: str | None
    phone: str | None
    role: UserRole
    branch_id: int | None
    is_active: bool
    must_change_password: bool


def check_may_manage(ctx: Ctx, role: UserRole, branch_id: int | None) -> None:
    """Managers manage cashiers, stock keepers and managers, within their branches."""
    if ctx.role is UserRole.MANAGER:
        if role is UserRole.ADMIN:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN, "Only an owner can manage owner accounts."
            )
        if not ctx.covers_all_branches and branch_id != ctx.user.branch_id:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN, "You can only manage staff in your branch."
            )


def find_user(ctx: Ctx, user_id: int) -> User:
    user = ctx.db.scalar(
        select(User)
        .where(User.id == user_id, User.organisation_id == ctx.org_id)
        # The manager's own row was read before the lock, so read it again.
        .execution_options(populate_existing=True)
    )
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Staff member not found.")
    return user


def check_branch(
    ctx: Ctx, branch_id: int | None, user_is_active: bool
) -> None:
    """The branch must be this shop's, and open if the user is active."""
    if branch_id is None:
        return
    branch = find_branch(ctx.db, ctx.org_id, branch_id)
    if user_is_active and not branch.is_active:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "This branch is not active. Choose another one."
        )


def check_owner_remains(db: Session, organisation_id: int) -> None:
    """Call after a change and before saving it."""
    db.flush()
    active_owners = db.scalar(
        select(func.count()).where(
            User.organisation_id == organisation_id,
            User.role == UserRole.ADMIN,
            User.is_active,
        )
    )
    if active_owners == 0:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Your shop needs at least one active owner."
        )


def log_out_everywhere(db: Session, user: User) -> None:
    db.execute(delete(UserSession).where(UserSession.user_id == user.id))


@router.get("")
def list_staff(ctx: Managers) -> list[StaffResponse]:
    query = select(User).where(User.organisation_id == ctx.org_id)
    if not ctx.covers_all_branches:
        query = query.where(User.branch_id == ctx.user.branch_id)
    return ctx.db.scalars(query.order_by(func.lower(User.full_name), User.id)).all()


@router.post("", status_code=status.HTTP_201_CREATED)
def add_staff(data: NewStaffRequest, ctx: Managers) -> StaffResponse:
    lock_organisation(ctx.db, ctx.org_id)
    check_may_manage(ctx, data.role, data.branch_id)
    check_branch(ctx, data.branch_id, user_is_active=True)
    user = User(
        organisation_id=ctx.org_id,
        password_hash=hash_password(data.password),
        must_change_password=True,
        **data.model_dump(exclude={"password"}),
    )
    ctx.db.add(user)
    flush_user(ctx.db)
    audit.record(ctx.db, ctx.user, "staff_added", "user", user.id,
                 new=audit.snapshot(user, AUDITED))
    ctx.db.commit()
    return user


@router.put("/{user_id}")
def edit_staff(user_id: RowId, data: StaffRequest, ctx: Managers) -> StaffResponse:
    lock_organisation(ctx.db, ctx.org_id)
    user = find_user(ctx, user_id)
    check_may_manage(ctx, user.role, user.branch_id)
    check_may_manage(ctx, data.role, data.branch_id)
    check_branch(ctx, data.branch_id, user.is_active)
    before = audit.snapshot(user, AUDITED)
    for name, value in data.model_dump().items():
        setattr(user, name, value)
    flush_user(ctx.db)
    check_owner_remains(ctx.db, ctx.org_id)
    old, new = audit.changes(before, audit.snapshot(user, AUDITED))
    audit.record(ctx.db, ctx.user, "staff_edited", "user", user.id, old, new)
    ctx.db.commit()
    return user


@router.put("/{user_id}/active")
def set_staff_active(user_id: RowId, data: ActiveRequest, ctx: Managers) -> StaffResponse:
    lock_organisation(ctx.db, ctx.org_id)
    user = find_user(ctx, user_id)
    check_may_manage(ctx, user.role, user.branch_id)
    check_branch(ctx, user.branch_id, data.is_active)
    user.is_active = data.is_active
    if not data.is_active:
        log_out_everywhere(ctx.db, user)
    check_owner_remains(ctx.db, ctx.org_id)
    audit.record(
        ctx.db, ctx.user,
        "staff_reactivated" if data.is_active else "staff_deactivated", "user", user.id,
    )
    ctx.db.commit()
    return user


@router.put("/{user_id}/password", status_code=status.HTTP_204_NO_CONTENT)
def set_temporary_password(
    user_id: RowId, data: TemporaryPasswordRequest, ctx: Managers
) -> None:
    """Give a staff member a temporary password that they must change."""
    user = find_user(ctx, user_id)
    check_may_manage(ctx, user.role, user.branch_id)
    if user.id == ctx.user.id:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Use the change password page for your own."
        )
    user.password_hash = hash_password(data.password)
    user.must_change_password = True
    user.failed_logins = 0
    user.locked_until = None
    log_out_everywhere(ctx.db, user)
    audit.record(ctx.db, ctx.user, "temporary_password_set", "user", user.id)
    ctx.db.commit()
    for login in (user.email, user.username, user.phone):
        if login:
            auth.login_limiter.reset(login.lower())
