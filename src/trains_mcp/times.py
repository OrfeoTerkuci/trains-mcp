"""Times are Belgian local time: read as such when they come in, with an offset going out."""

from datetime import UTC, date, datetime
from typing import Annotated

from pydantic import BeforeValidator

from trains_mcp.config import BRUSSELS
from trains_mcp.errors import InvalidInputError


def _date_and_time(value: object) -> object:
    # Pydantic would read a bare date as midnight and a number as a Unix timestamp.
    if isinstance(value, datetime) or (isinstance(value, str) and ":" in value):
        return value
    raise ValueError("give a date and a time, e.g. 2026-12-28T09:00")


type Day = date

type When = Annotated[datetime, BeforeValidator(_date_and_time)]


def to_brussels(value: datetime) -> datetime:
    """Convert to Belgian time. A time without an offset already is Belgian time."""
    if value.tzinfo is not None:
        return value.astimezone(BRUSSELS)
    local = value.replace(tzinfo=BRUSSELS)
    if local.astimezone(UTC).astimezone(BRUSSELS).replace(tzinfo=None) != value:
        raise InvalidInputError(
            f"{value:%Y-%m-%d %H:%M} doesn't exist in Belgium: the clock skips that hour when "
            "daylight saving time starts."
        )
    return local


def today() -> date:
    return datetime.now(BRUSSELS).date()


def from_unix(seconds: int) -> datetime:
    return datetime.fromtimestamp(seconds, BRUSSELS)
