"""Create a demo shop with months of realistic, generated history.

Run from the FYP-Backend folder:
    .venv\\Scripts\\python scripts\\generate_demo_data.py [--days 150] [--seed 7]

It adds a shop called "Kigali Fresh Market" (two branches, a store layout,
suppliers, about 50 products and staff), then simulates every day: customers
buy with weekly and month-end patterns, stock is reordered when it runs low,
sold first-expired-first-out, and what expires is disposed of. Finally it runs
the nightly checks, so forecasts and recommendations are ready.

Every account's password is printed at the end. Running it again does nothing
if the demo shop already exists, unless you pass --replace (which only removes
the demo shop, never other data).
"""

import argparse
import math
import random
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select, text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app import clock, inventory  # noqa: E402
from app.database import engine  # noqa: E402
from app.models import (  # noqa: E402
    ApprovalStatus, Batch, BatchLocation, BatchStatus, Branch, Category, Cell, Delivery,
    DisposalMethod, MovementType, Organisation, PaymentMethod, Product, RemovalType, Sale,
    SaleItem, ShelfRow, Shift, SpecialDay, StockMovement, StockRemoval, Supplier, User,
    UserRole, Zone, supplier_products,
)
from app.security import hash_password  # noqa: E402
from app.setup_defaults import add_default_categories, add_default_zones  # noqa: E402

SHOP = "Kigali Fresh Market"
PASSWORD = "Demo-2026!"

# name, category, unit, price RWF, cost share, units/day, shelf life days (None: no expiry)
PRODUCTS = [
    ("Inyange milk 500 ml", "Dairy", "piece", 600, 0.72, 30, 7),
    ("Inyange yoghurt 500 ml", "Dairy", "piece", 1200, 0.70, 14, 14),
    ("Fresh cheese 250 g", "Dairy", "piece", 3500, 0.68, 4, 21),
    ("Butter 250 g", "Dairy", "piece", 3000, 0.70, 5, 60),
    ("White bread loaf", "Bread and bakery", "piece", 1200, 0.65, 35, 4),
    ("Brown bread loaf", "Bread and bakery", "piece", 1500, 0.65, 12, 4),
    ("Croissant", "Bread and bakery", "piece", 700, 0.55, 18, 3),
    ("Bananas (kg)", "Fresh produce", "kg", 800, 0.60, 22, 6),
    ("Tomatoes (kg)", "Fresh produce", "kg", 1000, 0.60, 18, 7),
    ("Avocado", "Fresh produce", "piece", 300, 0.55, 25, 5),
    ("Irish potatoes (kg)", "Fresh produce", "kg", 600, 0.65, 30, 21),
    ("Chicken (kg)", "Meat and fish", "kg", 6500, 0.75, 8, 5),
    ("Beef (kg)", "Meat and fish", "kg", 7000, 0.76, 7, 4),
    ("Tilapia (kg)", "Meat and fish", "kg", 6000, 0.74, 5, 3),
    ("Fanta Orange 500 ml", "Beverages", "piece", 700, 0.70, 40, 180),
    ("Coca-Cola 500 ml", "Beverages", "piece", 700, 0.70, 45, 180),
    ("Nil mineral water 1.5 L", "Beverages", "piece", 800, 0.60, 38, 365),
    ("Inyange juice 1 L", "Beverages", "piece", 2000, 0.68, 12, 60),
    ("Primus beer 500 ml", "Beverages", "piece", 1000, 0.72, 26, 270),
    ("Baked beans 400 g", "Canned food", "piece", 1500, 0.66, 6, 540),
    ("Tomato paste 70 g", "Canned food", "piece", 400, 0.62, 15, 540),
    ("Tuna in oil 185 g", "Canned food", "piece", 2500, 0.70, 5, 720),
    ("Rice 5 kg", "Dry food and grains", "bag", 9000, 0.78, 9, 365),
    ("Maize flour 2 kg", "Dry food and grains", "bag", 2200, 0.74, 14, 180),
    ("Sugar 1 kg", "Dry food and grains", "bag", 1600, 0.80, 20, 540),
    ("Cooking oil 1 L", "Dry food and grains", "piece", 3500, 0.78, 12, 365),
    ("Spaghetti 500 g", "Dry food and grains", "piece", 1200, 0.65, 10, 540),
    ("Biscuits 200 g", "Snacks and sweets", "piece", 800, 0.60, 16, 150),
    ("Chocolate bar", "Snacks and sweets", "piece", 1500, 0.62, 9, 240),
    ("Crisps 100 g", "Snacks and sweets", "piece", 1000, 0.58, 11, 120),
    ("Body lotion 400 ml", "Cosmetics and personal care", "piece", 4500, 0.62, 3, 730),
    ("Toothpaste 100 ml", "Cosmetics and personal care", "piece", 1500, 0.60, 7, 730),
    ("Bath soap", "Cosmetics and personal care", "piece", 600, 0.58, 14, 900),
    ("Paracetamol 500 mg (strip)", "Medicine", "piece", 500, 0.50, 6, 730),
    ("Laundry soap bar", "Household and cleaning", "piece", 700, 0.62, 18, None),
    ("Washing powder 1 kg", "Household and cleaning", "bag", 3000, 0.66, 6, None),
    ("Bleach 1 L", "Household and cleaning", "piece", 1800, 0.60, 4, None),
    ("Toilet paper (4 rolls)", "Household and cleaning", "pack", 2000, 0.64, 9, None),
    ("Plastic bucket 10 L", "Utensils and electronics", "piece", 2500, 0.55, 1.2, None),
    ("Kitchen knife", "Utensils and electronics", "piece", 3000, 0.50, 0.5, None),
    ("AA batteries (2)", "Utensils and electronics", "pack", 1500, 0.55, 2.5, None),
    ("Phone charger", "Utensils and electronics", "piece", 6000, 0.55, 0.4, None),
    ("Exercise book 96 pages", "Stationery", "piece", 500, 0.55, 6, None),
    ("Ballpoint pen", "Stationery", "piece", 200, 0.45, 8, None),
    ("A4 paper ream", "Stationery", "pack", 6500, 0.70, 0.8, None),
]

