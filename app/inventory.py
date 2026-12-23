"""The rules every stock change follows (BR-03, BR-05, BR-06).

Quantities change only through these functions, and each change adds a stock
movement. Callers commit.
"""

from dataclasses import dataclass
from datetime import date

from fastapi import HTTPException, status
from sqlalchemy import case, func, select, update
from sqlalchemy.orm import Session

from app import clock
from app.models import (
    Acceptance,
    Batch,
    BatchLocation,
    BatchStatus,
    Category,
    Cell,
    MovementType,
    Organisation,
    Product,
    ShelfRow,
    StockMovement,
    User,
    Zone,
)


def conflict(message: str) -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, message)


# ---------------------------------------------------------------- expiry status


def alert_days(org: Organisation, category: Category | None) -> int:
    """The category's alert window when set, otherwise the shop default (FR-52)."""
    if category is not None and category.alert_days is not None:
        return category.alert_days
    return org.default_alert_days


def status_for(
    expiry: date | None,
    remaining: int,
    alert: int,
    critical: int,
    today: date | None = None,
) -> BatchStatus:
    """Where a batch is in its lifecycle (section 3.8)."""
    if remaining == 0:
        return BatchStatus.CLEARED
    if expiry is None:
        return BatchStatus.NO_EXPIRY
    days_left = (expiry - (today or clock.today())).days
    if days_left < 0:
        return BatchStatus.EXPIRED
    if days_left <= critical:
        return BatchStatus.CRITICAL
    if days_left <= alert:
        return BatchStatus.NEAR_EXPIRY
    return BatchStatus.SAFE


