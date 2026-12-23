from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    String,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CommonColumns, choice


class BatchStatus(StrEnum):
    SAFE = "safe"
    NEAR_EXPIRY = "near_expiry"
    CRITICAL = "critical"
    EXPIRED = "expired"
    NO_EXPIRY = "no_expiry"
    CLEARED = "cleared"


class Acceptance(StrEnum):
    """Batches with a short shelf life wait for a manager to accept them (BR-11)."""

    ACCEPTED = "accepted"
    PENDING = "pending"
    REJECTED = "rejected"


class Delivery(CommonColumns, Base):
    """One delivery note. Each product line on it becomes a batch."""

    __tablename__ = "deliveries"

    organisation_id: Mapped[int] = mapped_column(
        ForeignKey("organisations.id"), index=True
    )
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"))
    supplier_id: Mapped[int | None] = mapped_column(ForeignKey("suppliers.id"))
    note_number: Mapped[str | None] = mapped_column(String(60))
    received_by: Mapped[int] = mapped_column(ForeignKey("users.id"))


class Batch(CommonColumns, Base):
    """A quantity of one product received in one restock (one expiry, one cost)."""

    __tablename__ = "batches"
    __table_args__ = (
        CheckConstraint("qty_received > 0", name="received_positive"),
        CheckConstraint(
            "qty_remaining >= 0 AND qty_remaining <= qty_received", name="remaining"
        ),
        CheckConstraint("cost_price > 0 AND selling_price > 0", name="prices"),
        CheckConstraint(
            "expiry_date IS NULL OR expiry_date > received_date", name="expiry_after"
        ),
        CheckConstraint(
            "mfg_date IS NULL OR mfg_date <= received_date", name="mfg_before"
        ),
        Index(None, "organisation_id", "branch_id", "product_id", "status"),
        Index(None, "organisation_id", "expiry_date"),
    )

    organisation_id: Mapped[int] = mapped_column(ForeignKey("organisations.id"))
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"))
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    delivery_id: Mapped[int | None] = mapped_column(ForeignKey("deliveries.id"))
    supplier_id: Mapped[int | None] = mapped_column(ForeignKey("suppliers.id"))
    supplier_lot: Mapped[str | None] = mapped_column(String(40))
    qty_received: Mapped[int]
    qty_remaining: Mapped[int]
    cost_price: Mapped[int]
    selling_price: Mapped[int]  # the price at restock
    received_date: Mapped[date] = mapped_column(Date)
    mfg_date: Mapped[date | None] = mapped_column(Date)
    expiry_date: Mapped[date | None] = mapped_column(Date)
    status: Mapped[BatchStatus] = mapped_column(choice(BatchStatus, "status"))
    acceptance: Mapped[Acceptance] = mapped_column(
        choice(Acceptance, "acceptance"), server_default=Acceptance.ACCEPTED.value
    )
    received_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    # Staff confirm that an expired batch has left the shelf (FR-55).
    removal_confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    removal_confirmed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    # Set when the batch came from another branch.
    source_batch_id: Mapped[int | None] = mapped_column(ForeignKey("batches.id"))


class BatchLocation(Base):
    """How many units of a batch are in one cell (BR-05)."""

    __tablename__ = "batch_locations"
    __table_args__ = (CheckConstraint("quantity >= 0", name="quantity"),)

    batch_id: Mapped[int] = mapped_column(ForeignKey("batches.id"), primary_key=True)
    cell_id: Mapped[int] = mapped_column(
        ForeignKey("cells.id"), primary_key=True, index=True
    )
    quantity: Mapped[int]
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class MovementType(StrEnum):
    RESTOCK = "restock"
    SALE = "sale"
    SALE_VOID = "sale_void"
    TRANSFER = "transfer"
    BRANCH_TRANSFER_OUT = "branch_transfer_out"
    BRANCH_TRANSFER_IN = "branch_transfer_in"
    CUSTOMER_RETURN = "customer_return"
    SUPPLIER_RETURN = "supplier_return"
    DAMAGE = "damage"
    DISPOSAL = "disposal"
    ADJUSTMENT = "adjustment"
    CORRECTION = "correction"


class StockMovement(CommonColumns, Base):
    """Every change to a quantity (BR-06). Never edited or deleted."""

    __tablename__ = "stock_movements"
    __table_args__ = (
        Index(None, "organisation_id", "created_at"),
        Index(None, "batch_id"),
    )

    organisation_id: Mapped[int] = mapped_column(ForeignKey("organisations.id"))
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"))
    batch_id: Mapped[int] = mapped_column(ForeignKey("batches.id"))
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"))
    type: Mapped[MovementType] = mapped_column(choice(MovementType, "type"))
    # Change to the batch's remaining quantity: negative when stock leaves.
    quantity_change: Mapped[int]
    # Units moved, for transfers that do not change the batch total.
    quantity: Mapped[int]
    from_cell_id: Mapped[int | None] = mapped_column(ForeignKey("cells.id"))
    to_cell_id: Mapped[int | None] = mapped_column(ForeignKey("cells.id"))
    unit_cost: Mapped[int]
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    reference: Mapped[str | None] = mapped_column(String(60))  # e.g. "sale:123"
    reason: Mapped[str | None] = mapped_column(String(300))
