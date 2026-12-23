"""Store layout: zones, rows and cells (section 3.2)."""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app import audit
from app.fields import RowId, text_field
from app.models import (
    Batch,
    BatchLocation,
    BatchStatus,
    Cell,
    CountLine,
    Product,
    SaleItem,
    ShelfRow,
    StockMovement,
    StockRemoval,
    StorageType,
    Zone,
)
from app.scope import AnyStaff, BranchQuery, StockStaff

router = APIRouter(prefix="/layout", tags=["layout"])

# Worst first, for colouring a cell by the stock it holds (FR-13).
STATUS_RANK = {
    BatchStatus.EXPIRED: 0,
    BatchStatus.CRITICAL: 1,
    BatchStatus.NEAR_EXPIRY: 2,
    BatchStatus.SAFE: 3,
    BatchStatus.NO_EXPIRY: 4,
}


class ZoneRequest(BaseModel):
    name: Annotated[str, text_field(60)]
    storage_type: StorageType
    is_sales_floor: bool = False


class NewZoneRequest(ZoneRequest):
    branch_id: RowId | None = None
    code: str = Field(pattern=r"^[A-Za-z0-9]{1,6}$")


class RowRequest(BaseModel):
    cells: int = Field(ge=1, le=200)
    number: int | None = Field(default=None, ge=1, le=999)
    capacity: int | None = Field(default=None, ge=1, le=1_000_000)
    description: Annotated[str, text_field(100)] | None = None


class RowUpdate(BaseModel):
    description: Annotated[str, text_field(100)] | None = None
    is_active: bool = True


class AddCellsRequest(BaseModel):
    cells: int = Field(ge=1, le=200)
    capacity: int | None = Field(default=None, ge=1, le=1_000_000)


class CellUpdate(BaseModel):
    capacity: int | None = Field(default=None, ge=1, le=1_000_000)
    is_prime: bool = False
    is_active: bool = True


class ZoneResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    branch_id: int
    name: str
    code: str
    storage_type: StorageType
    is_sales_floor: bool
    is_active: bool


class CellResponse(BaseModel):
    id: int
    code: str
    number: int
    capacity: int | None
    is_prime: bool
    is_active: bool
    quantity: int
    worst_status: BatchStatus | None


class RowResponse(BaseModel):
    id: int
    number: int
    code: str
    description: str | None
    is_active: bool
    cells: list[CellResponse]


class ZoneGrid(ZoneResponse):
    rows: list[RowResponse]


class CellOption(BaseModel):
    id: int
    code: str
    zone_name: str
    is_sales_floor: bool
    is_prime: bool
    is_active: bool
    capacity: int | None
    quantity: int


class CellContent(BaseModel):
    batch_id: int
    product_id: int
    product_code: str
    product_name: str
    quantity: int
    expiry_date: str | None
    received_date: str
    status: BatchStatus


class CellDetail(BaseModel):
    id: int
    code: str
    zone_name: str
    branch_id: int
    capacity: int | None
    is_prime: bool
    is_active: bool
    quantity: int
    contents: list[CellContent]
    default_for: list[str]


def cell_code(zone_code: str, row_number: int, cell_number: int) -> str:
    return f"{zone_code.upper()}-R{row_number:02d}-C{cell_number:02d}"


def find_zone(ctx, zone_id: int) -> Zone:
    zone = ctx.db.scalar(
        select(Zone).where(Zone.id == zone_id, Zone.organisation_id == ctx.org_id)
    )
    if zone is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Zone not found.")
    ctx.check_branch(zone.branch_id)
    return zone


def find_row(ctx, row_id: int) -> tuple[ShelfRow, Zone]:
    row = ctx.db.scalar(
        select(ShelfRow).where(
            ShelfRow.id == row_id, ShelfRow.organisation_id == ctx.org_id
        )
    )
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Row not found.")
    return row, find_zone(ctx, row.zone_id)


def find_cell(ctx, cell_id: int) -> Cell:
    cell = ctx.db.scalar(
        select(Cell).where(Cell.id == cell_id, Cell.organisation_id == ctx.org_id)
    )
    if cell is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Cell not found.")
    ctx.check_branch(cell.branch_id)
    return cell


def stock_in_cells(ctx, cell_ids: list[int]) -> dict[int, int]:
    rows = ctx.db.execute(
        select(BatchLocation.cell_id, func.sum(BatchLocation.quantity))
        .where(BatchLocation.cell_id.in_(cell_ids))
        .group_by(BatchLocation.cell_id)
    )
    return {cell_id: int(total) for cell_id, total in rows}


