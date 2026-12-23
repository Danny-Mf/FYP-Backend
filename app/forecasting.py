"""Sales forecasting (section 3.10, Appendix A).

The model for each product depends on how much daily sales history it has:
  under 4 weeks   7-day moving average (category average for new products)
  4 to 8 weeks    simple exponential smoothing
  over 8 weeks    Holt-Winters with weekly seasonality, or linear regression on
                  day of week, month end and special days, whichever had the
                  lower MAPE over the last 4 weeks.
"""

import warnings
from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app import clock
from app.models import (
    Batch,
    Branch,
    Confidence,
    Forecast,
    ForecastSummary,
    Organisation,
    Product,
    Sale,
    SaleItem,
    SaleStatus,
    SalesHistory,
    SpecialDay,
)

HORIZON = 28  # days ahead (FR-63: the next 4 weeks)
BACKTEST = 28  # days used to measure accuracy
HISTORY = 365  # days of history used


@dataclass
class Result:
    model: str
    values: np.ndarray  # forecast for each of the next HORIZON days
    mape: float | None
    history_days: int


def mape(actual: np.ndarray, forecast: np.ndarray) -> float | None:
    """Mean absolute percentage error, leaving out days with no sales (Appendix A)."""
    mask = actual > 0
    if not mask.any():
        return None
    return float(np.mean(np.abs((actual[mask] - forecast[mask]) / actual[mask])) * 100)


def confidence(value: float | None) -> Confidence:
    if value is None:
        return Confidence.NOT_ENOUGH_DATA
    if value <= 15:
        return Confidence.HIGH
    if value <= 30:
        return Confidence.MEDIUM
    return Confidence.LOW


# ---------------------------------------------------------------- models


def moving_average(history: np.ndarray, days: int) -> np.ndarray:
    window = history[-7:] if len(history) else np.zeros(1)
    return np.full(days, float(window.mean()))


def exponential_smoothing(history: np.ndarray, days: int) -> np.ndarray:
    from statsmodels.tsa.holtwinters import SimpleExpSmoothing

    fit = SimpleExpSmoothing(history, initialization_method="estimated").fit()
    return np.asarray(fit.forecast(days))


def holt_winters(history: np.ndarray, days: int) -> np.ndarray:
    from statsmodels.tsa.holtwinters import ExponentialSmoothing

    fit = ExponentialSmoothing(
        history,
        trend="add",
        damped_trend=True,
        seasonal="add",
        seasonal_periods=7,
        initialization_method="estimated",
    ).fit()
    return np.asarray(fit.forecast(days))


def features(days: list[date], special: set[date], start: int) -> np.ndarray:
    """Day of week, month end, special day and trend, for linear regression."""
    rows = []
    for index, day in enumerate(days):
        week = [1.0 if day.weekday() == k else 0.0 for k in range(6)]
        next_month = (day.replace(day=28) + timedelta(days=4)).replace(day=1)
        month_end = 1.0 if (next_month - day).days <= 3 or day.day <= 2 else 0.0
        rows.append([1.0, *week, month_end, 1.0 if day in special else 0.0, start + index])
    return np.array(rows)


def regression(history: np.ndarray, days: list[date], future: list[date], special: set[date]):
    x = features(days, special, 0)
    coefficients, *_ = np.linalg.lstsq(x, history, rcond=None)
    return features(future, special, len(days)) @ coefficients


def forecast_series(
    history: np.ndarray, first_day: date, special: set[date], fallback: float | None
) -> Result:
    """Pick and run the model for one product (FR-64)."""
    n = len(history)
    future = [first_day + timedelta(days=n + i) for i in range(HORIZON)]
    if n == 0:
        values = np.full(HORIZON, fallback or 0.0)
        return Result("Category average (new product)", values, None, 0)

    def backtest(run) -> float | None:
        if n <= BACKTEST + 7:
            return None
        try:
            return mape(history[-BACKTEST:], np.clip(run(history[:-BACKTEST], BACKTEST), 0, None))
        except Exception:  # noqa: BLE001 - a model that fails is simply not chosen
            return None

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        if n < 28:
            return Result("7-day moving average", moving_average(history, HORIZON),
                          backtest(moving_average), n)
        if n <= 56:
            try:
                values = exponential_smoothing(history, HORIZON)
            except Exception:  # noqa: BLE001
                return Result("7-day moving average", moving_average(history, HORIZON),
                              backtest(moving_average), n)
            return Result("Simple exponential smoothing", values,
                          backtest(exponential_smoothing), n)

        days = [first_day + timedelta(days=i) for i in range(n)]

        def run_regression(part: np.ndarray, count: int) -> np.ndarray:
            part_days = days[: len(part)]
            ahead = [part_days[-1] + timedelta(days=i + 1) for i in range(count)]
            return regression(part, part_days, ahead, special)

        candidates = []
        for name, run in [
            ("Holt-Winters (weekly seasonality)", holt_winters),
            ("Linear regression (day of week, month end, holidays)", run_regression),
        ]:
            error = backtest(run)
            try:
                values = run(history, HORIZON)
            except Exception:  # noqa: BLE001
                continue
            candidates.append((error if error is not None else float("inf"), name, values, error))
        if not candidates:
            return Result("7-day moving average", moving_average(history, HORIZON), None, n)
        _, name, values, error = min(candidates, key=lambda c: c[0])
        return Result(name, values, error, n)