SUPPLIERS = [
    ("Inyange Industries", ["Dairy", "Beverages"], True, 5, 2),
    ("Kigali Bakers Ltd", ["Bread and bakery"], False, 0, 1),
    ("Nyabugogo Fresh Market", ["Fresh produce", "Meat and fish"], False, 0, 1),
    ("Bralirwa Distributors", ["Beverages"], True, 30, 3),
    ("Rwanda Foods Wholesale", ["Canned food", "Dry food and grains", "Snacks and sweets"], True, 60, 5),
    ("Clean Home Supplies", ["Household and cleaning", "Cosmetics and personal care", "Medicine"], True, 90, 7),
    ("Kigali Office & Home", ["Utensils and electronics", "Stationery"], True, 0, 10),
]

# Rwandan public holidays and other busy days.
HOLIDAYS = [((1, 1), "New Year's Day"), ((1, 2), "Day after New Year"), ((2, 1), "Heroes' Day"),
            ((4, 7), "Genocide against the Tutsi Memorial Day"), ((5, 1), "Labour Day"),
            ((7, 1), "Independence Day"), ((7, 4), "Liberation Day"), ((8, 1), "Umuganura"),
            ((8, 15), "Assumption Day"), ((12, 25), "Christmas Day"), ((12, 26), "Boxing Day")]


def demand_factor(day: date, special: set[date]) -> float:
    factor = {4: 1.15, 5: 1.35, 6: 1.25}.get(day.weekday(), 1.0)  # busier Fri-Sun
    if day.day >= 26 or day.day <= 2:
        factor *= 1.25  # salary days at month end
    if day in special:
        factor *= 1.5
    if day.month == 12 and 18 <= day.day <= 31:
        factor *= 1.3  # Christmas season
    return factor


