"""Damage, disposal, supplier returns (3.13) and stock counts (FR-60, FR-61)."""

from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select

from app import audit, clock, inventory, notify
from app.catalogue import find_supplier
from app.fields import Quantity, RowId, text_field
from app.inventory import Change, conflict
from app.models import (
    ApprovalStatus,
    Batch,
    BatchLocation,
    Cell,
    CountLine,
    CountScope,
    CountStatus,
    DisposalMethod,
    MovementType,
    Product,
    Recommendation,
    RemovalType,
    Severity,
    ShelfRow,
    StockCount,
    StockRemoval,
    Supplier,
    User,
    Zone,
)
from app.scope import AnyStaff, BranchQuery, Ctx, Managers, StockStaff

router = APIRouter(tags=["operations"])

MOVEMENT_FOR = {
    RemovalType.DAMAGE: MovementType.DAMAGE,
    RemovalType.DISPOSAL: MovementType.DISPOSAL,
    RemovalType.SUPPLIER_RETURN: MovementType.SUPPLIER_RETURN,
}


class RemovalRequest(BaseModel):
    type: RemovalType
    batch_id: RowId
    cell_id: RowId
    quantity: Quantity
    reason: Annotated[str, text_field(300)]
    method: DisposalMethod | None = None
    witness: Annotated[str, text_field(200)] | None = None
    supplier_id: RowId | None = None
    credit_value: int = Field(default=0, ge=0, le=1_000_000_000)
    removal_date: date | None = None
    recommendation_id: RowId | None = None

    @model_validator(mode="after")
    def details(self):
        if self.type is RemovalType.DISPOSAL and (self.method is None or not self.witness):
            raise ValueError("A disposal needs a method and a witness.")
        if self.type is RemovalType.SUPPLIER_RETURN and self.supplier_id is None:
            raise ValueError("Choose the supplier the goods go back to.")
        return self


class DecisionRequest(BaseModel):
    approve: bool
    note: Annotated[str, text_field(300)] | None = None


class RemovalOut(BaseModel):
    id: int
    type: RemovalType
    branch_id: int
    batch_id: int
    product_id: int
    product_name: str
    cell_code: str
    quantity: int
    reason: str
    method: DisposalMethod | None
    witness: str | None
    supplier_name: str | None
    credit_value: int
    loss_value: int
    removal_date: date
    status: ApprovalStatus
    requested_by_name: str
    decided_by_name: str | None
    created_at: datetime
    expiry_date: date | None


class CountRequest(BaseModel):
    branch_id: RowId | None = None
    scope: CountScope
    zone_id: RowId | None = None
    row_id: RowId | None = None
    category_id: RowId | None = None


class CountLineUpdate(BaseModel):
    line_id: RowId
    counted: int | None = Field(default=None, ge=0, le=10_000_000)
    reason: Annotated[str, text_field(300)] | None = None


class CountLinesRequest(BaseModel):
    lines: list[CountLineUpdate] = Field(max_length=5000)


class ExtraLineRequest(BaseModel):
    batch_id: RowId
    cell_id: RowId
    counted: int = Field(ge=0, le=10_000_000)
    reason: Annotated[str, text_field(300)] | None = None


class CountLineOut(BaseModel):
    id: int
    batch_id: int
    product_id: int
    product_code: str
    product_name: str
    cell_id: int
    cell_code: str
    expiry_date: date | None
    expected: int
    counted: int | None
    variance: int | None
    variance_value: int | None
    reason: str | None


class CountOut(BaseModel):
    id: int
    branch_id: int
    scope: CountScope
    scope_label: str
    status: CountStatus
    started_by_name: str
    created_at: datetime
    decided_at: datetime | None
    decision_note: str | None
    lines_total: int
    lines_counted: int
    variance_units: int
    variance_value: int


class CountDetail(CountOut):
    lines: list[CountLineOut]


