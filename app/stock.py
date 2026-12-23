"""Restocking, batches and stock movement (sections 3.5 and 3.6)."""

from datetime import date, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session

from app import audit, clock, inventory, notify
from app.catalogue import find_product, find_supplier, request_price_change
from app.fields import Money, Quantity, RowId, text_field
from app.inventory import Change, conflict
from app.models import (
    Acceptance,
    Batch,
    BatchLocation,
    BatchStatus,
    Branch,
    Category,
    Cell,
    Delivery,
    MovementType,
    Product,
    Severity,
    ShelfRow,
    StockMovement,
    Supplier,
    User,
    UserRole,
    Zone,
)
from app.scope import AnyStaff, BranchQuery, Ctx, Managers, StockStaff

router = APIRouter(tags=["stock"])

CORRECTION_WINDOW = timedelta(hours=24)  # FR-33
BATCH_FIELDS = [
    "qty_received", "cost_price", "selling_price", "expiry_date", "mfg_date",
    "supplier_id", "supplier_lot",
]


# ---------------------------------------------------------------- schemas


class Placement(BaseModel):
    cell_id: RowId
    quantity: Quantity


class RestockLine(BaseModel):
    product_id: RowId
    quantity: Quantity
    cost_price: Money
    selling_price: Money
    expiry_date: date | None = None
    mfg_date: date | None = None
    supplier_lot: Annotated[str, text_field(40)] | None = None
    placements: list[Placement] = Field(min_length=1, max_length=20)
    # The person saw the warnings and wants to go ahead.
    update_product_price: bool = False
    confirm_below_cost: bool = False
    confirm_short_shelf_life: bool = False
    confirm_over_capacity: bool = False


class RestockRequest(BaseModel):
    branch_id: RowId | None = None
    supplier_id: RowId | None = None
    note_number: Annotated[str, text_field(60)] | None = None
    lines: list[RestockLine] = Field(min_length=1, max_length=200)
    check_only: bool = False  # validate and advise without saving


class LineIssue(BaseModel):
    line: int  # position in the request, from 0
    kind: Literal["error", "warning", "advice"]
    code: str
    message: str


class RestockResult(BaseModel):
    saved: bool
    delivery_id: int | None = None
    batch_ids: list[int] = []
    issues: list[LineIssue]


class LocationOut(BaseModel):
    cell_id: int
    cell_code: str
    zone_name: str
    is_sales_floor: bool
    quantity: int


class BatchOut(BaseModel):
    id: int
    branch_id: int
    branch_name: str
    product_id: int
    product_code: str
    product_name: str
    is_perishable: bool
    unit: str
    qty_received: int
    qty_remaining: int
    cost_price: int
    selling_price: int
    received_date: date
    mfg_date: date | None
    expiry_date: date | None
    days_left: int | None
    status: BatchStatus
    acceptance: Acceptance
    supplier_id: int | None
    supplier_name: str | None
    supplier_lot: str | None
    delivery_id: int | None
    delivery_note: str | None
    received_by_name: str
    created_at: datetime
    removal_confirmed_at: datetime | None
    value_at_cost: int
    locations: list[LocationOut]
    can_correct: bool


class BatchPage(BaseModel):
    items: list[BatchOut]
    total: int


class MovementOut(BaseModel):
    id: int
    created_at: datetime
    type: MovementType
    batch_id: int
    product_name: str
    quantity: int
    quantity_change: int
    from_cell: str | None
    to_cell: str | None
    user_name: str
    reference: str | None
    reason: str | None


class BatchDetail(BatchOut):
    movements: list[MovementOut]


class CorrectionRequest(BaseModel):
    cost_price: Money
    selling_price: Money
    expiry_date: date | None = None
    mfg_date: date | None = None
    supplier_id: RowId | None = None
    supplier_lot: Annotated[str, text_field(40)] | None = None
    qty_received: Quantity
    # Where to add or remove units when the received quantity changes.
    cell_id: RowId | None = None
    reason: Annotated[str, text_field(300)]


class AcceptanceRequest(BaseModel):
    accept: bool
    note: Annotated[str, text_field(300)] | None = None


class TransferRequest(BaseModel):
    batch_id: RowId
    from_cell_id: RowId
    to_cell_id: RowId
    quantity: Quantity
    reason: Annotated[str, text_field(300)] | None = None


class BranchTransferRequest(BaseModel):
    batch_id: RowId
    from_cell_id: RowId
    to_branch_id: RowId
    to_cell_id: RowId
    quantity: Quantity
    reason: Annotated[str, text_field(300)] | None = None


