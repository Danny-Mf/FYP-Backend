"""What a cart costs: stock allocation, promotions and VAT (FR-42 to FR-44, FR-77/78).

The same function prices the till's preview and the saved sale, so the customer
pays exactly what they were shown.
"""

from dataclasses import dataclass, field

from fastapi import HTTPException, status
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app import clock, inventory, notify
from app.models import (
    Batch,
    BatchLocation,
    Cell,
    Organisation,
    Product,
    Promotion,
    PromotionItem,
    PromotionStatus,
    PromotionType,
    Severity,
)

VAT_RATE = 18  # percent, included in the price (BR-14)


@dataclass
class Allocation:
    batch: Batch
    cell: Cell
    quantity: int
    unit_price: int
    discount: int = 0  # for all units of this allocation
    promotion_id: int | None = None
    promotion_name: str | None = None

    @property
    def line_total(self) -> int:
        return self.quantity * self.unit_price - self.discount


@dataclass
class PricedLine:
    product: Product
    quantity: int
    allocations: list[Allocation] = field(default_factory=list)

    @property
    def subtotal(self) -> int:
        return sum(a.quantity * a.unit_price for a in self.allocations)

    @property
    def discount(self) -> int:
        return sum(a.discount for a in self.allocations)

    @property
    def total(self) -> int:
        return self.subtotal - self.discount

    @property
    def promotions(self) -> list[str]:
        return sorted({a.promotion_name for a in self.allocations if a.promotion_name})


@dataclass
class PricedCart:
    lines: list[PricedLine]

    @property
    def subtotal(self) -> int:
        return sum(line.subtotal for line in self.lines)

    @property
    def discount(self) -> int:
        return sum(line.discount for line in self.lines)

    @property
    def total(self) -> int:
        return self.subtotal - self.discount

    @property
    def vat(self) -> int:
        return sum(vat_in(line.total) for line in self.lines if line.product.vat_applicable)


def vat_in(amount: int) -> int:
    """The VAT included in a VAT-inclusive amount, in whole francs."""
    return round(amount * VAT_RATE / (100 + VAT_RATE))


def active_promotions(db: Session, organisation_id: int, branch_id: int) -> list[Promotion]:
    now = clock.now()
    return list(
        db.scalars(
            select(Promotion).where(
                Promotion.organisation_id == organisation_id,
                Promotion.status == PromotionStatus.ACTIVE,
                Promotion.starts_at <= now,
                or_(Promotion.ends_at.is_(None), Promotion.ends_at > now),
                or_(Promotion.branch_id.is_(None), Promotion.branch_id == branch_id),
            )
        )
    )


def unit_discount(promotion: Promotion, price: int) -> int:
    if promotion.type is PromotionType.PERCENT:
        return price * promotion.value // 100
    if promotion.type is PromotionType.AMOUNT:
        return min(price, promotion.value)
    return 0


def block_expired_only(db: Session, org: Organisation, branch_id: int, product: Product):
    """Tell the manager when a sale was refused because only expired stock is left."""
    expired = db.scalar(
        select(Batch.id).where(
            Batch.organisation_id == org.id,
            Batch.branch_id == branch_id,
            Batch.product_id == product.id,
            Batch.qty_remaining > 0,
            Batch.expiry_date < clock.today(),
        ).limit(1)
    )
    if expired is None:
        return
    notify.send(
        db, org.id, roles=notify.MANAGERS, branch_id=branch_id, kind="sale_blocked",
        severity=Severity.CRITICAL,
        title=f"Sale blocked: {product.name} is expired",
        body="A customer tried to buy it, but the only stock left is expired."
        " Remove it from the shelf and record a disposal or return.",
        link="/expiry/shelf-check",
        dedupe_key=f"sale_blocked:{product.id}:{branch_id}:{clock.today()}",
    )
    db.commit()
    raise HTTPException(
        status.HTTP_409_CONFLICT,
        f"{product.name} cannot be sold: the only stock left is expired.",
    )