def build_shop(db: Session, rng: random.Random):
    org = Organisation(name=SHOP, contact_email="info@kigalifresh.rw", phone="0788100200",
                       mall="Kigali Heights", floor_unit="Ground floor, unit G-04", tin="108765432",
                       receipt_text="Murakoze! Thank you for shopping with us.")
    db.add(org)
    db.flush()
    branches = [Branch(organisation_id=org.id, name="Kigali Heights", location="KG 7 Ave, Kacyiru"),
                Branch(organisation_id=org.id, name="Kimironko", location="Kimironko market road")]
    db.add_all(branches)
    db.flush()
    add_default_categories(db, org.id)
    cells: dict[int, dict[str, list[Cell]]] = {}
    for branch in branches:
        add_default_zones(db, branch)
        db.flush()
        cold = Zone(organisation_id=org.id, branch_id=branch.id, name="Cold room", code="CR",
                    storage_type="chilled", is_sales_floor=True)
        db.add(cold)
        db.flush()
        cells[branch.id] = {}
        for zone in db.scalars(select(Zone).where(Zone.branch_id == branch.id)):
            rows = {"SF": 6, "SR": 3, "CR": 2}[zone.code]
            for number in range(1, rows + 1):
                row = ShelfRow(organisation_id=org.id, zone_id=zone.id, number=number)
                db.add(row)
                db.flush()
                for cell_number in range(1, 9):
                    cell = Cell(organisation_id=org.id, branch_id=branch.id, row_id=row.id,
                                number=cell_number, code=f"{zone.code}-R{number:02d}-C{cell_number:02d}",
                                capacity=200 if zone.code != "SR" else 600,
                                is_prime=zone.code == "SF" and number == 1 and cell_number <= 3)
                    db.add(cell)
                    cells[branch.id].setdefault(zone.code, []).append(cell)
        db.flush()

    people = {}
    accounts = [("owner", "Aline Uwase", UserRole.ADMIN, None),
                ("manager", "Eric Mugisha", UserRole.MANAGER, None),
                ("manager2", "Diane Ingabire", UserRole.MANAGER, branches[1].id),
                ("stock", "Patrick Habimana", UserRole.STOCK_KEEPER, branches[0].id),
                ("stock2", "Claudine Mukamana", UserRole.STOCK_KEEPER, branches[1].id),
                ("cashier", "Jean Bosco Niyonzima", UserRole.CASHIER, branches[0].id),
                ("cashier2", "Grace Uwimana", UserRole.CASHIER, branches[0].id),
                ("cashier3", "Samuel Nkurunziza", UserRole.CASHIER, branches[1].id)]
    password_hash = hash_password(PASSWORD)
    for index, (username, name, role, branch_id) in enumerate(accounts):
        user = User(organisation_id=org.id, branch_id=branch_id, full_name=name,
                    email=f"{username}@kigalifresh.rw", username=f"kfm.{username}",
                    phone=f"25078810{index:04d}", password_hash=password_hash, role=role)
        db.add(user)
        people[username] = user
    db.flush()

    categories = {c.name: c for c in db.scalars(select(Category).where(Category.organisation_id == org.id))}
    suppliers = {}
    for name, cats, returns, min_days, lead in SUPPLIERS:
        supplier = Supplier(organisation_id=org.id, name=name, contact_person="Sales desk",
                            phone=f"2507{rng.randint(20000000, 99999999)}",
                            email=f"orders@{name.split()[0].lower()}.rw", accepts_returns=returns,
                            min_return_days=min_days, lead_time_days=lead)
        db.add(supplier)
        db.flush()
        for category in cats:
            suppliers[category] = supplier

    products = []
    for index, (name, category, unit, price, cost_share, rate, life) in enumerate(PRODUCTS):
        zone = "CR" if categories[category].storage_type != "ambient" else "SF"
        product = Product(organisation_id=org.id, code=f"6009{index:09d}"[:13], name=name,
                          category_id=categories[category].id, unit=unit, selling_price=price,
                          vat_applicable=category not in ("Fresh produce", "Medicine"),
                          is_perishable=life is not None, min_stock=math.ceil(rate * 2),
                          shelf_min=math.ceil(rate), brand=name.split()[0])
        db.add(product)
        db.flush()
        db.execute(supplier_products.insert().values(supplier_id=suppliers[category].id, product_id=product.id))
        products.append({"product": product, "rate": rate, "life": life, "cost": int(price * cost_share),
                         "supplier": suppliers[category], "zone": zone})
    for branch in branches:  # give each product a home cell on the shop floor
        for index, item in enumerate(products):
            pool = cells[branch.id][item["zone"]]
            item.setdefault("home", {})[branch.id] = pool[index % len(pool)]
        for item in products:
            if branch is branches[0]:
                item["product"].default_cell_id = item["home"][branch.id].id
    return org, branches, cells, people, products