class ReplenishLine(BaseModel):
    product_id: int
    product_name: str
    product_code: str
    shelf_min: int
    on_shelf: int
    to_move: int
    batch_id: int
    expiry_date: date | None
    from_cell_id: int
    from_cell: str
    available: int
    to_cell_id: int | None
    to_cell: str | None


class PickLine(BaseModel):
    product_id: int
    product_name: str
    batch_id: int
    expiry_date: date | None
    received_date: date
    from_cell_id: int
    from_cell: str
    quantity: int
    newer_batch_cell: str
    to_cell_id: int | None
    reason: str


# ---------------------------------------------------------------- helpers


def cells_with_zones(db: Session, organisation_id: int, ids: list[int]):
    return {
        cell.id: (cell, zone)
        for cell, zone in db.execute(
            select(Cell, Zone)
            .join(ShelfRow, ShelfRow.id == Cell.row_id)
            .join(Zone, Zone.id == ShelfRow.zone_id)
            .where(Cell.organisation_id == organisation_id, Cell.id.in_(ids))
        )
    }


def batch_outputs(ctx: Ctx, batches: list[Batch]) -> list[BatchOut]:
    if not batches:
        return []
    db = ctx.db
    ids = [b.id for b in batches]
    places: dict[int, list[LocationOut]] = {i: [] for i in ids}
    for location, cell, zone in db.execute(
        select(BatchLocation, Cell, Zone)
        .join(Cell, Cell.id == BatchLocation.cell_id)
        .join(ShelfRow, ShelfRow.id == Cell.row_id)
        .join(Zone, Zone.id == ShelfRow.zone_id)
        .where(BatchLocation.batch_id.in_(ids), BatchLocation.quantity > 0)
        .order_by(Cell.code)
    ):
        places[location.batch_id].append(
            LocationOut(
                cell_id=cell.id,
                cell_code=cell.code,
                zone_name=zone.name,
                is_sales_floor=zone.is_sales_floor,
                quantity=location.quantity,
            )
        )
    products = {
        p.id: p
        for p in db.scalars(select(Product).where(Product.id.in_({b.product_id for b in batches})))
    }
    branches = dict(db.execute(select(Branch.id, Branch.name).where(Branch.organisation_id == ctx.org_id)).all())
    suppliers = dict(
        db.execute(
            select(Supplier.id, Supplier.name).where(
                Supplier.id.in_({b.supplier_id for b in batches if b.supplier_id})
            )
        ).all()
    )
    notes = dict(
        db.execute(
            select(Delivery.id, Delivery.note_number).where(
                Delivery.id.in_({b.delivery_id for b in batches if b.delivery_id})
            )
        ).all()
    )
    users = dict(
        db.execute(
            select(User.id, User.full_name).where(User.id.in_({b.received_by for b in batches}))
        ).all()
    )
    today = clock.today()
    return [
        BatchOut(
            id=b.id,
            branch_id=b.branch_id,
            branch_name=branches.get(b.branch_id, ""),
            product_id=b.product_id,
            product_code=products[b.product_id].code,
            product_name=products[b.product_id].name,
            is_perishable=products[b.product_id].is_perishable,
            unit=products[b.product_id].unit,
            qty_received=b.qty_received,
            qty_remaining=b.qty_remaining,
            cost_price=b.cost_price,
            selling_price=b.selling_price,
            received_date=b.received_date,
            mfg_date=b.mfg_date,
            expiry_date=b.expiry_date,
            days_left=(b.expiry_date - today).days if b.expiry_date else None,
            status=b.status,
            acceptance=b.acceptance,
            supplier_id=b.supplier_id,
            supplier_name=suppliers.get(b.supplier_id),
            supplier_lot=b.supplier_lot,
            delivery_id=b.delivery_id,
            delivery_note=notes.get(b.delivery_id),
            received_by_name=users.get(b.received_by, ""),
            created_at=b.created_at,
            removal_confirmed_at=b.removal_confirmed_at,
            value_at_cost=b.qty_remaining * b.cost_price,
            locations=places[b.id],
            can_correct=may_correct(ctx, b),
        )
        for b in batches
    ]


def may_correct(ctx: Ctx, batch: Batch) -> bool:
    """Stock keepers correct within 24 hours; later only managers (FR-33)."""
    if ctx.is_manager:
        return True
    return (
        ctx.role is UserRole.STOCK_KEEPER
        and clock.now() - batch.created_at <= CORRECTION_WINDOW
    )