def add_cells(ctx, row: ShelfRow, zone: Zone, count: int, capacity: int | None) -> None:
    last = ctx.db.scalar(
        select(func.coalesce(func.max(Cell.number), 0)).where(Cell.row_id == row.id)
    )
    if last + count > 999:
        raise HTTPException(status.HTTP_409_CONFLICT, "A row can have up to 999 cells.")
    for number in range(last + 1, last + count + 1):
        ctx.db.add(
            Cell(
                organisation_id=ctx.org_id,
                branch_id=zone.branch_id,
                row_id=row.id,
                number=number,
                code=cell_code(zone.code, row.number, number),
                capacity=capacity,
            )
        )


# ---------------------------------------------------------------- zones


@router.get("/zones")
def list_zones(ctx: AnyStaff, branch_id: BranchQuery = None) -> list[ZoneResponse]:
    return ctx.db.scalars(
        select(Zone)
        .where(Zone.organisation_id == ctx.org_id, Zone.branch_id.in_(ctx.branches(branch_id)))
        .order_by(Zone.branch_id, Zone.code)
    ).all()


@router.post("/zones", status_code=status.HTTP_201_CREATED)
def add_zone(data: NewZoneRequest, ctx: StockStaff) -> ZoneResponse:
    zone = Zone(
        organisation_id=ctx.org_id,
        branch_id=ctx.branch(data.branch_id),
        name=data.name,
        code=data.code.upper(),
        storage_type=data.storage_type,
        is_sales_floor=data.is_sales_floor,
    )
    ctx.db.add(zone)
    try:
        ctx.db.flush()
    except IntegrityError as error:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "This branch already has a zone with that code."
        ) from error
    audit.record(ctx.db, ctx.user, "zone_added", "zone", zone.id, new=data.model_dump())
    ctx.db.commit()
    return zone


@router.put("/zones/{zone_id}")
def edit_zone(zone_id: RowId, data: ZoneRequest, ctx: StockStaff) -> ZoneResponse:
    zone = find_zone(ctx, zone_id)
    zone.name = data.name
    zone.storage_type = data.storage_type
    zone.is_sales_floor = data.is_sales_floor
    audit.record(ctx.db, ctx.user, "zone_edited", "zone", zone.id, new=data.model_dump())
    ctx.db.commit()
    return zone


@router.put("/zones/{zone_id}/active")
def set_zone_active(zone_id: RowId, is_active: bool, ctx: StockStaff) -> ZoneResponse:
    zone = find_zone(ctx, zone_id)
    if not is_active:
        held = ctx.db.scalar(
            select(func.coalesce(func.sum(BatchLocation.quantity), 0))
            .join(Cell, Cell.id == BatchLocation.cell_id)
            .join(ShelfRow, ShelfRow.id == Cell.row_id)
            .where(ShelfRow.zone_id == zone.id)
        )
        if held:
            raise HTTPException(
                status.HTTP_409_CONFLICT, "This zone still holds stock. Move it first."
            )
    zone.is_active = is_active
    audit.record(ctx.db, ctx.user, "zone_active_set", "zone", zone.id,
                 new={"is_active": is_active})
    ctx.db.commit()
    return zone


# ---------------------------------------------------------------- rows and cells


@router.post("/zones/{zone_id}/rows", status_code=status.HTTP_201_CREATED)
def add_row(zone_id: RowId, data: RowRequest, ctx: StockStaff) -> RowResponse:
    """Add a row and number its cells automatically (FR-09)."""
    zone = find_zone(ctx, zone_id)
    number = data.number or (
        ctx.db.scalar(
            select(func.coalesce(func.max(ShelfRow.number), 0)).where(
                ShelfRow.zone_id == zone.id
            )
        )
        + 1
    )
    row = ShelfRow(
        organisation_id=ctx.org_id,
        zone_id=zone.id,
        number=number,
        description=data.description,
    )
    ctx.db.add(row)
    try:
        ctx.db.flush()
    except IntegrityError as error:
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"Row R{number:02d} already exists in this zone."
        ) from error
    add_cells(ctx, row, zone, data.cells, data.capacity)
    ctx.db.flush()
    audit.record(ctx.db, ctx.user, "row_added", "row", row.id,
                 new={"zone": zone.code, "number": number, "cells": data.cells})
    ctx.db.commit()
    return grid_row(ctx, row, zone)


