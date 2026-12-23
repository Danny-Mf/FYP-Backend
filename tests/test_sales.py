"""The till (3.7), promotions (3.12) and returns (FR-80)."""

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import func, select, update

from app import clock
from app.models import Batch, Notification, Sale
from tests.helpers import add_person, batch, layout, open_shift, product, restock, sell, sign_up


@pytest.fixture
def shop(client):
    owner = sign_up(client)
    floor, store = layout(owner)
    open_shift(owner)
    return owner, floor, store


def taken(owner, batch_ids):
    return [b["qty_remaining"] for b in (batch(owner, i) for i in batch_ids)]


def test_fefo_for_perishable(shop):
    """FR-42: the batch that expires first sells first, wherever it is received."""
    owner, floor, store = shop
    milk = product(owner)
    late = restock(owner, milk["id"], floor[0], quantity=5, expiry_days=60)
    early = restock(owner, milk["id"], store[0], quantity=5, expiry_days=20)
    assert sell(owner, [(milk["id"], 7)]).status_code == 201
    assert taken(owner, [early, late]) == [0, 3]


def test_fifo_for_non_perishable(shop):
    owner, floor, store = shop
    pen = product(owner, name="Pen", perishable=False)
    first = restock(owner, pen["id"], store[0], quantity=5, expiry_days=None)
    second = restock(owner, pen["id"], floor[0], quantity=5, expiry_days=None)
    sell(owner, [(pen["id"], 6)])
    assert taken(owner, [first, second]) == [0, 4]


def test_shop_floor_before_store_room_within_a_batch(shop, session):
    owner, floor, store = shop
    milk = product(owner)
    result = owner.ok("POST", "/restock", {"branch_id": owner.branch_id, "lines": [{
        "product_id": milk["id"], "quantity": 10, "cost_price": 600, "selling_price": 1000,
        "expiry_date": (clock.today().replace(year=clock.today().year + 1)).isoformat(),
        "placements": [{"cell_id": store[0], "quantity": 6}, {"cell_id": floor[0], "quantity": 4}]}]})
    sale = sell(owner, [(milk["id"], 3)]).json()
    assert sale["items"][0]["cell_code"].startswith("SF-")


def test_expired_stock_is_never_sold_and_the_manager_is_told(shop, session):
    """FR-43, BR-04, UC-03 2a."""
    owner, floor, _ = shop
    milk = product(owner)
    batch_id = restock(owner, milk["id"], floor[0], quantity=5, expiry_days=30)
    today = clock.today()
    session.execute(update(Batch).where(Batch.id == batch_id).values(
        received_date=today - timedelta(days=10), expiry_date=today - timedelta(days=1)))
    session.commit()
    response = sell(owner, [(milk["id"], 1)])
    assert response.status_code == 409 and "expired" in response.json()["detail"]
    assert session.scalar(select(func.count()).where(Notification.kind == "sale_blocked")) == 1
    assert session.scalar(select(func.count()).select_from(Sale)) == 0


def test_not_enough_stock(shop):
    owner, floor, _ = shop
    milk = product(owner)
    restock(owner, milk["id"], floor[0], quantity=2)
    response = sell(owner, [(milk["id"], 3)])
    assert response.status_code == 409 and "Only 2" in response.json()["detail"]


def test_payment_change_and_vat(shop):
    """FR-45, BR-14: VAT 18% is inside the price."""
    owner, floor, _ = shop
    milk = product(owner, price=1180)
    pen = product(owner, name="Pen", perishable=False, price=500, vat_applicable=False)
    restock(owner, milk["id"], floor[0], price=1180)
    restock(owner, pen["id"], floor[1], price=500, expiry_days=None)
    assert sell(owner, [(milk["id"], 1)], received=1000).status_code == 409
    sale = sell(owner, [(milk["id"], 2), (pen["id"], 1)], received=5000).json()
    assert sale["total"] == 2860 and sale["change_given"] == 2140 and sale["vat_total"] == 360
    momo = sell(owner, [(pen["id"], 1)], method="momo", received=0).json()
    assert momo["amount_received"] == 500 and momo["change_given"] == 0


