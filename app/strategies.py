"""Selling strategies, promotions and stock keeper tasks (3.11, 3.12, Appendix B)."""

from datetime import date, datetime, time, timedelta
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app import audit, clock, forecasting, notify
from app.catalogue import find_product
from app.fields import RowId, text_field
from app.inventory import conflict
from app.models import (
    Batch,
    BatchLocation,
    Branch,
    Category,
    Cell,
    ForecastSummary,
    Organisation,
    Product,
    Promotion,
    PromotionItem,
    PromotionStatus,
    PromotionType,
    Recommendation,
    RecommendationStatus,
    RecommendationType,
    Sale,
    SaleItem,
    SaleStatus,
    Severity,
    ShelfRow,
    Supplier,
    Task,
    TaskStatus,
    User,
    Zone,
)
from app.scope import AnyStaff, BranchQuery, Ctx, Managers, StockStaff

router = APIRouter(tags=["strategies"])

# How much more sells per 1% off when a product has no price history of its own:
# a 10% discount is assumed to sell 20% more.
DEFAULT_ELASTICITY = 2.0
RT = RecommendationType


# ---------------------------------------------------------------- schemas


class RecommendationOut(BaseModel):
    id: int
    branch_id: int
    branch_name: str
    product_id: int
    product_name: str
    category_name: str
    batch_id: int | None
    expiry_date: date | None
    locations: str
    type: RecommendationType
    status: RecommendationStatus
    days_left: int | None
    quantity_at_risk: int
    value_at_risk: int
    expected_units_sold: int
    expected_loss_avoided: int
    discount_pct: int | None
    cost_price: int | None
    selling_price: int
    discounted_price: int | None
    below_cost: bool
    target_cell_id: int | None
    target_cell_code: str | None
    bundle_product_id: int | None
    bundle_product_name: str | None
    target_branch_id: int | None
    target_branch_name: str | None
    reason: str
    start_date: date | None
    end_date: date | None
    decided_by_name: str | None
    decided_at: datetime | None
    decision_note: str | None
    outcome_units_sold: int | None
    outcome_loss_avoided: int | None
    created_at: datetime


class RecommendationDecision(BaseModel):
    approve: bool
    note: Annotated[str, text_field(300)] | None = None
    discount_pct: int | None = Field(default=None, ge=1, le=100)
    start_date: date | None = None
    end_date: date | None = None
    target_cell_id: RowId | None = None
    override_below_cost: bool = False  # FR-72
    override_reason: Annotated[str, text_field(300)] | None = None  # BR-08


class PromotionRequest(BaseModel):
    name: Annotated[str, text_field(120)]
    type: PromotionType
    branch_id: RowId | None = None  # empty: every branch
    product_id: RowId | None = None
    batch_id: RowId | None = None
    value: int = Field(default=0, ge=0, le=1_000_000_000)
    buy_quantity: int | None = Field(default=None, ge=1, le=1000)
    free_quantity: int | None = Field(default=None, ge=1, le=1000)
    bundle: list[tuple[RowId, int]] = []  # (product_id, quantity)
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    override_reason: Annotated[str, text_field(300)] | None = None

    @model_validator(mode="after")
    def shape(self):
        if self.type is PromotionType.BUNDLE:
            if len(self.bundle) < 2:
                raise ValueError("A bundle needs at least two products.")
        elif self.product_id is None:
            raise ValueError("Choose the product.")
        if self.type is PromotionType.PERCENT and not 1 <= self.value <= 100:
            raise ValueError("Enter a percentage from 1 to 100.")
        if self.type is PromotionType.BUY_X_GET_Y and not (self.buy_quantity and self.free_quantity):
            raise ValueError("Enter how many to buy and how many are free.")
        return self


class PromotionOut(BaseModel):
    id: int
    name: str
    type: PromotionType
    branch_id: int | None
    product_id: int | None
    product_name: str | None
    batch_id: int | None
    value: int
    buy_quantity: int | None
    free_quantity: int | None
    bundle: list[dict]
    starts_at: datetime
    ends_at: datetime | None
    status: PromotionStatus
    override_reason: str | None
    created_by_name: str
    recommendation_id: int | None
    is_live: bool
    margin_per_unit: int | None  # selling price after discount minus cost (FR-79)


class TaskOut(BaseModel):
    id: int
    branch_id: int
    title: str
    details: str | None
    batch_id: int | None
    target_cell_id: int | None
    target_cell_code: str | None
    recommendation_id: int | None
    status: TaskStatus
    done_by_name: str | None
    done_at: datetime | None
    created_at: datetime


class EffectivenessRow(BaseModel):
    category_name: str
    type: RecommendationType
    approved: int
    completed: int
    units_sold: int
    loss_avoided: int


# ---------------------------------------------------------------- generation