@router.put("/rows/{row_id}")
def edit_row(row_id: RowId, data: RowUpdate, ctx: StockStaff) -> RowResponse:
    row, zone = find_row(ctx, row_id)
    if not data.is_active:
        cells = list(ctx.db.scalars(select(Cell.id).where(Cell.row_id == row.id)))
        if any(stock_in_cells(ctx, cells).values()):
            raise HTTPException(
                status.HTTP_409_CONFLICT, "This row still holds stock. Move it first."
            )
    row.description = data.description
    row.is_active = data.is_active
    audit.record(ctx.db, ctx.user, "row_edited", "row", row.id, new=data.model_dump())
    ctx.db.commit()
    return grid_row(ctx, row, zone)


@router.post("/rows/{row_id}/cells", status_code=status.HTTP_201_CREATED)
def add_more_cells(row_id: RowId, data: AddCellsRequest, ctx: StockStaff) -> RowResponse:
    row, zone = find_row(ctx, row_id)
    add_cells(ctx, row, zone, data.cells, data.capacity)
    ctx.db.flush()
    audit.record(ctx.db, ctx.user, "cells_added", "row", row.id, new=data.model_dump())
    ctx.db.commit()
    return grid_row(ctx, row, zone)


@router.put("/cells/{cell_id}")
def edit_cell(cell_id: RowId, data: CellUpdate, ctx: StockStaff) -> CellOption:
    cell = find_cell(ctx, cell_id)
    held = stock_in_cells(ctx, [cell.id]).get(cell.id, 0)
    if not data.is_active and held:
        raise HTTPException(  # BR-09
            status.HTTP_409_CONFLICT, "A cell that holds stock cannot be deactivated."
        )
    before = audit.snapshot(cell, ["capacity", "is_prime", "is_active"])
    cell.capacity = data.capacity
    cell.is_prime = data.is_prime
    cell.is_active = data.is_active
    old, new = audit.changes(before, data.model_dump())
    audit.record(ctx.db, ctx.user, "cell_edited", "cell", cell.id, old, new)
    ctx.db.commit()
    return cell_options(ctx, [cell.id])[0]


@router.delete("/cells/{cell_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_cell(cell_id: RowId, ctx: StockStaff) -> None:
    """Delete a cell that was never used. Used cells can only be deactivated."""
    cell = find_cell(ctx, cell_id)
    if stock_in_cells(ctx, [cell.id]).get(cell.id):
        raise HTTPException(  # FR-11
            status.HTTP_409_CONFLICT, "A cell that holds stock cannot be deleted."
        )
    used = any(
        ctx.db.scalar(select(column).where(condition).limit(1)) is not None
        for column, condition in [
            (StockMovement.id, (StockMovement.from_cell_id == cell.id)
             | (StockMovement.to_cell_id == cell.id)),
            (SaleItem.id, SaleItem.cell_id == cell.id),
            (StockRemoval.id, StockRemoval.cell_id == cell.id),
            (CountLine.id, CountLine.cell_id == cell.id),
            (Product.id, Product.default_cell_id == cell.id),
        ]
    )
    if used:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This cell has stock history, so it is kept. Deactivate it instead.",
        )
    ctx.db.delete(cell)
    audit.record(ctx.db, ctx.user, "cell_deleted", "cell", cell_id, old={"code": cell.code})
    ctx.db.commit()


# ---------------------------------------------------------------- views


def grid_row(ctx, row: ShelfRow, zone: Zone) -> RowResponse:
    return grid_rows(ctx, [row], zone)[0]


def grid_rows(ctx, rows: list[ShelfRow], zone: Zone) -> list[RowResponse]:
    cells = ctx.db.scalars(
        select(Cell).where(Cell.row_id.in_([r.id for r in rows])).order_by(Cell.number)
    ).all()
    ids = [c.id for c in cells]
    totals = stock_in_cells(ctx, ids)
    statuses: dict[int, BatchStatus] = {}
    for cell_id, batch_status in ctx.db.execute(
        select(BatchLocation.cell_id, Batch.status)
        .join(Batch, Batch.id == BatchLocation.batch_id)
        .where(BatchLocation.cell_id.in_(ids), BatchLocation.quantity > 0)
    ):
        current = statuses.get(cell_id)
        if current is None or STATUS_RANK.get(batch_status, 9) < STATUS_RANK.get(current, 9):
            statuses[cell_id] = batch_status
    by_row: dict[int, list[CellResponse]] = {r.id: [] for r in rows}
    for cell in cells:
        by_row[cell.row_id].append(
            CellResponse(
                id=cell.id,
                code=cell.code,
                number=cell.number,
                capacity=cell.capacity,
                is_prime=cell.is_prime,
                is_active=cell.is_active,
                quantity=totals.get(cell.id, 0),
                worst_status=statuses.get(cell.id),
            )
        )
    return [
        RowResponse(
            id=row.id,
            number=row.number,
            code=f"{zone.code}-R{row.number:02d}",
            description=row.description,
            is_active=row.is_active,
            cells=by_row[row.id],
        )
        for row in rows
    ]