def find_batch(ctx: Ctx, batch_id: int, lock: bool = False) -> Batch:
    if lock:
        batch = inventory.lock_batch(ctx.db, ctx.org_id, batch_id)
    else:
        batch = ctx.db.scalar(
            select(Batch).where(Batch.id == batch_id, Batch.organisation_id == ctx.org_id)
        )
        if batch is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Batch not found.")
    ctx.check_branch(batch.branch_id)
    return batch


def alert_window(ctx: Ctx, product: Product) -> int:
    category = ctx.db.get(Category, product.category_id)
    return inventory.alert_days(ctx.org, category)


# ---------------------------------------------------------------- restock


def check_line(
    ctx: Ctx, index: int, line: RestockLine, branch_id: int, today: date
) -> tuple[list[LineIssue], Product | None, dict[int, Cell]]:
    """Validate one product line of a delivery (FR-26 to FR-31)."""
    issues: list[LineIssue] = []

    def add(kind, code, message):
        issues.append(LineIssue(line=index, kind=kind, code=code, message=message))

    product = ctx.db.scalar(
        select(Product).where(
            Product.id == line.product_id, Product.organisation_id == ctx.org_id
        )
    )
    if product is None:
        add("error", "product", "Product not found.")
        return issues, None, {}
    if not product.is_active:
        add("error", "inactive", f"{product.name} is deactivated.")

    # BR-02 and FR-26: perishable needs an expiry date; non-perishable never has one.
    if product.is_perishable and line.expiry_date is None:
        add("error", "expiry_required", f"{product.name} is perishable: enter its expiry date.")
    if not product.is_perishable and line.expiry_date is not None:
        add("error", "expiry_not_allowed", f"{product.name} does not expire: leave the expiry date empty.")
    if line.expiry_date is not None:
        if line.expiry_date <= today:  # FR-27
            add("error", "expiry_past", "The expiry date must be after today's date.")
        else:
            life = (line.expiry_date - today).days
            window = alert_window(ctx, product)
            if life < window:  # FR-27 warning, BR-11 flag
                add(
                    "warning",
                    "short_shelf_life",
                    f"Only {life} days of shelf life left, less than the {window}-day"
                    " alert window. A manager must accept this batch or it is returned.",
                )
    if line.mfg_date is not None and line.mfg_date > today:
        add("error", "mfg_future", "The manufacture date cannot be after today.")
    if line.selling_price < line.cost_price:  # FR-28
        add(
            "warning",
            "below_cost",
            f"The selling price ({line.selling_price} RWF) is below the cost"
            f" ({line.cost_price} RWF). This needs a manager's approval.",
        )
    if line.selling_price != product.selling_price:
        add(
            "advice",
            "price_change",
            f"The current price is {product.selling_price} RWF. Tick 'update price'"
            f" to change it to {line.selling_price} RWF.",
        )

    # FR-29: the placements must add up to the quantity received.
    placed = sum(p.quantity for p in line.placements)
    if placed != line.quantity:
        add("error", "placements", f"The cells hold {placed} units but {line.quantity} were received.")
    if len({p.cell_id for p in line.placements}) != len(line.placements):
        add("error", "placements", "Each cell may appear only once per line.")
    cells = cells_with_zones(ctx.db, ctx.org_id, [p.cell_id for p in line.placements])
    for placement in line.placements:
        found = cells.get(placement.cell_id)
        if found is None or found[0].branch_id != branch_id:
            add("error", "cell", "A chosen cell is not in this branch.")
            continue
        cell, zone = found
        if not (cell.is_active and zone.is_active):
            add("error", "cell_inactive", f"Cell {cell.code} is not active.")
        if cell.capacity is not None:  # FR-30
            after = inventory.cell_total(ctx.db, cell.id) + placement.quantity
            if after > cell.capacity:
                add(
                    "warning",
                    "over_capacity",
                    f"Cell {cell.code} would hold {after} units, over its capacity of"
                    f" {cell.capacity}.",
                )

    # FR-31: place the new batch behind or below older stock of the same product.
    older = ctx.db.execute(
        select(Cell.code, func.sum(BatchLocation.quantity))
        .join(BatchLocation, BatchLocation.cell_id == Cell.id)
        .join(Batch, Batch.id == BatchLocation.batch_id)
        .where(
            Batch.product_id == product.id,
            Batch.branch_id == branch_id,
            BatchLocation.quantity > 0,
            (Batch.expiry_date <= line.expiry_date)
            if (product.is_perishable and line.expiry_date)
            else Batch.received_date <= today,
        )
        .group_by(Cell.code)
        .order_by(Cell.code)
    ).all()
    if older:
        where = ", ".join(f"{code} ({int(qty)})" for code, qty in older)
        rule = "expire first" if product.is_perishable else "arrived first"
        add(
            "advice",
            "placement",
            f"Older units that {rule} are in {where}. Put the new batch behind or"
            " below them so the older ones sell first.",
        )
    return issues, product, {cell_id: pair[0] for cell_id, pair in cells.items()}


