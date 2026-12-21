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

from app import auth
from app.auth import Admin, DatabaseSession, flush_user
from app.branches import ActiveRequest, find_branch, lock_organisation
from app.fields import NewPassword, RowId, text_field
from app.models import User, UserRole, UserSession
from app.security import hash_password

router = APIRouter(prefix="/staff", tags=["staff"])


class StaffRequest(BaseModel):
    full_name: Annotated[str, text_field(200)]
    email: EmailStr
    role: UserRole
    branch_id: RowId | None = Field(default=None, validate_default=True)

    @field_validator("branch_id")
    @classmethod
    def branch_matches_role(cls, branch_id: int | None, info: ValidationInfo):
        role = info.data.get("role")
        if role is UserRole.ADMIN and branch_id is not None:
            raise ValueError("Admins cover every branch.")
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
    role: UserRole
    branch_id: int | None
    is_active: bool
    must_change_password: bool


def find_user(db: Session, organisation_id: int, user_id: int) -> User:
    user = db.scalar(
        select(User)
        .where(User.id == user_id, User.organisation_id == organisation_id)
        # The admin's own row was read before the lock, so read it again.
        .execution_options(populate_existing=True)
    )
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Staff member not found.")
    return user


def check_branch(
    db: Session, organisation_id: int, branch_id: int | None, user_is_active: bool
) -> None:
    """The branch must be this organisation's, and open if the user is active."""
    if branch_id is None:
        return
    branch = find_branch(db, organisation_id, branch_id)
    if user_is_active and not branch.is_active:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "This branch is not active. Choose another one."
        )


def check_admin_remains(db: Session, organisation_id: int) -> None:
    """Call after a change and before saving it."""
    db.flush()
    active_admins = db.scalar(
        select(func.count()).where(
            User.organisation_id == organisation_id,
            User.role == UserRole.ADMIN,
            User.is_active,
        )
    )
    if active_admins == 0:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Your supermarket needs at least one active admin."
        )


def log_out_everywhere(db: Session, user: User) -> None:
    db.execute(delete(UserSession).where(UserSession.user_id == user.id))


@router.get("")
def list_staff(admin: Admin, db: DatabaseSession) -> list[StaffResponse]:
    return db.scalars(
        select(User)
        .where(User.organisation_id == admin.organisation_id)
        .order_by(func.lower(User.full_name), User.id)
    ).all()


@router.post("", status_code=status.HTTP_201_CREATED)
def add_staff(
    data: NewStaffRequest, admin: Admin, db: DatabaseSession
) -> StaffResponse:
    lock_organisation(db, admin.organisation_id)
    check_branch(db, admin.organisation_id, data.branch_id, user_is_active=True)
    user = User(
        organisation_id=admin.organisation_id,
        password_hash=hash_password(data.password),
        must_change_password=True,
        **data.model_dump(exclude={"password"}),
    )
    db.add(user)
    flush_user(db)
    db.commit()
    return user


@router.put("/{user_id}")
def edit_staff(
    user_id: RowId, data: StaffRequest, admin: Admin, db: DatabaseSession
) -> StaffResponse:
    lock_organisation(db, admin.organisation_id)
    user = find_user(db, admin.organisation_id, user_id)
    check_branch(db, admin.organisation_id, data.branch_id, user.is_active)
    for name, value in data.model_dump().items():
        setattr(user, name, value)
    flush_user(db)
    check_admin_remains(db, user.organisation_id)
    db.commit()
    return user


@router.put("/{user_id}/active")
def set_staff_active(
    user_id: RowId, data: ActiveRequest, admin: Admin, db: DatabaseSession
) -> StaffResponse:
    lock_organisation(db, admin.organisation_id)
    user = find_user(db, admin.organisation_id, user_id)
    check_branch(db, admin.organisation_id, user.branch_id, data.is_active)
    user.is_active = data.is_active
    if not data.is_active:
        log_out_everywhere(db, user)
    check_admin_remains(db, user.organisation_id)
    db.commit()
    return user


@router.put("/{user_id}/password", status_code=status.HTTP_204_NO_CONTENT)
def set_temporary_password(
    user_id: RowId, data: TemporaryPasswordRequest, admin: Admin, db: DatabaseSession
) -> None:
    """Give a staff member a temporary password that they must change."""
    user = find_user(db, admin.organisation_id, user_id)
    if user.id == admin.id:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Use the change password page for your own."
        )
    user.password_hash = hash_password(data.password)
    user.must_change_password = True
    log_out_everywhere(db, user)
    db.commit()
    auth.login_limiter.reset(user.email)