def price_cart(
    db: Session,
    org: Organisation,
    branch_id: int,
    wanted: list[tuple[int, int]],
) -> PricedCart:
    """Allocate stock FEFO/FIFO and apply promotions. Locks the rows it uses."""
    promotions = active_promotions(db, org.id, branch_id)
    bundle_items: dict[int, list[PromotionItem]] = {}
    bundles = [p for p in promotions if p.type is PromotionType.BUNDLE]
    if bundles:
        for item in db.scalars(
            select(PromotionItem).where(
                PromotionItem.promotion_id.in_([p.id for p in bundles])
            )
        ):
            bundle_items.setdefault(item.promotion_id, []).append(item)

    merged: dict[int, int] = {}
    for product_id, quantity in wanted:
        merged[product_id] = merged.get(product_id, 0) + quantity

    lines: list[PricedLine] = []
    for product_id, quantity in merged.items():
        product = db.scalar(
            select(Product).where(Product.id == product_id, Product.organisation_id == org.id)
        )
        if product is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Product not found.")
        if not product.is_active:
            raise HTTPException(status.HTTP_409_CONFLICT, f"{product.name} is no longer sold.")
        batch_promos = {
            p.batch_id: p for p in promotions if p.batch_id and p.product_id == product.id
        }
        places = inventory.sellable_locations(
            db, org.id, branch_id, product, list(batch_promos)
        )
        line = PricedLine(product=product, quantity=quantity)
        missing = quantity
        for batch, location, cell in places:
            if missing == 0:
                break
            take = min(missing, location.quantity)
            missing -= take
            line.allocations.append(
                Allocation(batch=batch, cell=cell, quantity=take,
                           unit_price=product.selling_price)
            )
        if missing:
            available = quantity - missing
            if available == 0:
                block_expired_only(db, org, branch_id, product)
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"Only {available} of {product.name} can be sold here"
                f" ({quantity} asked).",
            )

        # Batch discounts apply only to that batch's units (FR-78).
        product_promos = [
            p for p in promotions
            if p.product_id == product.id and p.batch_id is None
            and p.type in (PromotionType.PERCENT, PromotionType.AMOUNT)
        ]
        for allocation in line.allocations:
            options = [batch_promos[allocation.batch.id]] if allocation.batch.id in batch_promos else []
            options += product_promos
            best = max(options, key=lambda p: unit_discount(p, allocation.unit_price), default=None)
            if best and unit_discount(best, allocation.unit_price) > 0:
                allocation.discount = unit_discount(best, allocation.unit_price) * allocation.quantity
                allocation.promotion_id = best.id
                allocation.promotion_name = best.name

        # Buy X get Y: every X + Y units, Y are free (on undiscounted units).
        for promo in promotions:
            if promo.type is not PromotionType.BUY_X_GET_Y or promo.product_id != product.id:
                continue
            group = promo.buy_quantity + promo.free_quantity
            free = (quantity // group) * promo.free_quantity
            for allocation in reversed(line.allocations):
                if free == 0:
                    break
                if allocation.promotion_id is not None:
                    continue
                units = min(free, allocation.quantity)
                allocation.discount = units * allocation.unit_price
                allocation.promotion_id = promo.id
                allocation.promotion_name = promo.name
                free -= units
        lines.append(line)

    # Bundles: the bundle price replaces the sum of its items' prices.
    by_product = {line.product.id: line for line in lines}
    for promo in bundles:
        items = bundle_items.get(promo.id, [])
        if not items or any(i.product_id not in by_product for i in items):
            continue
        sets = min(by_product[i.product_id].quantity // i.quantity for i in items)
        if sets == 0:
            continue
        full = sum(by_product[i.product_id].product.selling_price * i.quantity for i in items)
        saving = (full - promo.value) * sets
        if saving <= 0:
            continue
        given = 0
        for index, item in enumerate(items):  # share the saving by each item's value
            line = by_product[item.product_id]
            if index == len(items) - 1:
                share = saving - given  # the last item takes what rounding left
            else:
                share = saving * line.product.selling_price * item.quantity // full
            given += share
            target = next((a for a in line.allocations if a.promotion_id is None), None)
            if target is None:
                continue
            target.discount = min(target.quantity * target.unit_price, target.discount + share)
            target.promotion_id = promo.id
            target.promotion_name = promo.name
    return PricedCart(lines=lines)
