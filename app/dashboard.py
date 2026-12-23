"""Dashboards (FR-89, FR-90) and the approvals inbox (BR-07)."""

from datetime import date, datetime, time, timedelta

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import func, select

from app import clock, inventory
from app.expiry import shelf_check
from app.models import (
    Acceptance,
    ApprovalStatus,
    Batch,
    BatchStatus,
    CountStatus,
    CustomerReturn,
    Delivery,
    PriceChange,
    PriceChangeStatus,
    Product,
    Recommendation,
    RecommendationStatus,
    RemovalType,
    ReturnStatus,
    Sale,
    SaleItem,
    SaleStatus,
    StockCount,
    StockRemoval,
    Task,
    TaskStatus,
    User,
)
from app.scope import AnyStaff, BranchQuery, Ctx, Managers, StockStaff
from app.stock import replenishment_list

router = APIRouter(tags=["dashboard"])


class SalesDay(BaseModel):
    day: date
    total: int
    transactions: int


class LowStockItem(BaseModel):
    product_id: int
    product_name: str
    stock: int
    min_stock: int


class ManagerDashboard(BaseModel):
    today_sales: int
    today_transactions: int
    today_average_basket: int
    stock_value_cost: int
    stock_value_retail: int
    near_expiry: int
    critical: int
    expired: int
    value_at_risk: int
    expiry_loss_this_month: int
    losses_this_month: int
    low_stock: list[LowStockItem]
    low_stock_count: int
    pending_approvals: int
    pending_recommendations: int
    sales_last_30_days: list[SalesDay]
    top_products: list[dict]


class Approval(BaseModel):
    kind: str
    id: int
    branch_id: int
    title: str
    details: str
    requested_by: str
    created_at: datetime
    link: str


class StockKeeperDashboard(BaseModel):
    shelf_check: list[dict]
    replenishment: list[dict]
    tasks: list[dict]
    pending_acceptance: list[dict]
    recent_restocks: list[dict]
    expired_unconfirmed: int


def local_day(column):
    return clock.local_date(column)


def approvals(ctx: Ctx, branch_ids: list[int]) -> list[Approval]:
    """Everything waiting for a manager: one place to approve it all."""
    db = ctx.db
    names = dict(db.execute(select(User.id, User.full_name).where(User.organisation_id == ctx.org_id)).all())
    result: list[Approval] = []
    for change, product in db.execute(
        select(PriceChange, Product).join(Product, Product.id == PriceChange.product_id)
        .where(PriceChange.organisation_id == ctx.org_id,
               PriceChange.status == PriceChangeStatus.PENDING_APPROVAL)
    ):
        result.append(Approval(
            kind="price_change", id=change.id, branch_id=branch_ids[0],
            title=f"Price change: {product.name}",
            details=f"{change.old_price:,} → {change.new_price:,} RWF. {change.reason or ''}",
            requested_by=names.get(change.requested_by, ""), created_at=change.created_at,
            link=f"/products/{product.id}"))
    for batch, product in db.execute(
        select(Batch, Product).join(Product, Product.id == Batch.product_id)
        .where(Batch.organisation_id == ctx.org_id, Batch.branch_id.in_(branch_ids),
               Batch.acceptance == Acceptance.PENDING)
    ):
        result.append(Approval(
            kind="batch_acceptance", id=batch.id, branch_id=batch.branch_id,
            title=f"Short shelf life: {product.name}",
            details=f"{batch.qty_received} units expire on {batch.expiry_date:%d/%m/%Y}. Accept or reject for return.",
            requested_by=names.get(batch.received_by, ""), created_at=batch.created_at,
            link=f"/batches/{batch.id}"))
    for sale in db.scalars(
        select(Sale).where(Sale.organisation_id == ctx.org_id, Sale.branch_id.in_(branch_ids),
                           Sale.status == SaleStatus.VOID_PENDING)
    ):
        result.append(Approval(
            kind="void", id=sale.id, branch_id=sale.branch_id, title=f"Void sale #{sale.id}",
            details=f"{sale.total:,} RWF. Reason: {sale.void_reason}",
            requested_by=names.get(sale.void_requested_by, ""), created_at=sale.updated_at,
            link=f"/sales/{sale.id}"))
    for item in db.scalars(
        select(CustomerReturn).where(CustomerReturn.organisation_id == ctx.org_id,
                                     CustomerReturn.branch_id.in_(branch_ids),
                                     CustomerReturn.status == ReturnStatus.PENDING)
    ):
        result.append(Approval(
            kind="customer_return", id=item.id, branch_id=item.branch_id,
            title=f"Customer return on sale #{item.sale_id}",
            details=f"{item.quantity} unit(s), refund {item.refund_amount:,} RWF. {item.reason}",
            requested_by=names.get(item.recorded_by, ""), created_at=item.created_at,
            link=f"/sales/{item.sale_id}"))
    for removal, product in db.execute(
        select(StockRemoval, Product).join(Batch, Batch.id == StockRemoval.batch_id)
        .join(Product, Product.id == Batch.product_id)
        .where(StockRemoval.organisation_id == ctx.org_id, StockRemoval.branch_id.in_(branch_ids),
               StockRemoval.status == ApprovalStatus.PENDING)
    ):
        result.append(Approval(
            kind="disposal", id=removal.id, branch_id=removal.branch_id,
            title=f"Disposal: {product.name}",
            details=f"{removal.quantity} unit(s), {removal.method.value if removal.method else ''}, witness {removal.witness}. {removal.reason}",
            requested_by=names.get(removal.requested_by, ""), created_at=removal.created_at,
            link="/losses"))
    for count in db.scalars(
        select(StockCount).where(StockCount.organisation_id == ctx.org_id,
                                 StockCount.branch_id.in_(branch_ids),
                                 StockCount.status == CountStatus.SUBMITTED)
    ):
        result.append(Approval(
            kind="stock_count", id=count.id, branch_id=count.branch_id,
            title=f"Stock count #{count.id}", details="Review variances and post adjustments.",
            requested_by=names.get(count.submitted_by, ""), created_at=count.updated_at,
            link=f"/counts/{count.id}"))
    return sorted(result, key=lambda a: a.created_at)