# ---------------------------------------------------------------- data


def daily_sales(db: Session, organisation_id: int, branch_id: int, since: date):
    """Units sold per product per local day, after returns."""
    day = clock.local_date(Sale.sold_at)
    rows = db.execute(
        select(SaleItem.product_id, day, func.sum(SaleItem.quantity - SaleItem.returned_quantity))
        .join(Sale, Sale.id == SaleItem.sale_id)
        .where(
            Sale.organisation_id == organisation_id,
            Sale.branch_id == branch_id,
            Sale.status != SaleStatus.VOIDED,
            day >= since,
        )
        .group_by(SaleItem.product_id, day)
    )
    sales: dict[int, dict[date, float]] = {}
    for product_id, sold_on, quantity in rows:
        sales.setdefault(product_id, {})[sold_on] = float(quantity)
    # Sales from before the shop used the system, imported from Excel.
    for product_id, sold_on, quantity in db.execute(
        select(SalesHistory.product_id, SalesHistory.day, SalesHistory.quantity).where(
            SalesHistory.organisation_id == organisation_id,
            SalesHistory.branch_id == branch_id,
            SalesHistory.day >= since,
        )
    ):
        days = sales.setdefault(product_id, {})
        days[sold_on] = days.get(sold_on, 0.0) + float(quantity)
    return sales


def first_sale_days(db: Session, organisation_id: int, branch_id: int) -> dict[int, date]:
    day = clock.local_date(func.min(Sale.sold_at))
    firsts = dict(
        db.execute(
            select(SaleItem.product_id, day)
            .join(Sale, Sale.id == SaleItem.sale_id)
            .where(Sale.organisation_id == organisation_id, Sale.branch_id == branch_id)
            .group_by(SaleItem.product_id)
        ).all()
    )
    for product_id, first in db.execute(
        select(SalesHistory.product_id, func.min(SalesHistory.day))
        .where(SalesHistory.organisation_id == organisation_id, SalesHistory.branch_id == branch_id)
        .group_by(SalesHistory.product_id)
    ):
        firsts[product_id] = min(first, firsts.get(product_id, first))
    return firsts


