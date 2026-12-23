"""Who may do what, and in which branches (FR-02, NFR-07, BR-13).

Every shop endpoint takes a `Ctx`. It holds the logged-in person, their shop and
the branches they may work in. Always filter queries by `ctx.org_id`, and check
any branch the request names with `ctx.branch()`.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import DatabaseSession, ReadyUser
from app.models import Branch, Organisation, User, UserRole

OWNER = UserRole.ADMIN
MANAGER = UserRole.MANAGER
STOCK_KEEPER = UserRole.STOCK_KEEPER
CASHIER = UserRole.CASHIER

MANAGERS = (OWNER, MANAGER)
STOCK_STAFF = (OWNER, MANAGER, STOCK_KEEPER)
SALES_STAFF = (OWNER, MANAGER, CASHIER)
ALL_STAFF = (OWNER, MANAGER, STOCK_KEEPER, CASHIER)


@dataclass
class Ctx:
    db: Session
    user: User
    org: Organisation
    branch_ids: list[int]  # the active branches this person may work in

    @property
    def org_id(self) -> int:
        return self.org.id

    @property
    def role(self) -> UserRole:
        return self.user.role

    @property
    def is_manager(self) -> bool:
        return self.user.role in MANAGERS

    @property
    def covers_all_branches(self) -> bool:
        return self.user.branch_id is None

    def branch(self, branch_id: int | None) -> int:
        """The branch a change happens in. Defaults to the person's only branch."""
        if branch_id is None:
            if len(self.branch_ids) == 1:
                return self.branch_ids[0]
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "Choose a branch first."
            )
        if branch_id not in self.branch_ids:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Branch not found.")
        return branch_id

    def branches(self, branch_id: int | None) -> list[int]:
        """Branches to show: the one asked for, or all this person may see."""
        return self.branch_ids if branch_id is None else [self.branch(branch_id)]

    def check_branch(self, branch_id: int) -> None:
        """Answer 404 for a row in a branch this person may not see."""
        if branch_id not in self.branch_ids:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found.")

    def require(self, roles: Iterable[UserRole], message: str | None = None) -> None:
        if self.user.role not in tuple(roles):
            raise HTTPException(
                status.HTTP_403_FORBIDDEN, message or "Your role cannot do this."
            )


def build_ctx(db: Session, user: User) -> Ctx:
    if user.organisation_id is None:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "System administrators do not work in a shop."
        )
    org = db.get_one(Organisation, user.organisation_id)
    query = select(Branch.id).where(
        Branch.organisation_id == org.id, Branch.is_active
    )
    if user.branch_id is not None:
        query = query.where(Branch.id == user.branch_id)
    branch_ids = list(db.scalars(query.order_by(Branch.id)))
    return Ctx(db=db, user=user, org=org, branch_ids=branch_ids)


def require(*roles: UserRole):
    allowed = roles or ALL_STAFF

    def dependency(user: ReadyUser, db: DatabaseSession) -> Ctx:
        ctx = build_ctx(db, user)
        ctx.require(allowed)
        return ctx

    return dependency


AnyStaff = Annotated[Ctx, Depends(require(*ALL_STAFF))]
Managers = Annotated[Ctx, Depends(require(*MANAGERS))]
StockStaff = Annotated[Ctx, Depends(require(*STOCK_STAFF))]
SalesStaff = Annotated[Ctx, Depends(require(*SALES_STAFF))]
Owner = Annotated[Ctx, Depends(require(OWNER))]

BranchQuery = Annotated[int | None, Query(ge=1, le=2**63 - 1)]