@router.get("/approvals")
def list_approvals(ctx: Managers, branch_id: BranchQuery = None) -> list[Approval]:
    return approvals(ctx, ctx.branches(branch_id))


@router.get("/dashboard/manager")
def manager_dashboard(ctx: Managers, branch_id: BranchQuery = None) -> ManagerDashboard:
    db = ctx.db
    branch_ids = ctx.branches(branch_id)
    inventory.refresh_statuses(db, ctx.org)
    db.commit()
    today = clock.today()
    sold = (Sale.organisation_id == ctx.org_id, Sale.branch_id.in_(branch_ids),
            Sale.status != SaleStatus.VOIDED)
    total, count = db.execute(
        select(func.coalesce(func.sum(Sale.total), 0), func.count())
        .where(*sold, local_day(Sale.sold_at) == today)
    ).one()
    cost, retail = db.execute(
        select(func.coalesce(func.sum(Batch.qty_remaining * Batch.cost_price), 0),
               func.coalesce(func.sum(Batch.qty_remaining * Product.selling_price), 0))
        .join(Product, Product.id == Batch.product_id)
        .where(Batch.organisation_id == ctx.org_id, Batch.branch_id.in_(branch_ids),
               Batch.qty_remaining > 0)
    ).one()
    statuses = dict(db.execute(
        select(Batch.status, func.count()).where(
            Batch.organisation_id == ctx.org_id, Batch.branch_id.in_(branch_ids),
            Batch.qty_remaining > 0).group_by(Batch.status)
    ).all())
    month_start = today.replace(day=1)
    losses = dict(db.execute(
        select(StockRemoval.type, func.coalesce(func.sum(StockRemoval.loss_value), 0))
        .where(StockRemoval.organisation_id == ctx.org_id, StockRemoval.branch_id.in_(branch_ids),
               StockRemoval.status == ApprovalStatus.APPROVED,
               StockRemoval.removal_date >= month_start)
        .group_by(StockRemoval.type)
    ).all())
    expiry_loss = int(db.scalar(
        select(func.coalesce(func.sum(StockRemoval.loss_value), 0))
        .join(Batch, Batch.id == StockRemoval.batch_id)
        .where(StockRemoval.organisation_id == ctx.org_id, StockRemoval.branch_id.in_(branch_ids),
               StockRemoval.status == ApprovalStatus.APPROVED,
               StockRemoval.removal_date >= month_start,
               Batch.expiry_date.isnot(None), Batch.expiry_date < StockRemoval.removal_date)
    ))
    stock = (
        select(func.coalesce(func.sum(Batch.qty_remaining), 0))
        .where(Batch.product_id == Product.id, Batch.branch_id.in_(branch_ids))
        .scalar_subquery()
    )
    low = db.execute(
        select(Product.id, Product.name, stock, Product.min_stock)
        .where(Product.organisation_id == ctx.org_id, Product.is_active,
               Product.min_stock > 0, stock < Product.min_stock)
        .order_by((stock * 1.0 / Product.min_stock))
    ).all()
    start = today - timedelta(days=29)
    by_day = {
        d: (int(t), int(c)) for d, t, c in db.execute(
            select(local_day(Sale.sold_at), func.sum(Sale.total), func.count())
            .where(*sold, local_day(Sale.sold_at) >= start)
            .group_by(local_day(Sale.sold_at))
        )
    }
    top = db.execute(
        select(Product.name, func.sum(SaleItem.quantity), func.sum(SaleItem.line_total))
        .join(Sale, Sale.id == SaleItem.sale_id)
        .join(Product, Product.id == SaleItem.product_id)
        .where(*sold, local_day(Sale.sold_at) >= start)
        .group_by(Product.name)
        .order_by(func.sum(SaleItem.line_total).desc())
        .limit(5)
    ).all()
    # A batch can have several recommendations: count its value once.
    per_batch = (
        select(func.max(Recommendation.value_at_risk).label("value"))
        .where(
            Recommendation.organisation_id == ctx.org_id,
            Recommendation.branch_id.in_(branch_ids),
            Recommendation.status.in_([RecommendationStatus.PENDING, RecommendationStatus.APPROVED]),
            Recommendation.batch_id.isnot(None),
        )
        .group_by(Recommendation.batch_id)
        .subquery()
    )
    value_at_risk = int(db.scalar(select(func.coalesce(func.sum(per_batch.c.value), 0))))
    pending_recommendations = db.scalar(select(func.count()).where(
        Recommendation.organisation_id == ctx.org_id, Recommendation.branch_id.in_(branch_ids),
        Recommendation.status == RecommendationStatus.PENDING))
    return ManagerDashboard(
        today_sales=int(total), today_transactions=int(count),
        today_average_basket=int(total) // count if count else 0,
        stock_value_cost=int(cost), stock_value_retail=int(retail),
        near_expiry=statuses.get(BatchStatus.NEAR_EXPIRY, 0),
        critical=statuses.get(BatchStatus.CRITICAL, 0),
        expired=statuses.get(BatchStatus.EXPIRED, 0),
        value_at_risk=value_at_risk,
        expiry_loss_this_month=expiry_loss,
        losses_this_month=int(sum(losses.values())),
        low_stock=[LowStockItem(product_id=i, product_name=n, stock=int(s), min_stock=m)
                   for i, n, s, m in low[:10]],
        low_stock_count=len(low),
        pending_approvals=len(approvals(ctx, branch_ids)),
        pending_recommendations=pending_recommendations,
        sales_last_30_days=[
            SalesDay(day=start + timedelta(days=i),
                     total=by_day.get(start + timedelta(days=i), (0, 0))[0],
                     transactions=by_day.get(start + timedelta(days=i), (0, 0))[1])
            for i in range(30)
        ],
        top_products=[{"name": n, "quantity": int(q), "revenue": int(r)} for n, q, r in top],
    )


