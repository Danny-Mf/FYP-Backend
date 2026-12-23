"""Store layout (3.2), product catalogue (3.3), prices (3.12) and suppliers (3.4)."""

from datetime import timedelta

import pytest

from app import clock
from app.catalogue import ean13_check_digit
from tests.helpers import layout, product, restock, sign_up


@pytest.fixture
def owner(client):
    return sign_up(client)


def test_row_generates_numbered_cells(owner):
    """FR-09: R03 with 20 cells makes R03-C01 to R03-C20."""
    zone = next(z for z in owner.ok("GET", "/layout/zones") if z["code"] == "SF")
    for _ in range(2):
        owner.ok("POST", f"/layout/zones/{zone['id']}/rows", {"cells": 1})
    row = owner.ok("POST", f"/layout/zones/{zone['id']}/rows", {"cells": 20, "capacity": 50})
    codes = [c["code"] for c in row["cells"]]
    assert codes[0] == "SF-R03-C01" and codes[-1] == "SF-R03-C20" and len(codes) == 20
    assert owner("POST", f"/layout/zones/{zone['id']}/rows", {"cells": 2, "number": 3}).status_code == 409
    more = owner.ok("POST", f"/layout/rows/{row['id']}/cells", {"cells": 2})
    assert more["cells"][-1]["code"] == "SF-R03-C22"
    found = owner.ok("GET", "/layout/cells/lookup", code="sf-r03-c05")  # FR-40, by label
    assert found["code"] == "SF-R03-C05"


def test_zone_storage_type_and_unique_code(owner):
    """FR-08."""
    cold = owner.ok("POST", "/layout/zones", {"name": "Cold room", "code": "CR", "storage_type": "chilled"})
    assert cold["storage_type"] == "chilled"
    assert owner("POST", "/layout/zones", {"name": "Again", "code": "cr", "storage_type": "frozen"}).status_code == 409


def test_cells_with_stock_cannot_be_deleted_or_deactivated(owner):
    """FR-11, BR-09."""
    floor, store = layout(owner)
    milk = product(owner)
    restock(owner, milk["id"], floor[0])
    assert owner("DELETE", f"/layout/cells/{floor[0]}").status_code == 409
    assert owner("PUT", f"/layout/cells/{floor[0]}", {"is_active": False}).status_code == 409
    owner.ok("PUT", f"/layout/cells/{floor[1]}", {"is_active": False, "is_prime": True})
    assert owner("DELETE", f"/layout/cells/{floor[2]}").status_code == 204


def test_grid_colours_cells_by_worst_status(owner):
    """FR-13."""
    floor, _ = layout(owner)
    milk = product(owner)
    restock(owner, milk["id"], floor[0], expiry_days=200)
    restock(owner, milk["id"], floor[0], expiry_days=5, confirm_short_shelf_life=True)
    grid = owner.ok("GET", "/layout/grid")
    cell = next(c for z in grid for r in z["rows"] for c in r["cells"] if c["id"] == floor[0])
    assert cell["worst_status"] == "critical" and cell["quantity"] == 20
    detail = owner.ok("GET", f"/layout/cells/{floor[0]}")  # FR-36
    assert len(detail["contents"]) == 2


def test_product_id_unique_per_shop(owner, client):
    """FR-16."""
    product(owner, code="6001234567890")
    assert owner("POST", "/products", {"code": "6001234567890", "name": "Copy", "category_id":
                                       owner.ok("GET", "/categories")[0]["id"], "selling_price": 5,
                                       "is_perishable": True}).status_code == 409
    other = sign_up(client, "second")
    product(other, code="6001234567890")  # another shop may use it


def test_generated_sku_is_a_valid_ean13(owner):
    """FR-17."""
    item = product(owner, code=None)
    code = item["code"]
    assert item["code_is_generated"] and len(code) == 13 and code.startswith("20")
    assert code[-1] == ean13_check_digit(code[:12])
    assert product(owner, name="Second", code=None)["code"] != code


