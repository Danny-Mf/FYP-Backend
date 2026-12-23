"""Reports for any date range, viewable and exportable to Excel and PDF (FR-91, FR-92)."""

import io
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import case, func, select

from app import clock, forecasting
from app.models import (
    ApprovalStatus,
    Batch,
    BatchLocation,
    Branch,
    Category,
    Cell,
    CountLine,
    CountStatus,
    CustomerReturn,
    Delivery,
    ForecastSummary,
    PriceChange,
    PriceChangeStatus,
    Product,
    Recommendation,
    RecommendationStatus,
    ReturnStatus,
    Sale,
    SaleItem,
    SaleStatus,
    ShelfRow,
    StockCount,
    StockRemoval,
    Supplier,
    User,
    Zone,
)
from app.pricing import VAT_RATE
from app.scope import BranchQuery, Ctx, require, ALL_STAFF, MANAGERS, STOCK_STAFF
from fastapi import Depends

router = APIRouter(prefix="/reports", tags=["reports"])

ColumnType = Literal["text", "int", "money", "date", "pct", "number"]


class Column(BaseModel):
    key: str
    label: str
    type: ColumnType = "text"


class ReportData(BaseModel):
    key: str
    title: str
    description: str
    date_from: date | None
    date_to: date | None
    columns: list[Column]
    rows: list[dict]
    totals: dict | None = None
    generated_at: datetime


class ReportInfo(BaseModel):
    key: str
    title: str
    description: str
    uses_dates: bool
    stock_report: bool


@dataclass
class Report:
    title: str
    description: str
    build: Callable
    uses_dates: bool = True
    stock_report: bool = False  # stock keepers may see these (permission matrix)


def local_day(column):
    return clock.local_date(column)


def vat_of(amount_column, applicable_column):
    return case((applicable_column, func.round(amount_column * VAT_RATE / (100.0 + VAT_RATE))), else_=0)


def sold_lines(ctx: Ctx, branch_ids, start, end):
    return (
        SaleItem.sale_id == Sale.id,
        Sale.organisation_id == ctx.org_id,
        Sale.branch_id.in_(branch_ids),
        Sale.status != SaleStatus.VOIDED,
        local_day(Sale.sold_at) >= start,
        local_day(Sale.sold_at) <= end,
    )


def sales_by(ctx, branch_ids, start, end, group_column, label_column, label):
    rows = ctx.db.execute(
        select(
            label_column,
            func.count(func.distinct(Sale.id)),
            func.sum(SaleItem.quantity),
            func.sum(SaleItem.quantity * SaleItem.unit_price),
            func.sum(SaleItem.discount),
            func.sum(SaleItem.line_total),
            func.sum(vat_of(SaleItem.line_total, SaleItem.vat_applicable)),
        )
        .select_from(SaleItem)
        .join(Sale, Sale.id == SaleItem.sale_id)
        .join(Product, Product.id == SaleItem.product_id)
        .join(Category, Category.id == Product.category_id)
        .join(User, User.id == Sale.cashier_id)
        .where(*sold_lines(ctx, branch_ids, start, end))
        .group_by(group_column, label_column)
        .order_by(func.sum(SaleItem.line_total).desc())
    ).all()
    columns = [
        Column(key="name", label=label), Column(key="sales", label="Sales", type="int"),
        Column(key="units", label="Units", type="int"), Column(key="gross", label="Before discounts", type="money"),
        Column(key="discounts", label="Discounts", type="money"), Column(key="total", label="Total (incl. VAT)", type="money"),
        Column(key="vat", label="VAT", type="money"), Column(key="net", label="Net of VAT", type="money"),
    ]
    data = [
        {"name": n, "sales": int(s), "units": int(u), "gross": int(g), "discounts": int(d),
         "total": int(t), "vat": int(v), "net": int(t) - int(v)}
        for n, s, u, g, d, t, v in rows
    ]
    return columns, data, totals(data, ["units", "gross", "discounts", "total", "vat", "net"])


def totals(rows: list[dict], keys: list[str]) -> dict:
    return {key: sum(row.get(key) or 0 for row in rows) for key in keys}


