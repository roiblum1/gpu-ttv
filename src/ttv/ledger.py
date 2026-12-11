"""Pure ledger planning: a scan's decisions into interval opens, closes, refreshes (§20.5-20.6)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from ttv.models import Bucket, Decision


@dataclass(frozen=True, order=True)
class BucketKey:
    """
    The identity of an open interval: any change in these fields closes it and opens a new one.

    Attributes:
        category (str): Capacity category.
        reason_code (str): Matching rule.
        stage_owner (str): Owning team, or "".
        holder_ref (str): Holding workload, or "".
        pool (str): Node pool, or "".
        team (str): Consuming team, or "".
        gpu_model (str): GPU model, or "".
        gpus (int): Physical GPUs.
    """

    category: str
    reason_code: str
    stage_owner: str
    holder_ref: str
    pool: str
    team: str
    gpu_model: str
    gpus: int


def key_of(bucket: Bucket) -> BucketKey:
    """
    Return the interval key of a bucket.

    Args:
        bucket (Bucket): The bucket.

    Returns:
        BucketKey: Its key; None fields become "".
    """
    return BucketKey(
        category=str(bucket.category),
        reason_code=str(bucket.reason),
        stage_owner=bucket.stage_owner or "",
        holder_ref=bucket.holder_ref or "",
        pool=bucket.pool or "",
        team=bucket.team or "",
        gpu_model=bucket.gpu_model or "",
        gpus=bucket.gpus,
    )


@dataclass(frozen=True)
class OpenInterval:
    """
    An interval currently open in the ledger.

    Attributes:
        id (int): Row id.
        asset_id (str): Asset.
        key (BucketKey): Its key.
        stage (str | None): Stage, for IDLE intervals.
        stage_entered_at (datetime | None): Start of the stage episode.
        stage_entered_lower_bound (bool): The episode may have begun earlier.
        started_at (datetime): When this interval opened.
        flags (tuple[str, ...]): Current flags.
        evidence (Mapping[str, Any]): Current evidence.
    """

    id: int
    asset_id: str
    key: BucketKey
    stage: str | None
    stage_entered_at: datetime | None
    stage_entered_lower_bound: bool
    started_at: datetime
    flags: tuple[str, ...] = ()
    evidence: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class LastStage:
    """
    The asset's most recent interval that had a stage (open or closed).

    Attributes:
        stage (str): That stage.
        stage_entered_at (datetime): Its episode start.
        lower_bound (bool): Whether that start was a lower bound.
        worked_since (bool): The asset ran a workload or was in repair after that interval
            ended, so its episode is over.
    """

    stage: str
    stage_entered_at: datetime
    lower_bound: bool
    worked_since: bool = False


@dataclass(frozen=True)
class NewInterval:
    """
    An interval to open.

    Attributes:
        asset_id (str): Asset.
        bucket (Bucket): Its classification.
        started_at (datetime): Open time (the scan time).
        stage_entered_at (datetime | None): Start of the stage episode.
        stage_entered_lower_bound (bool): Whether that start is a lower bound.
        policy_version (str): Policy the decision used.
    """

    asset_id: str
    bucket: Bucket
    started_at: datetime
    stage_entered_at: datetime | None
    stage_entered_lower_bound: bool
    policy_version: str


@dataclass(frozen=True)
class Close:
    """
    An interval to close.

    Attributes:
        interval_id (int): Row id.
        ended_at (datetime): Close time.
    """

    interval_id: int
    ended_at: datetime


@dataclass(frozen=True)
class Refresh:
    """
    New flags and evidence for an interval that stays open.

    Attributes:
        interval_id (int): Row id.
        flags (tuple[str, ...]): Flags now.
        evidence (Mapping[str, Any]): Evidence now.
    """

    interval_id: int
    flags: tuple[str, ...]
    evidence: Mapping[str, Any]


@dataclass(frozen=True)
class LedgerPlan:
    """
    Everything one scan changes in the ledger.

    Attributes:
        opens (tuple[NewInterval, ...]): Intervals to open.
        closes (tuple[Close, ...]): Intervals to close.
        refreshes (tuple[Refresh, ...]): Open intervals whose flags or evidence changed.
    """

    opens: tuple[NewInterval, ...] = ()
    closes: tuple[Close, ...] = ()
    refreshes: tuple[Refresh, ...] = ()


def plan(
    *,
    now: datetime,
    decisions: Mapping[str, Decision],
    open_intervals: Sequence[OpenInterval],
    last_stage: Mapping[str, LastStage],
    known_assets: Set[str],
    vanished: Mapping[str, datetime],
) -> LedgerPlan:
    """
    Diff this scan's decisions against the open intervals.

    Assets with a decision are reconciled bucket by bucket. Assets in `vanished` (absent from
    complete listings beyond the tombstone period) have every interval closed at their last
    observation. Every other asset keeps its open intervals untouched, so a partial or failed
    listing never reads as deletion (AGENT.md §4, §20.6).

    Args:
        now (datetime): Scan time.
        decisions (Mapping[str, Decision]): Decisions by asset id; an empty bucket tuple closes all.
        open_intervals (Sequence[OpenInterval]): Currently open intervals.
        last_stage (Mapping[str, LastStage]): Each asset's most recent staged interval.
        known_assets (Set[str]): Assets the ledger has seen before.
        vanished (Mapping[str, datetime]): Assets to retire, with their last observation time.

    Returns:
        LedgerPlan: The changes.
    """
    by_asset: dict[str, list[OpenInterval]] = defaultdict(list)
    for interval in open_intervals:
        by_asset[interval.asset_id].append(interval)

    opens: list[NewInterval] = []
    closes: list[Close] = []
    refreshes: list[Refresh] = []

    for asset_id, ended_at in vanished.items():
        if asset_id not in decisions:
            closes.extend(
                Close(i.id, max(ended_at, i.started_at)) for i in by_asset.get(asset_id, ())
            )

    for asset_id, decision in decisions.items():
        current = by_asset.get(asset_id, [])
        kept: dict[BucketKey, OpenInterval] = {}
        for interval in sorted(current, key=lambda i: i.id):
            if interval.key in kept:
                closes.append(Close(interval.id, now))
            else:
                kept[interval.key] = interval
        wanted = {key_of(b): b for b in decision.buckets}

        for key, interval in kept.items():
            bucket = wanted.get(key)
            if bucket is None:
                closes.append(Close(interval.id, now))
            elif tuple(bucket.flags) != tuple(interval.flags) or dict(bucket.evidence) != dict(
                interval.evidence
            ):
                refreshes.append(Refresh(interval.id, tuple(bucket.flags), dict(bucket.evidence)))

        for key, bucket in wanted.items():
            if key in kept:
                continue
            entered, lower = _stage_start(
                bucket, decision, current, last_stage.get(asset_id), asset_id in known_assets, now
            )
            opens.append(
                NewInterval(asset_id, bucket, now, entered, lower, decision.policy_version)
            )

    return LedgerPlan(tuple(opens), tuple(closes), tuple(refreshes))


def _stage_start(
    bucket: Bucket,
    decision: Decision,
    current: Sequence[OpenInterval],
    last: LastStage | None,
    known: bool,
    now: datetime,
) -> tuple[datetime | None, bool]:
    """
    Decide when the stage episode of a newly opened interval began.

    The episode carries over while the asset stays in the same stage, across reason changes and
    UNKNOWN gaps, but not across a workload or repair (ADR-0002, amendment 2026-12-11). A new
    asset uses the classifier's evidence; otherwise the episode starts at this scan.

    Args:
        bucket (Bucket): The new bucket.
        decision (Decision): Its decision (for the stage clock evidence).
        current (Sequence[OpenInterval]): The asset's intervals open before this scan.
        last (LastStage | None): The asset's most recent staged interval.
        known (bool): Whether the ledger has seen the asset before.
        now (datetime): Scan time.

    Returns:
        tuple[datetime | None, bool]: `(stage_entered_at, lower_bound)`; None if no stage.
    """
    if bucket.stage is None:
        return None, False
    stage = str(bucket.stage)
    carried = _carried(stage, current, last)
    if carried is not None:
        return carried
    if not known:
        clock = decision.stage_clocks.get(stage)
        if clock is not None and clock.since is not None and clock.since <= now:
            return clock.since, clock.lower_bound
        return now, True
    return now, _after_unknown(current)


def _carried(
    stage: str, current: Sequence[OpenInterval], last: LastStage | None
) -> tuple[datetime, bool] | None:
    """
    The episode a new interval in `stage` continues, if any.

    Args:
        stage (str): The new interval's stage.
        current (Sequence[OpenInterval]): The asset's intervals open before this scan.
        last (LastStage | None): The asset's most recent staged interval.

    Returns:
        tuple[datetime, bool] | None: An open same-stage interval's episode, else the last
            staged one's unless the asset worked or was in repair since; None for a new episode.
    """
    for interval in current:
        if interval.stage == stage and interval.stage_entered_at is not None:
            return interval.stage_entered_at, interval.stage_entered_lower_bound
    if last is not None and last.stage == stage and not last.worked_since:
        return last.stage_entered_at, last.lower_bound
    return None


def _after_unknown(current: Sequence[OpenInterval]) -> bool:
    """
    Whether a known asset's new episode start is a lower bound: nothing known just before it.

    Args:
        current (Sequence[OpenInterval]): The asset's intervals open before this scan.

    Returns:
        bool: True after UNKNOWN or with nothing open; False after any known state.
    """
    return not current or any(i.key.category == "UNKNOWN" for i in current)


@dataclass(frozen=True)
class Recorded:
    """
    One stored ledger interval, for replaying episode starts.

    Attributes:
        interval (OpenInterval): Its fields, as stored.
        ended_at (datetime | None): When it closed; None while open.
    """

    interval: OpenInterval
    ended_at: datetime | None


@dataclass(frozen=True)
class EpisodeFix:
    """
    A stored episode start that the current rule dates differently.

    Attributes:
        interval_id (int): Row id.
        asset_id (str): Asset.
        stage (str): Stage.
        started_at (datetime): When the interval opened.
        stored (tuple[datetime, bool]): Stored `(stage_entered_at, lower_bound)`.
        replayed (tuple[datetime, bool]): What the current rule gives.
    """

    interval_id: int
    asset_id: str
    stage: str
    started_at: datetime
    stored: tuple[datetime, bool]
    replayed: tuple[datetime, bool]


_WORK = frozenset({"PRODUCTIVE", "NOT_CHARGED"})


def replay_episodes(history: Sequence[Recorded]) -> list[EpisodeFix]:
    """
    Date every staged interval's episode again with `_stage_start`'s rule, oldest first.

    Args:
        history (Sequence[Recorded]): Every interval of the assets to check, in any order.

    Returns:
        list[EpisodeFix]: Intervals whose stored start differs, by asset and opening time.
    """
    by_asset: dict[str, list[Recorded]] = defaultdict(list)
    for row in history:
        by_asset[row.interval.asset_id].append(row)
    return [fix for asset_id in sorted(by_asset) for fix in _replay_asset(by_asset[asset_id])]


def _replay_asset(rows: Sequence[Recorded]) -> list[EpisodeFix]:
    """
    Replay one asset's scans from its stored intervals, using the starts already replayed.

    The asset's first intervals keep their stored start: the classifier's clock dated them.

    Args:
        rows (Sequence[Recorded]): All of the asset's intervals.

    Returns:
        list[EpisodeFix]: Its intervals whose stored start differs, by opening time.
    """
    ordered = sorted(rows, key=lambda r: (r.interval.started_at, r.interval.id))
    dated: dict[int, OpenInterval] = {}
    fixes: list[EpisodeFix] = []
    for row in ordered:
        x = row.interval
        earlier = [(dated.get(r.interval.id, r.interval), r.ended_at) for r in ordered
                   if r.interval.started_at < x.started_at]  # fmt: skip
        if x.stage is None or x.stage_entered_at is None or not earlier:
            continue
        current = [i for i, ended in earlier if ended is None or ended >= x.started_at]
        entered, lower = _carried(x.stage, current, _last_stage(earlier)) or (
            x.started_at,
            _after_unknown(current),
        )
        dated[x.id] = replace(x, stage_entered_at=entered, stage_entered_lower_bound=lower)
        if (entered, lower) != (x.stage_entered_at, x.stage_entered_lower_bound):
            fixes.append(
                EpisodeFix(
                    x.id,
                    x.asset_id,
                    x.stage,
                    x.started_at,
                    (x.stage_entered_at, x.stage_entered_lower_bound),
                    (entered, lower),
                )
            )
    return fixes


def _last_stage(earlier: Sequence[tuple[OpenInterval, datetime | None]]) -> LastStage | None:
    """
    What `store.load_state` would have read as the last staged interval, from earlier intervals.

    Args:
        earlier (Sequence[tuple[OpenInterval, datetime | None]]): Intervals opened before the
            scan, oldest first, with their close times.

    Returns:
        LastStage | None: The most recent one with a stage, if any.
    """
    staged = [(i, ended) for i, ended in earlier if i.stage and i.stage_entered_at]
    if not staged:
        return None
    last, ended = staged[-1]
    assert last.stage and last.stage_entered_at  # filtered above
    worked = ended is not None and any(
        i.key.category in _WORK and i.started_at >= ended for i, _ in earlier
    )
    return LastStage(last.stage, last.stage_entered_at, last.stage_entered_lower_bound, worked)
