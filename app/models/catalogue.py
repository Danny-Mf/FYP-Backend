from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    String,
    Table,
    Text,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CommonColumns, choice
from app.models.layout import StorageType


class Category(CommonColumns, Base):
    """A product group with its own expiry alert window (FR-20)."""

    __tablename__ = "categories"
    __table_args__ = (
        Index(
            "uq_categories_org_name",
            "organisation_id",
            text("lower(name)"),
            unique=True,
        ),
        CheckConstraint(
            "alert_days IS NULL OR alert_days BETWEEN 1 AND 365", name="alert_days"
        ),
    )

    organisation_id: Mapped[int] = mapped_column(ForeignKey("organisations.id"))
    name: Mapped[str] = mapped_column(String(80))
    alert_days: Mapped[int | None]  # empty means the shop default
    storage_type: Mapped[StorageType] = mapped_column(
        choice(StorageType, "storage"), server_default=StorageType.AMBIENT.value
    )
    is_active: Mapped[bool] = mapped_column(server_default=text("true"))


supplier_products = Table(
    "supplier_products",
    Base.metadata,
    Column("supplier_id", ForeignKey("suppliers.id"), primary_key=True),
    Column("product_id", ForeignKey("products.id"), primary_key=True, index=True),
)


class Supplier(CommonColumns, Base):
    __tablename__ = "suppliers"
    __table_args__ = (
        CheckConstraint(
            "min_return_days >= 0 AND lead_time_days BETWEEN 0 AND 365", name="days"
        ),
    )

    organisation_id: Mapped[int] = mapped_column(
        ForeignKey("organisations.id"), index=True
    )
    name: Mapped[str] = mapped_column(String(200))
    contact_person: Mapped[str | None] = mapped_column(String(200))
    phone: Mapped[str | None] = mapped_column(String(30))
    email: Mapped[str | None] = mapped_column(String(254))
    tin: Mapped[str | None] = mapped_column(String(20))
    # Return policy (FR-23).
    accepts_returns: Mapped[bool] = mapped_column(server_default=text("false"))
    min_return_days: Mapped[int] = mapped_column(server_default=text("0"))
    lead_time_days: Mapped[int] = mapped_column(server_default=text("7"))
    notes: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(server_default=text("true"))


class Product(CommonColumns, Base):
    """An item the shop sells. Created once, restocked many times."""

    __tablename__ = "products"
    __table_args__ = (
        Index(
            "uq_products_org_code", "organisation_id", text("lower(code)"), unique=True
        ),
        Index(None, "organisation_id", "name"),
        CheckConstraint("selling_price > 0", name="price_positive"),
        CheckConstraint("min_stock >= 0 AND shelf_min >= 0", name="minimums"),
    )

    organisation_id: Mapped[int] = mapped_column(ForeignKey("organisations.id"))
    code: Mapped[str] = mapped_column(String(30))  # barcode or shop SKU
    code_is_generated: Mapped[bool] = mapped_column(server_default=text("false"))
    name: Mapped[str] = mapped_column(String(120))
    brand: Mapped[str | None] = mapped_column(String(60))
    category_id: Mapped[int] = mapped_column(ForeignKey("categories.id"), index=True)
    unit: Mapped[str] = mapped_column(String(20))
    pack_size: Mapped[str | None] = mapped_column(String(30))
    selling_price: Mapped[int]  # whole RWF, VAT included when VAT applies
    vat_applicable: Mapped[bool] = mapped_column(server_default=text("true"))
    is_perishable: Mapped[bool]
    min_stock: Mapped[int] = mapped_column(server_default=text("0"))
    shelf_min: Mapped[int] = mapped_column(server_default=text("0"))
    default_cell_id: Mapped[int | None] = mapped_column(ForeignKey("cells.id"))
    is_active: Mapped[bool] = mapped_column(server_default=text("true"))


class PriceChangeStatus(StrEnum):
    PENDING_APPROVAL = "pending_approval"
    SCHEDULED = "scheduled"
    APPLIED = "applied"
    REJECTED = "rejected"
    CANCELLED = "cancelled"


class PriceChange(CommonColumns, Base):
    """A change of selling price, now or from a date. Applied rows are the history."""

    __tablename__ = "price_changes"
    __table_args__ = (
        CheckConstraint("new_price > 0 AND old_price > 0", name="prices_positive"),
        Index(None, "product_id", "status"),
    )

    organisation_id: Mapped[int] = mapped_column(
        ForeignKey("organisations.id"), index=True
    )
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"))
    old_price: Mapped[int]
    new_price: Mapped[int]
    effective_from: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[PriceChangeStatus] = mapped_column(
        choice(PriceChangeStatus, "status")
    )
    reason: Mapped[str | None] = mapped_column(String(300))
    requested_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
