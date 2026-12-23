"""Forecast views, reorder suggestions and slow movers (3.9, 3.10)."""

import math
from datetime import date, timedelta
from typing import Annotated, Literal

import numpy as np
from fastapi import APIRouter, Query
from pydantic import BaseModel
from sqlalchemy import func, select

from app import clock, forecasting
from app.catalogue import find_product
from app.fields import RowId
from app.models import (
    Batch,
    Category,
    Confidence,
    Forecast,
    ForecastSummary,
    Product,
    SpecialDay,
    Supplier,
    supplier_products,
)
from app.scope import AnyStaff, BranchQuery, Ctx, Managers

router = APIRouter(prefix="/forecasts", tags=["forecasts"])


class ForecastRow(BaseModel):
    product_id: int
    product_code: str
    product_name: str
    category_name: str
    is_perishable: bool
    branch_id: int
    model: str
    history_days: int
    mape: float | None
    confidence: Confidence
    daily_average: float
    weekly_forecast: float
    stock: int
    days_of_stock: float | None
    sell_out_date: date | None  # when stock runs out at forecast speed
    slow_moving: bool
    low_stock: bool


class ChartPoint(BaseModel):
    day: date
    actual: float | None
    forecast: float | None
    backtest: float | None  # what the model would have said, for accuracy


class ForecastChart(BaseModel):
    product_id: int
    product_name: str
    branch_id: int
    model: str
    mape: float | None
    confidence: Confidence
    points: list[ChartPoint]
    weekly: list[dict]


class AtRiskRow(BaseModel):
    batch_id: int
    branch_id: int
    product_id: int
    product_name: str
    expiry_date: date
    days_left: int
    quantity: int
    expected_sales: float
    older_units: int
    quantity_at_risk: int
    value_at_risk: int


class ReorderRow(BaseModel):
    product_id: int
    product_name: str
    branch_id: int
    is_perishable: bool
    stock: int
    daily_average: float
    lead_time_days: int
    supplier_name: str | None
    demand_until_next_delivery: float
    suggested_quantity: int
    capped_for_shelf_life: bool
    reason: str


def summaries(ctx: Ctx, branch_ids: list[int]):
    return ctx.db.execute(
        select(ForecastSummary, Product, Category.name)
        .join(Product, Product.id == ForecastSummary.product_id)
        .join(Category, Category.id == Product.category_id)
        .where(ForecastSummary.organisation_id == ctx.org_id,
               ForecastSummary.branch_id.in_(branch_ids))
        .order_by(Product.name)
    ).all()


@router.get("")
def forecast_list(
    ctx: Managers,
    branch_id: BranchQuery = None,
    confidence: Confidence | None = None,
    flag: Literal["slow_moving", "low_stock"] | None = None,
) -> list[ForecastRow]:
    """Every product's forecast, accuracy and when its stock will run out."""
    rows = []
    today = clock.today()
    for branch in ctx.branches(branch_id):
        stock = forecasting.stock_on_hand(ctx.db, branch)
        for summary, product, category in summaries(ctx, [branch]):
            quantity = stock.get(product.id, 0)
            rate = summary.daily_average
            days = quantity / rate if rate > 0 else None
            row = ForecastRow(
                product_id=product.id, product_code=product.code, product_name=product.name,
                category_name=category, is_perishable=product.is_perishable, branch_id=branch,
                model=summary.model, history_days=summary.history_days, mape=summary.mape,
                confidence=summary.confidence, daily_average=round(rate, 2),
                weekly_forecast=round(rate * 7, 1), stock=quantity,
                days_of_stock=None if days is None else round(days, 1),
                sell_out_date=None if days is None or days > 3650 else today + timedelta(days=math.floor(days)),
                slow_moving=quantity > 0 and (days is None or days > ctx.org.slow_moving_days),
                low_stock=quantity < product.min_stock,
            )
            if confidence and row.confidence is not confidence:
                continue
            if flag == "slow_moving" and not row.slow_moving:
                continue
            if flag == "low_stock" and not row.low_stock:
                continue
            rows.append(row)
    return rows


@router.get("/at-risk")
def at_risk(ctx: Managers, branch_id: BranchQuery = None) -> list[AtRiskRow]:
    """Units of each perishable batch expected to be unsold at expiry (FR-65)."""
    allowed = set(ctx.branches(branch_id))
    return [
        AtRiskRow(
            batch_id=r.batch.id, branch_id=r.batch.branch_id, product_id=r.product.id,
            product_name=r.product.name, expiry_date=r.batch.expiry_date,
            days_left=r.days_left, quantity=r.batch.qty_remaining,
            expected_sales=round(r.expected, 1), older_units=r.older,
            quantity_at_risk=r.at_risk, value_at_risk=r.value_at_risk,
        )
        for r in sorted(forecasting.quantity_at_risk(ctx.db, ctx.org), key=lambda r: -r.value_at_risk)
        if r.batch.branch_id in allowed and r.at_risk > 0
    ]


