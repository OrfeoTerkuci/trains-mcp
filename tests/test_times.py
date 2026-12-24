from datetime import UTC, datetime

import pytest
from pydantic import TypeAdapter, ValidationError

from trains_mcp.errors import InvalidInputError
from trains_mcp.times import When, from_unix, to_brussels

WHEN = TypeAdapter(When)


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("2026-12-28T09:00", "2026-12-28T09:00:00+01:00"),
        ("2026-07-01T09:00", "2026-07-01T09:00:00+02:00"),
        ("2026-12-28T08:00:00Z", "2026-12-28T09:00:00+01:00"),
        ("2026-07-01T09:00:00+01:00", "2026-07-01T10:00:00+02:00"),
        # The hour that happens twice: the first one, unless an offset says otherwise.
        ("2026-10-25T02:30", "2026-10-25T02:30:00+02:00"),
        ("2026-10-25T02:30:00+01:00", "2026-10-25T02:30:00+01:00"),
    ],
)
def test_reads_belgian_time(given: str, expected: str) -> None:
    assert to_brussels(WHEN.validate_python(given)).isoformat() == expected


def test_rejects_the_hour_the_clock_skips() -> None:
    with pytest.raises(InvalidInputError, match="2027-03-28 02:30 doesn't exist"):
        to_brussels(datetime.fromisoformat("2027-03-28T02:30"))


@pytest.mark.parametrize("given", ["2026-12-28", "tomorrow", 1798437360, "1798437360"])
def test_needs_a_date_and_a_time(given: object) -> None:
    with pytest.raises(ValidationError, match="give a date and a time"):
        WHEN.validate_python(given)


def test_from_unix_on_both_sides_of_the_clock_change() -> None:
    before = int(datetime(2026, 10, 25, 0, 30, tzinfo=UTC).timestamp())
    assert from_unix(before).isoformat() == "2026-10-25T02:30:00+02:00"
    assert from_unix(before + 3600).isoformat() == "2026-10-25T02:30:00+01:00"
