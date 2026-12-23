from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint, Date, DateTime, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CommonColumns, choice


class RemovalType(StrEnum):
    DAMAGE = "damage"
    DISPOSAL = "disposal"
    SUPPLIER_RETURN = "supplier_return"


class DisposalMethod(StrEnum):
    DESTROYED = "destroyed"
    RETURNED = "returned"
    DONATED = "donated"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class StockRemoval(CommonColumns, Base):
    """Damaged units, disposals and supplier returns (FR-81 to FR-84)."""

    __tablename__ = "stock_removals"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="quantity"),
        CheckConstraint("credit_value >= 0 AND loss_value >= 0", name="values"),
        CheckConstraint(
            "type <> 'disposal' OR (method IS NOT NULL AND witness IS NOT NULL)",
            name="disposal_details",
        ),
        CheckConstraint(
            "type <> 'supplier_return' OR supplier_id IS NOT NULL", name="supplier"
        ),
        Index(None, "organisation_id", "status"),
    )

    organisation_id: Mapped[int] = mapped_column(ForeignKey("organisations.id"))
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"))
    type: Mapped[RemovalType] = mapped_column(choice(RemovalType, "type"))
    batch_id: Mapped[int] = mapped_column(ForeignKey("batches.id"), index=True)
    cell_id: Mapped[int] = mapped_column(ForeignKey("cells.id"))
    quantity: Mapped[int]
    reason: Mapped[str] = mapped_column(String(300))
    method: Mapped[DisposalMethod | None] = mapped_column(
        choice(DisposalMethod, "method")
    )
    witness: Mapped[str | None] = mapped_column(String(200))
    supplier_id: Mapped[int | None] = mapped_column(ForeignKey("suppliers.id"))
    credit_value: Mapped[int]  # what the supplier pays back
    loss_value: Mapped[int]  # cost of the units minus any credit
    removal_date: Mapped[date] = mapped_column(Date)
    status: Mapped[ApprovalStatus] = mapped_column(choice(ApprovalStatus, "status"))
    requested_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_note: Mapped[str | None] = mapped_column(String(300))
    recommendation_id: Mapped[int | None] = mapped_column(
        ForeignKey("recommendations.id", use_alter=True)
    )


class CountStatus(StrEnum):
    COUNTING = "counting"
    SUBMITTED = "submitted"
    APPROVED = "approved"
    REJECTED = "rejected"


class CountScope(StrEnum):
    BRANCH = "branch"
    ZONE = "zone"
    ROW = "row"
    CATEGORY = "category"


class StockCount(CommonColumns, Base):
    """A physical count of part of a branch (FR-60, FR-61)."""

    __tablename__ = "stock_counts"

    organisation_id: Mapped[int] = mapped_column(
        ForeignKey("organisations.id"), index=True
    )
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"))
    scope: Mapped[CountScope] = mapped_column(choice(CountScope, "scope"))
    zone_id: Mapped[int | None] = mapped_column(ForeignKey("zones.id"))
    row_id: Mapped[int | None] = mapped_column(ForeignKey("shelf_rows.id"))
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"))
    status: Mapped[CountStatus] = mapped_column(choice(CountStatus, "status"))
    started_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    submitted_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_note: Mapped[str | None] = mapped_column(String(300))


class CountLine(CommonColumns, Base):
    __tablename__ = "count_lines"
    __table_args__ = (
        CheckConstraint("counted IS NULL OR counted >= 0", name="counted"),
        Index("uq_count_lines_place", "count_id", "batch_id", "cell_id", unique=True),
    )

    count_id: Mapped[int] = mapped_column(ForeignKey("stock_counts.id"))
    batch_id: Mapped[int] = mapped_column(ForeignKey("batches.id"))
    cell_id: Mapped[int] = mapped_column(ForeignKey("cells.id"))
    expected: Mapped[int]
    counted: Mapped[int | None]
    reason: Mapped[str | None] = mapped_column(String(300))