@router.post("/restock")
def restock(data: RestockRequest, ctx: StockStaff) -> RestockResult:
    """Record a delivery: each line becomes a batch (FR-25, FR-32, UC-01)."""
    result = save_restock(ctx, data)
    if result.saved:
        ctx.db.commit()
    return result


def save_restock(ctx: Ctx, data: RestockRequest) -> RestockResult:
    """Check a delivery and add its batches. The caller commits."""
    branch_id = ctx.branch(data.branch_id)
    if data.supplier_id is not None:
        supplier = find_supplier(ctx.db, ctx.org_id, data.supplier_id)
        if not supplier.is_active:
            raise conflict("This supplier is deactivated.")
    today = clock.today()

    issues: list[LineIssue] = []
    checked = []
    for index, line in enumerate(data.lines):
        line_issues, product, cells = check_line(ctx, index, line, branch_id, today)
        issues += line_issues
        checked.append((line, product, cells, {i.code for i in line_issues}))

    blocking = any(i.kind == "error" for i in issues)
    for index, (line, _, _, codes) in enumerate(checked):
        if "over_capacity" in codes and not line.confirm_over_capacity:
            issues.append(LineIssue(line=index, kind="error", code="confirm_capacity",
                                    message="Confirm that the cell may go over its capacity."))
            blocking = True
    if blocking or data.check_only:
        return RestockResult(saved=False, issues=issues)

    delivery = Delivery(
        organisation_id=ctx.org_id,
        branch_id=branch_id,
        supplier_id=data.supplier_id,
        note_number=data.note_number,
        received_by=ctx.user.id,
    )
    ctx.db.add(delivery)
    ctx.db.flush()

    batch_ids = []
    needs_approval = False
    for line, product, cells, codes in checked:
        short = "short_shelf_life" in codes
        # BR-11: a manager may accept a short shelf life on the spot.
        accepted = not short or (ctx.is_manager and line.confirm_short_shelf_life)
        batch = Batch(
            organisation_id=ctx.org_id,
            branch_id=branch_id,
            product_id=product.id,
            delivery_id=delivery.id,
            supplier_id=data.supplier_id,
            supplier_lot=line.supplier_lot,
            qty_received=line.quantity,
            qty_remaining=0,
            cost_price=line.cost_price,
            selling_price=line.selling_price,
            received_date=today,
            mfg_date=line.mfg_date,
            expiry_date=line.expiry_date,
            status=BatchStatus.SAFE,
            acceptance=Acceptance.ACCEPTED if accepted else Acceptance.PENDING,
            received_by=ctx.user.id,
        )
        ctx.db.add(batch)
        ctx.db.flush()
        for placement in line.placements:
            inventory.apply(
                ctx.db, ctx.org, ctx.user, batch,
                Change(MovementType.RESTOCK, placement.quantity,
                       to_cell=cells[placement.cell_id],
                       reference=f"delivery:{delivery.id}"),
            )
        if not accepted:
            needs_approval = True

        # Price: managers change it straight away; below cost needs their tick
        # (FR-28). Stock keepers cannot edit prices, so theirs wait for approval.
        below_cost = line.selling_price < line.cost_price
        wants_change = line.update_product_price or below_cost
        if wants_change and line.selling_price != product.selling_price:
            direct = ctx.is_manager and (not below_cost or line.confirm_below_cost)
            request_price_change(
                ctx.db, ctx.user, product, line.selling_price, None,
                f"Entered at restock (delivery {delivery.id})",
                needs_approval=not direct,
            )
            needs_approval = needs_approval or not direct
        batch_ids.append(batch.id)
        audit.record(ctx.db, ctx.user, "restock", "batch", batch.id,
                     new=audit.snapshot(batch, BATCH_FIELDS + ["acceptance"]))

    if needs_approval:
        notify.send(
            ctx.db, ctx.org_id, roles=notify.MANAGERS, branch_id=branch_id,
            kind="approval", severity=Severity.WARNING,
            title="A delivery needs your approval",
            body="A short shelf life or a price change from a restock is waiting.",
            link="/approvals", dedupe_key=f"approval:delivery:{delivery.id}",
        )
    return RestockResult(saved=True, delivery_id=delivery.id, batch_ids=batch_ids, issues=issues)


