"""The till: shifts, sales, voids and customer returns (sections 3.7 and 3.13)."""

from datetime import date, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app import audit, clock, inventory, notify
from app.fields import Quantity, RowId, text_field
from app.inventory import Change, conflict
from app.models import (
    ApprovalStatus,
    Batch,
    Branch,
    Cell,
    CustomerReturn,
    MovementType,
    PaymentMethod,
    Product,
    RemovalType,
    ReturnStatus,
    Sale,
    SaleItem,
    SaleStatus,
    Severity,
    Shift,
    StockRemoval,
    User,
)
from app.pricing import price_cart, vat_in
from app.scope import BranchQuery, Ctx, Managers, SalesStaff

router = APIRouter(tags=["sales"])


# ---------------------------------------------------------------- schemas


class CartLine(BaseModel):
    product_id: RowId
    quantity: Quantity


class QuoteRequest(BaseModel):
    branch_id: RowId | None = None
    lines: list[CartLine] = Field(min_length=1, max_length=200)


class QuoteLine(BaseModel):
    product_id: int
    product_code: str
    product_name: str
    quantity: int
    unit_price: int
    subtotal: int
    discount: int
    total: int
    promotions: list[str]


class Quote(BaseModel):
    lines: list[QuoteLine]
    subtotal: int
    discount: int
    total: int
    vat: int


class SaleRequest(QuoteRequest):
    client_id: str = Field(min_length=8, max_length=40, pattern=r"^[A-Za-z0-9-]+$")
    payment_method: PaymentMethod
    amount_received: int = Field(ge=0, le=1_000_000_000)
    sold_at: datetime | None = None  # when recorded offline (FR-50)
    recorded_offline: bool = False


class SaleItemOut(BaseModel):
    id: int
    product_id: int
    product_name: str
    batch_id: int
    cell_code: str
    quantity: int
    unit_price: int
    discount: int
    line_total: int
    returned_quantity: int
    promotion: str | None


class SaleOut(BaseModel):
    id: int
    branch_id: int
    branch_name: str
    shop_name: str
    receipt_text: str | None
    tin: str | None
    cashier_name: str
    sold_at: datetime
    status: SaleStatus
    subtotal: int
    discount_total: int
    total: int
    vat_total: int
    payment_method: PaymentMethod
    amount_received: int
    change_given: int
    recorded_offline: bool
    void_reason: str | None
    items: list[SaleItemOut]


class SaleRow(BaseModel):
    id: int
    sold_at: datetime
    branch_id: int
    cashier_name: str
    status: SaleStatus
    total: int
    payment_method: PaymentMethod
    item_count: int


class SalePage(BaseModel):
    items: list[SaleRow]
    total: int


class OpenShiftRequest(BaseModel):
    branch_id: RowId | None = None
    opening_float: int = Field(default=0, ge=0, le=100_000_000)


class CloseShiftRequest(BaseModel):
    counted_cash: int = Field(ge=0, le=1_000_000_000)


class ShiftSummary(BaseModel):
    id: int
    branch_id: int
    cashier_id: int
    cashier_name: str
    opened_at: datetime
    closed_at: datetime | None
    opening_float: int
    counted_cash: int | None
    sales_count: int
    voided_count: int
    total: int
    by_method: dict[str, int]
    refunds: int
    expected_cash: int
    cash_difference: int | None


class VoidRequest(BaseModel):
    reason: Annotated[str, text_field(300)]


class DecisionRequest(BaseModel):
    approve: bool
    note: Annotated[str, text_field(300)] | None = None


class ReturnRequest(BaseModel):
    sale_item_id: RowId
    quantity: Quantity
    reason: Annotated[str, text_field(300)]


class ReturnDecision(BaseModel):
    restock: bool  # True: back to stock. False: record as damaged.
    cell_id: RowId | None = None
    note: Annotated[str, text_field(300)] | None = None


