"""The shop's clock. All dates follow Central Africa Time, as the SRS requires."""

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

KIGALI = ZoneInfo("Africa/Kigali")


def now() -> datetime:
    return datetime.now(UTC)


def today() -> date:
    return datetime.now(KIGALI).date()


def local(moment: datetime) -> datetime:
    return moment.astimezone(KIGALI)


def local_date(column):
    """The shop's calendar date of a timestamp column, for SQL.

    The zone is written into the query, so the same expression can be used in
    SELECT and GROUP BY.
    """
    from sqlalchemy import func, literal_column

    return func.date(func.timezone(literal_column("'Africa/Kigali'"), column))
