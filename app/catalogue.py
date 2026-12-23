"""Categories, products, prices and suppliers (sections 3.3, 3.4 and 3.12)."""

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, EmailStr, Field
from sqlalchemy import and_, func, insert, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import audit, clock
from app.fields import Money, Phone, RowId, text_field
from app.inventory import find_cell
from app.models import (
    Batch,
    BatchLocation,
    Category,
    Cell,
    Delivery,
    Organisation,
    PriceChange,
    PriceChangeStatus,
    Product,
    SaleItem,
    StorageType,
    Supplier,
    User,
    supplier_products,
)
from app.scope import AnyStaff, BranchQuery, Ctx, Managers, StockStaff

router = APIRouter(tags=["catalogue"])

PRODUCT_FIELDS = [
    "code", "name", "brand", "category_id", "unit", "pack_size", "selling_price",
    "vat_applicable", "is_perishable", "min_stock", "shelf_min", "default_cell_id",
    "is_active",
]


# ---------------------------------------------------------------- schemas


class CategoryRequest(BaseModel):
    name: Annotated[str, text_field(80)]
    alert_days: int | None = Field(default=None, ge=1, le=365)
    storage_type: StorageType = StorageType.AMBIENT
    is_active: bool = True


class CategoryResponse(CategoryRequest):
    model_config = ConfigDict(from_attributes=True)
    id: int
    product_count: int = 0


class ProductRequest(BaseModel):
    code: Annotated[str, text_field(30)] | None = None  # empty: make a shop SKU
    name: Annotated[str, text_field(120)]
    brand: Annotated[str, text_field(60)] | None = None
    category_id: RowId
    unit: Annotated[str, text_field(20)] = "piece"
    pack_size: Annotated[str, text_field(30)] | None = None
    selling_price: Money
    vat_applicable: bool = True
    is_perishable: bool
    min_stock: int = Field(default=0, ge=0, le=10_000_000)
    shelf_min: int = Field(default=0, ge=0, le=10_000_000)
    default_cell_id: RowId | None = None
    supplier_ids: list[RowId] = []


class ProductUpdate(ProductRequest):
    selling_price: Money | None = None  # change prices with the price endpoint


class StockLevel(BaseModel):
    branch_id: int
    quantity: int
    value_at_cost: int


class ProductSummary(BaseModel):
    id: int
    code: str
    code_is_generated: bool
    name: str
    brand: str | None
    category_id: int
    category_name: str
    unit: str
    pack_size: str | None
    selling_price: int
    vat_applicable: bool
    is_perishable: bool
    min_stock: int
    shelf_min: int
    default_cell_id: int | None
    default_cell_code: str | None
    is_active: bool
    stock: int
    stock_status: Literal["out", "low", "ok"]
    latest_cost: int | None


class ProductPage(BaseModel):
    items: list[ProductSummary]
    total: int


class BatchAtLocation(BaseModel):
    batch_id: int
    branch_id: int
    cell_id: int
    cell_code: str
    quantity: int
    expiry_date: str | None
    received_date: str
    status: str
    cost_price: int
    selling_price: int


class PriceChangeResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    product_id: int
    product_name: str = ""
    old_price: int
    new_price: int
    effective_from: datetime
    status: PriceChangeStatus
    reason: str | None
    requested_by_name: str = ""
    decided_by_name: str | None = None
    applied_at: datetime | None
    created_at: datetime


class ProductDetail(ProductSummary):
    supplier_ids: list[int]
    stock_by_branch: list[StockLevel]
    batches: list[BatchAtLocation]
    price_history: list[PriceChangeResponse]


class PriceRequest(BaseModel):
    new_price: Money
    effective_from: datetime | None = None  # empty means now
    reason: Annotated[str, text_field(300)] | None = None


class DecisionRequest(BaseModel):
    approve: bool
    note: Annotated[str, text_field(300)] | None = None