class ReturnOut(BaseModel):
    id: int
    sale_id: int
    branch_id: int
    product_name: str
    quantity: int
    refund_amount: int
    reason: str
    status: ReturnStatus
    recorded_by_name: str
    created_at: datetime
    decided_at: datetime | None


# ---------------------------------------------------------------- helpers


def quote_from(cart) -> Quote:
    return Quote(
        lines=[
            QuoteLine(
                product_id=line.product.id,
                product_code=line.product.code,
                product_name=line.product.name,
                quantity=line.quantity,
                unit_price=line.product.selling_price,
                subtotal=line.subtotal,
                discount=line.discount,
                total=line.total,
                promotions=line.promotions,
            )
            for line in cart.lines
        ],
        subtotal=cart.subtotal,
        discount=cart.discount,
        total=cart.total,
        vat=cart.vat,
    )


def open_shift_of(ctx: Ctx) -> Shift | None:
    return ctx.db.scalar(
        select(Shift).where(Shift.cashier_id == ctx.user.id, Shift.closed_at.is_(None))
    )


def find_sale(ctx: Ctx, sale_id: int, lock: bool = False) -> Sale:
    query = select(Sale).where(Sale.id == sale_id, Sale.organisation_id == ctx.org_id)
    if lock:
        query = query.with_for_update()
    sale = ctx.db.scalar(query)
    if sale is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Sale not found.")
    ctx.check_branch(sale.branch_id)
    if ctx.role.value == "cashier" and sale.cashier_id != ctx.user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Sale not found.")
    return sale


def sale_out(ctx: Ctx, sale: Sale) -> SaleOut:
    rows = ctx.db.execute(
        select(SaleItem, Product.name, Cell.code)
        .join(Product, Product.id == SaleItem.product_id)
        .join(Cell, Cell.id == SaleItem.cell_id)
        .where(SaleItem.sale_id == sale.id)
        .order_by(SaleItem.id)
    ).all()
    from app.models import Promotion

    promo_names = dict(
        ctx.db.execute(
            select(Promotion.id, Promotion.name).where(
                Promotion.id.in_({i.promotion_id for i, _, _ in rows if i.promotion_id})
            )
        ).all()
    )
    branch = ctx.db.get_one(Branch, sale.branch_id)
    return SaleOut(
        id=sale.id,
        branch_id=sale.branch_id,
        branch_name=branch.name,
        shop_name=ctx.org.name,
        receipt_text=ctx.org.receipt_text,
        tin=ctx.org.tin,
        cashier_name=ctx.db.get_one(User, sale.cashier_id).full_name,
        sold_at=sale.sold_at,
        status=sale.status,
        subtotal=sale.subtotal,
        discount_total=sale.discount_total,
        total=sale.total,
        vat_total=sale.vat_total,
        payment_method=sale.payment_method,
        amount_received=sale.amount_received,
        change_given=sale.change_given,
        recorded_offline=sale.recorded_offline,
        void_reason=sale.void_reason,
        items=[
            SaleItemOut(
                id=item.id,
                product_id=item.product_id,
                product_name=name,
                batch_id=item.batch_id,
                cell_code=code,
                quantity=item.quantity,
                unit_price=item.unit_price,
                discount=item.discount,
                line_total=item.line_total,
                returned_quantity=item.returned_quantity,
                promotion=promo_names.get(item.promotion_id),
            )
            for item, name, code in rows
        ],
    )


# ---------------------------------------------------------------- shifts


@router.post("/pos/shifts/open", status_code=status.HTTP_201_CREATED)
def open_shift(data: OpenShiftRequest, ctx: SalesStaff) -> ShiftSummary:
    branch_id = ctx.branch(data.branch_id)
    if open_shift_of(ctx) is not None:
        raise conflict("You already have an open shift.")
    shift = Shift(
        organisation_id=ctx.org_id,
        branch_id=branch_id,
        cashier_id=ctx.user.id,
        opened_at=clock.now(),
        opening_float=data.opening_float,
    )
    ctx.db.add(shift)
    try:
        ctx.db.flush()
    except IntegrityError as error:
        raise conflict("You already have an open shift.") from error
    audit.record(ctx.db, ctx.user, "shift_opened", "shift", shift.id,
                 new={"opening_float": data.opening_float})
    ctx.db.commit()
    return shift_summary(ctx, shift)