def sales_by_payment(ctx, branch_ids, start, end):
    rows = ctx.db.execute(
        select(Sale.payment_method, func.count(), func.sum(Sale.total), func.sum(Sale.vat_total))
        .where(Sale.organisation_id == ctx.org_id, Sale.branch_id.in_(branch_ids),
               Sale.status != SaleStatus.VOIDED, local_day(Sale.sold_at) >= start,
               local_day(Sale.sold_at) <= end)
        .group_by(Sale.payment_method)
    ).all()
    data = [{"name": m.value, "sales": int(c), "total": int(t), "vat": int(v), "net": int(t) - int(v)}
            for m, c, t, v in rows]
    return ([Column(key="name", label="Payment method"), Column(key="sales", label="Sales", type="int"),
             Column(key="total", label="Total (incl. VAT)", type="money"), Column(key="vat", label="VAT", type="money"),
             Column(key="net", label="Net of VAT", type="money")],
            data, totals(data, ["sales", "total", "vat", "net"]))


def sales_by_day(ctx, branch_ids, start, end):
    rows = ctx.db.execute(
        select(local_day(Sale.sold_at), func.count(), func.sum(Sale.subtotal), func.sum(Sale.discount_total),
               func.sum(Sale.total), func.sum(Sale.vat_total))
        .where(Sale.organisation_id == ctx.org_id, Sale.branch_id.in_(branch_ids),
               Sale.status != SaleStatus.VOIDED, local_day(Sale.sold_at) >= start,
               local_day(Sale.sold_at) <= end)
        .group_by(local_day(Sale.sold_at)).order_by(local_day(Sale.sold_at))
    ).all()
    data = [{"day": d, "sales": int(c), "gross": int(g), "discounts": int(x), "total": int(t),
             "vat": int(v), "net": int(t) - int(v)} for d, c, g, x, t, v in rows]
    return ([Column(key="day", label="Day", type="date"), Column(key="sales", label="Sales", type="int"),
             Column(key="gross", label="Before discounts", type="money"), Column(key="discounts", label="Discounts", type="money"),
             Column(key="total", label="Total (incl. VAT)", type="money"), Column(key="vat", label="VAT", type="money"),
             Column(key="net", label="Net of VAT", type="money")],
            data, totals(data, ["sales", "gross", "discounts", "total", "vat", "net"]))


def stock_on_hand(ctx, branch_ids, start, end):
    rows = ctx.db.execute(
        select(Branch.name, Zone.name, Cell.code, Product.code, Product.name, Batch.id,
               Batch.expiry_date, BatchLocation.quantity, Batch.cost_price, Product.selling_price)
        .select_from(BatchLocation)
        .join(Batch, Batch.id == BatchLocation.batch_id)
        .join(Product, Product.id == Batch.product_id)
        .join(Cell, Cell.id == BatchLocation.cell_id)
        .join(ShelfRow, ShelfRow.id == Cell.row_id)
        .join(Zone, Zone.id == ShelfRow.zone_id)
        .join(Branch, Branch.id == Batch.branch_id)
        .where(Batch.organisation_id == ctx.org_id, Batch.branch_id.in_(branch_ids), BatchLocation.quantity > 0)
        .order_by(Branch.name, Cell.code, Product.name)
    ).all()
    data = [{"branch": b, "zone": z, "cell": c, "code": pc, "product": p, "batch": bid,
             "expiry": e, "quantity": q, "value_cost": q * cost, "value_retail": q * price}
            for b, z, c, pc, p, bid, e, q, cost, price in rows]
    return ([Column(key="branch", label="Branch"), Column(key="zone", label="Zone"), Column(key="cell", label="Cell"),
             Column(key="code", label="Product ID"), Column(key="product", label="Product"),
             Column(key="batch", label="Batch", type="int"), Column(key="expiry", label="Expiry", type="date"),
             Column(key="quantity", label="Quantity", type="int"), Column(key="value_cost", label="Value at cost", type="money"),
             Column(key="value_retail", label="Value at selling price", type="money")],
            data, totals(data, ["quantity", "value_cost", "value_retail"]))