def refresh_statuses(db: Session, org: Organisation, today: date | None = None) -> int:
    """Update the status of every batch in the shop. Returns how many changed."""
    today = today or clock.today()
    window = func.coalesce(
        select(Category.alert_days)
        .join(Product, Product.category_id == Category.id)
        .where(Product.id == Batch.product_id)
        .scalar_subquery(),
        org.default_alert_days,
    )
    days_left = Batch.expiry_date - today
    new_status = case(
        (Batch.qty_remaining == 0, BatchStatus.CLEARED.value),
        (Batch.expiry_date.is_(None), BatchStatus.NO_EXPIRY.value),
        (days_left < 0, BatchStatus.EXPIRED.value),
        (days_left <= org.critical_days, BatchStatus.CRITICAL.value),
        (days_left <= window, BatchStatus.NEAR_EXPIRY.value),
        else_=BatchStatus.SAFE.value,
    )
    result = db.execute(
        update(Batch)
        .where(Batch.organisation_id == org.id, Batch.status != new_status)
        .values(status=new_status)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount


def set_status(db: Session, batch: Batch, org: Organisation) -> None:
    product = db.get_one(Product, batch.product_id)
    category = db.get(Category, product.category_id)
    batch.status = status_for(
        batch.expiry_date,
        batch.qty_remaining,
        alert_days(org, category),
        org.critical_days,
    )


def is_expired(batch: Batch, today: date | None = None) -> bool:
    return batch.expiry_date is not None and batch.expiry_date < (
        today or clock.today()
    )


# ---------------------------------------------------------------- locations


def lock_batch(db: Session, organisation_id: int, batch_id: int) -> Batch:
    batch = db.scalar(
        select(Batch)
        .where(Batch.id == batch_id, Batch.organisation_id == organisation_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if batch is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Batch not found.")
    return batch


def find_cell(
    db: Session, organisation_id: int, cell_id: int, branch_id: int | None = None
) -> Cell:
    cell = db.scalar(
        select(Cell).where(Cell.id == cell_id, Cell.organisation_id == organisation_id)
    )
    if cell is None or (branch_id is not None and cell.branch_id != branch_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Cell not found.")
    return cell


def quantity_in(db: Session, batch_id: int, cell_id: int) -> int:
    return (
        db.scalar(
            select(BatchLocation.quantity).where(
                BatchLocation.batch_id == batch_id, BatchLocation.cell_id == cell_id
            )
        )
        or 0
    )


def cell_total(db: Session, cell_id: int) -> int:
    return db.scalar(
        select(func.coalesce(func.sum(BatchLocation.quantity), 0)).where(
            BatchLocation.cell_id == cell_id
        )
    )


def _put(db: Session, batch_id: int, cell_id: int, quantity: int) -> None:
    location = db.get(BatchLocation, (batch_id, cell_id), with_for_update=True)
    if location is None:
        db.add(BatchLocation(batch_id=batch_id, cell_id=cell_id, quantity=quantity))
    else:
        location.quantity += quantity


def _take(db: Session, batch_id: int, cell_id: int, quantity: int) -> None:
    location = db.get(BatchLocation, (batch_id, cell_id), with_for_update=True)
    if location is None or location.quantity < quantity:
        raise conflict("There are not enough units of this batch in that cell.")
    location.quantity -= quantity
    if location.quantity == 0:
        db.delete(location)


@dataclass
class Change:
    """One stock change, for `apply`."""

    type: MovementType
    quantity: int  # units, always positive
    from_cell: Cell | None = None  # units leave this cell
    to_cell: Cell | None = None  # units arrive in this cell
    reference: str | None = None
    reason: str | None = None


def apply(db: Session, org: Organisation, user: User, batch: Batch, change: Change):
    """Move units in or out of cells, update the batch and log the movement."""
    if change.quantity <= 0:
        raise conflict("The quantity must be more than zero.")
    for cell in (change.from_cell, change.to_cell):
        if cell is not None and cell.branch_id != batch.branch_id:
            raise conflict("The cell is in another branch.")
    if change.to_cell is not None and not change.to_cell.is_active:
        raise conflict(f"Cell {change.to_cell.code} is not active.")

    if change.from_cell is not None:
        _take(db, batch.id, change.from_cell.id, change.quantity)
    if change.to_cell is not None:
        _put(db, batch.id, change.to_cell.id, change.quantity)

    delta = 0
    if change.from_cell is not None and change.to_cell is None:
        delta = -change.quantity
    elif change.to_cell is not None and change.from_cell is None:
        delta = change.quantity
    if delta:
        if batch.qty_remaining + delta < 0:
            raise conflict("This batch does not have that many units left.")
        if batch.qty_remaining + delta > batch.qty_received:
            raise conflict("A batch cannot hold more units than it received.")
        batch.qty_remaining += delta
        set_status(db, batch, org)

    db.add(
        StockMovement(
            organisation_id=org.id,
            branch_id=batch.branch_id,
            batch_id=batch.id,
            product_id=batch.product_id,
            type=change.type,
            quantity_change=delta,
            quantity=change.quantity,
            from_cell_id=change.from_cell.id if change.from_cell else None,
            to_cell_id=change.to_cell.id if change.to_cell else None,
            unit_cost=batch.cost_price,
            user_id=user.id,
            reference=change.reference,
            reason=change.reason,
        )
    )
    db.flush()


# ---------------------------------------------------------------- selling order


def sellable_locations(
    db: Session,
    organisation_id: int,
    branch_id: int,
    product: Product,
    preferred_batch_ids: list[int] | None = None,
    today: date | None = None,
):
    """Where to take units from when selling, best first (FEFO/FIFO, FR-42).

    Discounted batches come first (FR-78). Then perishable stock by expiry date
    and other stock by date received. Within a batch, shop floor cells come
    before the store room. Expired and not-yet-accepted batches are left out.
    """
    today = today or clock.today()
    preferred = preferred_batch_ids or []
    order = []
    if preferred:
        order.append(case((Batch.id.in_(preferred), 0), else_=1))
    if product.is_perishable:
        order.append(Batch.expiry_date.asc().nulls_last())
    order += [
        Batch.received_date,
        Batch.id,
        case((Zone.is_sales_floor, 0), else_=1),
        BatchLocation.quantity.desc(),
    ]
    return db.execute(
        select(Batch, BatchLocation, Cell)
        .join(BatchLocation, BatchLocation.batch_id == Batch.id)
        .join(Cell, Cell.id == BatchLocation.cell_id)
        .join(ShelfRow, ShelfRow.id == Cell.row_id)
        .join(Zone, Zone.id == ShelfRow.zone_id)
        .where(
            Batch.organisation_id == organisation_id,
            Batch.branch_id == branch_id,
            Batch.product_id == product.id,
            Batch.acceptance == Acceptance.ACCEPTED,
            Batch.qty_remaining > 0,
            BatchLocation.quantity > 0,
            Batch.expiry_date.is_(None) | (Batch.expiry_date >= today),
        )
        .order_by(*order)
        .with_for_update(of=[Batch.__table__, BatchLocation.__table__])
    ).all()
