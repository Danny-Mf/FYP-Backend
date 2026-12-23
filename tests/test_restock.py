"""Restocking and stock movement (3.5, 3.6, BR-01 to BR-06, BR-11)."""

from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app import clock
from app.models import Batch, BatchLocation, StockMovement
from tests.helpers import add_person, batch, layout, product, restock, sign_up


@pytest.fixture
def shop(client):
    owner = sign_up(client)
    floor, store = layout(owner)
    return owner, floor, store


def line(product_id, cells, quantity=10, cost=600, price=1000, expiry_days=60, **extra):
    expiry = (clock.today() + timedelta(days=expiry_days)).isoformat() if expiry_days is not None else None
    placements = [{"cell_id": c, "quantity": q} for c, q in cells]
    return {"product_id": product_id, "quantity": quantity, "cost_price": cost, "selling_price": price,
            "expiry_date": expiry, "placements": placements, **extra}


def post(api, *lines, **extra):
    return api.ok("POST", "/restock", {"branch_id": api.branch_id, "lines": list(lines), **extra})


def errors(result):
    return {i["code"] for i in result["issues"] if i["kind"] == "error"}


def test_perishable_needs_expiry_and_others_never_have_one(shop):
    """BR-02, FR-26."""
    owner, floor, _ = shop
    milk, pen = product(owner), product(owner, name="Pen", perishable=False)
    assert "expiry_required" in errors(post(owner, line(milk["id"], [(floor[0], 10)], expiry_days=None)))
    assert "expiry_not_allowed" in errors(post(owner, line(pen["id"], [(floor[0], 10)])))
    saved = post(owner, line(pen["id"], [(floor[0], 10)], expiry_days=None))
    assert saved["saved"] and batch(owner, saved["batch_ids"][0])["status"] == "no_expiry"


@pytest.mark.parametrize("days", [0, -3])
def test_expiry_on_or_before_received_date_is_rejected(shop, days):
    """FR-27."""
    owner, floor, _ = shop
    milk = product(owner)
    assert "expiry_past" in errors(post(owner, line(milk["id"], [(floor[0], 10)], expiry_days=days)))


def test_split_across_cells_must_add_up(shop, session):
    """FR-29, BR-05."""
    owner, floor, store = shop
    milk = product(owner)
    assert "placements" in errors(post(owner, line(milk["id"], [(floor[0], 4), (store[0], 4)])))
    result = post(owner, line(milk["id"], [(floor[0], 4), (store[0], 6)]))
    places = dict(session.execute(select(BatchLocation.cell_id, BatchLocation.quantity)).all())
    assert places == {floor[0]: 4, store[0]: 6}
    assert session.scalar(select(func.count()).select_from(StockMovement)) == 2  # BR-06
    assert batch(owner, result["batch_ids"][0])["qty_remaining"] == 10


def test_capacity_warning_needs_confirmation(shop):
    """FR-30."""
    owner, floor, _ = shop
    owner.ok("PUT", f"/layout/cells/{floor[0]}", {"capacity": 5})
    milk = product(owner)
    first = post(owner, line(milk["id"], [(floor[0], 10)]))
    assert not first["saved"] and "confirm_capacity" in errors(first)
    assert post(owner, line(milk["id"], [(floor[0], 10)], confirm_over_capacity=True))["saved"]


def test_placement_advice_for_older_stock(shop):
    """FR-31."""
    owner, floor, store = shop
    milk = product(owner)
    restock(owner, milk["id"], store[0], expiry_days=20)
    advice = post(owner, line(milk["id"], [(floor[0], 10)], expiry_days=60), check_only=True)
    assert not advice["saved"]
    assert any(i["code"] == "placement" and "SR-R01-C01" in i["message"] for i in advice["issues"])


def test_one_delivery_note_with_many_products(shop, session):
    """FR-32."""
    owner, floor, _ = shop
    milk, bread = product(owner), product(owner, name="Bread")
    result = post(owner, line(milk["id"], [(floor[0], 10)]), line(bread["id"], [(floor[1], 5)], quantity=5),
                  note_number="DN-77")
    assert len(result["batch_ids"]) == 2
    assert {b.delivery_id for b in session.scalars(select(Batch))} == {result["delivery_id"]}


def test_one_bad_line_saves_nothing(shop, session):
    owner, floor, _ = shop
    milk = product(owner)
    result = post(owner, line(milk["id"], [(floor[0], 10)]), line(milk["id"], [(floor[0], 10)], expiry_days=None))
    assert not result["saved"]
    assert session.scalar(select(func.count()).select_from(Batch)) == 0