def stock_value(ctx, branch_ids, start, end):
    """Stock value at cost and at selling price by category and zone (FR-62)."""
    rows = ctx.db.execute(
        select(Category.name, Zone.name, func.sum(BatchLocation.quantity),
               func.sum(BatchLocation.quantity * Batch.cost_price),
               func.sum(BatchLocation.quantity * Product.selling_price))
        .select_from(BatchLocation)
        .join(Batch, Batch.id == BatchLocation.batch_id)
        .join(Product, Product.id == Batch.product_id)
        .join(Category, Category.id == Product.category_id)
        .join(Cell, Cell.id == BatchLocation.cell_id)
        .join(ShelfRow, ShelfRow.id == Cell.row_id)
        .join(Zone, Zone.id == ShelfRow.zone_id)
        .where(Batch.organisation_id == ctx.org_id, Batch.branch_id.in_(branch_ids))
        .group_by(Category.name, Zone.name).order_by(Category.name, Zone.name)
    ).all()
    data = [{"category": c, "zone": z, "quantity": int(q), "value_cost": int(v), "value_retail": int(r),
             "margin": int(r) - int(v)} for c, z, q, v, r in rows]
    return ([Column(key="category", label="Category"), Column(key="zone", label="Zone"),
             Column(key="quantity", label="Units", type="int"), Column(key="value_cost", label="Value at cost", type="money"),
             Column(key="value_retail", label="Value at selling price", type="money"),
             Column(key="margin", label="Potential margin", type="money")],
            data, totals(data, ["quantity", "value_cost", "value_retail", "margin"]))


def expiry_status(ctx, branch_ids, start, end):
    today = clock.today()
    rows = ctx.db.execute(
        select(Product.name, Batch.id, Batch.status, Batch.expiry_date, Batch.qty_remaining, Batch.cost_price)
        .join(Product, Product.id == Batch.product_id)
        .where(Batch.organisation_id == ctx.org_id, Batch.branch_id.in_(branch_ids),
               Batch.qty_remaining > 0)
        .order_by(Batch.expiry_date.asc().nulls_last(), Product.name)
    ).all()
    data = [{"product": p, "batch": b, "status": s.value.replace("_", " "), "expiry": e,
             "days_left": (e - today).days if e else None, "quantity": q, "value": q * c}
            for p, b, s, e, q, c in rows]
    return ([Column(key="product", label="Product"), Column(key="batch", label="Batch", type="int"),
             Column(key="status", label="Status"), Column(key="expiry", label="Expiry", type="date"),
             Column(key="days_left", label="Days left", type="int"), Column(key="quantity", label="Quantity", type="int"),
             Column(key="value", label="Value at cost", type="money")],
            data, totals(data, ["quantity", "value"]))


def losses(ctx, branch_ids, start, end):
    rows = ctx.db.execute(
        select(StockRemoval.removal_date, StockRemoval.type, Product.name, StockRemoval.quantity,
               StockRemoval.reason, StockRemoval.method, StockRemoval.credit_value, StockRemoval.loss_value,
               Batch.expiry_date)
        .join(Batch, Batch.id == StockRemoval.batch_id)
        .join(Product, Product.id == Batch.product_id)
        .where(StockRemoval.organisation_id == ctx.org_id, StockRemoval.branch_id.in_(branch_ids),
               StockRemoval.status == ApprovalStatus.APPROVED,
               StockRemoval.removal_date >= start, StockRemoval.removal_date <= end)
        .order_by(StockRemoval.removal_date)
    ).all()
    data = [{"day": d, "type": ("expired " if e and e < d else "") + t.value.replace("_", " "),
             "product": p, "quantity": q, "reason": r, "method": m.value if m else "",
             "credit": c, "loss": l} for d, t, p, q, r, m, c, l, e in rows]
    return ([Column(key="day", label="Date", type="date"), Column(key="type", label="Type"),
             Column(key="product", label="Product"), Column(key="quantity", label="Quantity", type="int"),
             Column(key="reason", label="Reason"), Column(key="method", label="Method"),
             Column(key="credit", label="Supplier credit", type="money"), Column(key="loss", label="Loss at cost", type="money")],
            data, totals(data, ["quantity", "credit", "loss"]))