# ---------------------------------------------------------------- removals


def removal_outputs(ctx: Ctx, removals: list[StockRemoval]) -> list[RemovalOut]:
    batches = {
        b.id: (b, name)
        for b, name in ctx.db.execute(
            select(Batch, Product.name)
            .join(Product, Product.id == Batch.product_id)
            .where(Batch.id.in_({r.batch_id for r in removals}))
        )
    }
    cells = dict(ctx.db.execute(select(Cell.id, Cell.code).where(Cell.id.in_({r.cell_id for r in removals}))).all())
    suppliers = dict(
        ctx.db.execute(
            select(Supplier.id, Supplier.name).where(
                Supplier.id.in_({r.supplier_id for r in removals if r.supplier_id})
            )
        ).all()
    )
    people = {r.requested_by for r in removals} | {r.decided_by for r in removals if r.decided_by}
    names = dict(ctx.db.execute(select(User.id, User.full_name).where(User.id.in_(people))).all())
    return [
        RemovalOut(
            id=r.id, type=r.type, branch_id=r.branch_id, batch_id=r.batch_id,
            product_id=batches[r.batch_id][0].product_id,
            product_name=batches[r.batch_id][1], cell_code=cells.get(r.cell_id, ""),
            quantity=r.quantity, reason=r.reason, method=r.method, witness=r.witness,
            supplier_name=suppliers.get(r.supplier_id), credit_value=r.credit_value,
            loss_value=r.loss_value, removal_date=r.removal_date, status=r.status,
            requested_by_name=names.get(r.requested_by, ""),
            decided_by_name=names.get(r.decided_by), created_at=r.created_at,
            expiry_date=batches[r.batch_id][0].expiry_date,
        )
        for r in removals
    ]


def carry_out(ctx: Ctx, removal: StockRemoval) -> None:
    """Take the units out of stock and record the loss (FR-84)."""
    batch = inventory.lock_batch(ctx.db, ctx.org_id, removal.batch_id)
    cell = inventory.find_cell(ctx.db, ctx.org_id, removal.cell_id, batch.branch_id)
    inventory.apply(ctx.db, ctx.org, ctx.user, batch,
                    Change(MOVEMENT_FOR[removal.type], removal.quantity, from_cell=cell,
                           reference=f"removal:{removal.id}", reason=removal.reason))
    removal.loss_value = max(0, removal.quantity * batch.cost_price - removal.credit_value)
    if removal.recommendation_id:
        recommendation = ctx.db.get(Recommendation, removal.recommendation_id)
        if recommendation is not None and recommendation.organisation_id == ctx.org_id:
            recommendation.outcome_units_sold = 0
            recommendation.outcome_loss_avoided = removal.credit_value