def test_the_same_sale_is_saved_once(shop, session):
    """FR-50: an offline sale sent twice is recorded once."""
    owner, floor, _ = shop
    milk = product(owner)
    restock(owner, milk["id"], floor[0])
    body = {"client_id": uuid.uuid4().hex, "branch_id": owner.branch_id, "payment_method": "cash",
            "amount_received": 5000, "lines": [{"product_id": milk["id"], "quantity": 1}],
            "recorded_offline": True, "sold_at": clock.now().isoformat()}
    first = owner("POST", "/pos/sales", body)
    second = owner("POST", "/pos/sales", body)
    assert (first.status_code, second.status_code) == (201, 200)
    assert first.json()["id"] == second.json()["id"] and first.json()["recorded_offline"]
    assert session.scalar(select(func.count()).select_from(Sale)) == 1


def test_selling_needs_an_open_shift(client, shop):
    owner, floor, _ = shop
    cashier, _ = add_person(client, owner, "cashier", owner.branch_id)
    cashier.branch_id = owner.branch_id
    milk = product(owner)
    restock(owner, milk["id"], floor[0])
    assert sell(cashier, [(milk["id"], 1)]).status_code == 409
    open_shift(cashier)
    assert sell(cashier, [(milk["id"], 1)]).status_code == 201


def test_batch_discount_applies_to_its_units_and_sells_first(shop):
    """FR-44, FR-78."""
    owner, floor, store = shop
    milk = product(owner, price=1000)
    soon = restock(owner, milk["id"], floor[0], quantity=3, expiry_days=10, confirm_short_shelf_life=True)
    later = restock(owner, milk["id"], floor[1], quantity=5, expiry_days=8, confirm_short_shelf_life=True)
    owner.ok("POST", "/promotions", {"name": "Yoghurt deal", "type": "percent", "product_id": milk["id"],
                                     "batch_id": soon, "value": 20})
    quote = owner.ok("POST", "/pos/quote", {"branch_id": owner.branch_id,
                                            "lines": [{"product_id": milk["id"], "quantity": 4}]})
    assert quote["subtotal"] == 4000 and quote["discount"] == 600 and quote["lines"][0]["promotions"] == ["Yoghurt deal"]
    sell(owner, [(milk["id"], 4)])
    assert taken(owner, [soon, later]) == [0, 4]  # discounted batch first, even if it expires later


def test_buy_x_get_y_and_bundle(shop):
    """FR-77."""
    owner, floor, _ = shop
    soap = product(owner, name="Soap", perishable=False, price=500)
    sponge = product(owner, name="Sponge", perishable=False, price=300)
    restock(owner, soap["id"], floor[0], quantity=20, expiry_days=None, price=500)
    restock(owner, sponge["id"], floor[1], quantity=20, expiry_days=None, price=300)
    owner.ok("POST", "/promotions", {"name": "Buy 2 get 1", "type": "buy_x_get_y", "product_id": soap["id"],
                                     "buy_quantity": 2, "free_quantity": 1})
    quote = owner.ok("POST", "/pos/quote", {"branch_id": owner.branch_id, "lines": [{"product_id": soap["id"], "quantity": 6}]})
    assert quote["total"] == 2000  # 2 of 6 free
    owner.ok("POST", "/promotions", {"name": "Clean kit", "type": "bundle", "value": 700,
                                     "bundle": [[sponge["id"], 1], [soap["id"], 1]]})
    quote = owner.ok("POST", "/pos/quote", {"branch_id": owner.branch_id, "lines": [
        {"product_id": sponge["id"], "quantity": 1}, {"product_id": soap["id"], "quantity": 1}]})
    assert quote["total"] == 700


