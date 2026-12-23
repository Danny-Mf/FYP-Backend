"""Excel upload for products, stock and past sales, with a template for each.

Every upload is checked first. Nothing is saved unless every row is valid.
"""

import io
from datetime import date, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, File, Form, HTTPException, UploadFile, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ValidationError
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app import audit, clock
from app.catalogue import ProductRequest, create_product
from app.models import Category, Cell, Product, SalesHistory, Supplier
from app.scope import Ctx, Managers, StockStaff
from app.stock import Placement, RestockLine, RestockRequest, save_restock

router = APIRouter(prefix="/imports", tags=["imports"])

Kind = Literal["products", "stock", "sales_history"]
MAX_ROWS = 5000

TEMPLATES: dict[str, list[tuple[str, str]]] = {
    "products": [
        ("Product ID", "Barcode or SKU. Leave empty to generate a shop SKU."),
        ("Name", "Required."),
        ("Brand", "Optional."),
        ("Category", "Required. A new name creates the category."),
        ("Unit", "piece, kg, litre, pack..."),
        ("Pack size", "Optional, e.g. 500 ml."),
        ("Selling price", "Whole RWF, VAT included."),
        ("VAT", "Yes or No."),
        ("Perishable", "Yes or No."),
        ("Minimum stock", "Whole units. Optional."),
        ("Shelf minimum", "Units to keep on the shop floor. Optional."),
        ("Default cell", "Cell code, e.g. SF-R03-C12. Optional."),
    ],
    "stock": [
        ("Product ID", "Must already exist."),
        ("Quantity", "Whole units."),
        ("Cost price", "Whole RWF per unit."),
        ("Selling price", "Whole RWF per unit. Empty keeps the current price."),
        ("Expiry date", "DD/MM/YYYY. Required for perishable products only."),
        ("Manufacture date", "DD/MM/YYYY. Optional."),
        ("Cell", "Cell code, e.g. SR-R01-C04. Empty uses the product's default cell."),
        ("Supplier", "Supplier name. Optional."),
        ("Delivery note", "Optional. Rows with the same supplier and note form one delivery."),
        ("Supplier lot", "Optional."),
    ],
    "sales_history": [
        ("Date", "DD/MM/YYYY. Days before the shop used this system."),
        ("Product ID", "Must already exist."),
        ("Quantity", "Whole units sold that day."),
    ],
}


class RowError(BaseModel):
    row: int  # spreadsheet row number
    message: str


class ImportResult(BaseModel):
    saved: bool
    rows: int
    created: int
    errors: list[RowError]
    warnings: list[RowError]


def read_rows(upload: UploadFile, kind: str) -> list[tuple[int, dict]]:
    from openpyxl import load_workbook

    content = upload.file.read(10 * 1024 * 1024 + 1)
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "The file is larger than 10 MB.")
    try:
        book = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception as error:  # noqa: BLE001
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                            "This is not an Excel (.xlsx) file.") from error
    sheet = book.worksheets[0]
    rows = sheet.iter_rows(values_only=True)
    header = [str(c).strip().lower() if c is not None else "" for c in next(rows, [])]
    expected = [name.lower() for name, _ in TEMPLATES[kind]]
    missing = [name for name in expected if name not in header]
    if missing:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                            f"Missing columns: {', '.join(missing)}. Use the template.")
    result = []
    for number, values in enumerate(rows, start=2):
        if values is None or all(v in (None, "") for v in values):
            continue
        result.append((number, {header[i]: v for i, v in enumerate(values) if i < len(header)}))
        if len(result) > MAX_ROWS:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                                f"Upload at most {MAX_ROWS} rows at a time.")
    return result


def text(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    value = str(value).strip()
    return value or None


def number(value) -> int | None:
    if value in (None, ""):
        return None
    try:
        result = float(str(value).replace(",", "").strip())
    except ValueError as error:
        raise ValueError(f"'{value}' is not a number") from error
    if not result.is_integer():
        raise ValueError(f"'{value}' must be a whole number")
    return int(result)


def yes_no(value, default: bool | None = None) -> bool:
    if value in (None, ""):
        if default is None:
            raise ValueError("enter Yes or No")
        return default
    answer = str(value).strip().lower()
    if answer in ("yes", "y", "true", "1", "yego"):
        return True
    if answer in ("no", "n", "false", "0", "oya"):
        return False
    raise ValueError(f"'{value}' should be Yes or No")


def day(value) -> date | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    for pattern in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(str(value).strip(), pattern).date()
        except ValueError:
            continue
    raise ValueError(f"'{value}' is not a date (use DD/MM/YYYY)")


def explain(error: Exception) -> str:
    if isinstance(error, ValidationError):
        first = error.errors()[0]
        return f"{'.'.join(str(p) for p in first['loc'])}: {first['msg']}"
    if isinstance(error, HTTPException):
        return str(error.detail)
    return str(error)


@router.get("/templates/{kind}")
def template(kind: Kind, ctx: StockStaff) -> StreamingResponse:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    book = Workbook()
    sheet = book.active
    sheet.title = kind
    sheet.append([name for name, _ in TEMPLATES[kind]])
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="166534")
    notes = book.create_sheet("Instructions")
    notes.append(["Column", "What to enter"])
    for name, hint in TEMPLATES[kind]:
        notes.append([name, hint])
    for column in "ABCDEFGHIJKL":
        sheet.column_dimensions[column].width = 18
    notes.column_dimensions["A"].width = 20
    notes.column_dimensions["B"].width = 70
    buffer = io.BytesIO()
    book.save(buffer)
    buffer.seek(0)
    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="template-{kind}.xlsx"'},
    )