@router.get("/pos/shifts/current")
def current_shift(ctx: SalesStaff, response: Response) -> ShiftSummary | None:
    shift = open_shift_of(ctx)
    if shift is None:
        response.status_code = status.HTTP_204_NO_CONTENT
        return None
    return shift_summary(ctx, shift)


@router.post("/pos/shifts/close")
def close_shift(data: CloseShiftRequest, ctx: SalesStaff) -> ShiftSummary:
    shift = open_shift_of(ctx)
    if shift is None:
        raise conflict("You have no open shift.")
    shift.closed_at = clock.now()
    shift.counted_cash = data.counted_cash
    summary = shift_summary(ctx, shift)
    audit.record(ctx.db, ctx.user, "shift_closed", "shift", shift.id,
                 new={"counted_cash": data.counted_cash, "total": summary.total})
    ctx.db.commit()
    return summary


def shift_summary(ctx: Ctx, shift: Shift) -> ShiftSummary:
    """Sales count and totals per payment method for one shift (FR-49)."""
    by_method = {
        method.value: int(total or 0)
        for method, total in ctx.db.execute(
            select(Sale.payment_method, func.sum(Sale.total))
            .where(Sale.shift_id == shift.id, Sale.status != SaleStatus.VOIDED)
            .group_by(Sale.payment_method)
        )
    }
    counts = dict(
        ctx.db.execute(
            select(Sale.status, func.count()).where(Sale.shift_id == shift.id).group_by(Sale.status)
        ).all()
    )
    refunds = int(
        ctx.db.scalar(
            select(func.coalesce(func.sum(CustomerReturn.refund_amount), 0))
            .join(Sale, Sale.id == CustomerReturn.sale_id)
            .where(
                CustomerReturn.recorded_by == shift.cashier_id,
                CustomerReturn.created_at >= shift.opened_at,
                CustomerReturn.created_at <= (shift.closed_at or clock.now()),
            )
        )
    )
    expected = shift.opening_float + by_method.get("cash", 0) - refunds
    return ShiftSummary(
        id=shift.id,
        branch_id=shift.branch_id,
        cashier_id=shift.cashier_id,
        cashier_name=ctx.db.get_one(User, shift.cashier_id).full_name,
        opened_at=shift.opened_at,
        closed_at=shift.closed_at,
        opening_float=shift.opening_float,
        counted_cash=shift.counted_cash,
        sales_count=sum(c for s, c in counts.items() if s is not SaleStatus.VOIDED),
        voided_count=counts.get(SaleStatus.VOIDED, 0),
        total=sum(by_method.values()),
        by_method=by_method,
        refunds=refunds,
        expected_cash=expected,
        cash_difference=None if shift.counted_cash is None else shift.counted_cash - expected,
    )


@router.get("/pos/shifts")
def list_shifts(
    ctx: Managers, branch_id: BranchQuery = None,
    day: date | None = None,
) -> list[ShiftSummary]:
    query = select(Shift).where(
        Shift.organisation_id == ctx.org_id, Shift.branch_id.in_(ctx.branches(branch_id))
    )
    if day:
        query = query.where(clock.local_date(Shift.opened_at) == day)
    shifts = ctx.db.scalars(query.order_by(Shift.opened_at.desc()).limit(200)).all()
    return [shift_summary(ctx, s) for s in shifts]