class SupplierRequest(BaseModel):
    name: Annotated[str, text_field(200)]
    contact_person: Annotated[str, text_field(200)] | None = None
    phone: Phone | None = None
    email: EmailStr | None = None
    tin: Annotated[str, text_field(20)] | None = None
    accepts_returns: bool = False
    min_return_days: int = Field(default=0, ge=0, le=3650)
    lead_time_days: int = Field(default=7, ge=0, le=365)
    notes: Annotated[str, text_field(1000)] | None = None
    is_active: bool = True
    product_ids: list[RowId] = []


class SupplierResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    contact_person: str | None
    phone: str | None
    email: str | None
    tin: str | None
    accepts_returns: bool
    min_return_days: int
    lead_time_days: int
    notes: str | None
    is_active: bool
    product_ids: list[int] = []
    total_bought: int = 0
    deliveries: int = 0


class PurchaseLine(BaseModel):
    batch_id: int
    received_date: str
    product_name: str
    quantity: int
    cost_price: int
    value: int
    delivery_note: str | None


class SupplierDetail(SupplierResponse):
    purchases: list[PurchaseLine]


# ---------------------------------------------------------------- helpers


def find_product(db: Session, organisation_id: int, product_id: int) -> Product:
    product = db.scalar(
        select(Product).where(
            Product.id == product_id, Product.organisation_id == organisation_id
        )
    )
    if product is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Product not found.")
    return product


def find_category(db: Session, organisation_id: int, category_id: int) -> Category:
    category = db.scalar(
        select(Category).where(
            Category.id == category_id, Category.organisation_id == organisation_id
        )
    )
    if category is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Category not found.")
    return category


def ean13_check_digit(digits: str) -> str:
    total = sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(digits))
    return str((10 - total % 10) % 10)


def new_sku(db: Session, organisation_id: int) -> str:
    """A shop SKU that prints as an in-store EAN-13 barcode (prefix 20) (FR-17)."""
    count = db.scalar(
        select(func.count()).where(
            Product.organisation_id == organisation_id, Product.code_is_generated
        )
    )
    number = count + 1
    while True:
        body = f"20{number:010d}"
        code = body + ean13_check_digit(body)
        taken = db.scalar(
            select(Product.id).where(
                Product.organisation_id == organisation_id,
                func.lower(Product.code) == code,
            )
        )
        if taken is None:
            return code
        number += 1


def save_product(db: Session) -> None:
    try:
        db.flush()
    except IntegrityError as error:
        if error.orig.diag.constraint_name == "uq_products_org_code":
            raise HTTPException(  # FR-16
                status.HTTP_409_CONFLICT, "Another product already has this Product ID."
            ) from error
        raise


def set_suppliers(db: Session, organisation_id: int, product: Product, ids: list[int]):
    valid = set(
        db.scalars(
            select(Supplier.id).where(
                Supplier.organisation_id == organisation_id, Supplier.id.in_(ids)
            )
        )
    )
    if len(valid) != len(set(ids)):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Supplier not found.")
    db.execute(
        supplier_products.delete().where(supplier_products.c.product_id == product.id)
    )
    if valid:
        db.execute(
            insert(supplier_products),
            [{"supplier_id": s, "product_id": product.id} for s in valid],
        )


def check_default_cell(ctx: Ctx, cell_id: int | None) -> None:
    if cell_id is not None:
        find_cell(ctx.db, ctx.org_id, cell_id)


def latest_costs(db: Session, product_ids: list[int]) -> dict[int, int]:
    newest = (
        select(Batch.product_id, func.max(Batch.id).label("batch_id"))
        .where(Batch.product_id.in_(product_ids))
        .group_by(Batch.product_id)
        .subquery()
    )
    return dict(
        db.execute(
            select(Batch.product_id, Batch.cost_price).join(
                newest, newest.c.batch_id == Batch.id
            )
        ).all()
    )