def strategy_results(ctx, branch_ids, start, end):
    rows = ctx.db.execute(
        select(Recommendation.created_at, Product.name, Recommendation.type, Recommendation.status,
               Recommendation.discount_pct, Recommendation.quantity_at_risk, Recommendation.value_at_risk,
               Recommendation.expected_loss_avoided, Recommendation.outcome_units_sold,
               Recommendation.outcome_loss_avoided)
        .join(Product, Product.id == Recommendation.product_id)
        .where(Recommendation.organisation_id == ctx.org_id, Recommendation.branch_id.in_(branch_ids),
               Recommendation.status.in_([RecommendationStatus.APPROVED, RecommendationStatus.COMPLETED,
                                          RecommendationStatus.REJECTED]),
               local_day(Recommendation.created_at) >= start, local_day(Recommendation.created_at) <= end)
        .order_by(Recommendation.created_at)
    ).all()
    data = [{"day": c.date(), "product": p, "strategy": t.value.replace("_", " "), "status": s.value,
             "discount": d, "at_risk": q, "value_at_risk": v, "expected_saving": x,
             "units_sold": u, "loss_avoided": l} for c, p, t, s, d, q, v, x, u, l in rows]
    return ([Column(key="day", label="Created", type="date"), Column(key="product", label="Product"),
             Column(key="strategy", label="Strategy"), Column(key="status", label="Status"),
             Column(key="discount", label="Discount %", type="int"), Column(key="at_risk", label="Units at risk", type="int"),
             Column(key="value_at_risk", label="Value at risk", type="money"),
             Column(key="expected_saving", label="Expected loss avoided", type="money"),
             Column(key="units_sold", label="Units sold", type="int"), Column(key="loss_avoided", label="Loss avoided", type="money")],
            data, totals(data, ["value_at_risk", "expected_saving", "units_sold", "loss_avoided"]))


def slow_moving(ctx, branch_ids, start, end):
    data = []
    for branch in branch_ids:
        stock = forecasting.stock_on_hand(ctx.db, branch)
        for summary, product in ctx.db.execute(
            select(ForecastSummary, Product).join(Product, Product.id == ForecastSummary.product_id)
            .where(ForecastSummary.branch_id == branch)
        ):
            quantity = stock.get(product.id, 0)
            days = quantity / summary.daily_average if summary.daily_average > 0 else None
            if quantity and (days is None or days > ctx.org.slow_moving_days):
                data.append({"product": product.name, "perishable": "Yes" if product.is_perishable else "No",
                             "stock": quantity, "daily": round(summary.daily_average, 2),
                             "days": None if days is None else round(days)})
    data.sort(key=lambda r: -(r["days"] or 10**9))
    return ([Column(key="product", label="Product"), Column(key="perishable", label="Perishable"),
             Column(key="stock", label="Stock", type="int"), Column(key="daily", label="Forecast per day", type="number"),
             Column(key="days", label="Days to sell (blank: no sales)", type="int")], data, None)


def restock_history(ctx, branch_ids, start, end):
    rows = ctx.db.execute(
        select(Batch.received_date, Delivery.note_number, Supplier.name, Product.name, Batch.qty_received,
               Batch.cost_price, Batch.expiry_date, User.full_name)
        .join(Product, Product.id == Batch.product_id)
        .outerjoin(Delivery, Delivery.id == Batch.delivery_id)
        .outerjoin(Supplier, Supplier.id == Batch.supplier_id)
        .join(User, User.id == Batch.received_by)
        .where(Batch.organisation_id == ctx.org_id, Batch.branch_id.in_(branch_ids),
               Batch.received_date >= start, Batch.received_date <= end)
        .order_by(Batch.received_date, Batch.id)
    ).all()
    data = [{"day": d, "note": n, "supplier": s, "product": p, "quantity": q, "cost": c,
             "value": q * c, "expiry": e, "by": u} for d, n, s, p, q, c, e, u in rows]
    return ([Column(key="day", label="Received", type="date"), Column(key="note", label="Delivery note"),
             Column(key="supplier", label="Supplier"), Column(key="product", label="Product"),
             Column(key="quantity", label="Quantity", type="int"), Column(key="cost", label="Unit cost", type="money"),
             Column(key="value", label="Value", type="money"), Column(key="expiry", label="Expiry", type="date"),
             Column(key="by", label="Received by")], data, totals(data, ["quantity", "value"]))