@router.get("/pos/shifts/{shift_id}")
def get_shift(shift_id: RowId, ctx: SalesStaff) -> ShiftSummary:
    shift = ctx.db.scalar(
        select(Shift).where(Shift.id == shift_id, Shift.organisation_id == ctx.org_id)
    )
    if shift is None or (not ctx.is_manager and shift.cashier_id != ctx.user.id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Shift not found.")
    ctx.check_branch(shift.branch_id)
    return shift_summary(ctx, shift)


# ---------------------------------------------------------------- selling


@router.post("/pos/quote")
def quote(data: QuoteRequest, ctx: SalesStaff) -> Quote:
    """Price a cart without saving: shows discounts and savings (FR-44)."""
    branch_id = ctx.branch(data.branch_id)
    cart = price_cart(ctx.db, ctx.org, branch_id,
                      [(line.product_id, line.quantity) for line in data.lines])
    result = quote_from(cart)
    ctx.db.rollback()  # release the locks taken while pricing
    return result


@router.post("/pos/sales", status_code=status.HTTP_201_CREATED)
def record_sale(data: SaleRequest, ctx: SalesStaff, response: Response) -> SaleOut:
    """Save a sale and take its units from stock, FEFO or FIFO (UC-03)."""
    existing = ctx.db.scalar(
        select(Sale).where(Sale.organisation_id == ctx.org_id, Sale.client_id == data.client_id)
    )
    if existing is not None:  # sent again after a lost connection
        response.status_code = status.HTTP_200_OK
        return sale_out(ctx, existing)

    branch_id = ctx.branch(data.branch_id)
    shift = open_shift_of(ctx)
    if shift is None and not data.recorded_offline:
        raise conflict("Open a shift before selling.")
    if shift is not None and shift.branch_id != branch_id:
        raise conflict("Your open shift is in another branch.")

    cart = price_cart(ctx.db, ctx.org, branch_id,
                      [(line.product_id, line.quantity) for line in data.lines])
    if data.payment_method is PaymentMethod.CASH:
        if data.amount_received < cart.total:
            raise conflict(f"The customer must pay at least {cart.total} RWF.")
        received = data.amount_received
    else:
        received = cart.total  # mobile money and cards pay the exact amount

    sold_at = clock.now()
    if data.recorded_offline and data.sold_at is not None:
        sold_at = min(max(data.sold_at, clock.now() - timedelta(days=7)), clock.now())

    sale = Sale(
        organisation_id=ctx.org_id,
        branch_id=branch_id,
        shift_id=shift.id if shift else None,
        cashier_id=ctx.user.id,
        client_id=data.client_id,
        sold_at=sold_at,
        subtotal=cart.subtotal,
        discount_total=cart.discount,
        total=cart.total,
        vat_total=cart.vat,
        payment_method=data.payment_method,
        amount_received=received,
        change_given=received - cart.total,
        recorded_offline=data.recorded_offline,
    )
    ctx.db.add(sale)
    try:
        ctx.db.flush()
    except IntegrityError:
        ctx.db.rollback()
        return sale_out(ctx, ctx.db.scalar(
            select(Sale).where(Sale.organisation_id == ctx.org_id, Sale.client_id == data.client_id)
        ))
    for line in cart.lines:
        for allocation in line.allocations:
            ctx.db.add(
                SaleItem(
                    sale_id=sale.id,
                    product_id=line.product.id,
                    batch_id=allocation.batch.id,
                    cell_id=allocation.cell.id,
                    quantity=allocation.quantity,
                    unit_price=allocation.unit_price,
                    unit_cost=allocation.batch.cost_price,
                    discount=allocation.discount,
                    line_total=allocation.line_total,
                    vat_applicable=line.product.vat_applicable,
                    promotion_id=allocation.promotion_id,
                )
            )
            inventory.apply(ctx.db, ctx.org, ctx.user, allocation.batch,
                            Change(MovementType.SALE, allocation.quantity,
                                   from_cell=allocation.cell, reference=f"sale:{sale.id}"))
    ctx.db.commit()
    return sale_out(ctx, sale)


@router.get("/sales")
def list_sales(
    ctx: SalesStaff,
    branch_id: BranchQuery = None,
    date_from: date | None = None,
    date_to: date | None = None,
    cashier_id: Annotated[int | None, Query(ge=1)] = None,
    status_filter: Annotated[SaleStatus | None, Query(alias="status")] = None,
    sale_id: Annotated[int | None, Query(ge=1)] = None,
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=500)] = 50,
) -> SalePage:
    query = select(Sale).where(
        Sale.organisation_id == ctx.org_id, Sale.branch_id.in_(ctx.branches(branch_id))
    )
    if ctx.role.value == "cashier":
        query = query.where(Sale.cashier_id == ctx.user.id)
    elif cashier_id:
        query = query.where(Sale.cashier_id == cashier_id)
    local_day = clock.local_date(Sale.sold_at)
    if date_from:
        query = query.where(local_day >= date_from)
    if date_to:
        query = query.where(local_day <= date_to)
    if status_filter:
        query = query.where(Sale.status == status_filter)
    if sale_id:
        query = query.where(Sale.id == sale_id)
    total = ctx.db.scalar(select(func.count()).select_from(query.subquery()))
    sales = ctx.db.scalars(
        query.order_by(Sale.sold_at.desc()).offset((page - 1) * page_size).limit(page_size)
    ).all()
    names = dict(
        ctx.db.execute(
            select(User.id, User.full_name).where(User.id.in_({s.cashier_id for s in sales}))
        ).all()
    )
    counts = dict(
        ctx.db.execute(
            select(SaleItem.sale_id, func.sum(SaleItem.quantity))
            .where(SaleItem.sale_id.in_([s.id for s in sales]))
            .group_by(SaleItem.sale_id)
        ).all()
    )
    return SalePage(
        total=total,
        items=[
            SaleRow(
                id=s.id, sold_at=s.sold_at, branch_id=s.branch_id,
                cashier_name=names.get(s.cashier_id, ""), status=s.status,
                total=s.total, payment_method=s.payment_method,
                item_count=int(counts.get(s.id) or 0),
            )
            for s in sales
        ],
    )


