"""Replaying stored intervals to re-date stage episodes (`ttv-repair-episodes`, ADR-0002)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from ttv.ledger import BucketKey, EpisodeFix, OpenInterval, Recorded, replay_episodes

A, B = "dell:srv0001", "dell:srv0002"
DEC6 = datetime(2026, 12, 6, 14, 57, tzinfo=UTC)
H = timedelta(hours=1)
REASONS = {"IDLE": "NO_WORKLOAD", "PRODUCTIVE": "SERVING_IN_USE", "UNKNOWN": "SOURCE_STALE"}


def rec(
    i: int,
    category: str,
    start: datetime,
    end: datetime | None,
    entered: datetime | None = None,
    lower: bool = False,
    *,
    asset: str = A,
    gpus: int = 8,
) -> Recorded:
    """
    One stored interval; IDLE ones are in the EMPTY stage.

    Args:
        i (int): Row id.
        category (str): Category.
        start (datetime): Opened.
        end (datetime | None): Closed; None while open.
        entered (datetime | None): Stored episode start (IDLE only).
        lower (bool): Stored lower-bound flag.
        asset (str): Asset id.
        gpus (int): GPUs (a different count is a different bucket).

    Returns:
        Recorded: The row.
    """
    key = BucketKey(category, REASONS[category], "", "", "", "", "H200", gpus)
    stage = "EMPTY" if category == "IDLE" else None
    return Recorded(OpenInterval(i, asset, key, stage, entered, lower, start), end)


def test_the_incident_restarts_the_clock_after_the_model_ran() -> None:
    """The incident: empty, a model from Dec 6 15:22 to Dec 9 10:44, empty again."""
    back = datetime(2026, 12, 9, 10, 44, tzinfo=UTC)
    history = [
        rec(1, "IDLE", DEC6, DEC6 + 25 * timedelta(minutes=1), DEC6, True),
        rec(2, "PRODUCTIVE", DEC6 + 25 * timedelta(minutes=1), back),
        rec(3, "IDLE", back, back + H, DEC6, True),
        rec(4, "IDLE", back + H, None, DEC6, True, gpus=4),  # the bucket changed; same episode
    ]
    assert replay_episodes(history) == [
        EpisodeFix(3, A, "EMPTY", back, (DEC6, True), (back, False)),
        EpisodeFix(4, A, "EMPTY", back + H, (DEC6, True), (back, False)),
    ]


def test_an_unknown_gap_keeps_the_episode_and_the_first_start_is_kept() -> None:
    history = [
        rec(1, "IDLE", DEC6, DEC6 + H, DEC6 - 48 * H, True),
        rec(2, "UNKNOWN", DEC6 + H, DEC6 + 3 * H),
        rec(3, "IDLE", DEC6 + 3 * H, None, DEC6 - 48 * H, True),
    ]
    assert replay_episodes(history) == []


def test_work_then_unknown_then_empty_starts_at_the_scan_as_a_lower_bound() -> None:
    t = [DEC6 + n * H for n in range(4)]
    history = [
        rec(1, "IDLE", t[0], t[1], t[0], True),
        rec(2, "PRODUCTIVE", t[1], t[2]),
        rec(3, "UNKNOWN", t[2], t[3]),
        rec(4, "IDLE", t[3], None, t[0], True),
    ]
    assert replay_episodes(history) == [EpisodeFix(4, A, "EMPTY", t[3], (t[0], True), (t[3], True))]


def test_straight_after_a_workload_the_start_loses_its_lower_bound() -> None:
    history = [
        rec(1, "PRODUCTIVE", DEC6, DEC6 + H, asset=B),
        rec(2, "IDLE", DEC6 + H, None, DEC6 + H, True, asset=B),
        rec(3, "IDLE", DEC6, None, DEC6, True),  # another asset's first interval: kept
    ]
    assert replay_episodes(history) == [
        EpisodeFix(2, B, "EMPTY", DEC6 + H, (DEC6 + H, True), (DEC6 + H, False))
    ]