@router.post("/removals", status_code=status.HTTP_201_CREATED)
def record_removal(data: RemovalRequest, ctx: StockStaff) -> RemovalOut:
    """Damage and supplier returns happen at once. Disposals wait for a manager
    unless a manager records them (FR-83, BR-07)."""
    batch = inventory.lock_batch(ctx.db, ctx.org_id, data.batch_id)
    ctx.check_branch(batch.branch_id)
    inventory.find_cell(ctx.db, ctx.org_id, data.cell_id, batch.branch_id)
    if inventory.quantity_in(ctx.db, batch.id, data.cell_id) < data.quantity:
        raise conflict("That cell does not hold that many units of this batch.")
    if data.type is RemovalType.SUPPLIER_RETURN:
        supplier = find_supplier(ctx.db, ctx.org_id, data.supplier_id)
        if not supplier.accepts_returns:
            raise conflict(f"{supplier.name} does not accept returns.")
        if batch.expiry_date is not None and not inventory.is_expired(batch):
            days_left = (batch.expiry_date - clock.today()).days
            if days_left < supplier.min_return_days:
                raise conflict(
                    f"{supplier.name} takes returns only with {supplier.min_return_days}"
                    f" or more days left; this batch has {days_left}."
                )
    if data.type is RemovalType.DISPOSAL and data.method is DisposalMethod.DONATED:
        if inventory.is_expired(batch):  # BR-04: donate only before expiry
            raise conflict("Expired goods cannot be donated.")
    if data.recommendation_id:
        recommendation = ctx.db.get(Recommendation, data.recommendation_id)
        if recommendation is None or recommendation.organisation_id != ctx.org_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Recommendation not found.")

    immediate = data.type is not RemovalType.DISPOSAL or ctx.is_manager
    removal = StockRemoval(
        organisation_id=ctx.org_id,
        branch_id=batch.branch_id,
        type=data.type,
        batch_id=batch.id,
        cell_id=data.cell_id,
        quantity=data.quantity,
        reason=data.reason,
        method=data.method,
        witness=data.witness,
        supplier_id=data.supplier_id,
        credit_value=data.credit_value,
        loss_value=max(0, data.quantity * batch.cost_price - data.credit_value),
        removal_date=data.removal_date or clock.today(),
        status=ApprovalStatus.APPROVED if immediate else ApprovalStatus.PENDING,
        requested_by=ctx.user.id,
        decided_by=ctx.user.id if immediate else None,
        decided_at=clock.now() if immediate else None,
        recommendation_id=data.recommendation_id,
    )
    ctx.db.add(removal)
    ctx.db.flush()
    if immediate:
        carry_out(ctx, removal)
    else:
        notify.send(
            ctx.db, ctx.org_id, roles=notify.MANAGERS, branch_id=batch.branch_id,
            kind="approval", severity=Severity.WARNING,
            title="A disposal needs your approval",
            body=f"{data.quantity} unit(s): {data.reason}", link="/approvals",
            dedupe_key=f"approval:removal:{removal.id}",
        )
    audit.record(ctx.db, ctx.user, f"{data.type.value}_recorded", "stock_removal", removal.id,
                 new=data.model_dump())
    ctx.db.commit()
    return removal_outputs(ctx, [removal])[0]


@router.get("/removals")
def list_removals(
    ctx: AnyStaff,
    branch_id: BranchQuery = None,
    type_filter: Annotated[RemovalType | None, Query(alias="type")] = None,
    status_filter: Annotated[ApprovalStatus | None, Query(alias="status")] = None,
    date_from: date | None = None,
    date_to: date | None = None,
) -> list[RemovalOut]:
    query = select(StockRemoval).where(
        StockRemoval.organisation_id == ctx.org_id,
        StockRemoval.branch_id.in_(ctx.branches(branch_id)),
    )
    if type_filter:
        query = query.where(StockRemoval.type == type_filter)
    if status_filter:
        query = query.where(StockRemoval.status == status_filter)
    if date_from:
        query = query.where(StockRemoval.removal_date >= date_from)
    if date_to:
        query = query.where(StockRemoval.removal_date <= date_to)
    removals = ctx.db.scalars(query.order_by(StockRemoval.id.desc()).limit(500)).all()
    return removal_outputs(ctx, list(removals))


@router.post("/removals/{removal_id}/decision")
def decide_removal(removal_id: RowId, data: DecisionRequest, ctx: Managers) -> RemovalOut:
    removal = ctx.db.scalar(
        select(StockRemoval)
        .where(StockRemoval.id == removal_id, StockRemoval.organisation_id == ctx.org_id)
        .with_for_update()
    )
    if removal is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Record not found.")
    ctx.check_branch(removal.branch_id)
    if removal.status is not ApprovalStatus.PENDING:
        raise conflict("This has already been decided.")
    removal.decided_by = ctx.user.id
    removal.decided_at = clock.now()
    removal.decision_note = data.note
    if data.approve:
        carry_out(ctx, removal)
        removal.status = ApprovalStatus.APPROVED
    else:
        removal.status = ApprovalStatus.REJECTED
    audit.record(ctx.db, ctx.user,
                 "disposal_approved" if data.approve else "disposal_rejected",
                 "stock_removal", removal.id, new={"note": data.note})
    ctx.db.commit()
    return removal_outputs(ctx, [removal])[0]


