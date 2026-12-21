from typing import Annotated

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth import Admin, DatabaseSession
from app.fields import RowId, text_field
from app.models import Branch, Organisation, User

router = APIRouter(prefix="/branches", tags=["branches"])


class BranchRequest(BaseModel):
    name: Annotated[str, text_field(200)]
    location: Annotated[str, text_field(300)] | None = None


class ActiveRequest(BaseModel):
    is_active: bool


class BranchResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    location: str | None
    is_active: bool


def lock_organisation(db: Session, organisation_id: int) -> None:
    """Make branch and staff changes in one organisation wait for each other.

    Without this, two changes at the same moment could together break a rule that
    each one respects, such as keeping one active admin.
    """
    db.execute(
        select(Organisation.id)
        .where(Organisation.id == organisation_id)
        .with_for_update(key_share=True)
    )


def find_branch(db: Session, organisation_id: int, branch_id: int) -> Branch:
    branch = db.scalar(
        select(Branch).where(
            Branch.id == branch_id, Branch.organisation_id == organisation_id
        )
    )
    if branch is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Branch not found.")
    return branch


def check_name_is_free(
    db: Session, organisation_id: int, name: str, ignore_id: int | None = None
) -> None:
    used_by = db.scalars(
        select(Branch.id).where(
            Branch.organisation_id == organisation_id,
            func.lower(Branch.name) == func.lower(name),
        )
    )
    if any(branch_id != ignore_id for branch_id in used_by):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "You already have a branch with this name."
        )


@router.get("")
def list_branches(admin: Admin, db: DatabaseSession) -> list[BranchResponse]:
    return db.scalars(
        select(Branch)
        .where(Branch.organisation_id == admin.organisation_id)
        .order_by(func.lower(Branch.name), Branch.id)
    ).all()


@router.post("", status_code=status.HTTP_201_CREATED)
def add_branch(
    data: BranchRequest, admin: Admin, db: DatabaseSession
) -> BranchResponse:
    lock_organisation(db, admin.organisation_id)
    check_name_is_free(db, admin.organisation_id, data.name)
    branch = Branch(organisation_id=admin.organisation_id, **data.model_dump())
    db.add(branch)
    db.commit()
    return branch


@router.put("/{branch_id}")
def edit_branch(
    branch_id: RowId, data: BranchRequest, admin: Admin, db: DatabaseSession
) -> BranchResponse:
    lock_organisation(db, admin.organisation_id)
    branch = find_branch(db, admin.organisation_id, branch_id)
    check_name_is_free(db, admin.organisation_id, data.name, ignore_id=branch.id)
    branch.name = data.name
    branch.location = data.location
    db.commit()
    return branch


@router.put("/{branch_id}/active")
def set_branch_active(
    branch_id: RowId, data: ActiveRequest, admin: Admin, db: DatabaseSession
) -> BranchResponse:
    lock_organisation(db, admin.organisation_id)
    branch = find_branch(db, admin.organisation_id, branch_id)
    if not data.is_active:
        active_user_id = db.scalar(
            select(User.id).where(User.branch_id == branch.id, User.is_active).limit(1)
        )
        if active_user_id is not None:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "This branch still has active staff. Move or deactivate them first.",
            )
    branch.is_active = data.is_active
    db.commit()
    return branch
