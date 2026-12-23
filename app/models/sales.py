from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CommonColumns, choice


class Shift(CommonColumns, Base):
    """A cashier's working period at the till (FR-49)."""

    __tablename__ = "shifts"
    __table_args__ = (
        # A cashier has at most one open shift.
        Index(
            "uq_shifts_open_cashier",
            "cashier_id",
            unique=True,
            postgresql_where=text("closed_at IS NULL"),
        ),
        CheckConstraint("opening_float >= 0", name="float"),
    )

    organisation_id: Mapped[int] = mapped_column(
        ForeignKey("organisations.id"), index=True
    )
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"))
    cashier_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    opening_float: Mapped[int] = mapped_column(server_default=text("0"))
    counted_cash: Mapped[int | None]


class PaymentMethod(StrEnum):
    CASH = "cash"
    MOMO = "momo"
    AIRTEL = "airtel"
    CARD = "card"


class SaleStatus(StrEnum):
    COMPLETED = "completed"
    VOID_PENDING = "void_pending"
    VOIDED = "voided"


class Sale(CommonColumns, Base):
    __tablename__ = "sales"
    __table_args__ = (
        # Lets a sale saved offline be sent again without being recorded twice.
        Index("uq_sales_org_client", "organisation_id", "client_id", unique=True),
        Index(None, "organisation_id", "branch_id", "sold_at"),
        CheckConstraint(
            "total >= 0 AND subtotal >= 0 AND discount_total >= 0 AND vat_total >= 0",
            name="amounts",
        ),
        CheckConstraint("amount_received >= total", name="paid"),
    )

    organisation_id: Mapped[int] = mapped_column(ForeignKey("organisations.id"))
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"))
    shift_id: Mapped[int | None] = mapped_column(ForeignKey("shifts.id"), index=True)
    cashier_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    client_id: Mapped[str] = mapped_column(String(40))
    sold_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[SaleStatus] = mapped_column(
        choice(SaleStatus, "status"), server_default=SaleStatus.COMPLETED.value
    )
    subtotal: Mapped[int]  # before discounts
    discount_total: Mapped[int]
    total: Mapped[int]
    vat_total: Mapped[int]  # included in the total
    payment_method: Mapped[PaymentMethod] = mapped_column(
        choice(PaymentMethod, "payment")
    )
    amount_received: Mapped[int]
    change_given: Mapped[int]
    recorded_offline: Mapped[bool] = mapped_column(server_default=text("false"))
    void_reason: Mapped[str | None] = mapped_column(String(300))
    void_requested_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    voided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    voided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SaleItem(CommonColumns, Base):
    """Units of one batch taken from one cell. A cart line can become several."""

    __tablename__ = "sale_items"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="quantity"),
        CheckConstraint(
            "returned_quantity >= 0 AND returned_quantity <= quantity", name="returned"
        ),
        CheckConstraint("discount >= 0 AND line_total >= 0", name="amounts"),
        Index(None, "product_id"),
    )

    sale_id: Mapped[int] = mapped_column(ForeignKey("sales.id"), index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"))
    batch_id: Mapped[int] = mapped_column(ForeignKey("batches.id"), index=True)
    cell_id: Mapped[int] = mapped_column(ForeignKey("cells.id"))
    quantity: Mapped[int]
    unit_price: Mapped[int]
    unit_cost: Mapped[int]
    discount: Mapped[int]  # for the whole line
    line_total: Mapped[int]
    vat_applicable: Mapped[bool]
    promotion_id: Mapped[int | None] = mapped_column(ForeignKey("promotions.id"))
    returned_quantity: Mapped[int] = mapped_column(server_default=text("0"))


class ReturnStatus(StrEnum):
    PENDING = "pending"
    RESTOCKED = "restocked"
    DAMAGED = "damaged"


class CustomerReturn(CommonColumns, Base):
    """A customer brings an item back. The manager decides where it goes (FR-80)."""

    __tablename__ = "customer_returns"
    __table_args__ = (CheckConstraint("quantity > 0", name="quantity"),)

    organisation_id: Mapped[int] = mapped_column(
        ForeignKey("organisations.id"), index=True
    )
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"))
    sale_id: Mapped[int] = mapped_column(ForeignKey("sales.id"))
    sale_item_id: Mapped[int] = mapped_column(ForeignKey("sale_items.id"))
    quantity: Mapped[int]
    refund_amount: Mapped[int]
    reason: Mapped[str] = mapped_column(String(300))
    status: Mapped[ReturnStatus] = mapped_column(
        choice(ReturnStatus, "status"), server_default=ReturnStatus.PENDING.value
    )
    recorded_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PromotionType(StrEnum):
    PERCENT = "percent"
    AMOUNT = "amount"
    BUY_X_GET_Y = "buy_x_get_y"
    BUNDLE = "bundle"


class PromotionStatus(StrEnum):
    PENDING_APPROVAL = "pending_approval"
    ACTIVE = "active"
    REJECTED = "rejected"
    ENDED = "ended"


class Promotion(CommonColumns, Base):
    """A discount with start and end dates (FR-77). With a batch, it applies
    only to that batch's units, which the till then sells first (FR-78)."""

    __tablename__ = "promotions"
    __table_args__ = (
        CheckConstraint("value >= 0", name="value"),
        CheckConstraint("type <> 'percent' OR value <= 100", name="percent"),
        CheckConstraint(
            "type <> 'buy_x_get_y' OR (buy_quantity > 0 AND free_quantity > 0)",
            name="buy_get",
        ),
        CheckConstraint("ends_at IS NULL OR ends_at > starts_at", name="dates"),
        Index(None, "organisation_id", "status"),
    )

    organisation_id: Mapped[int] = mapped_column(ForeignKey("organisations.id"))
    branch_id: Mapped[int | None] = mapped_column(ForeignKey("branches.id"))
    name: Mapped[str] = mapped_column(String(120))
    type: Mapped[PromotionType] = mapped_column(choice(PromotionType, "type"))
    product_id: Mapped[int | None] = mapped_column(ForeignKey("products.id"))
    batch_id: Mapped[int | None] = mapped_column(ForeignKey("batches.id"))
    # Percent off, RWF off, or the bundle's total price.
    value: Mapped[int] = mapped_column(server_default=text("0"))
    buy_quantity: Mapped[int | None]
    free_quantity: Mapped[int | None]
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[PromotionStatus] = mapped_column(choice(PromotionStatus, "status"))
    override_reason: Mapped[str | None] = mapped_column(String(300))
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    recommendation_id: Mapped[int | None] = mapped_column(
        ForeignKey("recommendations.id", use_alter=True)
    )


class PromotionItem(Base):
    """A product and quantity that make up a bundle."""

    __tablename__ = "promotion_items"
    __table_args__ = (CheckConstraint("quantity > 0", name="quantity"),)

    promotion_id: Mapped[int] = mapped_column(
        ForeignKey("promotions.id"), primary_key=True
    )
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), primary_key=True)
    quantity: Mapped[int]