# ---------------------------------------------------------------- stock counts


def find_count(ctx: Ctx, count_id: int, lock: bool = False) -> StockCount:
    query = select(StockCount).where(
        StockCount.id == count_id, StockCount.organisation_id == ctx.org_id
    )
    if lock:
        query = query.with_for_update()
    count = ctx.db.scalar(query)
    if count is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Count not found.")
    ctx.check_branch(count.branch_id)
    return count


def scope_label(ctx: Ctx, count: StockCount) -> str:
    if count.scope is CountScope.ZONE:
        return "Zone " + ctx.db.get_one(Zone, count.zone_id).name
    if count.scope is CountScope.ROW:
        row = ctx.db.get_one(ShelfRow, count.row_id)
        zone = ctx.db.get_one(Zone, row.zone_id)
        return f"Row {zone.code}-R{row.number:02d}"
    if count.scope is CountScope.CATEGORY:
        from app.models import Category

        return "Category " + ctx.db.get_one(Category, count.category_id).name
    return "Whole branch"


def count_lines(ctx: Ctx, count: StockCount) -> list[CountLineOut]:
    rows = ctx.db.execute(
        select(CountLine, Batch, Product, Cell)
        .join(Batch, Batch.id == CountLine.batch_id)
        .join(Product, Product.id == Batch.product_id)
        .join(Cell, Cell.id == CountLine.cell_id)
        .where(CountLine.count_id == count.id)
        .order_by(Cell.code, Product.name, Batch.expiry_date)
    ).all()
    return [
        CountLineOut(
            id=line.id, batch_id=batch.id, product_id=product.id,
            product_code=product.code, product_name=product.name, cell_id=cell.id,
            cell_code=cell.code, expiry_date=batch.expiry_date, expected=line.expected,
            counted=line.counted,
            variance=None if line.counted is None else line.counted - line.expected,
            variance_value=None if line.counted is None
            else (line.counted - line.expected) * batch.cost_price,
            reason=line.reason,
        )
        for line, batch, product, cell in rows
    ]


def count_out(ctx: Ctx, count: StockCount, lines: list[CountLineOut]) -> CountOut:
    counted = [line for line in lines if line.counted is not None]
    return CountOut(
        id=count.id, branch_id=count.branch_id, scope=count.scope,
        scope_label=scope_label(ctx, count), status=count.status,
        started_by_name=ctx.db.get_one(User, count.started_by).full_name,
        created_at=count.created_at, decided_at=count.decided_at,
        decision_note=count.decision_note, lines_total=len(lines),
        lines_counted=len(counted),
        variance_units=sum(abs(line.variance) for line in counted),
        variance_value=sum(line.variance_value for line in counted),
    )