def elasticity(db: Session, product_id: int, branch_id: int) -> float:
    """How strongly a product's sales rose in past discounts (Appendix B).

    Compares units per day while a discount ran with units per day otherwise,
    over the last 180 days. Falls back to the default with too little data.
    """
    since = clock.now() - timedelta(days=180)
    rows = db.execute(
        select(
            clock.local_date(Sale.sold_at),
            func.sum(SaleItem.quantity),
            func.sum(SaleItem.discount),
            func.sum(SaleItem.quantity * SaleItem.unit_price),
        )
        .join(Sale, Sale.id == SaleItem.sale_id)
        .where(
            SaleItem.product_id == product_id,
            Sale.branch_id == branch_id,
            Sale.status != SaleStatus.VOIDED,
            Sale.sold_at >= since,
        )
        .group_by(clock.local_date(Sale.sold_at))
    ).all()
    discounted = [(q, d / g) for _, q, d, g in rows if d and g and d / g >= 0.05]
    normal = [q for _, q, d, _ in rows if not d]
    if len(discounted) < 5 or len(normal) < 14:
        return DEFAULT_ELASTICITY
    base = sum(normal) / len(normal)
    rate = sum(q for q, _ in discounted) / len(discounted)
    depth = sum(p for _, p in discounted) / len(discounted)
    if base <= 0 or depth <= 0:
        return DEFAULT_ELASTICITY
    value = (rate / base - 1) / depth
    return min(max(value, 0.5), 6.0)


