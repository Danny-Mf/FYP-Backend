"""Reports (FR-91, FR-92), Excel import, tenancy (BR-13, NFR-07) and audit (FR-94, FR-95)."""

import io

import pytest
from openpyxl import load_workbook
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.reports import REPORTS
from tests.helpers import add_person, layout, open_shift, product, restock, sell, sign_up


@pytest.fixture
def shop(client):
    owner = sign_up(client)
    floor, store = layout(owner)
    milk = product(owner, code="MILK1")
    restock(owner, milk["id"], floor[0], quantity=20)
    open_shift(owner)
    sell(owner, [(milk["id"], 3)])
    return owner, floor, store, milk


@pytest.mark.parametrize("key", list(REPORTS))
def test_every_report_views_and_exports(shop, key):
    owner, *_ = shop
    report = owner.ok("GET", f"/reports/{key}")
    assert report["title"] and report["columns"]
    for kind, magic in (("xlsx", b"PK"), ("pdf", b"%PDF")):
        response = owner("GET", f"/reports/{key}/export", format=kind)
        assert response.status_code == 200 and response.content.startswith(magic)


def test_sales_report_shows_vat_separately(shop):
    """BR-14."""
    owner, *_ = shop
    report = owner.ok("GET", "/reports/sales_by_product")
    row = report["rows"][0]
    assert row["total"] == 3000 and row["vat"] == 458 and row["net"] == 2542


def template_upload(owner, kind, rows, dry_run):
    book = load_workbook(io.BytesIO(owner("GET", f"/imports/templates/{kind}").content))
    sheet = book.worksheets[0]
    for row in rows:
        sheet.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    return owner.client.post(f"/imports/{kind}", headers=owner.headers,
                             data={"dry_run": str(dry_run).lower(), "branch_id": owner.branch_id},
                             files={"file": ("upload.xlsx", buffer.getvalue())})


def test_excel_import_checks_everything_before_saving(shop):
    owner, floor, store, milk = shop
    rows = [
        ["P-1", "Rice 5 kg", "Mukamira", "Dry food and grains", "bag", "5 kg", 9000, "Yes", "Yes", 5, 2, "SF-R01-C02"],
        ["P-2", "Bucket", None, "Household and cleaning", "piece", None, 2500, "No", "No", None, None, None],
        ["P-3", "Broken", None, "Dairy", "piece", None, "lots", "Yes", "Maybe", None, None, None],
    ]
    checked = template_upload(owner, "products", rows, dry_run=True).json()
    assert not checked["saved"] and [e["row"] for e in checked["errors"]] == [4]
    saved = template_upload(owner, "products", rows[:2], dry_run=False).json()
    assert saved["saved"] and saved["created"] == 2
    stock = template_upload(owner, "stock", [["P-2", 12, 1500, None, None, None, "SR-R01-C01", None, "DN-9", None]], False)
    assert stock.json()["saved"], stock.json()
    assert owner.ok("GET", "/products", q="bucket")["items"][0]["stock"] == 12
    history = template_upload(owner, "sales_history", [["01/01/2026", "MILK1", 7], ["02/01/2026", "MILK1", 9]], False)
    assert history.json()["created"] == 2


def test_upload_must_be_an_excel_file(shop):
    owner, *_ = shop
    response = owner.client.post("/imports/products", headers=owner.headers, data={"dry_run": "true"},
                                 files={"file": ("x.xlsx", b"not a spreadsheet")})
    assert response.status_code == 422


def test_shops_never_see_each_other(client, shop):
    """BR-13, NFR-07."""
    owner, floor, store, milk = shop
    sale_id = owner.ok("GET", "/sales")["items"][0]["id"]
    batch_id = owner.ok("GET", "/batches")["items"][0]["id"]
    other = sign_up(client, "second")
    assert other.ok("GET", "/products")["total"] == 0
    assert other.ok("GET", "/sales")["total"] == 0
    for path in (f"/products/{milk['id']}", f"/sales/{sale_id}", f"/batches/{batch_id}",
                 f"/layout/cells/{floor[0]}"):
        assert other("GET", path).status_code == 404, path
    assert other("POST", "/stock/transfer", {"batch_id": batch_id, "from_cell_id": floor[0],
                                             "to_cell_id": floor[1], "quantity": 1}).status_code == 404
    assert other("POST", f"/sales/{sale_id}/void", {"reason": "x"}).status_code == 404
    assert other.ok("GET", "/audit")["total"] < owner.ok("GET", "/audit")["total"]


def test_branch_staff_see_only_their_branch(client, shop):
    owner, floor, store, milk = shop
    second = owner.ok("POST", "/branches", {"name": "Second"})
    cashier, _ = add_person(client, owner, "cashier", second["id"])
    assert cashier.ok("GET", "/sales")["total"] == 0
    assert cashier("GET", "/layout/zones", branch_id=owner.branch_id).status_code == 404


def test_audit_log_records_and_cannot_be_changed(shop, session):
    """FR-94, FR-95."""
    owner, *_ = shop
    actions = {row["action"] for row in owner.ok("GET", "/audit")["items"]}
    assert {"restock", "shop_registered", "product_added"} <= actions
    with pytest.raises(DBAPIError, match="cannot be changed"):
        session.execute(text("UPDATE audit_log SET action = 'edited'"))
    session.rollback()
    with pytest.raises(DBAPIError, match="cannot be changed"):
        session.execute(text("DELETE FROM audit_log"))
    session.rollback()


def test_notification_preferences(shop):
    """FR-88."""
    owner, *_ = shop
    preferences = owner.ok("GET", "/notifications/preferences")
    critical = next(p for p in preferences if p["kind"] == "critical")
    assert critical["sms"] is True  # FR-87 default
    owner.ok("PUT", "/notifications/preferences", {"preferences": [{**critical, "sms": False}]})
    assert next(p for p in owner.ok("GET", "/notifications/preferences") if p["kind"] == "critical")["sms"] is False


def test_dashboards(client, shop):
    """FR-89, FR-90."""
    owner, *_ = shop
    board = owner.ok("GET", "/dashboard/manager")
    assert board["today_sales"] == 3000 and board["today_transactions"] == 1
    assert len(board["sales_last_30_days"]) == 30
    keeper, _ = add_person(client, owner, "stock_keeper", owner.branch_id)
    assert set(keeper.ok("GET", "/dashboard/stock-keeper")) >= {"shelf_check", "replenishment", "tasks"}
