"""Forecasting (3.10, Appendix A) and selling strategies (3.11, Appendix B)."""

import math
from datetime import timedelta

import numpy as np
import pytest
from sqlalchemy import insert, select, update

from app import clock, forecasting, jobs
from app.models import Batch, Confidence, ForecastSummary, Organisation, SalesHistory
from tests.helpers import layout, open_shift, product, restock, sell, sign_up


def history(session, org_id, branch_id, product_id, days, per_day):
    today = clock.today()
    session.execute(insert(SalesHistory), [
        {"organisation_id": org_id, "branch_id": branch_id, "product_id": product_id,
         "day": today - timedelta(days=days - i), "quantity": per_day(i)}
        for i in range(days)
    ])
    session.commit()


def run_nightly(session, owner):
    org_id = session.scalar(select(Organisation.id))
    assert jobs.nightly_for(org_id) == "success"
    return org_id


@pytest.fixture
def shop(client, session):
    owner = sign_up(client)
    floor, store = layout(owner)
    org_id = session.scalar(select(Organisation.id))
    return owner, floor, store, org_id


def test_mape_leaves_out_days_without_sales():
    assert forecasting.mape(np.array([10, 0, 20]), np.array([12, 5, 15])) == pytest.approx(22.5)
    assert forecasting.mape(np.array([0, 0]), np.array([1, 1])) is None
    assert forecasting.confidence(10) is Confidence.HIGH
    assert forecasting.confidence(20) is Confidence.MEDIUM
    assert forecasting.confidence(40) is Confidence.LOW


def test_model_depends_on_history_length(shop, session):
    """FR-64, Appendix A."""
    owner, floor, store, org_id = shop
    short, medium, long_ = (product(owner, name=n) for n in ("Short", "Medium", "Long"))
    new = product(owner, name="Brand new")
    weekly = lambda i: 10 + (8 if (i % 7) in (5, 6) else 0)  # noqa: E731 - busy weekends
    history(session, org_id, owner.branch_id, short["id"], 14, weekly)
    history(session, org_id, owner.branch_id, medium["id"], 42, weekly)
    history(session, org_id, owner.branch_id, long_["id"], 120, weekly)
    run_nightly(session, owner)
    models = {s.product_id: s for s in session.scalars(select(ForecastSummary))}
    assert models[short["id"]].model == "7-day moving average"
    assert models[medium["id"]].model == "Simple exponential smoothing"
    assert models[long_["id"]].model.startswith(("Holt-Winters", "Linear regression"))
    assert models[long_["id"]].mape is not None and models[long_["id"]].mape <= 25  # NFR-17
    assert models[new["id"]].model == "Category average (new product)"
    assert models[new["id"]].daily_average > 0
    chart = owner.ok("GET", f"/forecasts/{long_['id']}", branch_id=owner.branch_id)  # FR-66
    assert len([p for p in chart["points"] if p["forecast"] is not None]) == 28  # FR-63
    assert any(p["backtest"] is not None for p in chart["points"])


def test_quantity_at_risk_after_older_batches(shop, session):
    """FR-65: Q_risk = max(0, Q_remaining - max(0, forecast to expiry - Q_older))."""
    owner, floor, store, org_id = shop
    milk = product(owner)
    history(session, org_id, owner.branch_id, milk["id"], 20, lambda i: 2)
    restock(owner, milk["id"], store[0], quantity=5, expiry_days=8, confirm_short_shelf_life=True)
    risky = restock(owner, milk["id"], floor[0], quantity=30, expiry_days=10)
    run_nightly(session, owner)
    row = next(r for r in owner.ok("GET", "/forecasts/at-risk") if r["batch_id"] == risky)
    expected = 2 * 11  # today to the expiry date, both included
    assert row["older_units"] == 5
    assert row["quantity_at_risk"] == 30 - (expected - 5)
    assert row["value_at_risk"] == row["quantity_at_risk"] * 600


def test_sell_out_date_slow_moving_and_reorder(shop, session):
    """FR-58, FR-59, and when stock will be sold out."""
    owner, floor, store, org_id = shop
    pen = product(owner, name="Pen", perishable=False, min_stock=10)
    milk = product(owner, min_stock=40)
    history(session, org_id, owner.branch_id, pen["id"], 20, lambda i: 1)
    history(session, org_id, owner.branch_id, milk["id"], 20, lambda i: 4)
    restock(owner, pen["id"], store[0], quantity=200, expiry_days=None)
    restock(owner, milk["id"], store[1], quantity=8, expiry_days=10)
    run_nightly(session, owner)
    rows = {r["product_id"]: r for r in owner.ok("GET", "/forecasts")}
    assert rows[pen["id"]]["slow_moving"] and rows[pen["id"]]["days_of_stock"] == 200
    assert rows[milk["id"]]["sell_out_date"] == (clock.today() + timedelta(days=2)).isoformat()
    reorder = {r["product_id"]: r for r in owner.ok("GET", "/forecasts/reorder")}
    assert pen["id"] not in reorder
    assert reorder[milk["id"]]["suggested_quantity"] > 0
    assert reorder[milk["id"]]["capped_for_shelf_life"]  # FR-58: kept within shelf life
    recommendations = owner.ok("GET", "/recommendations")
    assert any(r["type"] == "reduce_order" and r["product_id"] == pen["id"] for r in recommendations)


