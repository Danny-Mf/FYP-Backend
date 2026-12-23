"""Starting layout and categories for a new shop, so it can restock straight away."""

from sqlalchemy.orm import Session

from app.models import Branch, Category, StorageType, Zone

DEFAULT_ZONES = [
    ("Shop floor", "SF", StorageType.AMBIENT, True),
    ("Store room", "SR", StorageType.AMBIENT, False),
]

# Alert windows from FR-20. None means the shop default (30 days).
DEFAULT_CATEGORIES = [
    ("Dairy", 7, StorageType.CHILLED),
    ("Bread and bakery", 3, StorageType.AMBIENT),
    ("Fresh produce", 5, StorageType.AMBIENT),
    ("Meat and fish", 3, StorageType.FROZEN),
    ("Beverages", 30, StorageType.AMBIENT),
    ("Canned food", 90, StorageType.AMBIENT),
    ("Dry food and grains", 60, StorageType.AMBIENT),
    ("Snacks and sweets", 30, StorageType.AMBIENT),
    ("Cosmetics and personal care", 60, StorageType.AMBIENT),
    ("Medicine", 60, StorageType.AMBIENT),
    ("Household and cleaning", None, StorageType.AMBIENT),
    ("Utensils and electronics", None, StorageType.AMBIENT),
    ("Stationery", None, StorageType.AMBIENT),
]


def add_default_zones(db: Session, branch: Branch) -> None:
    for name, code, storage, sales_floor in DEFAULT_ZONES:
        db.add(
            Zone(
                organisation_id=branch.organisation_id,
                branch_id=branch.id,
                name=name,
                code=code,
                storage_type=storage,
                is_sales_floor=sales_floor,
            )
        )


def add_default_categories(db: Session, organisation_id: int) -> None:
    for name, alert, storage in DEFAULT_CATEGORIES:
        db.add(
            Category(
                organisation_id=organisation_id,
                name=name,
                alert_days=alert,
                storage_type=storage,
            )
        )