@router.get("/sales/{sale_id}")
def get_sale(sale_id: RowId, ctx: SalesStaff) -> SaleOut:
    """A sale with everything its receipt shows (FR-46)."""
    return sale_out(ctx, find_sale(ctx, sale_id))


def put_back(ctx: Ctx, sale: Sale, reason: str) -> None:
    """Return a voided sale's units to their original batches and cells (FR-48)."""
    for item in ctx.db.scalars(select(SaleItem).where(SaleItem.sale_id == sale.id)):
        units = item.quantity - item.returned_quantity
        if units == 0:
            continue
        batch = inventory.lock_batch(ctx.db, ctx.org_id, item.batch_id)
        cell = ctx.db.get_one(Cell, item.cell_id)
        inventory.apply(ctx.db, ctx.org, ctx.user, batch,
                        Change(MovementType.SALE_VOID, units, to_cell=cell,
                               reference=f"sale:{sale.id}", reason=reason))


@router.post("/sales/{sale_id}/void")
def void_sale(sale_id: RowId, data: VoidRequest, ctx: SalesStaff) -> SaleOut:
    """Managers void at once. A cashier's void waits for a manager (BR-07)."""
    sale = find_sale(ctx, sale_id, lock=True)
    if sale.status is not SaleStatus.COMPLETED:
        raise conflict("Only completed sales can be voided.")
    if ctx.db.scalar(select(CustomerReturn.id).where(CustomerReturn.sale_id == sale.id).limit(1)):
        raise conflict("This sale has returns. Handle it with returns instead.")
    sale.void_reason = data.reason
    sale.void_requested_by = ctx.user.id
    if ctx.is_manager:
        put_back(ctx, sale, data.reason)
        sale.status = SaleStatus.VOIDED
        sale.voided_by = ctx.user.id
        sale.voided_at = clock.now()
        audit.record(ctx.db, ctx.user, "sale_voided", "sale", sale.id,
                     new={"reason": data.reason, "total": sale.total})
    else:
        sale.status = SaleStatus.VOID_PENDING
        notify.send(
            ctx.db, ctx.org_id, roles=notify.MANAGERS, branch_id=sale.branch_id,
            kind="approval", severity=Severity.WARNING,
            title=f"Void requested for sale #{sale.id}",
            body=f"{ctx.user.full_name}: {data.reason}", link="/approvals",
            dedupe_key=f"approval:void:{sale.id}",
        )
        audit.record(ctx.db, ctx.user, "sale_void_requested", "sale", sale.id,
                     new={"reason": data.reason})
    ctx.db.commit()
    return sale_out(ctx, sale)


