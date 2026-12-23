"""Input rules shared by several requests."""

import re
from typing import Annotated

from pydantic import AfterValidator, Field, StringConstraints


def text_field(max_length: int):
    """Text that is trimmed, not empty and free of control characters."""
    return StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=max_length,
        pattern=r"^[^\x00-\x1f\x7f]+$",
    )


def normalise_phone(value: str) -> str:
    """Store Rwandan numbers one way: 0788 123 456 and +250788123456 match."""
    digits = re.sub(r"\D", "", value)
    if len(digits) == 10 and digits.startswith("0"):
        digits = "250" + digits[1:]
    if not 9 <= len(digits) <= 15:
        raise ValueError("Enter a valid phone number.")
    return digits


def check_username(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9._-]{2,49}", value):
        raise ValueError(
            "Use 3 to 50 letters, digits, dots, dashes or underscores,"
            " starting with a letter."
        )
    return value


Text = Annotated[str, text_field(200)]
NewPassword = Annotated[str, Field(min_length=8, max_length=128)]
RowId = Annotated[int, Field(ge=1, le=2**63 - 1)]  # the range of a database id
Phone = Annotated[str, Field(max_length=30), AfterValidator(normalise_phone)]
Username = Annotated[str, Field(max_length=50), AfterValidator(check_username)]
Money = Annotated[int, Field(ge=1, le=1_000_000_000)]  # whole RWF
Quantity = Annotated[int, Field(ge=1, le=10_000_000)]  # whole units