@router.post("/counts", status_code=status.HTTP_201_CREATED)
def start_count(data: CountRequest, ctx: StockStaff) -> CountDetail:
    """Start a count by branch, zone, row or category; lists what should be there."""
    branch_id = ctx.branch(data.branch_id)
    query = (
        select(BatchLocation)
        .join(Batch, Batch.id == BatchLocation.batch_id)
        .join(Cell, Cell.id == BatchLocation.cell_id)
        .join(ShelfRow, ShelfRow.id == Cell.row_id)
        .join(Product, Product.id == Batch.product_id)
        .where(
            Batch.organisation_id == ctx.org_id,
            Batch.branch_id == branch_id,
            BatchLocation.quantity > 0,
        )
    )
    if data.scope is CountScope.ZONE:
        if data.zone_id is None:
            raise conflict("Choose a zone.")
        query = query.where(ShelfRow.zone_id == data.zone_id)
    elif data.scope is CountScope.ROW:
        if data.row_id is None:
            raise conflict("Choose a row.")
        query = query.where(ShelfRow.id == data.row_id)
    elif data.scope is CountScope.CATEGORY:
        if data.category_id is None:
            raise conflict("Choose a category.")
        query = query.where(Product.category_id == data.category_id)
    open_count = ctx.db.scalar(
        select(StockCount.id).where(
            StockCount.branch_id == branch_id,
            StockCount.status.in_([CountStatus.COUNTING, CountStatus.SUBMITTED]),
        ).limit(1)
    )
    if open_count is not None:
        raise conflict(f"Count #{open_count} is still open in this branch. Finish it first.")
    count = StockCount(
        organisation_id=ctx.org_id, branch_id=branch_id, scope=data.scope,
        zone_id=data.zone_id if data.scope is CountScope.ZONE else None,
        row_id=data.row_id if data.scope is CountScope.ROW else None,
        category_id=data.category_id if data.scope is CountScope.CATEGORY else None,
        status=CountStatus.COUNTING, started_by=ctx.user.id,
    )
    ctx.db.add(count)
    ctx.db.flush()
    for location in ctx.db.scalars(query):
        ctx.db.add(
            CountLine(count_id=count.id, batch_id=location.batch_id,
                      cell_id=location.cell_id, expected=location.quantity)
        )
    ctx.db.flush()
    audit.record(ctx.db, ctx.user, "count_started", "stock_count", count.id,
                 new=data.model_dump())
    ctx.db.commit()
    return get_count(count.id, ctx)


@router.get("/counts")
def list_counts(ctx: StockStaff, branch_id: BranchQuery = None) -> list[CountOut]:
    counts = ctx.db.scalars(
        select(StockCount)
        .where(StockCount.organisation_id == ctx.org_id,
               StockCount.branch_id.in_(ctx.branches(branch_id)))
        .order_by(StockCount.id.desc())
        .limit(200)
    ).all()
    return [count_out(ctx, c, count_lines(ctx, c)) for c in counts]


@router.get("/counts/{count_id}")
def get_count(count_id: RowId, ctx: StockStaff) -> CountDetail:
    count = find_count(ctx, count_id)
    lines = count_lines(ctx, count)
    return CountDetail(**count_out(ctx, count, lines).model_dump(), lines=lines)


@router.put("/counts/{count_id}/lines")
def enter_counts(count_id: RowId, data: CountLinesRequest, ctx: StockStaff) -> CountDetail:
    count = find_count(ctx, count_id, lock=True)
    if count.status is not CountStatus.COUNTING:
        raise conflict("This count is no longer open for entries.")
    lines = {
        line.id: line
        for line in ctx.db.scalars(
            select(CountLine).where(
                CountLine.count_id == count.id,
                CountLine.id.in_([u.line_id for u in data.lines]),
            )
        )
    }
    for update_ in data.lines:
        line = lines.get(update_.line_id)
        if line is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Count line not found.")
        line.counted = update_.counted
        line.reason = update_.reason
    ctx.db.commit()
    return get_count(count.id, ctx)


@router.post("/counts/{count_id}/extra-line")
def add_found_stock(count_id: RowId, data: ExtraLineRequest, ctx: StockStaff) -> CountDetail:
    """Record units found in a cell where the system expected none."""
    count = find_count(ctx, count_id, lock=True)
    if count.status is not CountStatus.COUNTING:
        raise conflict("This count is no longer open for entries.")
    batch = inventory.lock_batch(ctx.db, ctx.org_id, data.batch_id)
    if batch.branch_id != count.branch_id:
        raise conflict("That batch is in another branch.")
    inventory.find_cell(ctx.db, ctx.org_id, data.cell_id, count.branch_id)
    exists = ctx.db.scalar(
        select(CountLine.id).where(
            CountLine.count_id == count.id, CountLine.batch_id == batch.id,
            CountLine.cell_id == data.cell_id,
        )
    )
    if exists:
        raise conflict("That batch and cell are already on the count sheet.")
    ctx.db.add(
        CountLine(count_id=count.id, batch_id=batch.id, cell_id=data.cell_id,
                  expected=inventory.quantity_in(ctx.db, batch.id, data.cell_id),
                  counted=data.counted, reason=data.reason)
    )
    ctx.db.commit()
    return get_count(count.id, ctx)