def run_forecasts(db: Session, org: Organisation, today: date | None = None) -> int:
    """Forecast every active product in every branch (FR-63). Returns how many."""
    today = today or clock.today()
    yesterday = today - timedelta(days=1)
    since = today - timedelta(days=HISTORY)
    special = set(
        db.scalars(select(SpecialDay.day).where(SpecialDay.organisation_id == org.id))
    )
    products = db.scalars(
        select(Product).where(Product.organisation_id == org.id, Product.is_active)
    ).all()
    branches = db.scalars(
        select(Branch.id).where(Branch.organisation_id == org.id, Branch.is_active)
    ).all()
    done = 0
    for branch_id in branches:
        sales = daily_sales(db, org.id, branch_id, since)
        firsts = first_sale_days(db, org.id, branch_id)
        results: dict[int, Result] = {}
        new_products = []
        for product in products:
            first = firsts.get(product.id)
            if first is None:
                new_products.append(product)
                continue
            start = max(first, since)
            n = (yesterday - start).days + 1
            if n <= 0:
                new_products.append(product)
                continue
            by_day = sales.get(product.id, {})
            history = np.array(
                [by_day.get(start + timedelta(days=i), 0.0) for i in range(n)]
            )
            results[product.id] = forecast_series(history, start, special, None)

        # Brand-new products use the average daily sales of their category.
        category_rates: dict[int, list[float]] = {}
        for product in products:
            if product.id in results:
                category_rates.setdefault(product.category_id, []).append(
                    float(np.mean(results[product.id].values))
                )
        for product in new_products:
            rates = category_rates.get(product.category_id)
            fallback = float(np.mean(rates)) if rates else 0.0
            results[product.id] = forecast_series(np.array([]), today, special, fallback)

        db.execute(
            delete(Forecast).where(Forecast.organisation_id == org.id, Forecast.branch_id == branch_id)
        )
        db.execute(
            delete(ForecastSummary).where(
                ForecastSummary.organisation_id == org.id, ForecastSummary.branch_id == branch_id
            )
        )
        forecast_rows, summaries = [], []
        for product_id, result in results.items():
            values = np.clip(np.nan_to_num(result.values, nan=0.0), 0, None)
            forecast_rows += [
                {
                    "organisation_id": org.id,
                    "branch_id": branch_id,
                    "product_id": product_id,
                    "day": today + timedelta(days=i),
                    "quantity": round(float(v), 3),
                }
                for i, v in enumerate(values)
            ]
            summaries.append(
                ForecastSummary(
                    organisation_id=org.id,
                    branch_id=branch_id,
                    product_id=product_id,
                    model=result.model,
                    history_days=result.history_days,
                    mape=None if result.mape is None else round(result.mape, 2),
                    confidence=confidence(result.mape),
                    daily_average=round(float(values.mean()), 4),
                )
            )
        if forecast_rows:
            db.execute(Forecast.__table__.insert(), forecast_rows)
        db.add_all(summaries)
        db.flush()
        done += len(results)
    return done


# ---------------------------------------------------------------- uses


def expected_sales(
    db: Session, branch_id: int, product_id: int, start: date, end: date
) -> float:
    """Forecast units sold from start to end, both included."""
    if end < start:
        return 0.0
    rows = dict(
        db.execute(
            select(Forecast.day, Forecast.quantity).where(
                Forecast.branch_id == branch_id,
                Forecast.product_id == product_id,
                Forecast.day >= start,
                Forecast.day <= end,
            )
        ).all()
    )
    summary = db.scalar(
        select(ForecastSummary.daily_average).where(
            ForecastSummary.branch_id == branch_id, ForecastSummary.product_id == product_id
        )
    )
    total = 0.0
    day = start
    while day <= end:  # beyond the 4-week forecast, use its daily average
        total += rows.get(day, summary or 0.0)
        day += timedelta(days=1)
    return total


@dataclass
class RiskResult:
    batch: Batch
    product: Product
    days_left: int
    expected: float  # forecast sales until expiry
    older: int  # units in batches that expire earlier
    at_risk: int
    value_at_risk: int


def quantity_at_risk(db: Session, org: Organisation, today: date | None = None) -> list[RiskResult]:
    """Units expected to be unsold on each perishable batch's expiry date (FR-65).

    Q_risk = max(0, Q_remaining - max(0, sum of forecast to expiry - Q_older)).
    """
    today = today or clock.today()
    batches = db.execute(
        select(Batch, Product)
        .join(Product, Product.id == Batch.product_id)
        .where(
            Batch.organisation_id == org.id,
            Batch.qty_remaining > 0,
            Batch.expiry_date.isnot(None),
            Batch.expiry_date >= today,
        )
        .order_by(Batch.branch_id, Batch.product_id, Batch.expiry_date, Batch.id)
    ).all()
    results = []
    older: dict[tuple[int, int], int] = {}
    for batch, product in batches:
        key = (batch.branch_id, product.id)
        expected = expected_sales(db, batch.branch_id, product.id, today, batch.expiry_date)
        before = older.get(key, 0)
        sold_from_this = max(0.0, expected - before)
        at_risk = max(0, batch.qty_remaining - int(round(sold_from_this)))
        results.append(
            RiskResult(
                batch=batch, product=product,
                days_left=(batch.expiry_date - today).days,
                expected=expected, older=before, at_risk=at_risk,
                value_at_risk=at_risk * batch.cost_price,
            )
        )
        older[key] = before + batch.qty_remaining
    return results


def stock_on_hand(db: Session, branch_id: int) -> dict[int, int]:
    return {
        product_id: int(total)
        for product_id, total in db.execute(
            select(Batch.product_id, func.sum(Batch.qty_remaining))
            .where(Batch.branch_id == branch_id, Batch.qty_remaining > 0)
            .group_by(Batch.product_id)
        )
    }