@router.get("/reorder")
def reorder(ctx: Managers, branch_id: BranchQuery = None) -> list[ReorderRow]:
    """How much to order, from forecast demand, lead time and stock (FR-58).

    For perishable products the suggestion is limited to what can be sold within
    the product's usual shelf life, so new stock does not expire unsold.
    """
    rows = []
    for branch in ctx.branches(branch_id):
        stock = forecasting.stock_on_hand(ctx.db, branch)
        for summary, product, _ in summaries(ctx, [branch]):
            supplier = ctx.db.scalar(
                select(Supplier).join(supplier_products, supplier_products.c.supplier_id == Supplier.id)
                .where(supplier_products.c.product_id == product.id, Supplier.is_active)
                .order_by(Supplier.lead_time_days).limit(1)
            )
            lead = supplier.lead_time_days if supplier else 7
            cover = lead + 7  # until the next delivery, plus a week of selling
            rate = summary.daily_average
            demand = rate * cover
            on_hand = stock.get(product.id, 0)
            need = demand + product.min_stock - on_hand
            if need <= 0:
                continue
            suggested = math.ceil(need)
            capped = False
            reason = (f"Forecast {demand:.0f} units over {cover} days (lead time {lead} + 7),"
                      f" minimum stock {product.min_stock}, {on_hand} in stock.")
            if product.is_perishable:
                life = ctx.db.scalar(
                    select(func.percentile_cont(0.5).within_group(Batch.expiry_date - Batch.received_date))
                    .where(Batch.product_id == product.id, Batch.expiry_date.isnot(None))
                )
                if life:
                    sellable = math.floor(rate * float(life)) - on_hand
                    if sellable < suggested:
                        suggested = max(sellable, 0)
                        capped = True
                        reason += f" Limited to what sells within its usual {int(life)}-day shelf life."
            if suggested <= 0:
                continue
            rows.append(ReorderRow(
                product_id=product.id, product_name=product.name, branch_id=branch,
                is_perishable=product.is_perishable, stock=on_hand,
                daily_average=round(rate, 2), lead_time_days=lead,
                supplier_name=supplier.name if supplier else None,
                demand_until_next_delivery=round(demand, 1), suggested_quantity=suggested,
                capped_for_shelf_life=capped, reason=reason,
            ))
    return sorted(rows, key=lambda r: r.stock / max(r.daily_average, 0.01))


@router.get("/{product_id}")
def forecast_chart(
    product_id: RowId, ctx: Managers, branch_id: BranchQuery = None,
    days_back: Annotated[int, Query(ge=14, le=365)] = 56,
) -> ForecastChart:
    """Actual against forecast sales for a product (FR-66, UC-08)."""
    product = find_product(ctx.db, ctx.org_id, product_id)
    branch = ctx.branch(branch_id) if branch_id or len(ctx.branch_ids) == 1 else ctx.branch_ids[0]
    today = clock.today()
    start = today - timedelta(days=days_back)
    sales = forecasting.daily_sales(ctx.db, ctx.org_id, branch, start).get(product.id, {})
    actual = np.array([sales.get(start + timedelta(days=i), 0.0) for i in range(days_back)])
    summary = ctx.db.scalar(
        select(ForecastSummary).where(ForecastSummary.branch_id == branch,
                                      ForecastSummary.product_id == product.id)
    )
    future = dict(ctx.db.execute(
        select(Forecast.day, Forecast.quantity).where(
            Forecast.branch_id == branch, Forecast.product_id == product.id)
    ).all())

    # Re-run the model on older history to show what it predicted for the last weeks.
    backtest: dict[date, float] = {}
    first = forecasting.first_sale_days(ctx.db, ctx.org_id, branch).get(product.id)
    if first is not None:
        full_start = max(first, today - timedelta(days=forecasting.HISTORY))
        all_sales = forecasting.daily_sales(ctx.db, ctx.org_id, branch, full_start).get(product.id, {})
        n = (today - full_start).days
        history = np.array([all_sales.get(full_start + timedelta(days=i), 0.0) for i in range(n)])
        span = min(28, days_back)
        if len(history) > span + 7:
            special = set(ctx.db.scalars(select(SpecialDay.day).where(SpecialDay.organisation_id == ctx.org_id)))
            result = forecasting.forecast_series(history[:-span], full_start, special, None)
            for i in range(span):
                backtest[today - timedelta(days=span - i)] = max(0.0, float(result.values[i]))

    points = [
        ChartPoint(day=start + timedelta(days=i), actual=float(actual[i]), forecast=None,
                   backtest=backtest.get(start + timedelta(days=i)))
        for i in range(days_back)
    ] + [
        ChartPoint(day=day, actual=None, forecast=round(value, 2), backtest=None)
        for day, value in sorted(future.items())
    ]
    weekly = []
    days = sorted(future)
    for week in range(0, len(days), 7):
        chunk = days[week:week + 7]
        weekly.append({"week_start": chunk[0], "quantity": round(sum(future[d] for d in chunk), 1)})
    return ForecastChart(
        product_id=product.id, product_name=product.name, branch_id=branch,
        model=summary.model if summary else "Not forecast yet",
        mape=summary.mape if summary else None,
        confidence=summary.confidence if summary else Confidence.NOT_ENOUGH_DATA,
        points=points, weekly=weekly,
    )