@router.get("/grid")
def layout_grid(ctx: AnyStaff, branch_id: BranchQuery = None) -> list[ZoneGrid]:
    """Every zone with its rows and cells, coloured by expiry status (FR-13)."""
    zones = ctx.db.scalars(
        select(Zone)
        .where(Zone.organisation_id == ctx.org_id, Zone.branch_id.in_(ctx.branches(branch_id)))
        .order_by(Zone.branch_id, Zone.code)
    ).all()
    result = []
    for zone in zones:
        rows = ctx.db.scalars(
            select(ShelfRow).where(ShelfRow.zone_id == zone.id).order_by(ShelfRow.number)
        ).all()
        result.append(
            ZoneGrid(
                **ZoneResponse.model_validate(zone).model_dump(),
                rows=grid_rows(ctx, rows, zone) if rows else [],
            )
        )
    return result


def cell_options(ctx, ids: list[int] | None = None, branch_ids: list[int] | None = None):
    query = (
        select(Cell, Zone)
        .join(ShelfRow, ShelfRow.id == Cell.row_id)
        .join(Zone, Zone.id == ShelfRow.zone_id)
        .where(Cell.organisation_id == ctx.org_id)
    )
    if ids is not None:
        query = query.where(Cell.id.in_(ids))
    if branch_ids is not None:
        query = query.where(Cell.branch_id.in_(branch_ids))
    found = ctx.db.execute(query.order_by(Cell.code)).all()
    totals = stock_in_cells(ctx, [cell.id for cell, _ in found])
    return [
        CellOption(
            id=cell.id,
            code=cell.code,
            zone_name=zone.name,
            is_sales_floor=zone.is_sales_floor,
            is_prime=cell.is_prime,
            is_active=cell.is_active and zone.is_active,
            capacity=cell.capacity,
            quantity=totals.get(cell.id, 0),
        )
        for cell, zone in found
    ]


@router.get("/cells")
def list_cells(ctx: AnyStaff, branch_id: BranchQuery = None) -> list[CellOption]:
    """Every cell, for location pickers."""
    return cell_options(ctx, branch_ids=ctx.branches(branch_id))


@router.get("/cells/lookup")
def find_cell_by_code(
    ctx: AnyStaff, code: Annotated[str, Query(max_length=30)], branch_id: BranchQuery = None
) -> CellDetail:
    """Open a cell from its scanned label (FR-40)."""
    cell = ctx.db.scalar(
        select(Cell).where(
            Cell.organisation_id == ctx.org_id,
            Cell.branch_id.in_(ctx.branches(branch_id)),
            Cell.code == code.strip().upper(),
        )
    )
    if cell is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No cell has that code.")
    return cell_detail(cell.id, ctx)


@router.get("/cells/{cell_id}")
def cell_detail(cell_id: RowId, ctx: AnyStaff) -> CellDetail:
    """Everything a cell holds (FR-36)."""
    cell = find_cell(ctx, cell_id)
    option = cell_options(ctx, [cell.id])[0]
    contents = ctx.db.execute(
        select(BatchLocation.quantity, Batch, Product)
        .join(Batch, Batch.id == BatchLocation.batch_id)
        .join(Product, Product.id == Batch.product_id)
        .where(BatchLocation.cell_id == cell.id, BatchLocation.quantity > 0)
        .order_by(Batch.expiry_date.asc().nulls_last(), Batch.received_date)
    ).all()
    default_for = list(
        ctx.db.scalars(select(Product.name).where(Product.default_cell_id == cell.id))
    )
    return CellDetail(
        id=cell.id,
        code=cell.code,
        zone_name=option.zone_name,
        branch_id=cell.branch_id,
        capacity=cell.capacity,
        is_prime=cell.is_prime,
        is_active=option.is_active,
        quantity=option.quantity,
        default_for=default_for,
        contents=[
            CellContent(
                batch_id=batch.id,
                product_id=product.id,
                product_code=product.code,
                product_name=product.name,
                quantity=quantity,
                expiry_date=batch.expiry_date.isoformat() if batch.expiry_date else None,
                received_date=batch.received_date.isoformat(),
                status=batch.status,
            )
            for quantity, batch, product in contents
        ],
    )