@router.get("/dashboard/stock-keeper")
def stock_keeper_dashboard(ctx: StockStaff, branch_id: BranchQuery = None) -> StockKeeperDashboard:
    """Shelf check list, replenishment list, tasks and recent restocks (FR-90)."""
    branch = ctx.branch(branch_id) if branch_id or len(ctx.branch_ids) == 1 else None
    branch_ids = [branch] if branch else ctx.branch_ids
    checks = [line.model_dump() for b in branch_ids for line in shelf_check(ctx, b)]
    refill = [line.model_dump() for b in branch_ids for line in replenishment_list(ctx, b)]
    tasks = ctx.db.scalars(
        select(Task).where(Task.organisation_id == ctx.org_id, Task.branch_id.in_(branch_ids),
                           Task.status == TaskStatus.OPEN).order_by(Task.id.desc()).limit(20)
    ).all()
    pending = ctx.db.execute(
        select(Batch, Product.name).join(Product, Product.id == Batch.product_id)
        .where(Batch.organisation_id == ctx.org_id, Batch.branch_id.in_(branch_ids),
               Batch.acceptance == Acceptance.PENDING)
    ).all()
    deliveries = ctx.db.execute(
        select(Delivery, func.count(Batch.id), func.sum(Batch.qty_received * Batch.cost_price))
        .join(Batch, Batch.delivery_id == Delivery.id)
        .where(Delivery.organisation_id == ctx.org_id, Delivery.branch_id.in_(branch_ids))
        .group_by(Delivery.id)
        .order_by(Delivery.id.desc())
        .limit(10)
    ).all()
    return StockKeeperDashboard(
        shelf_check=checks,
        replenishment=refill,
        tasks=[{"id": t.id, "title": t.title, "details": t.details, "created_at": t.created_at} for t in tasks],
        pending_acceptance=[
            {"batch_id": b.id, "product_name": n, "quantity": b.qty_received,
             "expiry_date": b.expiry_date} for b, n in pending
        ],
        recent_restocks=[
            {"delivery_id": d.id, "note_number": d.note_number, "created_at": d.created_at,
             "lines": int(lines), "value": int(value or 0)} for d, lines, value in deliveries
        ],
        expired_unconfirmed=sum(
            1 for c in checks if c["status"] == "expired" and not c["removal_confirmed"]
        ),
    )