def test_short_shelf_life_waits_for_a_manager(client, shop):
    """BR-11: flagged for the manager to accept or return; not sold meanwhile."""
    owner, floor, _ = shop
    keeper, _ = add_person(client, owner, "stock_keeper", owner.branch_id)
    keeper.branch_id = owner.branch_id
    milk = product(owner)  # Dairy alerts at 7 days
    result = post(keeper, line(milk["id"], [(floor[0], 10)], expiry_days=4))
    assert any(i["code"] == "short_shelf_life" for i in result["issues"])
    batch_id = result["batch_ids"][0]
    assert batch(owner, batch_id)["acceptance"] == "pending"
    approvals = owner.ok("GET", "/approvals")
    assert [a["kind"] for a in approvals] == ["batch_acceptance"]
    owner.ok("POST", "/pos/shifts/open", {"branch_id": owner.branch_id})
    quote = owner("POST", "/pos/quote", {"branch_id": owner.branch_id, "lines": [{"product_id": milk["id"], "quantity": 1}]})
    assert quote.status_code == 409  # not sellable until accepted
    owner.ok("POST", f"/batches/{batch_id}/acceptance", {"accept": True})
    assert owner("POST", "/pos/quote", {"branch_id": owner.branch_id, "lines": [{"product_id": milk["id"], "quantity": 1}]}).status_code == 200


def test_price_below_cost_needs_manager_approval(client, shop):
    """FR-28."""
    owner, floor, _ = shop
    keeper, _ = add_person(client, owner, "stock_keeper", owner.branch_id)
    keeper.branch_id = owner.branch_id
    milk = product(owner, price=1000)
    post(keeper, line(milk["id"], [(floor[0], 10)], cost=900, price=800))
    assert owner.ok("GET", f"/products/{milk['id']}")["selling_price"] == 1000  # unchanged
    change = next(a for a in owner.ok("GET", "/approvals") if a["kind"] == "price_change")
    owner.ok("POST", f"/price-changes/{change['id']}/decision", {"approve": True})
    assert owner.ok("GET", f"/products/{milk['id']}")["selling_price"] == 800


def test_correction_within_24_hours_by_stock_keeper(client, shop, session):
    """FR-33: later only the manager; every change logged."""
    owner, floor, _ = shop
    keeper, _ = add_person(client, owner, "stock_keeper", owner.branch_id)
    keeper.branch_id = owner.branch_id
    milk = product(owner)
    batch_id = restock(keeper, milk["id"], floor[0], quantity=10)
    fixed = {"cost_price": 650, "selling_price": 1000,
             "expiry_date": (clock.today() + timedelta(days=50)).isoformat(),
             "qty_received": 12, "cell_id": floor[0], "reason": "Miscounted"}
    corrected = keeper.ok("PUT", f"/batches/{batch_id}", fixed)
    assert corrected["qty_remaining"] == 12 and corrected["cost_price"] == 650
    session.execute(Batch.__table__.update().values(created_at=clock.now() - timedelta(hours=25)))
    session.commit()
    assert keeper("PUT", f"/batches/{batch_id}", fixed).status_code == 403
    owner.ok("PUT", f"/batches/{batch_id}", {**fixed, "qty_received": 11})
    audit = owner.ok("GET", "/audit", action="batch_corrected")
    assert audit["total"] == 2


def test_transfer_between_cells(shop):
    """FR-37, UC-02."""
    owner, floor, store = shop
    milk = product(owner)
    batch_id = restock(owner, milk["id"], store[0], quantity=24)
    moved = owner.ok("POST", "/stock/transfer", {"batch_id": batch_id, "from_cell_id": store[0],
                                                  "to_cell_id": floor[0], "quantity": 20})
    assert {l["cell_id"]: l["quantity"] for l in moved["locations"]} == {store[0]: 4, floor[0]: 20}
    assert moved["qty_remaining"] == 24
    assert owner("POST", "/stock/transfer", {"batch_id": batch_id, "from_cell_id": store[0],
                                             "to_cell_id": floor[0], "quantity": 5}).status_code == 409


def test_branch_transfer_creates_a_batch_there(shop):
    owner, floor, store = shop
    second = owner.ok("POST", "/branches", {"name": "Second"})
    zone = next(z for z in owner.ok("GET", "/layout/zones", branch_id=second["id"]) if z["code"] == "SF")
    there = owner.ok("POST", f"/layout/zones/{zone['id']}/rows", {"cells": 1})["cells"][0]["id"]
    milk = product(owner)
    batch_id = restock(owner, milk["id"], store[0], quantity=10, expiry_days=30)
    new = owner.ok("POST", "/stock/branch-transfer", {"batch_id": batch_id, "from_cell_id": store[0],
                                                      "to_branch_id": second["id"], "to_cell_id": there, "quantity": 4})
    assert new["branch_id"] == second["id"] and new["qty_remaining"] == 4
    assert new["expiry_date"] == batch(owner, batch_id)["expiry_date"]
    assert batch(owner, batch_id)["qty_remaining"] == 6


def test_replenishment_and_pick_lists(shop):
    """FR-38, FR-39."""
    owner, floor, store = shop
    milk = product(owner, shelf_min=10, default_cell_id=floor[0])
    restock(owner, milk["id"], store[0], quantity=20, expiry_days=10, confirm_short_shelf_life=True)
    restock(owner, milk["id"], floor[0], quantity=4, expiry_days=40)
    refill = owner.ok("GET", "/stock/replenishment", branch_id=owner.branch_id)
    assert refill[0]["to_move"] == 6 and refill[0]["from_cell_id"] == store[0]
    picks = owner.ok("GET", "/stock/pick-list", branch_id=owner.branch_id)
    assert picks[0]["from_cell_id"] == store[0]  # the older batch is behind the shelf
