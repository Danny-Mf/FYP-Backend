from enum import StrEnum

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CommonColumns, choice


class StorageType(StrEnum):
    AMBIENT = "ambient"
    CHILLED = "chilled"
    FROZEN = "frozen"


class Zone(CommonColumns, Base):
    """An area of a branch: shop floor, store room, cold room or freezer."""

    __tablename__ = "zones"
    __table_args__ = (
        Index("uq_zones_branch_code", "branch_id", text("upper(code)"), unique=True),
        CheckConstraint("code ~ '^[A-Za-z0-9]{1,6}$'", name="code_format"),
    )

    organisation_id: Mapped[int] = mapped_column(
        ForeignKey("organisations.id"), index=True
    )
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"))
    name: Mapped[str] = mapped_column(String(60))
    code: Mapped[str] = mapped_column(String(6))  # e.g. SF for shop floor
    storage_type: Mapped[StorageType] = mapped_column(choice(StorageType, "storage"))
    # Shop floor zones are where customers buy. Others hold reserve stock.
    is_sales_floor: Mapped[bool] = mapped_column(server_default=text("false"))
    is_active: Mapped[bool] = mapped_column(server_default=text("true"))


class ShelfRow(CommonColumns, Base):
    """A shelf unit or aisle in a zone, such as R03."""

    __tablename__ = "shelf_rows"
    __table_args__ = (
        Index("uq_shelf_rows_zone_number", "zone_id", "number", unique=True),
        CheckConstraint("number BETWEEN 1 AND 999", name="number_range"),
    )

    organisation_id: Mapped[int] = mapped_column(
        ForeignKey("organisations.id"), index=True
    )
    zone_id: Mapped[int] = mapped_column(ForeignKey("zones.id"))
    number: Mapped[int]
    description: Mapped[str | None] = mapped_column(String(100))
    is_active: Mapped[bool] = mapped_column(server_default=text("true"))


class Cell(CommonColumns, Base):
    """A slot in a row. Its code, such as SF-R03-C12, is unique in the branch."""

    __tablename__ = "cells"
    __table_args__ = (
        Index("uq_cells_branch_code", "branch_id", "code", unique=True),
        Index("uq_cells_row_number", "row_id", "number", unique=True),
        CheckConstraint("number BETWEEN 1 AND 999", name="number_range"),
        CheckConstraint("capacity IS NULL OR capacity > 0", name="capacity_positive"),
    )

    organisation_id: Mapped[int] = mapped_column(
        ForeignKey("organisations.id"), index=True
    )
    branch_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("branches.id"))
    row_id: Mapped[int] = mapped_column(ForeignKey("shelf_rows.id"))
    number: Mapped[int]
    code: Mapped[str] = mapped_column(String(30))
    capacity: Mapped[int | None]
    # Eye level or near the entrance: where at-risk stock sells best.
    is_prime: Mapped[bool] = mapped_column(server_default=text("false"))
    is_active: Mapped[bool] = mapped_column(server_default=text("true"))