def apply_due_price_changes(db: Session, organisation_id: int | None = None) -> int:
    """Apply scheduled prices whose date has come (FR-76)."""
    query = select(PriceChange).where(
        PriceChange.status == PriceChangeStatus.SCHEDULED,
        PriceChange.effective_from <= clock.now(),
    )
    if organisation_id is not None:
        query = query.where(PriceChange.organisation_id == organisation_id)
    due = db.scalars(query.order_by(PriceChange.effective_from).with_for_update()).all()
    for change in due:
        product = db.get_one(Product, change.product_id)
        change.old_price = product.selling_price
        product.selling_price = change.new_price
        change.status = PriceChangeStatus.APPLIED
        change.applied_at = clock.now()
    return len(due)


def request_price_change(
    db: Session,
    user: User,
    product: Product,
    new_price: int,
    effective_from: datetime | None,
    reason: str | None,
    needs_approval: bool = False,
) -> PriceChange:
    when = effective_from or clock.now()
    change = PriceChange(
        organisation_id=product.organisation_id,
        product_id=product.id,
        old_price=product.selling_price,
        new_price=new_price,
        effective_from=when,
        reason=reason,
        requested_by=user.id,
        status=PriceChangeStatus.PENDING_APPROVAL
        if needs_approval
        else PriceChangeStatus.SCHEDULED,
    )
    db.add(change)
    db.flush()
    if not needs_approval and when <= clock.now():
        apply_due_price_changes(db, product.organisation_id)
    audit.record(db, user, "price_change_requested" if needs_approval else "price_changed",
                 "product", product.id,
                 old={"selling_price": change.old_price},
                 new={"selling_price": new_price, "effective_from": when})
    return change


def price_change_responses(db: Session, changes: list[PriceChange]):
    names = dict(
        db.execute(
            select(User.id, User.full_name).where(
                User.id.in_(
                    {c.requested_by for c in changes}
                    | {c.decided_by for c in changes if c.decided_by}
                )
            )
        ).all()
    )
    products = dict(
        db.execute(
            select(Product.id, Product.name).where(
                Product.id.in_({c.product_id for c in changes})
            )
        ).all()
    )
    return [
        PriceChangeResponse.model_validate(change).model_copy(
            update={
                "product_name": products.get(change.product_id, ""),
                "requested_by_name": names.get(change.requested_by, ""),
                "decided_by_name": names.get(change.decided_by),
            }
        )
        for change in changes
    ]


def product_summaries(
    db: Session, org: Organisation, products: list[Product], branch_ids: list[int]
) -> list[ProductSummary]:
    ids = [p.id for p in products]
    stock = dict(
        db.execute(
            select(Batch.product_id, func.sum(Batch.qty_remaining))
            .where(Batch.product_id.in_(ids), Batch.branch_id.in_(branch_ids))
            .group_by(Batch.product_id)
        ).all()
    )
    categories = dict(
        db.execute(
            select(Category.id, Category.name).where(
                Category.organisation_id == org.id
            )
        ).all()
    )
    cells = dict(
        db.execute(
            select(Cell.id, Cell.code).where(
                Cell.id.in_({p.default_cell_id for p in products if p.default_cell_id})
            )
        ).all()
    )
    costs = latest_costs(db, ids)
    result = []
    for product in products:
        quantity = int(stock.get(product.id) or 0)
        level = (
            "out" if quantity == 0 else "low" if quantity < product.min_stock else "ok"
        )
        result.append(
            ProductSummary(
                **{
                    f: getattr(product, f)
                    for f in ProductSummary.model_fields
                    if hasattr(product, f)
                },
                category_name=categories.get(product.category_id, ""),
                default_cell_code=cells.get(product.default_cell_id),
                stock=quantity,
                stock_status=level,
                latest_cost=costs.get(product.id),
            )
        )
    return result


# ---------------------------------------------------------------- categories