# ---------------------------------------------------------------- batches


@router.get("/batches")
def list_batches(
    ctx: AnyStaff,
    branch_id: BranchQuery = None,
    product_id: Annotated[int | None, Query(ge=1)] = None,
    delivery_id: Annotated[int | None, Query(ge=1)] = None,
    status_filter: Annotated[list[BatchStatus] | None, Query(alias="status")] = None,
    acceptance: Acceptance | None = None,
    q: Annotated[str | None, Query(max_length=120)] = None,
    include_cleared: bool = False,
    received_from: date | None = None,
    received_to: date | None = None,
    sort: Literal["expiry", "received", "recent"] = "expiry",
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=500)] = 50,
) -> BatchPage:
    """Find batches: by product, status, delivery or date received."""
    query = (
        select(Batch)
        .join(Product, Product.id == Batch.product_id)
        .where(Batch.organisation_id == ctx.org_id, Batch.branch_id.in_(ctx.branches(branch_id)))
    )
    if product_id:
        query = query.where(Batch.product_id == product_id)
    if delivery_id:
        query = query.where(Batch.delivery_id == delivery_id)
    if status_filter:
        query = query.where(Batch.status.in_(status_filter))
    elif not include_cleared:
        query = query.where(Batch.qty_remaining > 0)
    if acceptance:
        query = query.where(Batch.acceptance == acceptance)
    if received_from:
        query = query.where(Batch.received_date >= received_from)
    if received_to:
        query = query.where(Batch.received_date <= received_to)
    if q:
        pattern = f"%{q.strip().lower()}%"
        query = query.where(
            or_(func.lower(Product.name).like(pattern), func.lower(Product.code).like(pattern))
        )
    order = {
        "expiry": [Batch.expiry_date.asc().nulls_last(), Batch.received_date, Batch.id],
        "received": [Batch.received_date, Batch.id],
        "recent": [Batch.id.desc()],
    }[sort]
    total = ctx.db.scalar(select(func.count()).select_from(query.subquery()))
    batches = ctx.db.scalars(
        query.order_by(*order).offset((page - 1) * page_size).limit(page_size)
    ).all()
    return BatchPage(items=batch_outputs(ctx, list(batches)), total=total)


def movement_outputs(ctx: Ctx, movements: list[StockMovement]) -> list[MovementOut]:
    cell_ids = {m.from_cell_id for m in movements if m.from_cell_id} | {
        m.to_cell_id for m in movements if m.to_cell_id
    }
    cells = dict(ctx.db.execute(select(Cell.id, Cell.code).where(Cell.id.in_(cell_ids))).all())
    users = dict(
        ctx.db.execute(
            select(User.id, User.full_name).where(User.id.in_({m.user_id for m in movements}))
        ).all()
    )
    products = dict(
        ctx.db.execute(
            select(Product.id, Product.name).where(
                Product.id.in_({m.product_id for m in movements})
            )
        ).all()
    )
    return [
        MovementOut(
            id=m.id,
            created_at=m.created_at,
            type=m.type,
            batch_id=m.batch_id,
            product_name=products.get(m.product_id, ""),
            quantity=m.quantity,
            quantity_change=m.quantity_change,
            from_cell=cells.get(m.from_cell_id),
            to_cell=cells.get(m.to_cell_id),
            user_name=users.get(m.user_id, ""),
            reference=m.reference,
            reason=m.reason,
        )
        for m in movements
    ]


@router.get("/batches/{batch_id}")
def batch_detail(batch_id: RowId, ctx: AnyStaff) -> BatchDetail:
    batch = find_batch(ctx, batch_id)
    movements = ctx.db.scalars(
        select(StockMovement)
        .where(StockMovement.batch_id == batch.id)
        .order_by(StockMovement.id.desc())
    ).all()
    return BatchDetail(
        **batch_outputs(ctx, [batch])[0].model_dump(),
        movements=movement_outputs(ctx, list(movements)),
    )