def test_perishable_cannot_change_once_stocked(owner):
    """BR-01/BR-02 stay true for stock already received."""
    floor, _ = layout(owner)
    milk = product(owner)
    restock(owner, milk["id"], floor[0])
    body = {"name": "Milk", "category_id": milk["category_id"], "selling_price": 1000, "is_perishable": False}
    assert owner("PUT", f"/products/{milk['id']}", body).status_code == 409


def test_search_and_filters(owner):
    """FR-18."""
    floor, store = layout(owner)
    milk = product(owner, name="Inyange milk 500 ml", min_stock=50)
    product(owner, name="Notebook", perishable=False)
    restock(owner, milk["id"], store[0], quantity=10)
    assert [p["name"] for p in owner.ok("GET", "/products", q="inyange")["items"]] == ["Inyange milk 500 ml"]
    assert owner.ok("GET", "/products", perishable="false")["items"][0]["name"] == "Notebook"
    assert owner.ok("GET", "/products", stock_status="low")["items"][0]["id"] == milk["id"]
    assert owner.ok("GET", "/products", stock_status="out")["items"][0]["name"] == "Notebook"
    assert owner.ok("GET", "/products", cell_id=store[0])["total"] == 1
    detail = owner.ok("GET", f"/products/{milk['id']}")  # FR-35
    assert detail["batches"][0]["cell_id"] == store[0]


def test_price_change_now_later_and_history(owner):
    """FR-19, FR-76."""
    milk = product(owner, price=1000)
    owner.ok("POST", f"/products/{milk['id']}/price", {"new_price": 1100, "reason": "Supplier price"})
    later = (clock.now() + timedelta(days=2)).isoformat()
    scheduled = owner.ok("POST", f"/products/{milk['id']}/price", {"new_price": 1200, "effective_from": later})
    assert scheduled["status"] == "scheduled"
    detail = owner.ok("GET", f"/products/{milk['id']}")
    assert detail["selling_price"] == 1100
    history = {(h["old_price"], h["new_price"], h["status"]) for h in detail["price_history"]}
    assert (1000, 1100, "applied") in history and (1100, 1200, "scheduled") in history
    owner.ok("POST", f"/price-changes/{scheduled['id']}/cancel")


def test_deactivate_keeps_history_and_delete_only_unused(owner):
    """FR-21, BR-10."""
    floor, _ = layout(owner)
    milk = product(owner)
    restock(owner, milk["id"], floor[0])
    assert owner("DELETE", f"/products/{milk['id']}").status_code == 409
    owner.ok("PUT", f"/products/{milk['id']}/active", is_active=False)
    assert owner.ok("GET", "/products", active="false")["items"][0]["id"] == milk["id"]
    unused = product(owner, name="Never stocked")
    assert owner("DELETE", f"/products/{unused['id']}").status_code == 204


def test_category_alert_window(owner):
    """FR-20, FR-56."""
    category = owner.ok("POST", "/categories", {"name": "Yoghurt", "alert_days": 10, "storage_type": "chilled"})
    updated = owner.ok("PUT", f"/categories/{category['id']}", {**category, "alert_days": 12})
    assert updated["alert_days"] == 12
    assert owner("POST", "/categories", {"name": "yoghurt"}).status_code == 409


def test_supplier_with_return_policy_and_history(owner):
    """FR-22 to FR-24."""
    floor, _ = layout(owner)
    milk = product(owner)
    supplier = owner.ok("POST", "/suppliers", {
        "name": "Inyange Industries", "contact_person": "Jean", "phone": "0788000000",
        "email": "sales@example.com", "tin": "100000001", "accepts_returns": True,
        "min_return_days": 5, "product_ids": [milk["id"]]})
    owner.ok("POST", "/restock", {"branch_id": owner.branch_id, "supplier_id": supplier["id"], "note_number": "DN-1",
                                  "lines": [{"product_id": milk["id"], "quantity": 10, "cost_price": 600,
                                             "selling_price": 1000,
                                             "expiry_date": (clock.today() + timedelta(days=60)).isoformat(),
                                             "placements": [{"cell_id": floor[0], "quantity": 10}]}]})
    detail = owner.ok("GET", f"/suppliers/{supplier['id']}")
    assert detail["total_bought"] == 6000 and detail["purchases"][0]["delivery_note"] == "DN-1"
    assert detail["product_ids"] == [milk["id"]]