def price_changes(ctx, branch_ids, start, end):
    rows = ctx.db.execute(
        select(PriceChange.applied_at, Product.name, PriceChange.old_price, PriceChange.new_price,
               PriceChange.reason, User.full_name)
        .join(Product, Product.id == PriceChange.product_id)
        .join(User, User.id == PriceChange.requested_by)
        .where(PriceChange.organisation_id == ctx.org_id, PriceChange.status == PriceChangeStatus.APPLIED,
               local_day(PriceChange.applied_at) >= start, local_day(PriceChange.applied_at) <= end)
        .order_by(PriceChange.applied_at)
    ).all()
    data = [{"day": clock.local(a).date(), "product": p, "old": o, "new": n, "change": n - o,
             "pct": round((n - o) * 100 / o, 1), "reason": r, "by": u} for a, p, o, n, r, u in rows]
    return ([Column(key="day", label="Date", type="date"), Column(key="product", label="Product"),
             Column(key="old", label="Old price", type="money"), Column(key="new", label="New price", type="money"),
             Column(key="change", label="Change", type="money"), Column(key="pct", label="Change %", type="pct"),
             Column(key="reason", label="Reason"), Column(key="by", label="By")], data, None)


def count_variances(ctx, branch_ids, start, end):
    rows = ctx.db.execute(
        select(StockCount.id, StockCount.decided_at, Product.name, Cell.code, CountLine.expected,
               CountLine.counted, Batch.cost_price, CountLine.reason)
        .join(StockCount, StockCount.id == CountLine.count_id)
        .join(Batch, Batch.id == CountLine.batch_id)
        .join(Product, Product.id == Batch.product_id)
        .join(Cell, Cell.id == CountLine.cell_id)
        .where(StockCount.organisation_id == ctx.org_id, StockCount.branch_id.in_(branch_ids),
               StockCount.status == CountStatus.APPROVED, CountLine.counted != CountLine.expected,
               local_day(StockCount.decided_at) >= start, local_day(StockCount.decided_at) <= end)
        .order_by(StockCount.id, Cell.code)
    ).all()
    data = [{"count": i, "day": clock.local(d).date(), "product": p, "cell": c, "expected": e,
             "counted": n, "variance": n - e, "value": (n - e) * cost, "reason": r}
            for i, d, p, c, e, n, cost, r in rows]
    return ([Column(key="count", label="Count", type="int"), Column(key="day", label="Approved", type="date"),
             Column(key="product", label="Product"), Column(key="cell", label="Cell"),
             Column(key="expected", label="Expected", type="int"), Column(key="counted", label="Counted", type="int"),
             Column(key="variance", label="Variance", type="int"), Column(key="value", label="Value", type="money"),
             Column(key="reason", label="Reason")], data, totals(data, ["variance", "value"]))


def profit_margin(ctx, branch_ids, start, end):
    rows = ctx.db.execute(
        select(Product.name, Category.name, func.sum(SaleItem.quantity), func.sum(SaleItem.line_total),
               func.sum(vat_of(SaleItem.line_total, SaleItem.vat_applicable)),
               func.sum(SaleItem.quantity * SaleItem.unit_cost))
        .select_from(SaleItem)
        .join(Sale, Sale.id == SaleItem.sale_id)
        .join(Product, Product.id == SaleItem.product_id)
        .join(Category, Category.id == Product.category_id)
        .where(*sold_lines(ctx, branch_ids, start, end))
        .group_by(Product.name, Category.name)
        .order_by(func.sum(SaleItem.line_total).desc())
    ).all()
    data = []
    for p, c, q, revenue, vat, cost in rows:
        net = int(revenue) - int(vat)
        margin = net - int(cost)
        data.append({"product": p, "category": c, "units": int(q), "revenue": int(revenue), "vat": int(vat),
                     "net": net, "cost": int(cost), "margin": margin,
                     "pct": round(margin * 100 / net, 1) if net else None})
    return ([Column(key="product", label="Product"), Column(key="category", label="Category"),
             Column(key="units", label="Units", type="int"), Column(key="revenue", label="Revenue (incl. VAT)", type="money"),
             Column(key="vat", label="VAT", type="money"), Column(key="net", label="Net revenue", type="money"),
             Column(key="cost", label="Cost", type="money"), Column(key="margin", label="Margin", type="money"),
             Column(key="pct", label="Margin %", type="pct")],
            data, totals(data, ["units", "revenue", "vat", "net", "cost", "margin"]))