def max_discount_above_cost(batch: Batch, price: int) -> int:
    """The largest whole percentage that keeps the price at or above cost."""
    if price <= batch.cost_price:
        return 0
    return int((price - batch.cost_price) * 100 // price)


def prime_cell(db: Session, branch_id: int, exclude: set[int]) -> Cell | None:
    """An eye-level or entrance cell, preferring empty ones."""
    held = (
        select(func.coalesce(func.sum(BatchLocation.quantity), 0))
        .where(BatchLocation.cell_id == Cell.id)
        .scalar_subquery()
    )
    return db.scalar(
        select(Cell)
        .join(ShelfRow, ShelfRow.id == Cell.row_id)
        .join(Zone, Zone.id == ShelfRow.zone_id)
        .where(
            Cell.branch_id == branch_id,
            Cell.is_prime,
            Cell.is_active,
            Zone.is_active,
            Cell.id.notin_(exclude or {0}),
        )
        .order_by(held, Cell.code)
        .limit(1)
    )


def fast_seller(db: Session, branch_id: int, exclude: int) -> Product | None:
    product_id = db.scalar(
        select(ForecastSummary.product_id)
        .join(Product, Product.id == ForecastSummary.product_id)
        .where(
            ForecastSummary.branch_id == branch_id,
            ForecastSummary.product_id != exclude,
            Product.is_active,
        )
        .order_by(ForecastSummary.daily_average.desc())
        .limit(1)
    )
    return db.get(Product, product_id) if product_id else None


def upsert(db: Session, org: Organisation, values: dict) -> None:
    """Update the pending recommendation of this type for the batch, or add one."""
    query = select(Recommendation).where(
        Recommendation.organisation_id == org.id,
        Recommendation.branch_id == values["branch_id"],
        Recommendation.product_id == values["product_id"],
        Recommendation.type == values["type"],
        Recommendation.status.in_([RecommendationStatus.PENDING, RecommendationStatus.APPROVED]),
    )
    query = query.where(
        Recommendation.batch_id == values["batch_id"]
        if values.get("batch_id") else Recommendation.batch_id.is_(None)
    )
    existing = db.scalar(query)
    if existing is not None:
        if existing.status is RecommendationStatus.PENDING:
            for key, value in values.items():
                setattr(existing, key, value)
        return
    db.add(Recommendation(organisation_id=org.id, status=RecommendationStatus.PENDING, **values))


def generate(db: Session, org: Organisation, today: date | None = None) -> int:
    """Create recommendations from expiry status and forecasts (FR-69, UC-04)."""
    today = today or clock.today()
    critical = org.critical_days
    branches = {b.id: b for b in db.scalars(select(Branch).where(Branch.organisation_id == org.id, Branch.is_active))}
    made = 0
    for risk in forecasting.quantity_at_risk(db, org, today):
        batch, product = risk.batch, risk.product
        if risk.at_risk <= 0 or batch.branch_id not in branches:
            continue
        days = risk.days_left
        price = product.selling_price
        base = {
            "branch_id": batch.branch_id,
            "product_id": product.id,
            "batch_id": batch.id,
            "days_left": days,
            "quantity_at_risk": risk.at_risk,
            "value_at_risk": risk.value_at_risk,
        }
        selling_now = max(0, batch.qty_remaining - risk.at_risk)
        explain = (
            f"{risk.at_risk} of {batch.qty_remaining} units are expected to be unsold when"
            f" the batch expires in {days} day(s): forecast sales until then are"
            f" {risk.expected:.0f} units, {risk.older} of them from older batches."
            f" Value at risk: {risk.value_at_risk:,} RWF at cost."
        )
        options: list[dict] = []
        if days <= critical:  # critical: discount 30-50% and feature at checkout
            ceiling = max_discount_above_cost(batch, price)
            pct = 50 if risk.expected <= 0 else min(50, max(30, int(30 + 20 * risk.at_risk / batch.qty_remaining)))
            note = ""
            if pct > ceiling:
                note = (f" {pct}% would take the price below cost, so {max(ceiling, 0)}% is"
                        " suggested; a manager may override.")
                pct = ceiling
            if pct > 0:
                e = elasticity(db, product.id, batch.branch_id)
                expected_units = min(batch.qty_remaining, int(risk.expected * (1 + e * pct / 100)) - risk.older)
                saved = max(0, max(expected_units, 0) - selling_now)
                options.append({"type": RT.DISCOUNT, "discount_pct": pct,
                                "expected_units_sold": max(expected_units, 0),
                                "expected_loss_avoided": saved * batch.cost_price,
                                "reason": explain + f" Critical: discount {pct}%." + note})
            options.append({"type": RT.FEATURE_AT_CHECKOUT, "expected_units_sold": selling_now,
                            "expected_loss_avoided": 0,
                            "reason": explain + " Critical: place it at the checkout counter."})
        elif days <= 14:  # 8-14 days: discount 10-20%, sized to clear the stock
            e = elasticity(db, product.id, batch.branch_id)
            demand = max(risk.expected - risk.older, 0.1)
            needed = batch.qty_remaining / demand - 1
            pct = int(min(20, max(10, round(needed / e * 100))))
            ceiling = max_discount_above_cost(batch, price)
            note = ""
            if pct > ceiling:
                note = f" Limited to {ceiling}% to stay above cost."
                pct = ceiling
            if pct > 0:
                expected_units = min(batch.qty_remaining, int(demand * (1 + e * pct / 100)))
                saved = max(0, expected_units - selling_now)
                options.append({"type": RT.DISCOUNT, "discount_pct": pct,
                                "expected_units_sold": expected_units,
                                "expected_loss_avoided": saved * batch.cost_price,
                                "reason": explain + f" A {pct}% discount should sell about"
                                f" {expected_units} units before expiry." + note})
        else:  # 15-30 days: better shelf and a bundle with a fast seller
            on_cells = set(db.scalars(select(BatchLocation.cell_id).where(BatchLocation.batch_id == batch.id)))
            cell = prime_cell(db, batch.branch_id, on_cells)
            if cell is not None:
                options.append({"type": RT.MOVE, "target_cell_id": cell.id,
                                "expected_units_sold": selling_now,
                                "expected_loss_avoided": int(risk.value_at_risk * 0.3),
                                "reason": explain + f" Move it to {cell.code}, at eye level or near the entrance."})
            partner = fast_seller(db, batch.branch_id, product.id)
            if partner is not None:
                options.append({"type": RT.BUNDLE, "bundle_product_id": partner.id,
                                "expected_units_sold": selling_now,
                                "expected_loss_avoided": int(risk.value_at_risk * 0.3),
                                "reason": explain + f" Bundle it with {partner.name}, a fast seller."})

        supplier = db.get(Supplier, batch.supplier_id) if batch.supplier_id else None
        if supplier is not None and supplier.accepts_returns and days >= supplier.min_return_days:
            options.append({"type": RT.RETURN_TO_SUPPLIER, "expected_units_sold": 0,
                            "expected_loss_avoided": risk.value_at_risk,
                            "reason": explain + f" {supplier.name} accepts returns with"
                            f" {supplier.min_return_days} or more days left."})

        for other_id in branches:
            if other_id == batch.branch_id:
                continue
            demand_there = forecasting.expected_sales(db, other_id, product.id, today + timedelta(days=1), batch.expiry_date)
            if demand_there >= risk.at_risk * 1.2 and days >= 3:
                options.append({"type": RT.TRANSFER_BRANCH, "target_branch_id": other_id,
                                "expected_units_sold": risk.at_risk,
                                "expected_loss_avoided": risk.value_at_risk,
                                "reason": explain + f" {branches[other_id].name} expects to sell"
                                f" {demand_there:.0f} units before expiry."})
                break

        unlikely = risk.expected - risk.older < batch.qty_remaining * 0.5
        if unlikely and 2 <= days <= critical * 2:
            options.append({"type": RT.DONATE, "expected_units_sold": 0,
                            "expected_loss_avoided": 0,
                            "reason": explain + " Less than half is likely to sell. Donate"
                            " it before the expiry date, with manager approval."})

        for option in options:
            upsert(db, org, {**base, "target_cell_id": None, "bundle_product_id": None,
                             "target_branch_id": None, "discount_pct": None, **option})
            made += 1

    made += slow_movers(db, org, branches)
    expire_old(db, org, today)
    return made


def slow_movers(db: Session, org: Organisation, branches: dict[int, Branch]) -> int:
    """Non-perishable stock that would take too long to sell (FR-59, Appendix B)."""
    made = 0
    for branch_id in branches:
        stock = forecasting.stock_on_hand(db, branch_id)
        rates = dict(
            db.execute(
                select(ForecastSummary.product_id, ForecastSummary.daily_average)
                .where(ForecastSummary.branch_id == branch_id)
            ).all()
        )
        for product in db.scalars(
            select(Product).where(
                Product.organisation_id == org.id, Product.is_active,
                Product.id.in_(list(stock)),
            )
        ):
            quantity = stock[product.id]
            rate = rates.get(product.id, 0.0)
            days = quantity / rate if rate > 0 else float("inf")
            if product.is_perishable or days <= org.slow_moving_days:
                continue
            cost = db.scalar(
                select(func.sum(Batch.qty_remaining * Batch.cost_price))
                .where(Batch.product_id == product.id, Batch.branch_id == branch_id)
            ) or 0
            excess = quantity - int(rate * org.slow_moving_days)
            reason = (
                f"{quantity} units in stock would take "
                + ("forever" if rate == 0 else f"about {days:.0f} days")
                + f" to sell at the forecast speed, more than {org.slow_moving_days} days."
            )
            for kind, extra in [
                (RT.REDUCE_ORDER, " Order less next time."),
                (RT.DISCOUNT, " A small 5% discount can speed it up."),
            ]:
                upsert(db, org, {
                    "branch_id": branch_id, "product_id": product.id, "batch_id": None,
                    "type": kind, "days_left": None, "quantity_at_risk": max(excess, 0),
                    "value_at_risk": int(cost * max(excess, 0) / quantity) if quantity else 0,
                    "expected_units_sold": 0, "expected_loss_avoided": 0,
                    "discount_pct": 5 if kind is RT.DISCOUNT else None,
                    "target_cell_id": None, "bundle_product_id": None, "target_branch_id": None,
                    "reason": reason + extra,
                })
                made += 1
    return made


def expire_old(db: Session, org: Organisation, today: date) -> None:
    """Pending recommendations lapse when their batch expires or empties (BR-12)."""
    for recommendation in db.scalars(
        select(Recommendation)
        .join(Batch, Batch.id == Recommendation.batch_id)
        .where(
            Recommendation.organisation_id == org.id,
            Recommendation.status == RecommendationStatus.PENDING,
            or_(Batch.expiry_date < today, Batch.qty_remaining == 0),
        )
    ):
        recommendation.status = RecommendationStatus.EXPIRED


def record_outcomes(db: Session, org: Organisation, today: date | None = None) -> int:
    """When a strategy ends, record units sold and loss avoided (FR-74)."""
    today = today or clock.today()
    done = 0
    for recommendation in db.scalars(
        select(Recommendation).where(
            Recommendation.organisation_id == org.id,
            Recommendation.status == RecommendationStatus.APPROVED,
        )
    ):
        batch = db.get(Batch, recommendation.batch_id) if recommendation.batch_id else None
        ended = (recommendation.end_date is not None and recommendation.end_date < today) or (
            batch is not None and (batch.qty_remaining == 0 or (batch.expiry_date and batch.expiry_date < today))
        )
        if not ended:
            continue
        start = datetime.combine(recommendation.start_date or recommendation.created_at.date(), time.min, clock.KIGALI)
        query = (
            select(func.coalesce(func.sum(SaleItem.quantity - SaleItem.returned_quantity), 0))
            .join(Sale, Sale.id == SaleItem.sale_id)
            .where(Sale.sold_at >= start, Sale.status != SaleStatus.VOIDED,
                   Sale.branch_id == recommendation.branch_id)
        )
        query = query.where(SaleItem.batch_id == batch.id) if batch else query.where(
            SaleItem.product_id == recommendation.product_id)
        sold = int(db.scalar(query))
        if recommendation.outcome_units_sold is None:
            recommendation.outcome_units_sold = sold
        if recommendation.outcome_loss_avoided is None:
            cost = batch.cost_price if batch else 0
            recommendation.outcome_loss_avoided = min(sold, recommendation.quantity_at_risk) * cost
        recommendation.status = RecommendationStatus.COMPLETED
        done += 1
    return done


# ---------------------------------------------------------------- recommendations API


def recommendation_outputs(ctx: Ctx, items: list[Recommendation]) -> list[RecommendationOut]:
    if not items:
        return []
    db = ctx.db
    products = {p.id: p for p in db.scalars(select(Product).where(Product.id.in_(
        {r.product_id for r in items} | {r.bundle_product_id for r in items if r.bundle_product_id})))}
    categories = dict(db.execute(select(Category.id, Category.name).where(Category.organisation_id == ctx.org_id)).all())
    batches = {b.id: b for b in db.scalars(select(Batch).where(Batch.id.in_({r.batch_id for r in items if r.batch_id})))}
    branches = dict(db.execute(select(Branch.id, Branch.name).where(Branch.organisation_id == ctx.org_id)).all())
    cells = dict(db.execute(select(Cell.id, Cell.code).where(Cell.id.in_({r.target_cell_id for r in items if r.target_cell_id}))).all())
    names = dict(db.execute(select(User.id, User.full_name).where(User.id.in_({r.decided_by for r in items if r.decided_by}))).all())
    places: dict[int, list[str]] = {}
    for batch_id, code, quantity in db.execute(
        select(BatchLocation.batch_id, Cell.code, BatchLocation.quantity)
        .join(Cell, Cell.id == BatchLocation.cell_id)
        .where(BatchLocation.batch_id.in_(list(batches)), BatchLocation.quantity > 0)
    ):
        places.setdefault(batch_id, []).append(f"{code} ({quantity})")
    output = []
    for r in items:
        product = products[r.product_id]
        batch = batches.get(r.batch_id)
        discounted = (
            product.selling_price - product.selling_price * r.discount_pct // 100
            if r.discount_pct else None
        )
        output.append(RecommendationOut(
            id=r.id, branch_id=r.branch_id, branch_name=branches.get(r.branch_id, ""),
            product_id=product.id, product_name=product.name,
            category_name=categories.get(product.category_id, ""),
            batch_id=r.batch_id, expiry_date=batch.expiry_date if batch else None,
            locations=", ".join(places.get(r.batch_id, [])), type=r.type, status=r.status,
            days_left=r.days_left, quantity_at_risk=r.quantity_at_risk,
            value_at_risk=r.value_at_risk, expected_units_sold=r.expected_units_sold,
            expected_loss_avoided=r.expected_loss_avoided, discount_pct=r.discount_pct,
            cost_price=batch.cost_price if batch else None,
            selling_price=product.selling_price, discounted_price=discounted,
            below_cost=bool(batch and discounted is not None and discounted < batch.cost_price),
            target_cell_id=r.target_cell_id, target_cell_code=cells.get(r.target_cell_id),
            bundle_product_id=r.bundle_product_id,
            bundle_product_name=products[r.bundle_product_id].name if r.bundle_product_id else None,
            target_branch_id=r.target_branch_id,
            target_branch_name=branches.get(r.target_branch_id),
            reason=r.reason, start_date=r.start_date, end_date=r.end_date,
            decided_by_name=names.get(r.decided_by), decided_at=r.decided_at,
            decision_note=r.decision_note, outcome_units_sold=r.outcome_units_sold,
            outcome_loss_avoided=r.outcome_loss_avoided, created_at=r.created_at,
        ))
    return output


@router.get("/recommendations")
def list_recommendations(
    ctx: Managers,
    branch_id: BranchQuery = None,
    status_filter: Annotated[list[RecommendationStatus] | None, Query(alias="status")] = None,
    type_filter: Annotated[RecommendationType | None, Query(alias="type")] = None,
) -> list[RecommendationOut]:
    """Ranked by value at risk, most costly first (FR-75)."""
    query = select(Recommendation).where(
        Recommendation.organisation_id == ctx.org_id,
        Recommendation.branch_id.in_(ctx.branches(branch_id)),
        Recommendation.status.in_(status_filter or [RecommendationStatus.PENDING]),
    )
    if type_filter:
        query = query.where(Recommendation.type == type_filter)
    items = ctx.db.scalars(
        query.order_by(Recommendation.value_at_risk.desc(), Recommendation.id).limit(500)
    ).all()
    return recommendation_outputs(ctx, list(items))


def add_task(ctx: Ctx, recommendation: Recommendation, title: str, details: str,
             target_cell_id: int | None = None) -> None:
    ctx.db.add(Task(
        organisation_id=ctx.org_id, branch_id=recommendation.branch_id, title=title,
        details=details, batch_id=recommendation.batch_id, target_cell_id=target_cell_id,
        recommendation_id=recommendation.id, status=TaskStatus.OPEN,
    ))
    notify.send(
        ctx.db, ctx.org_id, roles=notify.STOCK_TEAM, branch_id=recommendation.branch_id,
        kind="task", severity=Severity.INFO, title=f"New task: {title}", body=details,
        link="/tasks", dedupe_key=f"task:recommendation:{recommendation.id}",
    )


@router.post("/recommendations/{recommendation_id}/decision")
def decide_recommendation(
    recommendation_id: RowId, data: RecommendationDecision, ctx: Managers
) -> RecommendationOut:
    """Approve, edit or reject a recommendation (FR-73, UC-05)."""
    r = ctx.db.scalar(
        select(Recommendation)
        .where(Recommendation.id == recommendation_id, Recommendation.organisation_id == ctx.org_id)
        .with_for_update()
    )
    if r is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Recommendation not found.")
    ctx.check_branch(r.branch_id)
    if r.status is not RecommendationStatus.PENDING:
        raise conflict("This recommendation has already been decided.")
    r.decided_by = ctx.user.id
    r.decided_at = clock.now()
    r.decision_note = data.note
    if not data.approve:
        if not data.note:
            raise conflict("Give a reason for rejecting it.")
        r.status = RecommendationStatus.REJECTED
        audit.record(ctx.db, ctx.user, "recommendation_rejected", "recommendation", r.id,
                     new={"note": data.note})
        ctx.db.commit()
        return recommendation_outputs(ctx, [r])[0]

    product = ctx.db.get_one(Product, r.product_id)
    batch = ctx.db.get(Batch, r.batch_id) if r.batch_id else None
    r.start_date = data.start_date or clock.today()
    default_end = batch.expiry_date if batch and batch.expiry_date else r.start_date + timedelta(days=14)
    r.end_date = data.end_date or default_end
    if r.end_date < r.start_date:
        raise conflict("The end date must be on or after the start date.")
    if data.target_cell_id:
        r.target_cell_id = data.target_cell_id

    if r.type is RT.DISCOUNT:
        r.discount_pct = data.discount_pct or r.discount_pct
        promotion = Promotion(
            organisation_id=ctx.org_id, branch_id=r.branch_id,
            name=f"{r.discount_pct}% off {product.name}" + (" (this batch)" if batch else ""),
            type=PromotionType.PERCENT, product_id=product.id,
            batch_id=batch.id if batch else None, value=r.discount_pct,
            starts_at=datetime.combine(r.start_date, time.min, clock.KIGALI),
            ends_at=datetime.combine(r.end_date + timedelta(days=1), time.min, clock.KIGALI),
            status=PromotionStatus.ACTIVE, created_by=ctx.user.id, decided_by=ctx.user.id,
            recommendation_id=r.id,
        )
        check_promotion_limits(ctx, promotion, data.override_below_cost, data.override_reason)
        ctx.db.add(promotion)
        add_task(ctx, r, f"Re-price {product.name}",
                 f"Put {r.discount_pct}% discount labels on batch {r.batch_id or ''} from"
                 f" {r.start_date:%d/%m/%Y}.".replace("batch  ", "the product "))
    elif r.type is RT.BUNDLE and r.bundle_product_id:
        partner = ctx.db.get_one(Product, r.bundle_product_id)
        full = product.selling_price + partner.selling_price
        promotion = Promotion(
            organisation_id=ctx.org_id, branch_id=r.branch_id,
            name=f"Bundle: {product.name} + {partner.name}", type=PromotionType.BUNDLE,
            value=full - full * (data.discount_pct or 10) // 100,
            starts_at=datetime.combine(r.start_date, time.min, clock.KIGALI),
            ends_at=datetime.combine(r.end_date + timedelta(days=1), time.min, clock.KIGALI),
            status=PromotionStatus.ACTIVE, created_by=ctx.user.id, decided_by=ctx.user.id,
            recommendation_id=r.id,
        )
        ctx.db.add(promotion)
        ctx.db.flush()
        ctx.db.add_all([PromotionItem(promotion_id=promotion.id, product_id=product.id, quantity=1),
                        PromotionItem(promotion_id=promotion.id, product_id=partner.id, quantity=1)])
        add_task(ctx, r, f"Set up bundle: {product.name} + {partner.name}",
                 f"Place them together with a bundle price label of {promotion.value:,} RWF.")
    else:
        titles = {
            RT.MOVE: f"Move {product.name} to a better cell",
            RT.FEATURE_AT_CHECKOUT: f"Feature {product.name} at the checkout",
            RT.RETURN_TO_SUPPLIER: f"Return {product.name} to the supplier",
            RT.TRANSFER_BRANCH: f"Transfer {product.name} to another branch",
            RT.DONATE: f"Donate {product.name} before it expires",
            RT.DISPOSE: f"Dispose of expired {product.name}",
            RT.REDUCE_ORDER: f"Order less {product.name} next time",
        }
        add_task(ctx, r, titles[r.type], r.reason, r.target_cell_id)
    r.status = RecommendationStatus.APPROVED
    audit.record(ctx.db, ctx.user, "recommendation_approved", "recommendation", r.id,
                 new={"type": r.type, "discount_pct": r.discount_pct,
                      "start": r.start_date, "end": r.end_date, "note": data.note})
    ctx.db.commit()
    return recommendation_outputs(ctx, [r])[0]


@router.get("/recommendations/effectiveness")
def effectiveness(ctx: Managers, branch_id: BranchQuery = None) -> list[EffectivenessRow]:
    """Which strategies work best per category (FR-74)."""
    rows = ctx.db.execute(
        select(
            Category.name, Recommendation.type,
            func.count().filter(Recommendation.status.in_([RecommendationStatus.APPROVED, RecommendationStatus.COMPLETED])),
            func.count().filter(Recommendation.status == RecommendationStatus.COMPLETED),
            func.coalesce(func.sum(Recommendation.outcome_units_sold), 0),
            func.coalesce(func.sum(Recommendation.outcome_loss_avoided), 0),
        )
        .join(Product, Product.id == Recommendation.product_id)
        .join(Category, Category.id == Product.category_id)
        .where(Recommendation.organisation_id == ctx.org_id,
               Recommendation.branch_id.in_(ctx.branches(branch_id)))
        .group_by(Category.name, Recommendation.type)
        .order_by(Category.name)
    ).all()
    return [
        EffectivenessRow(category_name=c, type=t, approved=a, completed=d,
                         units_sold=int(u), loss_avoided=int(l))
        for c, t, a, d, u, l in rows if a
    ]


# ---------------------------------------------------------------- promotions


def check_promotion_limits(ctx: Ctx, promotion: Promotion, below_cost_ok: bool,
                           override_reason: str | None) -> None:
    """Keep discounts above cost (FR-72) and under the shop maximum (BR-08),
    unless a manager overrides with a reason."""
    if promotion.type not in (PromotionType.PERCENT, PromotionType.AMOUNT) or not promotion.product_id:
        return
    product = ctx.db.get_one(Product, promotion.product_id)
    price = product.selling_price
    off = price * promotion.value // 100 if promotion.type is PromotionType.PERCENT else promotion.value
    pct = off * 100 / price
    if pct > ctx.org.max_discount_pct:
        if not override_reason:
            raise conflict(
                f"This is {pct:.0f}% off, above the shop maximum of"
                f" {ctx.org.max_discount_pct}%. Give an override reason."
            )
        promotion.override_reason = override_reason
    if promotion.batch_id:
        cost = ctx.db.get_one(Batch, promotion.batch_id).cost_price
    else:
        cost = ctx.db.scalar(select(Batch.cost_price).where(Batch.product_id == product.id)
                             .order_by(Batch.id.desc()).limit(1))
    if cost and price - off < cost and not (below_cost_ok and (override_reason or promotion.override_reason)):
        raise conflict(
            f"The discounted price ({price - off} RWF) is below cost ({cost} RWF)."
            " A manager must override with a reason."
        )
    if cost and price - off < cost:
        promotion.override_reason = override_reason or promotion.override_reason


def promotion_outputs(ctx: Ctx, promotions: list[Promotion]) -> list[PromotionOut]:
    if not promotions:
        return []
    names = dict(ctx.db.execute(select(User.id, User.full_name).where(User.id.in_({p.created_by for p in promotions}))).all())
    items: dict[int, list] = {}
    for item, name in ctx.db.execute(
        select(PromotionItem, Product.name).join(Product, Product.id == PromotionItem.product_id)
        .where(PromotionItem.promotion_id.in_([p.id for p in promotions]))
    ):
        items.setdefault(item.promotion_id, []).append(
            {"product_id": item.product_id, "product_name": name, "quantity": item.quantity})
    products = {p.id: p for p in ctx.db.scalars(select(Product).where(Product.id.in_({p.product_id for p in promotions if p.product_id})))}
    now = clock.now()
    output = []
    for p in promotions:
        product = products.get(p.product_id)
        margin = None
        if product and p.type in (PromotionType.PERCENT, PromotionType.AMOUNT):
            off = product.selling_price * p.value // 100 if p.type is PromotionType.PERCENT else p.value
            cost = (ctx.db.get(Batch, p.batch_id).cost_price if p.batch_id else
                    ctx.db.scalar(select(Batch.cost_price).where(Batch.product_id == product.id).order_by(Batch.id.desc()).limit(1)))
            margin = None if cost is None else product.selling_price - off - cost
        output.append(PromotionOut(
            id=p.id, name=p.name, type=p.type, branch_id=p.branch_id, product_id=p.product_id,
            product_name=product.name if product else None, batch_id=p.batch_id, value=p.value,
            buy_quantity=p.buy_quantity, free_quantity=p.free_quantity,
            bundle=items.get(p.id, []), starts_at=p.starts_at, ends_at=p.ends_at,
            status=p.status, override_reason=p.override_reason,
            created_by_name=names.get(p.created_by, ""), recommendation_id=p.recommendation_id,
            is_live=p.status is PromotionStatus.ACTIVE and p.starts_at <= now and (p.ends_at is None or p.ends_at > now),
            margin_per_unit=margin,
        ))
    return output


@router.get("/promotions")
def list_promotions(ctx: AnyStaff, include_ended: bool = False) -> list[PromotionOut]:
    query = select(Promotion).where(
        Promotion.organisation_id == ctx.org_id,
        or_(Promotion.branch_id.is_(None), Promotion.branch_id.in_(ctx.branch_ids)),
    )
    if not include_ended:
        query = query.where(Promotion.status == PromotionStatus.ACTIVE,
                            or_(Promotion.ends_at.is_(None), Promotion.ends_at > clock.now()))
    promotions = ctx.db.scalars(query.order_by(Promotion.starts_at.desc()).limit(500)).all()
    return promotion_outputs(ctx, list(promotions))


@router.post("/promotions", status_code=status.HTTP_201_CREATED)
def add_promotion(data: PromotionRequest, ctx: Managers) -> PromotionOut:
    """Percentage off, amount off, buy X get Y, or bundle price, with dates (FR-77)."""
    if data.branch_id is not None:
        ctx.branch(data.branch_id)
    elif not ctx.covers_all_branches:
        raise conflict("Choose your branch for this promotion.")
    if data.product_id:
        find_product(ctx.db, ctx.org_id, data.product_id)
    if data.batch_id:
        batch = ctx.db.scalar(select(Batch).where(Batch.id == data.batch_id, Batch.organisation_id == ctx.org_id))
        if batch is None or batch.product_id != data.product_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Batch not found for this product.")
    starts = data.starts_at or clock.now()
    if data.ends_at is not None and data.ends_at <= starts:
        raise conflict("The end must be after the start.")
    promotion = Promotion(
        organisation_id=ctx.org_id, branch_id=data.branch_id, name=data.name, type=data.type,
        product_id=data.product_id if data.type is not PromotionType.BUNDLE else None,
        batch_id=data.batch_id, value=data.value, buy_quantity=data.buy_quantity,
        free_quantity=data.free_quantity, starts_at=starts, ends_at=data.ends_at,
        status=PromotionStatus.ACTIVE, created_by=ctx.user.id, decided_by=ctx.user.id,
    )
    check_promotion_limits(ctx, promotion, bool(data.override_reason), data.override_reason)
    ctx.db.add(promotion)
    ctx.db.flush()
    if data.type is PromotionType.BUNDLE:
        for product_id, quantity in data.bundle:
            find_product(ctx.db, ctx.org_id, product_id)
            if quantity < 1:
                raise conflict("Bundle quantities must be at least 1.")
            ctx.db.add(PromotionItem(promotion_id=promotion.id, product_id=product_id, quantity=quantity))
    audit.record(ctx.db, ctx.user, "promotion_added", "promotion", promotion.id,
                 new=data.model_dump())
    ctx.db.commit()
    return promotion_outputs(ctx, [promotion])[0]


@router.post("/promotions/{promotion_id}/end")
def end_promotion(promotion_id: RowId, ctx: Managers) -> PromotionOut:
    promotion = ctx.db.scalar(
        select(Promotion).where(Promotion.id == promotion_id, Promotion.organisation_id == ctx.org_id)
    )
    if promotion is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Promotion not found.")
    promotion.status = PromotionStatus.ENDED
    promotion.ends_at = min(promotion.ends_at or clock.now(), clock.now())
    audit.record(ctx.db, ctx.user, "promotion_ended", "promotion", promotion.id)
    ctx.db.commit()
    return promotion_outputs(ctx, [promotion])[0]


# ---------------------------------------------------------------- tasks


def task_outputs(ctx: Ctx, tasks: list[Task]) -> list[TaskOut]:
    cells = dict(ctx.db.execute(select(Cell.id, Cell.code).where(Cell.id.in_({t.target_cell_id for t in tasks if t.target_cell_id}))).all())
    names = dict(ctx.db.execute(select(User.id, User.full_name).where(User.id.in_({t.done_by for t in tasks if t.done_by}))).all())
    return [
        TaskOut(id=t.id, branch_id=t.branch_id, title=t.title, details=t.details,
                batch_id=t.batch_id, target_cell_id=t.target_cell_id,
                target_cell_code=cells.get(t.target_cell_id), recommendation_id=t.recommendation_id,
                status=t.status, done_by_name=names.get(t.done_by), done_at=t.done_at,
                created_at=t.created_at)
        for t in tasks
    ]


@router.get("/tasks")
def list_tasks(ctx: StockStaff, branch_id: BranchQuery = None,
               status_filter: Annotated[TaskStatus | None, Query(alias="status")] = TaskStatus.OPEN) -> list[TaskOut]:
    query = select(Task).where(Task.organisation_id == ctx.org_id, Task.branch_id.in_(ctx.branches(branch_id)))
    if status_filter:
        query = query.where(Task.status == status_filter)
    return task_outputs(ctx, list(ctx.db.scalars(query.order_by(Task.id.desc()).limit(300))))


@router.post("/tasks/{task_id}/done")
def complete_task(task_id: RowId, ctx: StockStaff) -> TaskOut:
    task = ctx.db.scalar(select(Task).where(Task.id == task_id, Task.organisation_id == ctx.org_id))
    if task is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Task not found.")
    ctx.check_branch(task.branch_id)
    task.status = TaskStatus.DONE
    task.done_by = ctx.user.id
    task.done_at = clock.now()
    audit.record(ctx.db, ctx.user, "task_done", "task", task.id)
    ctx.db.commit()
    return task_outputs(ctx, [task])[0]