def simulate(db, org, branches, cells, people, products, days: int, rng: random.Random):
    today = clock.today()
    start = today - timedelta(days=days)
    special = set()
    for year in (start.year, today.year):
        for (month, day), name in HOLIDAYS:
            special_day = date(year, month, day)
            if special_day not in special:
                special.add(special_day)
                db.add(SpecialDay(organisation_id=org.id, day=special_day, name=name))
    for year in (start.year, today.year):
        for month in range(1, 13):
            pay = (date(year, month, 28))
            if pay not in special:
                special.add(pay)
                db.add(SpecialDay(organisation_id=org.id, day=pay, name="Month-end salary day"))
    db.flush()

    cashiers = {branches[0].id: [people["cashier"], people["cashier2"]], branches[1].id: [people["cashier3"]]}
    keepers = {branches[0].id: people["stock"], branches[1].id: people["stock2"]}
    scale = {branches[0].id: 1.0, branches[1].id: 0.6}
    stock: dict[tuple[int, int], list[Batch]] = {}
    every_batch: list[Batch] = []
    counts = {"sales": 0, "batches": 0, "disposed": 0}

    def receive(branch, item, day, quantity):
        product = item["product"]
        life = item["life"]
        # Most deliveries come fresh; now and then one arrives with little shelf life left.
        expiry = None
        if life:
            left = max(2, int(life * rng.uniform(0.85, 1.0)))
            if rng.random() < 0.05:
                left = max(2, life // 3)
            expiry = day + timedelta(days=left)
        cost = max(1, int(item["cost"] * rng.uniform(0.97, 1.03)))
        delivery = Delivery(organisation_id=org.id, branch_id=branch.id, supplier_id=item["supplier"].id,
                            note_number=f"DN-{day:%y%m%d}-{product.id}", received_by=keepers[branch.id].id)
        db.add(delivery)
        db.flush()
        batch = Batch(organisation_id=org.id, branch_id=branch.id, product_id=product.id,
                      delivery_id=delivery.id, supplier_id=item["supplier"].id, qty_received=quantity,
                      qty_remaining=quantity, cost_price=cost, selling_price=product.selling_price,
                      received_date=day, expiry_date=expiry, status=BatchStatus.SAFE,
                      received_by=keepers[branch.id].id)
        db.add(batch)
        db.flush()
        home = item["home"][branch.id]
        db.add(BatchLocation(batch_id=batch.id, cell_id=home.id, quantity=quantity))
        moment = datetime.combine(day, time(7, 30), clock.KIGALI)
        db.add(StockMovement(organisation_id=org.id, branch_id=branch.id, batch_id=batch.id,
                             product_id=product.id, type=MovementType.RESTOCK, quantity_change=quantity,
                             quantity=quantity, to_cell_id=home.id, unit_cost=cost,
                             user_id=keepers[branch.id].id, reference=f"delivery:{delivery.id}",
                             created_at=moment))
        batch.home_cell = home
        stock.setdefault((branch.id, product.id), []).append(batch)
        every_batch.append(batch)
        counts["batches"] += 1

    for offset in range(days):
        day = start + timedelta(days=offset)
        factor = demand_factor(day, special)
        for branch in branches:
            # Morning: throw away yesterday's expired stock, then reorder.
            for item in products:
                key = (branch.id, item["product"].id)
                for batch in list(stock.get(key, [])):
                    if batch.expiry_date and batch.expiry_date < day and batch.qty_remaining > 0:
                        units = batch.qty_remaining
                        removal = StockRemoval(
                            organisation_id=org.id, branch_id=branch.id, type=RemovalType.DISPOSAL,
                            batch_id=batch.id, cell_id=batch.home_cell.id, quantity=units,
                            reason="Expired on the shelf", method=DisposalMethod.DESTROYED,
                            witness="Shift supervisor", credit_value=0, loss_value=units * batch.cost_price,
                            removal_date=day, status=ApprovalStatus.APPROVED,
                            requested_by=keepers[branch.id].id, decided_by=people["manager"].id,
                            decided_at=datetime.combine(day, time(8), clock.KIGALI))
                        db.add(removal)
                        db.add(StockMovement(organisation_id=org.id, branch_id=branch.id, batch_id=batch.id,
                                             product_id=batch.product_id, type=MovementType.DISPOSAL,
                                             quantity_change=-units, quantity=units,
                                             from_cell_id=batch.home_cell.id, unit_cost=batch.cost_price,
                                             user_id=keepers[branch.id].id, reason="Expired",
                                             created_at=datetime.combine(day, time(8), clock.KIGALI)))
                        batch.qty_remaining = 0
                        counts["disposed"] += units
                    if batch.qty_remaining == 0:
                        stock[key].remove(batch)
                on_hand = sum(b.qty_remaining for b in stock.get(key, []))
                daily = item["rate"] * scale[branch.id]
                cover = min(item["life"] or 14, item["supplier"].lead_time_days + 4)
                if on_hand < daily * (item["supplier"].lead_time_days + 1) and rng.random() < 0.85:
                    # Shops often over-order perishables: that is what the system fixes.
                    quantity = max(2, int(daily * cover * rng.uniform(1.0, 1.4)) - on_hand)
                    receive(branch, item, day, quantity)

            # The day's customers.
            lines = []
            for item in products:
                expected = item["rate"] * scale[branch.id] * factor
                wanted = sum(1 for _ in range(int(expected * 3)) if rng.random() < 1 / 3)
                lines += [item] * wanted
            rng.shuffle(lines)
            shift = Shift(organisation_id=org.id, branch_id=branch.id, cashier_id=cashiers[branch.id][0].id,
                          opened_at=datetime.combine(day, time(7), clock.KIGALI),
                          closed_at=datetime.combine(day, time(22), clock.KIGALI), opening_float=20000)
            db.add(shift)
            db.flush()
            position = 0
            cash_total = 0
            while position < len(lines):
                size = rng.choice([1, 1, 2, 2, 3, 4, 5])
                basket = lines[position:position + size]
                position += size
                moment = datetime.combine(day, time(7), clock.KIGALI) + timedelta(
                    minutes=int(rng.triangular(0, 900, 600)))
                cart: dict[int, int] = {}
                for item in basket:
                    cart[item["product"].id] = cart.get(item["product"].id, 0) + 1
                items, total, vat, subtotal = [], 0, 0, 0
                for item in {i["product"].id: i for i in basket}.values():
                    product = item["product"]
                    need = cart[product.id]
                    batches = sorted(stock.get((branch.id, product.id), []),
                                     key=lambda b: (b.expiry_date or date.max, b.received_date, b.id))
                    for batch in batches:
                        if need == 0:
                            break
                        if batch.expiry_date and batch.expiry_date < day:
                            continue
                        take = min(need, batch.qty_remaining)
                        if take <= 0:
                            continue
                        need -= take
                        batch.qty_remaining -= take
                        line_total = take * product.selling_price
                        items.append((product, batch, take, line_total))
                        subtotal += line_total
                        total += line_total
                        if product.vat_applicable:
                            vat += round(line_total * 18 / 118)
                if not items:
                    continue
                method = rng.choices(list(PaymentMethod), weights=[55, 30, 8, 7])[0]
                received = total if method is not PaymentMethod.CASH else int(math.ceil(total / 1000) * 1000)
                if method is PaymentMethod.CASH:
                    cash_total += total
                sale = Sale(organisation_id=org.id, branch_id=branch.id, shift_id=shift.id,
                            cashier_id=rng.choice(cashiers[branch.id]).id, client_id=f"demo-{branch.id}-{offset}-{position}",
                            sold_at=moment, subtotal=subtotal, discount_total=0, total=total, vat_total=vat,
                            payment_method=method, amount_received=received, change_given=received - total,
                            created_at=moment)
                db.add(sale)
                db.flush()
                for product, batch, take, line_total in items:
                    db.add(SaleItem(sale_id=sale.id, product_id=product.id, batch_id=batch.id,
                                    cell_id=batch.home_cell.id, quantity=take, unit_price=product.selling_price,
                                    unit_cost=batch.cost_price, discount=0, line_total=line_total,
                                    vat_applicable=product.vat_applicable))
                    db.add(StockMovement(organisation_id=org.id, branch_id=branch.id, batch_id=batch.id,
                                         product_id=product.id, type=MovementType.SALE, quantity_change=-take,
                                         quantity=take, from_cell_id=batch.home_cell.id,
                                         unit_cost=batch.cost_price, user_id=sale.cashier_id,
                                         reference=f"sale:{sale.id}", created_at=moment))
                counts["sales"] += 1
            shift.counted_cash = 20000 + cash_total
        db.flush()
        if offset % 15 == 0:
            print(f"  simulated up to {day:%d/%m/%Y}: {counts['sales']} sales so far", flush=True)

    # Locations follow the batches' remaining quantities.
    for batch in every_batch:
        location = db.get(BatchLocation, (batch.id, batch.home_cell.id))
        location.quantity = batch.qty_remaining
    db.flush()
    db.execute(text("DELETE FROM batch_locations WHERE quantity = 0"))
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--days", type=int, default=150)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--replace", action="store_true", help="remove the demo shop first")
    args = parser.parse_args()
    rng = random.Random(args.seed)
    with Session(engine) as db:
        existing = db.scalar(select(Organisation).where(Organisation.name == SHOP))
        if existing is not None:
            if not args.replace:
                sys.exit(f'"{SHOP}" already exists. Use --replace to create it again.')
            remove_demo(db, existing.id)
        print(f"Creating {SHOP} with {args.days} days of history...", flush=True)
        org, branches, cells, people, products = build_shop(db, rng)
        counts = simulate(db, org, branches, cells, people, products, args.days, rng)
        inventory.refresh_statuses(db, org)
        db.commit()
        org_id = org.id
    print(f"Done: {counts['sales']} sales, {counts['batches']} deliveries, {counts['disposed']} units expired.")
    print("Running the nightly checks (forecasts and recommendations)...", flush=True)
    from app import jobs

    print("  nightly:", jobs.nightly_for(org_id))
    print("\nLog in at http://localhost:3000 with any of these (password for all: " + PASSWORD + "):")
    for login, role in [("owner@kigalifresh.rw", "Owner"), ("manager@kigalifresh.rw", "Manager, both branches"),
                        ("manager2@kigalifresh.rw", "Manager, Kimironko"),
                        ("stock@kigalifresh.rw", "Stock keeper, Kigali Heights"),
                        ("cashier@kigalifresh.rw", "Cashier, Kigali Heights")]:
        print(f"  {login:28} {role}")


