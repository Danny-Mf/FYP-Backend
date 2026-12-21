"""Input rules shared by several requests."""

from typing import Annotated

from pydantic import Field, StringConstraints


def text_field(max_length: int):
    """Text that is trimmed, not empty and free of control characters."""
    return StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=max_length,
        pattern=r"^[^\x00-\x1f\x7f]+$",
    )


NewPassword = Annotated[str, Field(min_length=8, max_length=128)]
RowId = Annotated[int, Field(ge=1, le=2**63 - 1)]  # the range of a database id