@router.post("/sales/{sale_id}/void-decision")
def decide_void(sale_id: RowId, data: DecisionRequest, ctx: Managers) -> SaleOut:
    sale = find_sale(ctx, sale_id, lock=True)
    if sale.status is not SaleStatus.VOID_PENDING:
        raise conflict("No void is waiting for this sale.")
    if data.approve:
        put_back(ctx, sale, sale.void_reason or "")
        sale.status = SaleStatus.VOIDED
        sale.voided_by = ctx.user.id
        sale.voided_at = clock.now()
    else:
        sale.status = SaleStatus.COMPLETED
    audit.record(ctx.db, ctx.user, "sale_void_approved" if data.approve else "sale_void_rejected",
                 "sale", sale.id, new={"note": data.note})
    ctx.db.commit()
    return sale_out(ctx, sale)


# ---------------------------------------------------------------- returns


def return_outputs(ctx: Ctx, returns: list[CustomerReturn]) -> list[ReturnOut]:
    items = {
        item.id: name
        for item, name in ctx.db.execute(
            select(SaleItem, Product.name)
            .join(Product, Product.id == SaleItem.product_id)
            .where(SaleItem.id.in_({r.sale_item_id for r in returns}))
        )
    }
    names = dict(
        ctx.db.execute(
            select(User.id, User.full_name).where(User.id.in_({r.recorded_by for r in returns}))
        ).all()
    )
    return [
        ReturnOut(
            id=r.id, sale_id=r.sale_id, branch_id=r.branch_id,
            product_name=items.get(r.sale_item_id, ""), quantity=r.quantity,
            refund_amount=r.refund_amount, reason=r.reason, status=r.status,
            recorded_by_name=names.get(r.recorded_by, ""), created_at=r.created_at,
            decided_at=r.decided_at,
        )
        for r in returns
    ]


@router.post("/sales/{sale_id}/returns", status_code=status.HTTP_201_CREATED)
def record_return(sale_id: RowId, data: ReturnRequest, ctx: SalesStaff) -> ReturnOut:
    """A customer brings an item back (FR-80). A manager decides where it goes."""
    sale = find_sale(ctx, sale_id, lock=True)
    if sale.status is not SaleStatus.COMPLETED:
        raise conflict("Items can only be returned from completed sales.")
    item = ctx.db.scalar(
        select(SaleItem).where(SaleItem.id == data.sale_item_id, SaleItem.sale_id == sale.id)
        .with_for_update()
    )
    if item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "That item is not on this sale.")
    if item.returned_quantity + data.quantity > item.quantity:
        raise conflict(f"Only {item.quantity - item.returned_quantity} can still be returned.")
    item.returned_quantity += data.quantity
    refund = item.line_total * data.quantity // item.quantity
    customer_return = CustomerReturn(
        organisation_id=ctx.org_id,
        branch_id=sale.branch_id,
        sale_id=sale.id,
        sale_item_id=item.id,
        quantity=data.quantity,
        refund_amount=refund,
        reason=data.reason,
        recorded_by=ctx.user.id,
    )
    ctx.db.add(customer_return)
    ctx.db.flush()
    notify.send(
        ctx.db, ctx.org_id, roles=notify.MANAGERS, branch_id=sale.branch_id,
        kind="approval", severity=Severity.INFO,
        title="A customer return needs a decision",
        body=f"Sale #{sale.id}: {data.quantity} unit(s). {data.reason}",
        link="/approvals", dedupe_key=f"approval:return:{customer_return.id}",
    )
    audit.record(ctx.db, ctx.user, "customer_return", "sale", sale.id,
                 new={"item": item.id, "quantity": data.quantity, "refund": refund})
    ctx.db.commit()
    return return_outputs(ctx, [customer_return])[0]