@router.post("/counts/{count_id}/submit")
def submit_count(count_id: RowId, ctx: StockStaff) -> CountDetail:
    count = find_count(ctx, count_id, lock=True)
    if count.status is not CountStatus.COUNTING:
        raise conflict("This count was already submitted.")
    missing = ctx.db.scalar(
        select(func.count()).where(CountLine.count_id == count.id, CountLine.counted.is_(None))
    )
    if missing:
        raise conflict(f"{missing} line(s) have no counted quantity yet.")
    count.status = CountStatus.SUBMITTED
    count.submitted_by = ctx.user.id
    notify.send(
        ctx.db, ctx.org_id, roles=notify.MANAGERS, branch_id=count.branch_id,
        kind="approval", severity=Severity.INFO,
        title=f"Stock count #{count.id} is ready for approval",
        body="Review the variances and post them as adjustments.",
        link=f"/counts/{count.id}", dedupe_key=f"approval:count:{count.id}",
    )
    audit.record(ctx.db, ctx.user, "count_submitted", "stock_count", count.id)
    ctx.db.commit()
    return get_count(count.id, ctx)


@router.post("/counts/{count_id}/decision")
def decide_count(count_id: RowId, data: DecisionRequest, ctx: Managers) -> CountDetail:
    """Post variances as adjustments, each with a reason (FR-61)."""
    count = find_count(ctx, count_id, lock=True)
    if count.status is not CountStatus.SUBMITTED:
        raise conflict("Only submitted counts can be decided.")
    count.decided_by = ctx.user.id
    count.decided_at = clock.now()
    count.decision_note = data.note
    if not data.approve:
        count.status = CountStatus.REJECTED
        audit.record(ctx.db, ctx.user, "count_rejected", "stock_count", count.id,
                     new={"note": data.note})
        ctx.db.commit()
        return get_count(count.id, ctx)
    lines = ctx.db.scalars(
        select(CountLine).where(CountLine.count_id == count.id, CountLine.counted != CountLine.expected)
    ).all()
    for line in lines:
        reason = line.reason or data.note
        if not reason:
            raise conflict("Every variance needs a reason. Add one to the lines or the note.")
        batch = inventory.lock_batch(ctx.db, ctx.org_id, line.batch_id)
        cell = ctx.db.get_one(Cell, line.cell_id)
        variance = line.counted - line.expected
        if variance > 0:
            # Found more than was ever received: raise the received figure too.
            room = batch.qty_received - batch.qty_remaining
            if variance > room:
                batch.qty_received += variance - room
            inventory.apply(ctx.db, ctx.org, ctx.user, batch,
                            Change(MovementType.ADJUSTMENT, variance, to_cell=cell,
                                   reference=f"count:{count.id}", reason=reason))
        else:
            available = inventory.quantity_in(ctx.db, batch.id, cell.id)
            units = min(-variance, available)
            if units:
                inventory.apply(ctx.db, ctx.org, ctx.user, batch,
                                Change(MovementType.ADJUSTMENT, units, from_cell=cell,
                                       reference=f"count:{count.id}", reason=reason))
    count.status = CountStatus.APPROVED
    audit.record(ctx.db, ctx.user, "count_approved", "stock_count", count.id,
                 new={"adjusted_lines": len(lines), "note": data.note})
    ctx.db.commit()
    return get_count(count.id, ctx)