@router.get("/categories")
def list_categories(ctx: AnyStaff) -> list[CategoryResponse]:
    counts = dict(
        ctx.db.execute(
            select(Product.category_id, func.count())
            .where(Product.organisation_id == ctx.org_id)
            .group_by(Product.category_id)
        ).all()
    )
    categories = ctx.db.scalars(
        select(Category)
        .where(Category.organisation_id == ctx.org_id)
        .order_by(func.lower(Category.name))
    ).all()
    return [
        CategoryResponse.model_validate(c).model_copy(
            update={"product_count": counts.get(c.id, 0)}
        )
        for c in categories
    ]


def save_category(db: Session) -> None:
    try:
        db.flush()
    except IntegrityError as error:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "A category with this name already exists."
        ) from error


@router.post("/categories", status_code=status.HTTP_201_CREATED)
def add_category(data: CategoryRequest, ctx: Managers) -> CategoryResponse:
    category = Category(organisation_id=ctx.org_id, **data.model_dump())
    ctx.db.add(category)
    save_category(ctx.db)
    audit.record(ctx.db, ctx.user, "category_added", "category", category.id,
                 new=data.model_dump())
    ctx.db.commit()
    return category


@router.put("/categories/{category_id}")
def edit_category(category_id: RowId, data: CategoryRequest, ctx: Managers):
    """Change a category, including its alert window (FR-56)."""
    category = find_category(ctx.db, ctx.org_id, category_id)
    before = audit.snapshot(category, list(data.model_dump()))
    for name, value in data.model_dump().items():
        setattr(category, name, value)
    save_category(ctx.db)
    old, new = audit.changes(before, audit.snapshot(category, list(data.model_dump())))
    audit.record(ctx.db, ctx.user, "category_edited", "category", category.id, old, new)
    ctx.db.commit()
    return CategoryResponse.model_validate(category)


# ---------------------------------------------------------------- products