@router.get("/returns")
def list_returns(
    ctx: SalesStaff,
    branch_id: BranchQuery = None,
    status_filter: Annotated[ReturnStatus | None, Query(alias="status")] = None,
) -> list[ReturnOut]:
    query = select(CustomerReturn).where(
        CustomerReturn.organisation_id == ctx.org_id,
        CustomerReturn.branch_id.in_(ctx.branches(branch_id)),
    )
    if status_filter:
        query = query.where(CustomerReturn.status == status_filter)
    if ctx.role.value == "cashier":
        query = query.where(CustomerReturn.recorded_by == ctx.user.id)
    returns = ctx.db.scalars(query.order_by(CustomerReturn.id.desc()).limit(300)).all()
    return return_outputs(ctx, list(returns))


@router.post("/returns/{return_id}/decision")
def decide_return(return_id: RowId, data: ReturnDecision, ctx: Managers) -> ReturnOut:
    customer_return = ctx.db.scalar(
        select(CustomerReturn)
        .where(CustomerReturn.id == return_id, CustomerReturn.organisation_id == ctx.org_id)
        .with_for_update()
    )
    if customer_return is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Return not found.")
    ctx.check_branch(customer_return.branch_id)
    if customer_return.status is not ReturnStatus.PENDING:
        raise conflict("This return has already been decided.")
    item = ctx.db.get_one(SaleItem, customer_return.sale_item_id)
    batch = inventory.lock_batch(ctx.db, ctx.org_id, item.batch_id)
    if data.restock:
        if inventory.is_expired(batch):
            raise conflict("This batch has expired, so the item cannot go back on sale.")
        cell = inventory.find_cell(
            ctx.db, ctx.org_id, data.cell_id or item.cell_id, batch.branch_id
        )
        inventory.apply(ctx.db, ctx.org, ctx.user, batch,
                        Change(MovementType.CUSTOMER_RETURN, customer_return.quantity,
                               to_cell=cell, reference=f"return:{customer_return.id}",
                               reason=customer_return.reason))
        customer_return.status = ReturnStatus.RESTOCKED
    else:
        # The units never come back into stock: record their cost as a loss (FR-84).
        ctx.db.add(
            StockRemoval(
                organisation_id=ctx.org_id,
                branch_id=customer_return.branch_id,
                type=RemovalType.DAMAGE,
                batch_id=batch.id,
                cell_id=item.cell_id,
                quantity=customer_return.quantity,
                reason=f"Customer return: {customer_return.reason}",
                credit_value=0,
                loss_value=customer_return.quantity * item.unit_cost,
                removal_date=clock.today(),
                status=ApprovalStatus.APPROVED,
                requested_by=customer_return.recorded_by,
                decided_by=ctx.user.id,
                decided_at=clock.now(),
            )
        )
        customer_return.status = ReturnStatus.DAMAGED
    customer_return.decided_by = ctx.user.id
    customer_return.decided_at = clock.now()
    audit.record(ctx.db, ctx.user, "return_decided", "customer_return", customer_return.id,
                 new={"status": customer_return.status, "note": data.note})
    ctx.db.commit()
    return return_outputs(ctx, [customer_return])[0]