def customer_returns(ctx, branch_ids, start, end):
    rows = ctx.db.execute(
        select(CustomerReturn.created_at, CustomerReturn.sale_id, Product.name, CustomerReturn.quantity,
               CustomerReturn.refund_amount, CustomerReturn.status, CustomerReturn.reason)
        .join(SaleItem, SaleItem.id == CustomerReturn.sale_item_id)
        .join(Product, Product.id == SaleItem.product_id)
        .where(CustomerReturn.organisation_id == ctx.org_id, CustomerReturn.branch_id.in_(branch_ids),
               local_day(CustomerReturn.created_at) >= start, local_day(CustomerReturn.created_at) <= end)
        .order_by(CustomerReturn.created_at)
    ).all()
    data = [{"day": clock.local(d).date(), "sale": s, "product": p, "quantity": q, "refund": r,
             "status": st.value, "reason": why} for d, s, p, q, r, st, why in rows]
    return ([Column(key="day", label="Date", type="date"), Column(key="sale", label="Sale", type="int"),
             Column(key="product", label="Product"), Column(key="quantity", label="Quantity", type="int"),
             Column(key="refund", label="Refund", type="money"), Column(key="status", label="Decision"),
             Column(key="reason", label="Reason")], data, totals(data, ["quantity", "refund"]))


REPORTS: dict[str, Report] = {
    "sales_by_day": Report("Sales by day", "Daily sales, discounts and VAT.", sales_by_day),
    "sales_by_product": Report(
        "Sales by product", "Units, discounts, totals and VAT per product.",
        lambda c, b, s, e: sales_by(c, b, s, e, Product.id, Product.name, "Product")),
    "sales_by_category": Report(
        "Sales by category", "Sales grouped by product category.",
        lambda c, b, s, e: sales_by(c, b, s, e, Category.id, Category.name, "Category")),
    "sales_by_cashier": Report(
        "Sales by cashier", "Sales recorded by each cashier.",
        lambda c, b, s, e: sales_by(c, b, s, e, User.id, User.full_name, "Cashier")),
    "sales_by_payment": Report("Sales by payment method", "Cash, MoMo, Airtel Money and card.", sales_by_payment),
    "profit_margin": Report("Profit margin", "Revenue, cost and margin per product, VAT shown separately.", profit_margin),
    "stock_on_hand": Report("Stock on hand by location", "Every batch in every cell, with its value.",
                            stock_on_hand, uses_dates=False, stock_report=True),
    "stock_value": Report("Stock value", "Value at cost and at selling price by category and zone.",
                          stock_value, uses_dates=False, stock_report=True),
    "expiry_status": Report("Expiry status", "Every batch with stock, by expiry date.",
                            expiry_status, uses_dates=False, stock_report=True),
    "losses": Report("Losses", "Expired, damaged and returned goods, valued at cost.", losses, stock_report=True),
    "customer_returns": Report("Customer returns", "Items brought back and what was decided.", customer_returns),
    "strategy_results": Report("Strategy results", "Approved strategies and what they achieved.", strategy_results),
    "slow_moving": Report("Slow-moving stock", "Stock that would take too long to sell.",
                          slow_moving, uses_dates=False, stock_report=True),
    "restock_history": Report("Restock history", "Every batch received.", restock_history, stock_report=True),
    "price_changes": Report("Price changes", "Applied selling price changes.", price_changes),
    "count_variances": Report("Stock count variances", "Approved differences between counts and records.",
                              count_variances, stock_report=True),
}

Viewer = Annotated[Ctx, Depends(require(*STOCK_STAFF))]


def build(key: str, ctx: Ctx, branch_id, date_from, date_to) -> ReportData:
    report = REPORTS.get(key)
    if report is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Report not found.")
    if not ctx.is_manager and not report.stock_report:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Stock keepers can see stock reports only.")
    end = date_to or clock.today()
    start = date_from or end - timedelta(days=29)
    if start > end:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "The start date is after the end date.")
    columns, rows, total = report.build(ctx, ctx.branches(branch_id), start, end)
    return ReportData(
        key=key, title=report.title, description=report.description,
        date_from=start if report.uses_dates else None, date_to=end if report.uses_dates else None,
        columns=columns, rows=rows, totals=total, generated_at=clock.now(),
    )


@router.get("")
def list_reports(ctx: Viewer) -> list[ReportInfo]:
    return [
        ReportInfo(key=key, title=r.title, description=r.description, uses_dates=r.uses_dates,
                   stock_report=r.stock_report)
        for key, r in REPORTS.items() if ctx.is_manager or r.stock_report
    ]