def test_discount_limits(shop):
    """BR-08 maximum discount, FR-72 never below cost without an override."""
    owner, floor, _ = shop
    milk = product(owner, price=1000)
    restock(owner, milk["id"], floor[0], cost=600)
    big = {"name": "Big", "type": "percent", "product_id": milk["id"], "value": 60}
    assert owner("POST", "/promotions", big).status_code == 409  # over 50% and below cost
    assert owner("POST", "/promotions", {**big, "override_reason": "Clearance"}).status_code == 201
    below = {"name": "Below", "type": "percent", "product_id": milk["id"], "value": 45}
    assert owner("POST", "/promotions", below).status_code == 409  # 550 < 600 cost
    ok = owner.ok("POST", "/promotions", {"name": "Fine", "type": "percent", "product_id": milk["id"], "value": 30})
    assert ok["margin_per_unit"] == 100  # FR-79


def test_cashier_void_needs_manager_and_returns_units_to_batches(client, shop):
    """FR-48, BR-07."""
    owner, floor, _ = shop
    cashier, _ = add_person(client, owner, "cashier", owner.branch_id)
    cashier.branch_id = owner.branch_id
    open_shift(cashier)
    milk = product(owner)
    batch_id = restock(owner, milk["id"], floor[0], quantity=5)
    sale = sell(cashier, [(milk["id"], 2)]).json()
    pending = cashier.ok("POST", f"/sales/{sale['id']}/void", {"reason": "Customer changed mind"})
    assert pending["status"] == "void_pending" and taken(owner, [batch_id]) == [3]
    done = owner.ok("POST", f"/sales/{sale['id']}/void-decision", {"approve": True})
    assert done["status"] == "voided" and taken(owner, [batch_id]) == [5]
    assert cashier("POST", f"/sales/{sale['id']}/void", {"reason": "again"}).status_code == 409


def test_customer_return_restock_or_damage(shop):
    """FR-80, FR-84."""
    owner, floor, _ = shop
    milk = product(owner)
    batch_id = restock(owner, milk["id"], floor[0], quantity=5)
    sale = sell(owner, [(milk["id"], 3)]).json()
    item = sale["items"][0]["id"]
    first = owner.ok("POST", f"/sales/{sale['id']}/returns", {"sale_item_id": item, "quantity": 1, "reason": "Unopened"})
    assert first["refund_amount"] == 1000
    owner.ok("POST", f"/returns/{first['id']}/decision", {"restock": True})
    assert taken(owner, [batch_id]) == [3]
    second = owner.ok("POST", f"/sales/{sale['id']}/returns", {"sale_item_id": item, "quantity": 2, "reason": "Leaking"})
    owner.ok("POST", f"/returns/{second['id']}/decision", {"restock": False})
    assert taken(owner, [batch_id]) == [3]
    losses = owner.ok("GET", "/removals")
    assert losses[0]["loss_value"] == 1200
    assert owner("POST", f"/sales/{sale['id']}/returns", {"sale_item_id": item, "quantity": 1, "reason": "x"}).status_code == 409


def test_end_of_shift_summary(shop):
    """FR-49."""
    owner, floor, _ = shop
    milk = product(owner)
    restock(owner, milk["id"], floor[0])
    sell(owner, [(milk["id"], 2)])
    sell(owner, [(milk["id"], 1)], method="momo", received=0)
    summary = owner.ok("POST", "/pos/shifts/close", {"counted_cash": 2000})
    assert summary["sales_count"] == 2 and summary["by_method"] == {"cash": 2000, "momo": 1000}
    assert summary["cash_difference"] == 0


def test_receipt_details(shop):
    """FR-46."""
    owner, floor, _ = shop
    owner.ok("PUT", "/settings", {**{k: v for k, v in owner.ok("GET", "/settings").items() if k != "id"},
                                  "receipt_text": "Murakoze!"})
    milk = product(owner)
    restock(owner, milk["id"], floor[0])
    sale = sell(owner, [(milk["id"], 1)]).json()
    receipt = owner.ok("GET", f"/sales/{sale['id']}")
    assert receipt["shop_name"] == "first" and receipt["receipt_text"] == "Murakoze!"
    assert receipt["items"][0]["product_name"] == "Milk"