def test_critical_batch_gets_a_discount_that_stays_above_cost(shop, session):
    """Appendix B, FR-71, FR-72, FR-75."""
    owner, floor, store, org_id = shop
    milk = product(owner, price=1000)
    history(session, org_id, owner.branch_id, milk["id"], 20, lambda i: 1)
    restock(owner, milk["id"], floor[0], quantity=30, cost=700, expiry_days=5, confirm_short_shelf_life=True)
    run_nightly(session, owner)
    recommendations = owner.ok("GET", "/recommendations")
    discount = next(r for r in recommendations if r["type"] == "discount")
    assert discount["discount_pct"] <= 30 and discount["discounted_price"] >= 700  # cost 700
    assert "below cost" in discount["reason"]
    assert any(r["type"] == "feature_at_checkout" for r in recommendations)
    assert discount["value_at_risk"] > 0 and discount["days_left"] == 5
    values = [r["value_at_risk"] for r in recommendations]
    assert values == sorted(values, reverse=True)


def test_approved_discount_goes_live_at_the_till(shop, session):
    """FR-73, UC-05."""
    owner, floor, store, org_id = shop
    milk = product(owner, price=1000)
    history(session, org_id, owner.branch_id, milk["id"], 20, lambda i: 1)
    batch_id = restock(owner, milk["id"], floor[0], quantity=40, cost=500, expiry_days=10)
    run_nightly(session, owner)
    discount = next(r for r in owner.ok("GET", "/recommendations") if r["type"] == "discount")
    assert 10 <= discount["discount_pct"] <= 20
    assert owner("POST", f"/recommendations/{discount['id']}/decision", {"approve": False}).status_code == 409
    approved = owner.ok("POST", f"/recommendations/{discount['id']}/decision",
                        {"approve": True, "discount_pct": 15})
    assert approved["status"] == "approved" and approved["end_date"] == (clock.today() + timedelta(days=10)).isoformat()
    open_shift(owner)
    sale = sell(owner, [(milk["id"], 2)]).json()
    assert sale["discount_total"] == 300 and sale["items"][0]["batch_id"] == batch_id
    assert any(t["title"].startswith("Re-price") for t in owner.ok("GET", "/tasks"))


def test_strategies_for_8_to_14_and_15_to_30_days(shop, session):
    owner, floor, store, org_id = shop
    owner.ok("PUT", f"/layout/cells/{floor[3]}", {"is_prime": True})
    yoghurt = product(owner, name="Yoghurt")
    juice = product(owner, name="Juice")
    history(session, org_id, owner.branch_id, yoghurt["id"], 20, lambda i: 1)
    history(session, org_id, owner.branch_id, juice["id"], 20, lambda i: 9)
    restock(owner, yoghurt["id"], floor[0], quantity=60, expiry_days=25)
    run_nightly(session, owner)
    kinds = {r["type"]: r for r in owner.ok("GET", "/recommendations") if r["product_id"] == yoghurt["id"]}
    assert kinds["move"]["target_cell_id"] == floor[3]
    assert kinds["bundle"]["bundle_product_id"] == juice["id"]


def test_pending_recommendations_expire_with_their_batch(shop, session):
    """BR-12."""
    owner, floor, store, org_id = shop
    milk = product(owner)
    history(session, org_id, owner.branch_id, milk["id"], 20, lambda i: 1)
    batch_id = restock(owner, milk["id"], floor[0], quantity=30, expiry_days=5, confirm_short_shelf_life=True)
    run_nightly(session, owner)
    assert owner.ok("GET", "/recommendations")
    today = clock.today()
    session.execute(update(Batch).where(Batch.id == batch_id).values(
        received_date=today - timedelta(days=20), expiry_date=today - timedelta(days=1)))
    session.commit()
    run_nightly(session, owner)
    assert owner.ok("GET", "/recommendations", status="pending") == []
    assert {r["status"] for r in owner.ok("GET", "/recommendations", status="expired")} == {"expired"}


def test_outcome_recorded_when_the_strategy_ends(shop, session):
    """FR-74."""
    owner, floor, store, org_id = shop
    milk = product(owner, price=1000)
    history(session, org_id, owner.branch_id, milk["id"], 20, lambda i: 1)
    batch_id = restock(owner, milk["id"], floor[0], quantity=40, cost=500, expiry_days=10)
    run_nightly(session, owner)
    discount = next(r for r in owner.ok("GET", "/recommendations") if r["type"] == "discount")
    owner.ok("POST", f"/recommendations/{discount['id']}/decision", {"approve": True})
    open_shift(owner)
    sell(owner, [(milk["id"], 40)])
    run_nightly(session, owner)
    done = owner.ok("GET", "/recommendations", status="completed")
    assert done[0]["outcome_units_sold"] == 40 and done[0]["outcome_loss_avoided"] > 0
    table = owner.ok("GET", "/recommendations/effectiveness")
    assert table[0]["category_name"] == "Dairy" and table[0]["units_sold"] == 40


def test_alerts_are_sent_once_per_stage(shop, session):
    """FR-85, FR-87, acceptance: an alert within 24 hours of entering the window."""
    owner, floor, store, org_id = shop
    milk = product(owner)
    restock(owner, milk["id"], floor[0], quantity=10, expiry_days=5, confirm_short_shelf_life=True)
    run_nightly(session, owner)
    run_nightly(session, owner)
    alerts = owner.ok("GET", "/notifications")["items"]
    assert [a["kind"] for a in alerts if a["kind"] == "critical"] == ["critical"]
    assert math.isfinite(len(alerts))