@router.put("/batches/{batch_id}")
def correct_batch(batch_id: RowId, data: CorrectionRequest, ctx: StockStaff) -> BatchOut:
    """Fix a restock entry: stock keepers within 24 hours, managers later (FR-33)."""
    batch = find_batch(ctx, batch_id, lock=True)
    if not may_correct(ctx, batch):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "After 24 hours, only a manager can correct a batch.",
        )
    product = ctx.db.get_one(Product, batch.product_id)
    if product.is_perishable and data.expiry_date is None:
        raise conflict("This product is perishable, so the batch needs an expiry date.")
    if not product.is_perishable and data.expiry_date is not None:
        raise conflict("This product does not expire, so leave the expiry date empty.")
    if data.expiry_date is not None and data.expiry_date <= batch.received_date:
        raise conflict("The expiry date must be after the date received.")
    if data.mfg_date is not None and data.mfg_date > batch.received_date:
        raise conflict("The manufacture date cannot be after the date received.")
    if data.supplier_id is not None:
        find_supplier(ctx.db, ctx.org_id, data.supplier_id)

    before = audit.snapshot(batch, BATCH_FIELDS)
    difference = data.qty_received - batch.qty_received
    if difference:
        if data.cell_id is None:
            raise conflict("Choose the cell where units are added or removed.")
        cell = inventory.find_cell(ctx.db, ctx.org_id, data.cell_id, batch.branch_id)
        if difference > 0:
            batch.qty_received = data.qty_received
            inventory.apply(ctx.db, ctx.org, ctx.user, batch,
                            Change(MovementType.CORRECTION, difference, to_cell=cell,
                                   reason=data.reason))
        else:
            inventory.apply(ctx.db, ctx.org, ctx.user, batch,
                            Change(MovementType.CORRECTION, -difference, from_cell=cell,
                                   reason=data.reason))
            batch.qty_received = data.qty_received
    for name in ["cost_price", "selling_price", "expiry_date", "mfg_date",
                 "supplier_id", "supplier_lot"]:
        setattr(batch, name, getattr(data, name))
    ctx.db.flush()
    inventory.set_status(ctx.db, batch, ctx.org)
    old, new = audit.changes(before, audit.snapshot(batch, BATCH_FIELDS))
    audit.record(ctx.db, ctx.user, "batch_corrected", "batch", batch.id, old,
                 {**new, "reason": data.reason})
    ctx.db.commit()
    return batch_outputs(ctx, [batch])[0]


@router.post("/batches/{batch_id}/acceptance")
def decide_acceptance(batch_id: RowId, data: AcceptanceRequest, ctx: Managers) -> BatchOut:
    """Accept a short-shelf-life batch, or reject it for return (BR-11)."""
    batch = find_batch(ctx, batch_id, lock=True)
    if batch.acceptance is not Acceptance.PENDING:
        raise conflict("This batch has already been decided.")
    batch.acceptance = Acceptance.ACCEPTED if data.accept else Acceptance.REJECTED
    audit.record(ctx.db, ctx.user,
                 "batch_accepted" if data.accept else "batch_rejected", "batch",
                 batch.id, new={"note": data.note})
    ctx.db.commit()
    return batch_outputs(ctx, [batch])[0]


@router.post("/batches/{batch_id}/confirm-removal")
def confirm_removal(batch_id: RowId, ctx: StockStaff) -> BatchOut:
    """Confirm an expired batch has left the shelf (FR-55)."""
    batch = find_batch(ctx, batch_id, lock=True)
    if not inventory.is_expired(batch):
        raise conflict("Only expired batches are confirmed as removed.")
    batch.removal_confirmed_at = clock.now()
    batch.removal_confirmed_by = ctx.user.id
    audit.record(ctx.db, ctx.user, "expired_removed_from_shelf", "batch", batch.id)
    ctx.db.commit()
    return batch_outputs(ctx, [batch])[0]


# ---------------------------------------------------------------- movement


@router.post("/stock/transfer")
def transfer(data: TransferRequest, ctx: StockStaff) -> BatchOut:
    """Move units of a batch from one cell to another (FR-37, UC-02)."""
    batch = find_batch(ctx, data.batch_id, lock=True)
    if data.from_cell_id == data.to_cell_id:
        raise conflict("Choose two different cells.")
    source = inventory.find_cell(ctx.db, ctx.org_id, data.from_cell_id, batch.branch_id)
    target = inventory.find_cell(ctx.db, ctx.org_id, data.to_cell_id, batch.branch_id)
    inventory.apply(ctx.db, ctx.org, ctx.user, batch,
                    Change(MovementType.TRANSFER, data.quantity, from_cell=source,
                           to_cell=target, reason=data.reason))
    audit.record(ctx.db, ctx.user, "stock_transferred", "batch", batch.id,
                 new={"from": source.code, "to": target.code, "quantity": data.quantity})
    ctx.db.commit()
    return batch_outputs(ctx, [batch])[0]