@router.get("/{key}")
def view_report(key: str, ctx: Viewer, branch_id: BranchQuery = None,
                date_from: date | None = None, date_to: date | None = None) -> ReportData:
    return build(key, ctx, branch_id, date_from, date_to)


def cell_text(value, kind: str) -> str:
    if value is None:
        return ""
    if kind == "money":
        return f"{int(value):,}"
    if kind == "date" and isinstance(value, date):
        return value.strftime("%d/%m/%Y")
    if kind == "pct":
        return f"{value}%"
    return str(value)


def to_excel(report: ReportData, shop: str) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    book = Workbook()
    sheet = book.active
    sheet.title = report.title[:31]
    sheet.append([f"{shop}: {report.title}"])
    sheet["A1"].font = Font(bold=True, size=14)
    period = (f"{report.date_from:%d/%m/%Y} to {report.date_to:%d/%m/%Y}" if report.date_from
              else f"As of {clock.local(report.generated_at):%d/%m/%Y %H:%M}")
    sheet.append([period])
    sheet.append([])
    sheet.append([c.label for c in report.columns])
    for cell in sheet[4]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="166534")
        cell.alignment = Alignment(wrap_text=True, vertical="top")
    formats = {"money": "#,##0", "int": "#,##0", "date": "DD/MM/YYYY", "pct": "0.0", "number": "0.00"}
    for row in report.rows:
        sheet.append([row.get(c.key) for c in report.columns])
        for index, column in enumerate(report.columns, start=1):
            if column.type in formats:
                sheet.cell(sheet.max_row, index).number_format = formats[column.type]
    if report.totals:
        sheet.append(["Total"] + [report.totals.get(c.key, None) for c in report.columns[1:]])
        for cell in sheet[sheet.max_row]:
            cell.font = Font(bold=True)
    for index, column in enumerate(report.columns, start=1):
        sheet.column_dimensions[get_column_letter(index)].width = max(12, min(40, len(column.label) + 6))
    sheet.freeze_panes = "A5"
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def to_pdf(report: ReportData, shop: str) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import cm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    buffer = io.BytesIO()
    document = SimpleDocTemplate(buffer, pagesize=landscape(A4), leftMargin=1.2 * cm,
                                 rightMargin=1.2 * cm, topMargin=1.2 * cm, bottomMargin=1.2 * cm,
                                 title=report.title)
    styles = getSampleStyleSheet()
    small = styles["BodyText"].clone("small", fontSize=7.5, leading=9)
    period = (f"{report.date_from:%d/%m/%Y} to {report.date_to:%d/%m/%Y}" if report.date_from
              else f"As of {clock.local(report.generated_at):%d/%m/%Y %H:%M}")
    story = [Paragraph(f"{shop}: {report.title}", styles["Title"]),
             Paragraph(f"{period}. {report.description}", styles["BodyText"]), Spacer(1, 8)]
    header = [Paragraph(f"<b>{c.label}</b>", small) for c in report.columns]
    body = [[Paragraph(cell_text(row.get(c.key), c.type), small) for c in report.columns] for row in report.rows]
    if report.totals:
        body.append([Paragraph("<b>Total</b>", small)] + [
            Paragraph(f"<b>{cell_text(report.totals.get(c.key), c.type)}</b>", small) for c in report.columns[1:]])
    if not body:
        body = [[Paragraph("No data for this period.", small)] + [""] * (len(report.columns) - 1)]
    table = Table([header] + body, repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#dcfce7")),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#9ca3af")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f9fafb")]),
    ]))
    story.append(table)
    story.append(Spacer(1, 6))
    story.append(Paragraph(f"Generated {clock.local(report.generated_at):%d/%m/%Y %H:%M} (CAT)", small))
    document.build(story)
    return buffer.getvalue()


@router.get("/{key}/export")
def export_report(key: str, ctx: Viewer, format: Literal["xlsx", "pdf"] = "xlsx",
                  branch_id: BranchQuery = None, date_from: date | None = None,
                  date_to: date | None = None) -> StreamingResponse:
    report = build(key, ctx, branch_id, date_from, date_to)
    content = to_excel(report, ctx.org.name) if format == "xlsx" else to_pdf(report, ctx.org.name)
    media = ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
             if format == "xlsx" else "application/pdf")
    name = f"{key}-{clock.today():%Y%m%d}.{format}"
    return StreamingResponse(io.BytesIO(content), media_type=media,
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})
