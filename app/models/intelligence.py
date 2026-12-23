from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CommonColumns, choice


class SpecialDay(CommonColumns, Base):
    """Holidays and salary days that change how much sells (FR-68)."""

    __tablename__ = "special_days"
    __table_args__ = (
        Index("uq_special_days_org_day", "organisation_id", "day", unique=True),
    )

    organisation_id: Mapped[int] = mapped_column(ForeignKey("organisations.id"))
    day: Mapped[date] = mapped_column(Date)
    name: Mapped[str] = mapped_column(String(100))


class Forecast(Base):
    """Expected unit sales of a product in a branch on one day (FR-63)."""

    __tablename__ = "forecasts"

    organisation_id: Mapped[int] = mapped_column(
        ForeignKey("organisations.id"), index=True
    )
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"), primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    quantity: Mapped[float] = mapped_column(Float)


class Confidence(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    NOT_ENOUGH_DATA = "not_enough_data"


class ForecastSummary(CommonColumns, Base):
    """The model chosen for a product and how accurate it has been (FR-64, FR-67)."""

    __tablename__ = "forecast_summaries"
    __table_args__ = (
        Index("uq_forecast_summaries", "branch_id", "product_id", unique=True),
    )

    organisation_id: Mapped[int] = mapped_column(
        ForeignKey("organisations.id"), index=True
    )
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"))
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"))
    model: Mapped[str] = mapped_column(String(60))
    history_days: Mapped[int]
    mape: Mapped[float | None] = mapped_column(Float)
    confidence: Mapped[Confidence] = mapped_column(choice(Confidence, "confidence"))
    daily_average: Mapped[float] = mapped_column(Float)  # forecast over 28 days / 28


class RecommendationType(StrEnum):
    DISCOUNT = "discount"
    BUNDLE = "bundle"
    MOVE = "move"
    FEATURE_AT_CHECKOUT = "feature_at_checkout"
    RETURN_TO_SUPPLIER = "return_to_supplier"
    TRANSFER_BRANCH = "transfer_branch"
    DONATE = "donate"
    DISPOSE = "dispose"
    REDUCE_ORDER = "reduce_order"


class RecommendationStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"
    COMPLETED = "completed"


class Recommendation(CommonColumns, Base):
    """A suggested way to sell stock before it expires (FR-69 to FR-75)."""

    __tablename__ = "recommendations"
    __table_args__ = (
        CheckConstraint(
            "discount_pct IS NULL OR discount_pct BETWEEN 1 AND 100", name="discount"
        ),
        Index(None, "organisation_id", "status", "value_at_risk"),
    )

    organisation_id: Mapped[int] = mapped_column(ForeignKey("organisations.id"))
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"))
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"))
    batch_id: Mapped[int | None] = mapped_column(ForeignKey("batches.id"), index=True)
    type: Mapped[RecommendationType] = mapped_column(
        choice(RecommendationType, "type")
    )
    status: Mapped[RecommendationStatus] = mapped_column(
        choice(RecommendationStatus, "status")
    )
    days_left: Mapped[int | None]
    quantity_at_risk: Mapped[int]
    value_at_risk: Mapped[int]  # at cost, RWF
    expected_units_sold: Mapped[int]
    expected_loss_avoided: Mapped[int]
    discount_pct: Mapped[int | None]
    target_cell_id: Mapped[int | None] = mapped_column(ForeignKey("cells.id"))
    bundle_product_id: Mapped[int | None] = mapped_column(ForeignKey("products.id"))
    target_branch_id: Mapped[int | None] = mapped_column(ForeignKey("branches.id"))
    reason: Mapped[str] = mapped_column(Text)
    start_date: Mapped[date | None] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_note: Mapped[str | None] = mapped_column(String(300))
    # Filled in when the strategy ends (FR-74).
    outcome_units_sold: Mapped[int | None]
    outcome_loss_avoided: Mapped[int | None]


class TaskStatus(StrEnum):
    OPEN = "open"
    DONE = "done"


class Task(CommonColumns, Base):
    """Work for the stock keeper, such as moving a batch to a better cell."""

    __tablename__ = "tasks"
    __table_args__ = (Index(None, "organisation_id", "branch_id", "status"),)

    organisation_id: Mapped[int] = mapped_column(ForeignKey("organisations.id"))
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"))
    title: Mapped[str] = mapped_column(String(200))
    details: Mapped[str | None] = mapped_column(Text)
    batch_id: Mapped[int | None] = mapped_column(ForeignKey("batches.id"))
    target_cell_id: Mapped[int | None] = mapped_column(ForeignKey("cells.id"))
    recommendation_id: Mapped[int | None] = mapped_column(
        ForeignKey("recommendations.id")
    )
    status: Mapped[TaskStatus] = mapped_column(choice(TaskStatus, "status"))
    done_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SalesHistory(Base):
    """Daily units sold before the shop used this system, imported from Excel.

    Used only by forecasts, so shops get accurate forecasts from the start.
    """

    __tablename__ = "sales_history"

    organisation_id: Mapped[int] = mapped_column(
        ForeignKey("organisations.id"), index=True
    )
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"), primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    quantity: Mapped[int]