def import_products(ctx: Ctx, rows, dry_run: bool) -> ImportResult:
    categories = {
        name.lower(): category_id
        for category_id, name in ctx.db.execute(
            select(Category.id, Category.name).where(Category.organisation_id == ctx.org_id))
    }
    cells = {code: cell_id for cell_id, code in ctx.db.execute(
        select(Cell.id, Cell.code).where(Cell.organisation_id == ctx.org_id,
                                         Cell.branch_id.in_(ctx.branch_ids)))}
    errors, created = [], 0
    seen: set[str] = set()
    for number_, row in rows:
        try:
            name = text(row.get("category"))
            if not name:
                raise ValueError("Category is required")
            if name.lower() not in categories:
                if not ctx.is_manager:
                    raise ValueError(f"category '{name}' does not exist")
                category = Category(organisation_id=ctx.org_id, name=name)
                ctx.db.add(category)
                ctx.db.flush()
                categories[name.lower()] = category.id
            cell_code = text(row.get("default cell"))
            if cell_code and cell_code.upper() not in cells:
                raise ValueError(f"cell {cell_code} does not exist")
            code = text(row.get("product id"))
            if code:
                if code.lower() in seen:
                    raise ValueError("this Product ID appears twice in the file")
                seen.add(code.lower())
            request = ProductRequest(
                code=code, name=text(row.get("name")) or "",
                brand=text(row.get("brand")), category_id=categories[name.lower()],
                unit=text(row.get("unit")) or "piece", pack_size=text(row.get("pack size")),
                selling_price=number(row.get("selling price")) or 0,
                vat_applicable=yes_no(row.get("vat"), True),
                is_perishable=yes_no(row.get("perishable")),
                min_stock=number(row.get("minimum stock")) or 0,
                shelf_min=number(row.get("shelf minimum")) or 0,
                default_cell_id=cells.get(cell_code.upper()) if cell_code else None,
            )
            with ctx.db.begin_nested():
                create_product(ctx, request)
            created += 1
        except Exception as error:  # noqa: BLE001 - every row problem is reported
            errors.append(RowError(row=number_, message=explain(error)))
    return finish(ctx, rows, created, errors, [], dry_run, "products")


def import_stock(ctx: Ctx, rows, branch_id: int | None, dry_run: bool) -> ImportResult:
    branch = ctx.branch(branch_id)
    products = {code.lower(): product for code, product in (
        (p.code, p) for p in ctx.db.scalars(select(Product).where(Product.organisation_id == ctx.org_id)))}
    cells = {code: cell_id for cell_id, code in ctx.db.execute(
        select(Cell.id, Cell.code).where(Cell.organisation_id == ctx.org_id, Cell.branch_id == branch))}
    suppliers = {name.lower(): supplier_id for supplier_id, name in ctx.db.execute(
        select(Supplier.id, Supplier.name).where(Supplier.organisation_id == ctx.org_id))}
    errors, warnings = [], []
    deliveries: dict[tuple, list[tuple[int, RestockLine]]] = {}
    for number_, row in rows:
        try:
            code = text(row.get("product id"))
            product = products.get((code or "").lower())
            if product is None:
                raise ValueError(f"no product has the ID '{code}'")
            cell_code = text(row.get("cell"))
            if cell_code:
                cell_id = cells.get(cell_code.upper())
                if cell_id is None:
                    raise ValueError(f"cell {cell_code} is not in this branch")
            elif product.default_cell_id in cells.values():
                cell_id = product.default_cell_id
            else:
                raise ValueError("enter a cell: the product has no default cell in this branch")
            supplier_name = text(row.get("supplier"))
            supplier_id = None
            if supplier_name:
                supplier_id = suppliers.get(supplier_name.lower())
                if supplier_id is None:
                    raise ValueError(f"supplier '{supplier_name}' does not exist")
            quantity = number(row.get("quantity")) or 0
            line = RestockLine(
                product_id=product.id, quantity=quantity,
                cost_price=number(row.get("cost price")) or 0,
                selling_price=number(row.get("selling price")) or product.selling_price,
                expiry_date=day(row.get("expiry date")), mfg_date=day(row.get("manufacture date")),
                supplier_lot=text(row.get("supplier lot")),
                placements=[Placement(cell_id=cell_id, quantity=max(quantity, 1))],
                update_product_price=row.get("selling price") not in (None, ""),
                confirm_below_cost=ctx.is_manager, confirm_short_shelf_life=ctx.is_manager,
                confirm_over_capacity=True,
            )
            key = (supplier_id, text(row.get("delivery note")))
            deliveries.setdefault(key, []).append((number_, line))
        except Exception as error:  # noqa: BLE001
            errors.append(RowError(row=number_, message=explain(error)))

    created = 0
    for (supplier_id, note), lines in deliveries.items():
        request = RestockRequest(branch_id=branch, supplier_id=supplier_id, note_number=note,
                                 lines=[line for _, line in lines], check_only=True)
        result = save_restock(ctx, request)
        for issue in result.issues:
            target = errors if issue.kind == "error" else warnings
            if issue.kind != "advice":
                target.append(RowError(row=lines[issue.line][0], message=issue.message))
    if errors or dry_run:
        return ImportResult(saved=False, rows=len(rows), created=0, errors=errors, warnings=warnings)
    for (supplier_id, note), lines in deliveries.items():
        result = save_restock(ctx, RestockRequest(
            branch_id=branch, supplier_id=supplier_id, note_number=note,
            lines=[line for _, line in lines]))
        if not result.saved:  # stock changed since the check
            ctx.db.rollback()
            return ImportResult(saved=False, rows=len(rows), created=0, warnings=warnings,
                                errors=[RowError(row=lines[i.line][0], message=i.message)
                                        for i in result.issues if i.kind == "error"])
        created += len(result.batch_ids)
    audit.record(ctx.db, ctx.user, "stock_imported", "import", None, new={"rows": len(rows)})
    ctx.db.commit()
    return ImportResult(saved=True, rows=len(rows), created=created, errors=[], warnings=warnings)