def remove_demo(db: Session, org_id: int) -> None:
    """Delete only the demo shop's rows, table by table."""
    from app.models import Base

    print("Removing the old demo shop...", flush=True)
    db.execute(text("ALTER TABLE audit_log DISABLE TRIGGER audit_log_read_only"))
    users = f"(SELECT id FROM users WHERE organisation_id = {int(org_id)})"
    for statement in (
        f"DELETE FROM sessions WHERE user_id IN {users}",
        f"DELETE FROM password_reset_codes WHERE user_id IN {users}",
        f"DELETE FROM notification_preferences WHERE user_id IN {users}",
        f"DELETE FROM count_lines WHERE count_id IN (SELECT id FROM stock_counts WHERE organisation_id = {int(org_id)})",
        f"DELETE FROM promotion_items WHERE promotion_id IN (SELECT id FROM promotions WHERE organisation_id = {int(org_id)})",
        f"DELETE FROM supplier_products WHERE supplier_id IN (SELECT id FROM suppliers WHERE organisation_id = {int(org_id)})",
        f"UPDATE products SET default_cell_id = NULL WHERE organisation_id = {int(org_id)}",
    ):
        db.execute(text(statement))
    try:
        for table in reversed(Base.metadata.sorted_tables):
            if "organisation_id" in table.c:
                db.execute(table.delete().where(table.c.organisation_id == org_id))
            elif table.name in ("batch_locations",):
                db.execute(table.delete().where(table.c.batch_id.in_(
                    select(Batch.id).where(Batch.organisation_id == org_id))))
            elif table.name in ("sale_items",):
                db.execute(table.delete().where(table.c.sale_id.in_(
                    select(Sale.id).where(Sale.organisation_id == org_id))))
        db.execute(text(f"DELETE FROM organisations WHERE id = {int(org_id)}"))
    finally:
        db.execute(text("ALTER TABLE audit_log ENABLE TRIGGER audit_log_read_only"))
    db.commit()


if __name__ == "__main__":
    main()
