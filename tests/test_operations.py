"""Damage, disposal, supplier returns (3.13) and stock counts (FR-60, FR-61)."""

from datetime import timedelta

import pytest
from sqlalchemy import update

from app import clock
from app.models import Batch
from tests.helpers import add_person, batch, layout, product, restock, sign_up


@pytest.fixture
def shop(client):
    owner = sign_up(client)
    floor, store = layout(owner)
    return owner, floor, store


def removal(api, kind, batch_id, cell_id, quantity, **extra):
    return api("POST", "/removals", {"type": kind, "batch_id": batch_id, "cell_id": cell_id,
                                     "quantity": quantity, "reason": "test", **extra})


def test_damage_is_recorded_at_once_as_a_loss(shop):
    """FR-81, FR-84."""
    owner, floor, _ = shop
    milk = product(owner)
    batch_id = restock(owner, milk["id"], floor[0], quantity=10, cost=600)
    done = removal(owner, "damage", batch_id, floor[0], 2).json()
    assert done["status"] == "approved" and done["loss_value"] == 1200
    assert batch(owner, batch_id)["qty_remaining"] == 8
    assert removal(owner, "damage", batch_id, floor[0], 9).status_code == 409


def test_disposal_needs_manager_approval_and_a_witness(client, shop):
    """FR-83, BR-07, UC-07."""
    owner, floor, _ = shop
    keeper, _ = add_person(client, owner, "stock_keeper", owner.branch_id)
    milk = product(owner)
    batch_id = restock(owner, milk["id"], floor[0], quantity=10)
    assert removal(keeper, "disposal", batch_id, floor[0], 10, method="destroyed").status_code == 422
    pending = removal(keeper, "disposal", batch_id, floor[0], 10, method="destroyed", witness="Alice").json()
    assert pending["status"] == "pending" and batch(owner, batch_id)["qty_remaining"] == 10
    owner.ok("POST", f"/removals/{pending['id']}/decision", {"approve": True})
    cleared = batch(owner, batch_id)
    assert cleared["qty_remaining"] == 0 and cleared["status"] == "cleared"


def test_expired_goods_cannot_be_donated(shop, session):
    """BR-04: donate only before expiry."""
    owner, floor, _ = shop
    milk = product(owner)
    batch_id = restock(owner, milk["id"], floor[0], quantity=5)
    today = clock.today()
    session.execute(update(Batch).values(received_date=today - timedelta(days=9), expiry_date=today - timedelta(days=1)))
    session.commit()
    response = removal(owner, "disposal", batch_id, floor[0], 5, method="donated", witness="Bob")
    assert response.status_code == 409
    owner.ok("POST", f"/batches/{batch_id}/confirm-removal")  # FR-55
    lines = owner.ok("GET", "/expiry/shelf-check", branch_id=owner.branch_id)
    assert lines[0]["removal_confirmed"] is True


def test_supplier_return_follows_the_return_policy(shop):
    """FR-23, FR-82."""
    owner, floor, _ = shop
    milk = product(owner)
    strict = owner.ok("POST", "/suppliers", {"name": "No returns"})
    kind = owner.ok("POST", "/suppliers", {"name": "Kind", "accepts_returns": True, "min_return_days": 10})
    batch_id = restock(owner, milk["id"], floor[0], quantity=10, cost=600, expiry_days=30)
    assert removal(owner, "supplier_return", batch_id, floor[0], 2, supplier_id=strict["id"]).status_code == 409
    done = removal(owner, "supplier_return", batch_id, floor[0], 2, supplier_id=kind["id"], credit_value=1000).json()
    assert done["loss_value"] == 200 and done["credit_value"] == 1000


def test_stock_count_variances_posted_after_approval(client, shop):
    """FR-60, FR-61, UC-06."""
    owner, floor, store = shop
    keeper, _ = add_person(client, owner, "stock_keeper", owner.branch_id)
    milk, bread = product(owner), product(owner, name="Bread")
    milk_batch = restock(owner, milk["id"], floor[0], quantity=10)
    bread_batch = restock(owner, bread["id"], store[0], quantity=5)
    zones = {z["code"]: z["id"] for z in owner.ok("GET", "/layout/zones")}
    count = keeper.ok("POST", "/counts", {"branch_id": owner.branch_id, "scope": "zone", "zone_id": zones["SF"]})
    assert len(count["lines"]) == 1  # only the shop floor
    assert keeper("POST", "/counts", {"branch_id": owner.branch_id, "scope": "branch"}).status_code == 409
    line = count["lines"][0]
    assert keeper("POST", f"/counts/{count['id']}/submit").status_code == 409  # not counted yet
    keeper.ok("PUT", f"/counts/{count['id']}/lines", {"lines": [{"line_id": line["id"], "counted": 8, "reason": "Broken"}]})
    submitted = keeper.ok("POST", f"/counts/{count['id']}/submit")
    assert submitted["variance_units"] == 2 and submitted["variance_value"] == -1200
    assert keeper("POST", f"/counts/{count['id']}/decision", {"approve": True}).status_code == 403
    owner.ok("POST", f"/counts/{count['id']}/decision", {"approve": True})
    assert batch(owner, milk_batch)["qty_remaining"] == 8
    assert batch(owner, bread_batch)["qty_remaining"] == 5


def test_found_stock_raises_the_count(shop):
    owner, floor, _ = shop
    milk = product(owner)
    batch_id = restock(owner, milk["id"], floor[0], quantity=10)
    count = owner.ok("POST", "/counts", {"branch_id": owner.branch_id, "scope": "branch"})
    owner.ok("PUT", f"/counts/{count['id']}/lines", {"lines": [{"line_id": count["lines"][0]["id"], "counted": 10}]})
    owner.ok("POST", f"/counts/{count['id']}/extra-line", {"batch_id": batch_id, "cell_id": floor[1], "counted": 3,
                                                          "reason": "Found behind shelf"})
    owner.ok("POST", f"/counts/{count['id']}/submit")
    owner.ok("POST", f"/counts/{count['id']}/decision", {"approve": True})
    found = batch(owner, batch_id)
    assert found["qty_remaining"] == 13 and found["qty_received"] == 13