@router.post("/stock/branch-transfer")
def branch_transfer(data: BranchTransferRequest, ctx: Managers) -> BatchOut:
    """Send units to another branch of the same shop (FR-70).

    The units become a new batch there, with the same expiry date and cost.
    """
    batch = find_batch(ctx, data.batch_id, lock=True)
    to_branch = ctx.branch(data.to_branch_id)
    if to_branch == batch.branch_id:
        raise conflict("Choose a different branch.")
    if inventory.is_expired(batch):
        raise conflict("Expired stock cannot be transferred.")
    source = inventory.find_cell(ctx.db, ctx.org_id, data.from_cell_id, batch.branch_id)
    target = inventory.find_cell(ctx.db, ctx.org_id, data.to_cell_id, to_branch)
    inventory.apply(ctx.db, ctx.org, ctx.user, batch,
                    Change(MovementType.BRANCH_TRANSFER_OUT, data.quantity,
                           from_cell=source, reason=data.reason,
                           reference=f"branch:{to_branch}"))
    copy = Batch(
        organisation_id=ctx.org_id,
        branch_id=to_branch,
        product_id=batch.product_id,
        delivery_id=None,
        supplier_id=batch.supplier_id,
        supplier_lot=batch.supplier_lot,
        qty_received=data.quantity,
        qty_remaining=0,
        cost_price=batch.cost_price,
        selling_price=batch.selling_price,
        received_date=clock.today(),
        mfg_date=batch.mfg_date,
        expiry_date=batch.expiry_date,
        status=batch.status,
        acceptance=Acceptance.ACCEPTED,
        received_by=ctx.user.id,
        source_batch_id=batch.id,
    )
    if copy.expiry_date is not None and copy.expiry_date <= copy.received_date:
        raise conflict("This batch expires today, so it cannot be transferred.")
    ctx.db.add(copy)
    ctx.db.flush()
    inventory.apply(ctx.db, ctx.org, ctx.user, copy,
                    Change(MovementType.BRANCH_TRANSFER_IN, data.quantity, to_cell=target,
                           reason=data.reason, reference=f"batch:{batch.id}"))
    audit.record(ctx.db, ctx.user, "branch_transfer", "batch", batch.id,
                 new={"to_branch": to_branch, "new_batch": copy.id, "quantity": data.quantity})
    ctx.db.commit()
    return batch_outputs(ctx, [copy])[0]


@router.get("/stock/movements")
def list_movements(
    ctx: AnyStaff,
    branch_id: BranchQuery = None,
    batch_id: Annotated[int | None, Query(ge=1)] = None,
    product_id: Annotated[int | None, Query(ge=1)] = None,
    type_filter: Annotated[list[MovementType] | None, Query(alias="type")] = None,
    date_from: date | None = None,
    date_to: date | None = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
) -> list[MovementOut]:
    query = select(StockMovement).where(
        StockMovement.organisation_id == ctx.org_id,
        StockMovement.branch_id.in_(ctx.branches(branch_id)),
    )
    if batch_id:
        query = query.where(StockMovement.batch_id == batch_id)
    if product_id:
        query = query.where(StockMovement.product_id == product_id)
    if type_filter:
        query = query.where(StockMovement.type.in_(type_filter))
    if date_from:
        query = query.where(clock.local_date(StockMovement.created_at) >= date_from)
    if date_to:
        query = query.where(clock.local_date(StockMovement.created_at) <= date_to)
    movements = ctx.db.scalars(query.order_by(StockMovement.id.desc()).limit(limit)).all()
    return movement_outputs(ctx, list(movements))


def shelf_stock(ctx: Ctx, branch_id: int):
    """Per product and batch: units on the shop floor and elsewhere."""
    return ctx.db.execute(
        select(Batch, Product, BatchLocation, Cell, Zone)
        .join(Product, Product.id == Batch.product_id)
        .join(BatchLocation, BatchLocation.batch_id == Batch.id)
        .join(Cell, Cell.id == BatchLocation.cell_id)
        .join(ShelfRow, ShelfRow.id == Cell.row_id)
        .join(Zone, Zone.id == ShelfRow.zone_id)
        .where(
            Batch.organisation_id == ctx.org_id,
            Batch.branch_id == branch_id,
            BatchLocation.quantity > 0,
            Batch.acceptance == Acceptance.ACCEPTED,
            Product.is_active,
            Batch.expiry_date.is_(None) | (Batch.expiry_date >= clock.today()),
        )
        .order_by(
            Product.id,
            case((Product.is_perishable, Batch.expiry_date), else_=None).asc().nulls_last(),
            Batch.received_date,
            Batch.id,
        )
    ).all()


