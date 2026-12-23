"""Branches of a shop. Everyone sees the branches they work in; owners manage them."""

from typing import Annotated

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import audit
from app.fields import RowId, text_field
from app.models import Batch, Branch, Organisation, User
from app.scope import AnyStaff, Owner
from app.setup_defaults import add_default_zones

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
    """Make changes in one shop that depend on each other wait their turn.

    Without this, two changes at the same moment could together break a rule that
    each one respects, such as keeping one active owner.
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
def list_branches(ctx: AnyStaff) -> list[BranchResponse]:
    """Owners see every branch, active or not. Others see the ones they work in."""
    query = select(Branch).where(Branch.organisation_id == ctx.org_id)
    if ctx.role.value != "admin":
        query = query.where(Branch.id.in_(ctx.branch_ids))
    return ctx.db.scalars(query.order_by(func.lower(Branch.name), Branch.id)).all()


@router.post("", status_code=status.HTTP_201_CREATED)
def add_branch(data: BranchRequest, ctx: Owner) -> BranchResponse:
    lock_organisation(ctx.db, ctx.org_id)
    check_name_is_free(ctx.db, ctx.org_id, data.name)
    branch = Branch(organisation_id=ctx.org_id, **data.model_dump())
    ctx.db.add(branch)
    ctx.db.flush()
    add_default_zones(ctx.db, branch)
    audit.record(ctx.db, ctx.user, "branch_added", "branch", branch.id, new=data.model_dump())
    ctx.db.commit()
    return branch


@router.put("/{branch_id}")
def edit_branch(branch_id: RowId, data: BranchRequest, ctx: Owner) -> BranchResponse:
    lock_organisation(ctx.db, ctx.org_id)
    branch = find_branch(ctx.db, ctx.org_id, branch_id)
    check_name_is_free(ctx.db, ctx.org_id, data.name, ignore_id=branch.id)
    before = audit.snapshot(branch, ["name", "location"])
    branch.name = data.name
    branch.location = data.location
    old, new = audit.changes(before, audit.snapshot(branch, ["name", "location"]))
    audit.record(ctx.db, ctx.user, "branch_edited", "branch", branch.id, old, new)
    ctx.db.commit()
    return branch


@router.put("/{branch_id}/active")
def set_branch_active(
    branch_id: RowId, data: ActiveRequest, ctx: Owner
) -> BranchResponse:
    lock_organisation(ctx.db, ctx.org_id)
    branch = find_branch(ctx.db, ctx.org_id, branch_id)
    if not data.is_active:
        active_user_id = ctx.db.scalar(
            select(User.id).where(User.branch_id == branch.id, User.is_active).limit(1)
        )
        if active_user_id is not None:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "This branch still has active staff. Move or deactivate them first.",
            )
        stock_id = ctx.db.scalar(
            select(Batch.id)
            .where(Batch.branch_id == branch.id, Batch.qty_remaining > 0)
            .limit(1)
        )
        if stock_id is not None:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "This branch still holds stock. Sell, move or remove it first.",
            )
    branch.is_active = data.is_active
    audit.record(
        ctx.db, ctx.user,
        "branch_reactivated" if data.is_active else "branch_deactivated",
        "branch", branch.id,
    )
    ctx.db.commit()
    return branch
