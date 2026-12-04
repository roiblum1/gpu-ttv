"""Work time: the last work day the Apply page's GPU power covers (ADR-0013)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from ttv.config import Policy, Weekday, WorkHours

SUN_TO_THU = frozenset({Weekday.SUN, Weekday.MON, Weekday.TUE, Weekday.WED, Weekday.THU})


def utc(month: int, day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=UTC)


def day(month: int, d: int, opens: int, closes: int) -> tuple[datetime, datetime]:
    return utc(month, d, opens), utc(month, d, closes)


def test_the_default_is_08_to_20_israel_time_every_day(policy: Policy) -> None:
    assert policy.work_hours == WorkHours(timezone="Asia/Jerusalem", start=8, end=20)
    assert policy.work_hours.iso_days == [1, 2, 3, 4, 5, 6, 7]
    assert [d.iso for d in (Weekday.MON, Weekday.SUN)] == [1, 7]  # Postgres isodow


W, SUN_THU, ALL_DAY = WorkHours(), WorkHours(days=SUN_TO_THU), WorkHours(start=0, end=24)
CASES = {
    # Friday 10:00 in winter (UTC+2): 2 h today, the other 10 h from Thursday's day.
    "morning": (W, utc(12, 4, 8), [day(12, 4, 6, 8), day(12, 3, 8, 18)]),
    "evening": (W, utc(12, 4, 19), [day(12, 4, 6, 18)]),  # 21:00: today, whole
    "before-work": (W, utc(12, 4, 5, 30), [day(12, 3, 6, 18)]),  # 07:30: yesterday
    "summer": (W, utc(7, 1, 7), [day(7, 1, 5, 7), day(6, 30, 7, 17)]),  # UTC+3
    # Each day keeps its own offset across the clock changes (27 March and 25 October 2026).
    "march-change": (W, utc(3, 27, 6), [day(3, 27, 5, 6), day(3, 26, 7, 18)]),
    "october-change": (W, utc(10, 25, 7), [day(10, 25, 6, 7), day(10, 24, 6, 17)]),
    # Sunday to Thursday: Sunday 10:00 reaches back to Thursday over the weekend.
    "weekend": (SUN_THU, utc(12, 6, 8), [day(12, 6, 6, 8), day(12, 3, 8, 18)]),
    # All day: the last 24 hours.
    "all-day": (
        ALL_DAY,
        utc(12, 4, 10, 30),
        [(utc(12, 3, 22), utc(12, 4, 10, 30)), (utc(12, 3, 10, 30), utc(12, 3, 22))],
    ),
}


@pytest.mark.parametrize(("hours", "now", "expected"), CASES.values(), ids=CASES)
def test_the_last_work_day(
    hours: WorkHours, now: datetime, expected: list[tuple[datetime, datetime]]
) -> None:
    got = hours.last_day(now)
    assert list(got) == expected
    assert sum((b - a).total_seconds() for a, b in got) == (hours.end - hours.start) * 3600


def test_days_come_from_the_policy_by_name() -> None:
    hours = WorkHours.model_validate({"days": ["sun", "mon", "tue", "wed", "thu"], "start": 9})
    assert (hours.iso_days, hours.start, hours.end) == ([1, 2, 3, 4, 7], 9, 20)


@pytest.mark.parametrize(
    "bad",
    [
        {"timezone": "Israel/Nowhere"},
        {"start": 20, "end": 8},
        {"start": 8, "end": 8},
        {"end": 25},
        {"days": []},
        {"days": ["fri", "someday"]},
    ],
    ids=["unknown-zone", "ends-before-start", "empty", "past-midnight", "no-days", "bad-day"],
)
def test_bad_work_hours_are_refused(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        WorkHours.model_validate(bad)
