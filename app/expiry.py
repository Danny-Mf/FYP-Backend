"""Expiry monitoring lists (section 3.8)."""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import BaseModel
from sqlalchemy import func, select

from app import clock, inventory
from app.models import Batch, BatchLocation, BatchStatus, Cell, Product, ShelfRow, Zone
from app.scope import AnyStaff, BranchQuery, StockStaff

router = APIRouter(prefix="/expiry", tags=["expiry"])

WATCHED = [BatchStatus.NEAR_EXPIRY, BatchStatus.CRITICAL, BatchStatus.EXPIRED]


class ExpiryLine(BaseModel):
    batch_id: int
    branch_id: int
    product_id: int
    product_code: str
    product_name: str
    status: BatchStatus
    expiry_date: date
    days_left: int
    quantity: int
    cost_price: int
    value_at_cost: int
    locations: str  # e.g. "SF-R03-C12 (10), SR-R01-C04 (24)"
    removal_confirmed: bool


class ExpirySummary(BaseModel):
    near_expiry: int
    critical: int
    expired: int
    value_near_expiry: int
    value_critical: int
    value_expired: int


class ShelfCheckLine(BaseModel):
    cell_id: int
    cell_code: str
    zone_name: str
    batch_id: int
    product_name: str
    status: BatchStatus
    expiry_date: date
    days_left: int
    quantity: int
    action: str
    removal_confirmed: bool


@router.get("")
def expiry_list(
    ctx: AnyStaff,
    branch_id: BranchQuery = None,
    status: Annotated[list[BatchStatus] | None, Query()] = None,
) -> list[ExpiryLine]:
    """Near-expiry, critical and expired batches, soonest first (FR-53)."""
    inventory.refresh_statuses(ctx.db, ctx.org)
    ctx.db.commit()
    wanted = [s for s in (status or WATCHED) if s in WATCHED]
    batches = ctx.db.execute(
        select(Batch, Product)
        .join(Product, Product.id == Batch.product_id)
        .where(
            Batch.organisation_id == ctx.org_id,
            Batch.branch_id.in_(ctx.branches(branch_id)),
            Batch.status.in_(wanted),
            Batch.qty_remaining > 0,
        )
        .order_by(Batch.expiry_date, Product.name)
    ).all()
    places: dict[int, list[str]] = {}
    for batch_id, code, quantity in ctx.db.execute(
        select(BatchLocation.batch_id, Cell.code, BatchLocation.quantity)
        .join(Cell, Cell.id == BatchLocation.cell_id)
        .where(
            BatchLocation.batch_id.in_([b.id for b, _ in batches]),
            BatchLocation.quantity > 0,
        )
        .order_by(Cell.code)
    ):
        places.setdefault(batch_id, []).append(f"{code} ({quantity})")
    today = clock.today()
    return [
        ExpiryLine(
            batch_id=batch.id,
            branch_id=batch.branch_id,
            product_id=product.id,
            product_code=product.code,
            product_name=product.name,
            status=batch.status,
            expiry_date=batch.expiry_date,
            days_left=(batch.expiry_date - today).days,
            quantity=batch.qty_remaining,
            cost_price=batch.cost_price,
            value_at_cost=batch.qty_remaining * batch.cost_price,
            locations=", ".join(places.get(batch.id, [])),
            removal_confirmed=batch.removal_confirmed_at is not None,
        )
        for batch, product in batches
    ]


@router.get("/summary")
def expiry_summary(ctx: AnyStaff, branch_id: BranchQuery = None) -> ExpirySummary:
    inventory.refresh_statuses(ctx.db, ctx.org)
    ctx.db.commit()
    counts = {
        status: (int(count), int(value or 0))
        for status, count, value in ctx.db.execute(
            select(
                Batch.status,
                func.count(),
                func.sum(Batch.qty_remaining * Batch.cost_price),
            )
            .where(
                Batch.organisation_id == ctx.org_id,
                Batch.branch_id.in_(ctx.branches(branch_id)),
                Batch.status.in_(WATCHED),
                Batch.qty_remaining > 0,
            )
            .group_by(Batch.status)
        )
    }

    def get(status):
        return counts.get(status, (0, 0))

    return ExpirySummary(
        near_expiry=get(BatchStatus.NEAR_EXPIRY)[0],
        critical=get(BatchStatus.CRITICAL)[0],
        expired=get(BatchStatus.EXPIRED)[0],
        value_near_expiry=get(BatchStatus.NEAR_EXPIRY)[1],
        value_critical=get(BatchStatus.CRITICAL)[1],
        value_expired=get(BatchStatus.EXPIRED)[1],
    )


@router.get("/shelf-check")
def shelf_check(ctx: StockStaff, branch_id: BranchQuery = None) -> list[ShelfCheckLine]:
    """Cells holding critical or expired batches, to remove or re-price (FR-54).

    Expired batches stay on the list until someone confirms removal (FR-55).
    """
    inventory.refresh_statuses(ctx.db, ctx.org)
    ctx.db.commit()
    today = clock.today()
    rows = ctx.db.execute(
        select(Batch, Product, BatchLocation, Cell, Zone)
        .join(Product, Product.id == Batch.product_id)
        .join(BatchLocation, BatchLocation.batch_id == Batch.id)
        .join(Cell, Cell.id == BatchLocation.cell_id)
        .join(ShelfRow, ShelfRow.id == Cell.row_id)
        .join(Zone, Zone.id == ShelfRow.zone_id)
        .where(
            Batch.organisation_id == ctx.org_id,
            Batch.branch_id.in_(ctx.branches(branch_id)),
            Batch.status.in_([BatchStatus.CRITICAL, BatchStatus.EXPIRED]),
            BatchLocation.quantity > 0,
        )
        .order_by(Cell.code, Batch.expiry_date)
    ).all()
    return [
        ShelfCheckLine(
            cell_id=cell.id,
            cell_code=cell.code,
            zone_name=zone.name,
            batch_id=batch.id,
            product_name=product.name,
            status=batch.status,
            expiry_date=batch.expiry_date,
            days_left=(batch.expiry_date - today).days,
            quantity=location.quantity,
            action=(
                "Remove from the shelf and record a disposal or supplier return"
                if batch.status is BatchStatus.EXPIRED
                else "Check the price label and bring forward; apply any approved discount"
            ),
            removal_confirmed=batch.removal_confirmed_at is not None,
        )
        for batch, product, location, cell, zone in rows
    ]