@router.get("/products")
def list_products(
    ctx: AnyStaff,
    q: Annotated[str | None, Query(max_length=120)] = None,
    category_id: Annotated[int | None, Query(ge=1)] = None,
    perishable: bool | None = None,
    active: bool | None = True,
    stock_status: Literal["out", "low", "ok"] | None = None,
    cell_id: Annotated[int | None, Query(ge=1)] = None,
    zone_id: Annotated[int | None, Query(ge=1)] = None,
    branch_id: BranchQuery = None,
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=500)] = 50,
) -> ProductPage:
    """Search and filter products (FR-18)."""
    branch_ids = ctx.branches(branch_id)
    query = select(Product).where(Product.organisation_id == ctx.org_id)
    if q:
        pattern = f"%{q.strip().lower()}%"
        query = query.where(
            or_(
                func.lower(Product.name).like(pattern),
                func.lower(Product.code).like(pattern),
                func.lower(Product.brand).like(pattern),
            )
        )
    if category_id:
        query = query.where(Product.category_id == category_id)
    if perishable is not None:
        query = query.where(Product.is_perishable == perishable)
    if active is not None:
        query = query.where(Product.is_active == active)
    if cell_id or zone_id:
        from app.models import ShelfRow

        held = (
            select(Batch.product_id)
            .join(BatchLocation, BatchLocation.batch_id == Batch.id)
            .join(Cell, Cell.id == BatchLocation.cell_id)
            .join(ShelfRow, ShelfRow.id == Cell.row_id)
            .where(BatchLocation.quantity > 0)
        )
        held = held.where(Cell.id == cell_id) if cell_id else held.where(
            ShelfRow.zone_id == zone_id
        )
        query = query.where(Product.id.in_(held))
    if stock_status:
        on_hand = (
            select(func.coalesce(func.sum(Batch.qty_remaining), 0))
            .where(Batch.product_id == Product.id, Batch.branch_id.in_(branch_ids))
            .scalar_subquery()
        )
        query = query.where(
            {
                "out": on_hand == 0,
                "low": and_(on_hand > 0, on_hand < Product.min_stock),
                "ok": and_(on_hand > 0, on_hand >= Product.min_stock),
            }[stock_status]
        )
    total = ctx.db.scalar(select(func.count()).select_from(query.subquery()))
    products = ctx.db.scalars(
        query.order_by(func.lower(Product.name), Product.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return ProductPage(
        items=product_summaries(ctx.db, ctx.org, products, branch_ids), total=total
    )


@router.get("/products/lookup")
def lookup_product(
    ctx: AnyStaff,
    code: Annotated[str, Query(min_length=1, max_length=30)],
    branch_id: BranchQuery = None,
) -> ProductSummary:
    """Find a product by scanned barcode or SKU."""
    apply_due_price_changes(ctx.db, ctx.org_id)
    ctx.db.commit()
    product = ctx.db.scalar(
        select(Product).where(
            Product.organisation_id == ctx.org_id,
            func.lower(Product.code) == code.strip().lower(),
        )
    )
    if product is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No product has this code.")
    return product_summaries(ctx.db, ctx.org, [product], ctx.branches(branch_id))[0]


@router.get("/products/{product_id}")
def product_detail(
    product_id: RowId, ctx: AnyStaff, branch_id: BranchQuery = None
) -> ProductDetail:
    """A product with its batches by location (FR-35) and price history (FR-19)."""
    product = find_product(ctx.db, ctx.org_id, product_id)
    branch_ids = ctx.branches(branch_id)
    summary = product_summaries(ctx.db, ctx.org, [product], branch_ids)[0]
    levels = ctx.db.execute(
        select(
            Batch.branch_id,
            func.sum(Batch.qty_remaining),
            func.sum(Batch.qty_remaining * Batch.cost_price),
        )
        .where(Batch.product_id == product.id, Batch.branch_id.in_(branch_ids))
        .group_by(Batch.branch_id)
    ).all()
    places = ctx.db.execute(
        select(Batch, BatchLocation, Cell)
        .join(BatchLocation, BatchLocation.batch_id == Batch.id)
        .join(Cell, Cell.id == BatchLocation.cell_id)
        .where(
            Batch.product_id == product.id,
            Batch.branch_id.in_(branch_ids),
            BatchLocation.quantity > 0,
        )
        .order_by(Batch.expiry_date.asc().nulls_last(), Batch.received_date, Cell.code)
    ).all()
    history = ctx.db.scalars(
        select(PriceChange)
        .where(PriceChange.product_id == product.id)
        .order_by(PriceChange.created_at.desc())
        .limit(50)
    ).all()
    supplier_ids = list(
        ctx.db.scalars(
            select(supplier_products.c.supplier_id).where(
                supplier_products.c.product_id == product.id
            )
        )
    )
    return ProductDetail(
        **summary.model_dump(),
        supplier_ids=supplier_ids,
        stock_by_branch=[
            StockLevel(branch_id=b, quantity=int(q or 0), value_at_cost=int(v or 0))
            for b, q, v in levels
        ],
        batches=[
            BatchAtLocation(
                batch_id=batch.id,
                branch_id=batch.branch_id,
                cell_id=cell.id,
                cell_code=cell.code,
                quantity=location.quantity,
                expiry_date=batch.expiry_date.isoformat() if batch.expiry_date else None,
                received_date=batch.received_date.isoformat(),
                status=batch.status.value,
                cost_price=batch.cost_price,
                selling_price=batch.selling_price,
            )
            for batch, location, cell in places
        ],
        price_history=price_change_responses(ctx.db, list(history)),
    )


def create_product(ctx: Ctx, data: ProductRequest) -> Product:
    """Add a product without saving yet, so imports can add many together."""
    find_category(ctx.db, ctx.org_id, data.category_id)
    check_default_cell(ctx, data.default_cell_id)
    values = data.model_dump(exclude={"supplier_ids"})
    generated = not values["code"]
    if generated:
        values["code"] = new_sku(ctx.db, ctx.org_id)
    product = Product(organisation_id=ctx.org_id, code_is_generated=generated, **values)
    ctx.db.add(product)
    save_product(ctx.db)
    set_suppliers(ctx.db, ctx.org_id, product, data.supplier_ids)
    audit.record(ctx.db, ctx.user, "product_added", "product", product.id,
                 new=audit.snapshot(product, PRODUCT_FIELDS))
    return product


@router.post("/products", status_code=status.HTTP_201_CREATED)
def add_product(data: ProductRequest, ctx: StockStaff) -> ProductSummary:
    """Owners, managers and stock keepers add products (permission matrix)."""
    product = create_product(ctx, data)
    ctx.db.commit()
    return product_summaries(ctx.db, ctx.org, [product], ctx.branch_ids)[0]


@router.put("/products/{product_id}")
def edit_product(product_id: RowId, data: ProductUpdate, ctx: Managers) -> ProductSummary:
    """Only managers edit products. Prices change through /price (FR-19)."""
    product = find_product(ctx.db, ctx.org_id, product_id)
    find_category(ctx.db, ctx.org_id, data.category_id)
    check_default_cell(ctx, data.default_cell_id)
    if data.is_perishable != product.is_perishable:
        has_batches = ctx.db.scalar(
            select(Batch.id).where(Batch.product_id == product.id).limit(1)
        )
        if has_batches is not None:
            raise HTTPException(  # keeps BR-02 true for stock already received
                status.HTTP_409_CONFLICT,
                "This product already has stock, so perishable cannot be changed.",
            )
    before = audit.snapshot(product, PRODUCT_FIELDS)
    values = data.model_dump(exclude={"supplier_ids", "selling_price"})
    if not values["code"]:
        values["code"] = product.code
    elif values["code"].lower() != product.code.lower():
        values["code_is_generated"] = False
    for name, value in values.items():
        setattr(product, name, value)
    save_product(ctx.db)
    set_suppliers(ctx.db, ctx.org_id, product, data.supplier_ids)
    old, new = audit.changes(before, audit.snapshot(product, PRODUCT_FIELDS))
    audit.record(ctx.db, ctx.user, "product_edited", "product", product.id, old, new)
    ctx.db.commit()
    return product_summaries(ctx.db, ctx.org, [product], ctx.branch_ids)[0]


@router.put("/products/{product_id}/active")
def set_product_active(product_id: RowId, is_active: bool, ctx: Managers):
    """Stop selling a product without losing its history (FR-21, BR-10)."""
    product = find_product(ctx.db, ctx.org_id, product_id)
    product.is_active = is_active
    audit.record(ctx.db, ctx.user, "product_active_set", "product", product.id,
                 new={"is_active": is_active})
    ctx.db.commit()
    return product_summaries(ctx.db, ctx.org, [product], ctx.branch_ids)[0]


@router.delete("/products/{product_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_product(product_id: RowId, ctx: Managers) -> None:
    """Delete a product that was never stocked or sold. Others are deactivated."""
    product = find_product(ctx.db, ctx.org_id, product_id)
    used = ctx.db.scalar(select(Batch.id).where(Batch.product_id == product.id).limit(1))
    sold = ctx.db.scalar(
        select(SaleItem.id).where(SaleItem.product_id == product.id).limit(1)
    )
    priced = ctx.db.scalar(
        select(PriceChange.id).where(PriceChange.product_id == product.id).limit(1)
    )
    if used is not None or sold is not None or priced is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This product has stock, sales or price history, so it can only be"
            " deactivated.",
        )
    ctx.db.execute(
        supplier_products.delete().where(supplier_products.c.product_id == product.id)
    )
    audit.record(ctx.db, ctx.user, "product_deleted", "product", product.id,
                 old=audit.snapshot(product, PRODUCT_FIELDS))
    ctx.db.delete(product)
    ctx.db.commit()


@router.post("/products/{product_id}/price", status_code=status.HTTP_201_CREATED)
def change_price(product_id: RowId, data: PriceRequest, ctx: Managers):
    """Change a selling price now or from a date (FR-76)."""
    product = find_product(ctx.db, ctx.org_id, product_id)
    if data.effective_from is not None and data.effective_from < clock.now():
        data.effective_from = None
    change = request_price_change(
        ctx.db, ctx.user, product, data.new_price, data.effective_from, data.reason
    )
    ctx.db.commit()
    return price_change_responses(ctx.db, [change])[0]


@router.get("/price-changes")
def list_price_changes(
    ctx: AnyStaff, status_filter: Annotated[PriceChangeStatus | None, Query(alias="status")] = None
) -> list[PriceChangeResponse]:
    apply_due_price_changes(ctx.db, ctx.org_id)
    ctx.db.commit()
    query = select(PriceChange).where(PriceChange.organisation_id == ctx.org_id)
    if status_filter:
        query = query.where(PriceChange.status == status_filter)
    changes = ctx.db.scalars(query.order_by(PriceChange.created_at.desc()).limit(500)).all()
    return price_change_responses(ctx.db, list(changes))


def find_price_change(ctx: Ctx, change_id: int) -> PriceChange:
    change = ctx.db.scalar(
        select(PriceChange)
        .where(PriceChange.id == change_id, PriceChange.organisation_id == ctx.org_id)
        .with_for_update()
    )
    if change is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Price change not found.")
    return change


@router.post("/price-changes/{change_id}/decision")
def decide_price_change(change_id: RowId, data: DecisionRequest, ctx: Managers):
    """Approve or reject a price below cost entered at restock (FR-28)."""
    change = find_price_change(ctx, change_id)
    if change.status is not PriceChangeStatus.PENDING_APPROVAL:
        raise HTTPException(status.HTTP_409_CONFLICT, "This change is already decided.")
    change.decided_by = ctx.user.id
    change.status = (
        PriceChangeStatus.SCHEDULED if data.approve else PriceChangeStatus.REJECTED
    )
    if data.approve:
        change.effective_from = max(change.effective_from, clock.now())
        ctx.db.flush()
        apply_due_price_changes(ctx.db, ctx.org_id)
    audit.record(ctx.db, ctx.user,
                 "price_change_approved" if data.approve else "price_change_rejected",
                 "price_change", change.id, new={"note": data.note})
    ctx.db.commit()
    return price_change_responses(ctx.db, [change])[0]


@router.post("/price-changes/{change_id}/cancel")
def cancel_price_change(change_id: RowId, ctx: Managers):
    change = find_price_change(ctx, change_id)
    if change.status not in (
        PriceChangeStatus.SCHEDULED, PriceChangeStatus.PENDING_APPROVAL
    ):
        raise HTTPException(status.HTTP_409_CONFLICT, "Only waiting changes can be cancelled.")
    change.status = PriceChangeStatus.CANCELLED
    change.decided_by = ctx.user.id
    audit.record(ctx.db, ctx.user, "price_change_cancelled", "price_change", change.id)
    ctx.db.commit()
    return price_change_responses(ctx.db, [change])[0]


# ---------------------------------------------------------------- suppliers


def find_supplier(db: Session, organisation_id: int, supplier_id: int) -> Supplier:
    supplier = db.scalar(
        select(Supplier).where(
            Supplier.id == supplier_id, Supplier.organisation_id == organisation_id
        )
    )
    if supplier is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Supplier not found.")
    return supplier


def supplier_responses(db: Session, suppliers: list[Supplier]) -> list[SupplierResponse]:
    ids = [s.id for s in suppliers]
    links: dict[int, list[int]] = {}
    for supplier_id, product_id in db.execute(
        select(supplier_products.c.supplier_id, supplier_products.c.product_id).where(
            supplier_products.c.supplier_id.in_(ids)
        )
    ):
        links.setdefault(supplier_id, []).append(product_id)
    totals = {
        supplier_id: (int(value or 0), int(count or 0))
        for supplier_id, value, count in db.execute(
            select(
                Batch.supplier_id,
                func.sum(Batch.qty_received * Batch.cost_price),
                func.count(func.distinct(Batch.delivery_id)),
            )
            .where(Batch.supplier_id.in_(ids))
            .group_by(Batch.supplier_id)
        )
    }
    return [
        SupplierResponse.model_validate(s).model_copy(
            update={
                "product_ids": links.get(s.id, []),
                "total_bought": totals.get(s.id, (0, 0))[0],
                "deliveries": totals.get(s.id, (0, 0))[1],
            }
        )
        for s in suppliers
    ]


def set_supplier_products(ctx: Ctx, supplier: Supplier, ids: list[int]) -> None:
    valid = set(
        ctx.db.scalars(
            select(Product.id).where(
                Product.organisation_id == ctx.org_id, Product.id.in_(ids)
            )
        )
    )
    if len(valid) != len(set(ids)):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Product not found.")
    ctx.db.execute(
        supplier_products.delete().where(supplier_products.c.supplier_id == supplier.id)
    )
    if valid:
        ctx.db.execute(
            insert(supplier_products),
            [{"supplier_id": supplier.id, "product_id": p} for p in valid],
        )


@router.get("/suppliers")
def list_suppliers(ctx: AnyStaff) -> list[SupplierResponse]:
    suppliers = ctx.db.scalars(
        select(Supplier)
        .where(Supplier.organisation_id == ctx.org_id)
        .order_by(func.lower(Supplier.name))
    ).all()
    return supplier_responses(ctx.db, list(suppliers))


@router.get("/suppliers/{supplier_id}")
def supplier_detail(supplier_id: RowId, ctx: AnyStaff) -> SupplierDetail:
    """A supplier with what was bought from them (FR-24)."""
    supplier = find_supplier(ctx.db, ctx.org_id, supplier_id)
    lines = ctx.db.execute(
        select(Batch, Product.name, Delivery.note_number)
        .join(Product, Product.id == Batch.product_id)
        .outerjoin(Delivery, Delivery.id == Batch.delivery_id)
        .where(Batch.supplier_id == supplier.id, Batch.branch_id.in_(ctx.branch_ids))
        .order_by(Batch.received_date.desc(), Batch.id.desc())
        .limit(500)
    ).all()
    return SupplierDetail(
        **supplier_responses(ctx.db, [supplier])[0].model_dump(),
        purchases=[
            PurchaseLine(
                batch_id=batch.id,
                received_date=batch.received_date.isoformat(),
                product_name=name,
                quantity=batch.qty_received,
                cost_price=batch.cost_price,
                value=batch.qty_received * batch.cost_price,
                delivery_note=note,
            )
            for batch, name, note in lines
        ],
    )


@router.post("/suppliers", status_code=status.HTTP_201_CREATED)
def add_supplier(data: SupplierRequest, ctx: Managers) -> SupplierResponse:
    supplier = Supplier(
        organisation_id=ctx.org_id, **data.model_dump(exclude={"product_ids"})
    )
    ctx.db.add(supplier)
    ctx.db.flush()
    set_supplier_products(ctx, supplier, data.product_ids)
    audit.record(ctx.db, ctx.user, "supplier_added", "supplier", supplier.id,
                 new=data.model_dump())
    ctx.db.commit()
    return supplier_responses(ctx.db, [supplier])[0]


@router.put("/suppliers/{supplier_id}")
def edit_supplier(supplier_id: RowId, data: SupplierRequest, ctx: Managers):
    supplier = find_supplier(ctx.db, ctx.org_id, supplier_id)
    fields = list(data.model_dump(exclude={"product_ids"}))
    before = audit.snapshot(supplier, fields)
    for name in fields:
        setattr(supplier, name, getattr(data, name))
    set_supplier_products(ctx, supplier, data.product_ids)
    old, new = audit.changes(before, audit.snapshot(supplier, fields))
    audit.record(ctx.db, ctx.user, "supplier_edited", "supplier", supplier.id, old, new)
    ctx.db.commit()
    return supplier_responses(ctx.db, [supplier])[0]