@router.get("/stock/replenishment")
def replenishment_list(ctx: StockStaff, branch_id: BranchQuery = None) -> list[ReplenishLine]:
    """Products below their shelf minimum, and where to take them from (FR-38)."""
    branch = ctx.branch(branch_id)
    rows = shelf_stock(ctx, branch)
    on_floor: dict[int, int] = {}
    floor_cell: dict[int, tuple[int, str]] = {}
    reserve: dict[int, list] = {}
    products: dict[int, Product] = {}
    for batch, product, location, cell, zone in rows:
        products[product.id] = product
        if zone.is_sales_floor:
            on_floor[product.id] = on_floor.get(product.id, 0) + location.quantity
            floor_cell.setdefault(product.id, (cell.id, cell.code))
        else:
            reserve.setdefault(product.id, []).append((batch, location, cell))
    defaults = dict(
        ctx.db.execute(
            select(Cell.id, Cell.code).where(
                Cell.id.in_({p.default_cell_id for p in products.values() if p.default_cell_id})
            )
        ).all()
    )
    lines = []
    for product_id, sources in reserve.items():
        product = products[product_id]
        missing = product.shelf_min - on_floor.get(product_id, 0)
        if product.shelf_min <= 0 or missing <= 0:
            continue
        target = (
            (product.default_cell_id, defaults.get(product.default_cell_id))
            if product.default_cell_id in defaults
            else floor_cell.get(product_id, (None, None))
        )
        for batch, location, cell in sources:  # oldest batch first
            if missing <= 0:
                break
            take = min(missing, location.quantity)
            missing -= take
            lines.append(
                ReplenishLine(
                    product_id=product.id,
                    product_name=product.name,
                    product_code=product.code,
                    shelf_min=product.shelf_min,
                    on_shelf=on_floor.get(product_id, 0),
                    to_move=take,
                    batch_id=batch.id,
                    expiry_date=batch.expiry_date,
                    from_cell_id=cell.id,
                    from_cell=cell.code,
                    available=location.quantity,
                    to_cell_id=target[0],
                    to_cell=target[1],
                )
            )
    return sorted(lines, key=lambda line: (line.on_shelf - line.shelf_min, line.product_name))


@router.get("/stock/pick-list")
def pick_list(ctx: StockStaff, branch_id: BranchQuery = None) -> list[PickLine]:
    """Older batches kept away from the shelf while newer ones are on it (FR-39)."""
    branch = ctx.branch(branch_id)
    by_product: dict[int, list] = {}
    for batch, product, location, cell, zone in shelf_stock(ctx, branch):
        by_product.setdefault(product.id, []).append((batch, product, location, cell, zone))
    lines = []
    for entries in by_product.values():
        product = entries[0][1]
        floor = [e for e in entries if e[4].is_sales_floor]
        if not floor:
            continue

        def age(batch: Batch):
            if product.is_perishable:
                return (batch.expiry_date or date.max, batch.received_date, batch.id)
            return (batch.received_date, batch.id)

        newest_on_floor = max(floor, key=lambda e: age(e[0]))
        for batch, _, location, cell, zone in entries:
            if zone.is_sales_floor or age(batch) >= age(newest_on_floor[0]):
                continue
            lines.append(
                PickLine(
                    product_id=product.id,
                    product_name=product.name,
                    batch_id=batch.id,
                    expiry_date=batch.expiry_date,
                    received_date=batch.received_date,
                    from_cell_id=cell.id,
                    from_cell=cell.code,
                    quantity=location.quantity,
                    newer_batch_cell=newest_on_floor[3].code,
                    to_cell_id=newest_on_floor[3].id,
                    reason=(
                        f"Expires {batch.expiry_date:%d/%m/%Y}, before the batch on the shelf"
                        if product.is_perishable
                        else f"Received {batch.received_date:%d/%m/%Y}, before the batch on the shelf"
                    ),
                )
            )
    return sorted(lines, key=lambda line: (line.expiry_date or date.max, line.product_name))