def import_history(ctx: Ctx, rows, branch_id: int | None, dry_run: bool) -> ImportResult:
    branch = ctx.branch(branch_id)
    products = {code.lower(): pid for pid, code in ctx.db.execute(
        select(Product.id, Product.code).where(Product.organisation_id == ctx.org_id))}
    errors, values = [], {}
    today = clock.today()
    for number_, row in rows:
        try:
            sold_on = day(row.get("date"))
            if sold_on is None or sold_on >= today:
                raise ValueError("enter a past date")
            product_id = products.get((text(row.get("product id")) or "").lower())
            if product_id is None:
                raise ValueError(f"no product has the ID '{text(row.get('product id'))}'")
            quantity = number(row.get("quantity"))
            if quantity is None or quantity < 0:
                raise ValueError("enter a quantity of 0 or more")
            key = (product_id, sold_on)
            values[key] = values.get(key, 0) + quantity
        except Exception as error:  # noqa: BLE001
            errors.append(RowError(row=number_, message=explain(error)))
    if errors or dry_run:
        return ImportResult(saved=False, rows=len(rows), created=0, errors=errors, warnings=[])
    for (product_id, sold_on), quantity in values.items():
        ctx.db.execute(
            insert(SalesHistory)
            .values(organisation_id=ctx.org_id, branch_id=branch, product_id=product_id,
                    day=sold_on, quantity=quantity)
            .on_conflict_do_update(index_elements=["branch_id", "product_id", "day"],
                                   set_={"quantity": quantity})
        )
    audit.record(ctx.db, ctx.user, "sales_history_imported", "import", None,
                 new={"rows": len(rows), "days": len(values)})
    ctx.db.commit()
    return ImportResult(saved=True, rows=len(rows), created=len(values), errors=[], warnings=[])


def finish(ctx, rows, created, errors, warnings, dry_run, what) -> ImportResult:
    if errors or dry_run:
        ctx.db.rollback()
        return ImportResult(saved=False, rows=len(rows), created=0 if errors else created,
                            errors=errors, warnings=warnings)
    audit.record(ctx.db, ctx.user, f"{what}_imported", "import", None, new={"rows": len(rows)})
    ctx.db.commit()
    return ImportResult(saved=True, rows=len(rows), created=created, errors=[], warnings=warnings)


@router.post("/products")
def upload_products(ctx: StockStaff, file: Annotated[UploadFile, File()],
                    dry_run: Annotated[bool, Form()] = True) -> ImportResult:
    return import_products(ctx, read_rows(file, "products"), dry_run)


@router.post("/stock")
def upload_stock(ctx: StockStaff, file: Annotated[UploadFile, File()],
                 dry_run: Annotated[bool, Form()] = True,
                 branch_id: Annotated[int | None, Form()] = None) -> ImportResult:
    return import_stock(ctx, read_rows(file, "stock"), branch_id, dry_run)


@router.post("/sales_history")
def upload_history(ctx: Managers, file: Annotated[UploadFile, File()],
                   dry_run: Annotated[bool, Form()] = True,
                   branch_id: Annotated[int | None, Form()] = None) -> ImportResult:
    return import_history(ctx, read_rows(file, "sales_history"), branch_id, dry_run)
