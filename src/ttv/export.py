"""Network handoff over metrics (ADR-0012): a scan's results as `ttv_export_*` series, and back."""

from __future__ import annotations

import json
import math
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from prometheus_client.core import GaugeMetricFamily, Metric
from prometheus_client.registry import Collector

from ttv.models import Bucket, Category, Decision, Reason, Stage, StageClock
from ttv.networks import PowerRow
from ttv.store import AssetRow, Milestone, ServingHour, WorkloadRow

FORMAT = "3"
READS = frozenset({"2", FORMAT})  # format 2 lacks tokens and hours: a 0.14 network1 upgrades first
PREFIX = "ttv_export_"
FAMILIES: dict[str, tuple[str, ...]] = {
    "info": ("format", "version"),
    "scan": ("field",),
    "asset": (
        "asset_id",
        "vendor",
        "serial",
        "system_uuid",
        "server_name",
        "model",
        "site",
        "gpu_model",
        "gpu_count",
        "source",
        "serverscan_id",
        "policy_version",
    ),
    "carried": ("asset_id",),
    "bucket": (
        "asset_id",
        "bucket",
        "category",
        "reason",
        "stage",
        "stage_owner",
        "holder_ref",
        "pool",
        "team",
        "gpu_model",
        "ttv_cluster",
        "node_uid",
        "flags",
        "ev_cluster",
        "ev_cluster_name",
    ),
    "stage_clock": ("asset_id", "stage", "lower_bound", "clock_source"),
    "milestone": ("asset_id", "milestone", "lower_bound"),
    "workload": (
        "ttv_cluster",
        "holder_ref",
        "reason",
        "category",
        "kind",
        "runai",
        "stage",
        "stage_owner",
        "gpu_models",
        "field",
    ),
    "power": ("ttv_cluster", "gpu_model", "field"),
    "serving_hour": ("ttv_cluster", "holder_ref", "slot", "field"),
}
_HELP = {
    "info": "gpu-ttv export format and release (ADR-0012).",
    "scan": "The exported scan: observed_at, listing_complete, dry_run and series counts.",
    "asset": "A classified server; the value is its classified GPUs (0: none).",
    "carried": "A listed server not classified this scan; its intervals stay as they are.",
    "bucket": "GPUs of a server that share one classification.",
    "stage_clock": "When a server's stage began, Unix seconds.",
    "milestone": "A server's first-time lifecycle fact, Unix seconds.",
    "workload": "One field of a GPU-holding workload (workloads_now).",
    "power": "One field of a cluster's GPU power per card model (gpu_power_samples).",
    "serving_hour": "One field of a served model's requests in one clock hour (serving_hourly).",
}
WORKLOAD_FIELDS = (
    "gpus",
    "requests_window",
    "window_hours",
    "window_complete",
    "requests_recent",
    "recent_hours",
    "recent_complete",
    "requests_per_gpu_hour",
    "gpu_busy_peak",
    "busy_window_hours",
    "gpu_power_peak",
    "gpu_power_avg",
    "gpu_power_work_avg",
    "since",
    "tokens_window",
    "tokens_recent",
    "tokens_complete",
)
_BOOL_FIELDS = frozenset({"window_complete", "recent_complete", "tokens_complete"})
POWER_FIELDS = ("gpus", "watts", "rated_gpus", "rated_draw", "rated_watts")
HOUR_FIELDS = ("hour", "requests", "tokens", "gpus", "complete")  # tokens only when known
EXPORT_HOURS = 6  # full hours sent each scan; a slot label keeps the series from churning
_COUNTS = ("assets", "carried", "buckets", "workloads", "power", "serving_hours")


class HandoffError(ValueError):
    """The exported series cannot be read as one install's results."""


@dataclass(frozen=True)
class Handoff:
    """
    One install's scan results as another network sees them (ADR-0012).

    Attributes:
        observed_at (datetime): The sender's scan time.
        listing_complete (bool): The sender's server-scan listing was complete, nothing pending.
        dry_run (bool): The sender writes no ledger of its own.
        assets (Mapping[str, AssetRow]): Every classified server, by asset id.
        decisions (Mapping[str, Decision]): Their decisions (same keys as `assets`).
        carried (frozenset[str]): Servers listed but not classified this scan.
        milestones (tuple[Milestone, ...]): First-time facts (never `first_seen`).
        workloads (tuple[WorkloadRow, ...]): GPU-holding workloads.
        power (tuple[PowerRow, ...]): GPU power per cluster and card model.
        serving_hours (tuple[ServingHour, ...]): Served models' last `EXPORT_HOURS` full hours.
        complete (bool): Decoding only: every declared series arrived and every server agreed.
        inconsistent (frozenset[str]): Decoding only: servers carried because their series
            disagreed (for example mid-way through a change).
    """

    observed_at: datetime
    listing_complete: bool
    dry_run: bool
    assets: Mapping[str, AssetRow]
    decisions: Mapping[str, Decision]
    carried: frozenset[str] = frozenset()
    milestones: tuple[Milestone, ...] = ()
    workloads: tuple[WorkloadRow, ...] = ()
    power: tuple[PowerRow, ...] = ()
    serving_hours: tuple[ServingHour, ...] = ()
    complete: bool = True
    inconsistent: frozenset[str] = field(default_factory=frozenset)

    def clusters(self) -> set[str]:
        """
        Every cluster name the results mention.

        Returns:
            set[str]: Bucket, evidence, workload, power and hourly-history clusters.
        """
        names = {w.cluster for w in self.workloads} | {p.cluster for p in self.power}
        names |= {h.cluster for h in self.serving_hours}
        for d in self.decisions.values():
            for b in d.buckets:
                names |= {
                    n
                    for n in (b.cluster, b.evidence.get("cluster"), b.evidence.get("cluster_name"))
                    if isinstance(n, str) and n
                }
        return names


def _stamp(at: datetime) -> float:
    """
    Unix seconds of a time.

    Args:
        at (datetime): Timezone-aware time.

    Returns:
        float: Seconds.
    """
    return at.timestamp()


def _text(value: Any) -> str:
    """
    A label value: empty for None.

    Args:
        value (Any): The value.

    Returns:
        str: The text.
    """
    return "" if value is None else str(value)


def encode(h: Handoff, version: str) -> list[Metric]:
    """
    Turn one scan's results into the `ttv_export_*` metric families.

    Args:
        h (Handoff): The results.
        version (str): This release, for `ttv_export_info`.

    Returns:
        list[Metric]: One gauge family per entry of `FAMILIES`.
    """
    fams = {
        name: GaugeMetricFamily(PREFIX + name, _HELP[name], labels=list(labels))
        for name, labels in FAMILIES.items()
    }
    fams["info"].add_metric([FORMAT, version], 1)
    buckets = 0
    for asset_id in sorted(h.decisions):
        a, d = h.assets[asset_id], h.decisions[asset_id]
        fams["asset"].add_metric(
            [
                asset_id,
                a.vendor,
                a.serial,
                _text(a.system_uuid),
                a.name,
                _text(a.model),
                _text(a.site),
                _text(a.gpu_model),
                _text(a.gpu_count),
                a.source,
                _text(a.aliases.get("serverscan_id")),
                d.policy_version,
            ],
            sum(b.gpus for b in d.buckets),
        )
        for i, b in enumerate(d.buckets):
            buckets += 1
            fams["bucket"].add_metric(
                [
                    asset_id,
                    str(i),
                    str(b.category),
                    str(b.reason),
                    _text(b.stage),
                    _text(b.stage_owner),
                    _text(b.holder_ref),
                    _text(b.pool),
                    _text(b.team),
                    _text(b.gpu_model),
                    _text(b.cluster),
                    _text(b.node_uid),
                    ",".join(b.flags),
                    _evidence_text(b.evidence.get("cluster")),
                    _evidence_text(b.evidence.get("cluster_name")),
                ],
                b.gpus,
            )
        for stage, clock in sorted(d.stage_clocks.items()):
            if clock.since is not None:
                fams["stage_clock"].add_metric(
                    [asset_id, stage, _flag(clock.lower_bound), clock.source], _stamp(clock.since)
                )
    for asset_id in sorted(h.carried - set(h.decisions)):
        fams["carried"].add_metric([asset_id], 1)
    for m in h.milestones:
        fams["milestone"].add_metric(
            [m.asset_id, m.milestone, _flag(m.lower_bound)], _stamp(m.observed_at)
        )
    for w in h.workloads:
        labels = [
            w.cluster,
            w.holder_ref,
            w.reason,
            w.category,
            w.kind,
            _flag(w.runai),
            _text(w.stage),
            _text(w.stage_owner),
            json.dumps(list(w.gpu_models)),
        ]
        for name in WORKLOAD_FIELDS:
            value = getattr(w, name)
            if value is not None:
                number = _stamp(value) if isinstance(value, datetime) else float(value)
                fams["workload"].add_metric([*labels, name], number)
    for p in h.power:
        for name in POWER_FIELDS:
            fams["power"].add_metric([p.cluster, p.gpu_model, name], float(getattr(p, name)))
    for hour in h.serving_hours:
        labels = [hour.cluster, hour.holder_ref, _slot(hour.hour)]
        for name, value in (
            ("hour", _stamp(hour.hour)),
            ("requests", hour.requests),
            ("tokens", hour.tokens),
            ("gpus", hour.gpus),
            ("complete", float(hour.complete)),
        ):
            if value is not None:
                fams["serving_hour"].add_metric([*labels, name], float(value))
    scan = {
        "observed_at": _stamp(h.observed_at),
        "listing_complete": float(h.listing_complete),
        "dry_run": float(h.dry_run),
        "assets": len(h.decisions),
        "carried": len(h.carried - set(h.decisions)),
        "buckets": buckets,
        "workloads": len(h.workloads),
        "power": len(h.power),
        "serving_hours": len(h.serving_hours),
    }
    for name, value in scan.items():
        fams["scan"].add_metric([name], value)
    return list(fams.values())


def _slot(hour: datetime) -> str:
    """
    The `slot` label of an hour: the same series carries every `EXPORT_HOURS`-th hour.

    Args:
        hour (datetime): Start of the hour.

    Returns:
        str: `0` to `EXPORT_HOURS - 1`.
    """
    return str(int(_stamp(hour)) // 3600 % EXPORT_HOURS)


def _flag(value: bool) -> str:
    """
    A boolean label value.

    Args:
        value (bool): The flag.

    Returns:
        str: `true` or `false`.
    """
    return "true" if value else "false"


def _evidence_text(value: Any) -> str:
    """
    An evidence value as a label, only when it is text.

    Args:
        value (Any): The evidence value.

    Returns:
        str: The text, or empty.
    """
    return value if isinstance(value, str) else ""


class ExportCollector(Collector):
    """`/metrics` collector of the last published scan; a scrape never sees half of a scan."""

    def __init__(self, version: str) -> None:
        """
        Start with nothing published.

        Args:
            version (str): This release, for `ttv_export_info`.
        """
        self.version = version
        self._families: tuple[Metric, ...] = ()

    def publish(self, handoff: Handoff) -> None:
        """
        Replace what scrapes return with this scan's results, in one step.

        Args:
            handoff (Handoff): The scan's results.
        """
        self._families = tuple(encode(handoff, self.version))

    def describe(self) -> list[Metric]:
        """
        Nothing to describe up front (the families change every scan).

        Returns:
            list[Metric]: Empty.
        """
        return []

    def collect(self) -> Iterator[Metric]:
        """
        The families of the last published scan.

        Yields:
            Metric: Each family.
        """
        yield from self._families


def promql(family: str, selector: str) -> str:
    """
    The import query of one family: its labels only, so forwarding labels and replicas collapse.

    Args:
        family (str): Key of `FAMILIES`.
        selector (str): Label matchers without braces, e.g. `network="network2"`.

    Returns:
        str: The PromQL.
    """
    return f"max by ({', '.join(FAMILIES[family])}) ({PREFIX}{family}{{{selector}}})"


class Series(Protocol):
    """One series of an import query (`ttv.sources.thanos.Sample` has this shape)."""

    @property
    def labels(self) -> Mapping[str, str]:
        """Its labels."""
        ...

    @property
    def value(self) -> float:
        """Its value."""
        ...


def _get(s: Series, name: str) -> str | None:
    """
    A label value; empty is None.

    Args:
        s (Series): The series.
        name (str): Label name.

    Returns:
        str | None: The value.
    """
    return s.labels.get(name) or None


def _time(value: float) -> datetime:
    """
    A time from Unix seconds.

    Args:
        value (float): Seconds.

    Returns:
        datetime: The UTC time.
    """
    return datetime.fromtimestamp(value, UTC)


def decode(series: Mapping[str, Sequence[Series]], *, network: str) -> Handoff:
    """
    Read one network's exported results back, checking each server's series agree.

    Args:
        series (Mapping[str, Sequence[Series]]): Query results by `FAMILIES` key.
        network (str): The sending network, for evidence and aliases.

    Returns:
        Handoff: The results; servers whose series disagree are carried, not classified.

    Raises:
        HandoffError: No results, a format this release cannot read, or no scan time.
    """
    formats = sorted({_get(s, "format") or "" for s in series.get("info", ())})
    if not formats:
        raise HandoffError(
            f"no {PREFIX}info series for {network}: is TTV_EXPORT on there, "
            "and are its metrics scraped and forwarded?"
        )
    if not READS & set(formats):
        raise HandoffError(
            f"{network} exports format {formats}, this release reads {sorted(READS)}"
        )
    scan = {_get(s, "field"): s.value for s in series.get("scan", ())}
    if "observed_at" not in scan:
        raise HandoffError(f"{network} sent no observed_at")

    rows: dict[str, list[Series]] = defaultdict(list)
    for s in series.get("asset", ()):
        if _get(s, "asset_id"):
            rows[s.labels["asset_id"]].append(s)
    carried = {s.labels["asset_id"] for s in series.get("carried", ()) if _get(s, "asset_id")}
    bad: set[str] = {a for a, found in rows.items() if len(found) > 1} | (carried & set(rows))
    buckets = _group(series.get("bucket", ()))
    clocks = _group(series.get("stage_clock", ()))

    assets: dict[str, AssetRow] = {}
    decisions: dict[str, Decision] = {}
    for asset_id, (row, *_rest) in sorted(rows.items()):
        if asset_id in bad:
            continue
        try:
            built = _decision(
                asset_id, row, buckets.get(asset_id, []), clocks.get(asset_id, []), network
            )
        except (ValueError, KeyError):
            built = None
        if built is None:
            bad.add(asset_id)
            continue
        assets[asset_id] = _asset(row, network)
        decisions[asset_id] = built

    milestones = tuple(
        Milestone(
            s.labels["asset_id"],
            s.labels["milestone"],
            _time(s.value),
            _get(s, "lower_bound") == "true",
            {"source": f"import:{network}"},
        )
        for s in series.get("milestone", ())
        if _get(s, "asset_id") and _get(s, "milestone")
    )
    declared = {name: int(scan.get(name, -1)) for name in _COUNTS}
    arrived = {
        "assets": len(rows),
        "carried": len(carried),
        "buckets": len(series.get("bucket", ())),
    }
    complete = not bad and all(declared[k] == arrived[k] for k in arrived)
    observed_at = _time(scan["observed_at"])
    return Handoff(
        observed_at=observed_at,
        listing_complete=scan.get("listing_complete") == 1,
        dry_run=scan.get("dry_run") == 1,
        assets=assets,
        decisions=decisions,
        carried=frozenset(carried | bad),
        milestones=tuple(m for m in milestones if m.asset_id in decisions),
        workloads=_workloads(series.get("workload", ())),
        power=_power(series.get("power", ()), observed_at),
        serving_hours=_serving_hours(series.get("serving_hour", ())),
        complete=complete,
        inconsistent=frozenset(bad),
    )


def _group(items: Sequence[Series]) -> dict[str, list[Series]]:
    """
    Series by their `asset_id` label.

    Args:
        items (Sequence[Series]): The series.

    Returns:
        dict[str, list[Series]]: Asset id → its series.
    """
    out: dict[str, list[Series]] = defaultdict(list)
    for s in items:
        if _get(s, "asset_id"):
            out[s.labels["asset_id"]].append(s)
    return out


def _asset(s: Series, network: str) -> AssetRow:
    """
    A server's descriptive row from its `asset` series.

    Args:
        s (Series): The series.
        network (str): The sending network.

    Returns:
        AssetRow: The row.
    """
    count = _get(s, "gpu_count")
    return AssetRow(
        asset_id=s.labels["asset_id"],
        vendor=_get(s, "vendor") or "",
        serial=_get(s, "serial") or "",
        system_uuid=_get(s, "system_uuid"),
        name=_get(s, "server_name") or "",
        model=_get(s, "model"),
        site=_get(s, "site"),
        gpu_model=_get(s, "gpu_model"),
        gpu_count=int(count) if count and count.isdigit() else None,
        source=_get(s, "source") or "",
        aliases={
            "serverscan_id": _get(s, "serverscan_id"),
            "serverscan_name": _get(s, "server_name"),
            "network": network,
        },
    )


def _decision(
    asset_id: str,
    row: Series,
    buckets: Sequence[Series],
    clocks: Sequence[Series],
    network: str,
) -> Decision | None:
    """
    A server's decision, marked as imported, or None when its buckets miss its GPU count.

    Args:
        asset_id (str): The server.
        row (Series): Its `asset` series (value: classified GPUs).
        buckets (Sequence[Series]): Its `bucket` series.
        clocks (Sequence[Series]): Its `stage_clock` series.
        network (str): The sending network.

    Returns:
        Decision | None: The decision.

    Raises:
        ValueError: A label holds a value this release does not know.
        KeyError: A required label is missing.
    """
    expected = row.value
    if expected < 0 or expected != int(expected):
        return None
    indexed: dict[int, Bucket] = {}
    for s in buckets:
        gpus, index = s.value, int(s.labels["bucket"])
        if gpus < 1 or gpus != int(gpus) or index in indexed:
            return None
        stage = _get(s, "stage")
        flags = _get(s, "flags")
        indexed[index] = Bucket(
            category=Category(s.labels["category"]),
            reason=Reason(s.labels["reason"]),
            gpus=int(gpus),
            gpu_model=_get(s, "gpu_model"),
            stage=Stage(stage) if stage else None,
            stage_owner=_get(s, "stage_owner"),
            flags=tuple(flags.split(",")) if flags else (),
            holder_ref=_get(s, "holder_ref"),
            pool=_get(s, "pool"),
            team=_get(s, "team"),
            evidence={
                k: v
                for k, v in (
                    ("cluster", _get(s, "ev_cluster")),
                    ("cluster_name", _get(s, "ev_cluster_name")),
                    ("imported_from", network),
                )
                if v
            },
            cluster=_get(s, "ttv_cluster"),
            node_uid=_get(s, "node_uid"),
        )
    ordered = tuple(indexed[i] for i in sorted(indexed))
    if sum(b.gpus for b in ordered) != int(expected):
        return None
    stage_clocks = {
        s.labels["stage"]: StageClock(
            _time(s.value), _get(s, "lower_bound") == "true", _get(s, "clock_source") or ""
        )
        for s in clocks
        if _get(s, "stage")
    }
    return Decision(
        asset_id=asset_id,
        expected_gpus=int(expected),
        buckets=ordered,
        trace=(f"imported from {network}; its own /explain lists the rules evaluated",),
        stage_clocks=stage_clocks,
        policy_version=_get(row, "policy_version") or "",
    )


def _workloads(items: Sequence[Series]) -> tuple[WorkloadRow, ...]:
    """
    Workload rows from their per-field series; rows without valid GPUs or kind are dropped.

    Args:
        items (Sequence[Series]): `workload` series.

    Returns:
        tuple[WorkloadRow, ...]: One row per (cluster, workload, reason), sorted.
    """
    labels = FAMILIES["workload"][:-1]
    grouped: dict[tuple[str, ...], dict[str, float]] = defaultdict(dict)
    for s in items:
        if _get(s, "field") in WORKLOAD_FIELDS:
            grouped[tuple(s.labels.get(n, "") for n in labels)][s.labels["field"]] = s.value
    rows: dict[tuple[str, str, str], WorkloadRow] = {}
    for key, values in sorted(grouped.items()):
        cluster, holder, reason, category, kind, runai, stage, owner, models = key
        gpus = values.get("gpus", 0.0)
        if (
            not (cluster and holder and reason)
            or kind not in ("serving", "ml", "unresolved")
            or category not in {str(c) for c in Category}
            or gpus < 1
            or (cluster, holder, reason) in rows
        ):
            continue
        number = {
            n: (bool(v) if n in _BOOL_FIELDS else v)
            for n, v in values.items()
            if n not in ("gpus", "since")
        }
        rows[(cluster, holder, reason)] = WorkloadRow(
            cluster=cluster,
            holder_ref=holder,
            reason=reason,
            category=category,
            kind=kind,
            runai=runai == "true",
            stage=stage or None,
            stage_owner=owner or None,
            gpus=int(gpus),
            gpu_models=_models(models),
            since=_time(values["since"]) if "since" in values else None,
            **number,  # ty: ignore[invalid-argument-type]
        )
    return tuple(rows[k] for k in sorted(rows))


def _models(text: str) -> tuple[str, ...]:
    """
    The `gpu_models` label back as a tuple.

    Args:
        text (str): A JSON list.

    Returns:
        tuple[str, ...]: The models; empty when unreadable.
    """
    try:
        value = json.loads(text) if text else []
    except json.JSONDecodeError:
        return ()
    return tuple(v for v in value if isinstance(v, str)) if isinstance(value, list) else ()


def _power(items: Sequence[Series], observed_at: datetime) -> tuple[PowerRow, ...]:
    """
    Power rows from their per-field series; incomplete or impossible rows are dropped.

    Args:
        items (Sequence[Series]): `power` series.
        observed_at (datetime): The sender's scan time.

    Returns:
        tuple[PowerRow, ...]: One row per cluster and card model, sorted.
    """
    grouped: dict[tuple[str, str], dict[str, float]] = defaultdict(dict)
    for s in items:
        if _get(s, "ttv_cluster") and _get(s, "gpu_model") and _get(s, "field") in POWER_FIELDS:
            key = (s.labels["ttv_cluster"], s.labels["gpu_model"])
            grouped[key][s.labels["field"]] = s.value
    out: list[PowerRow] = []
    for (cluster, model), v in sorted(grouped.items()):
        if set(v) != set(POWER_FIELDS) or not all(math.isfinite(x) and x >= 0 for x in v.values()):
            continue
        if v["gpus"] < 1 or v["rated_gpus"] > v["gpus"]:
            continue
        out.append(
            PowerRow(
                observed_at,
                cluster,
                model,
                int(v["gpus"]),
                v["watts"],
                int(v["rated_gpus"]),
                v["rated_draw"],
                v["rated_watts"],
            )
        )
    return tuple(out)


def _serving_hours(items: Sequence[Series]) -> tuple[ServingHour, ...]:
    """
    Hourly-history rows from their per-field series; incomplete or impossible rows are dropped.

    Args:
        items (Sequence[Series]): `serving_hour` series.

    Returns:
        tuple[ServingHour, ...]: One row per cluster, model and hour, sorted.
    """
    grouped: dict[tuple[str, str, str], dict[str, float]] = defaultdict(dict)
    for s in items:
        if _get(s, "ttv_cluster") and _get(s, "holder_ref") and _get(s, "field") in HOUR_FIELDS:
            key = (s.labels["ttv_cluster"], s.labels["holder_ref"], s.labels.get("slot", ""))
            grouped[key][s.labels["field"]] = s.value
    out: dict[tuple[str, str, datetime], ServingHour] = {}
    for (cluster, holder, _slot_label), v in sorted(grouped.items()):
        if not {"hour", "requests", "gpus", "complete"} <= set(v):
            continue
        if not all(math.isfinite(x) and x >= 0 for x in v.values()):
            continue
        hour = _time(v["hour"])
        if hour.minute or hour.second or hour.microsecond:
            continue
        out[(cluster, holder, hour)] = ServingHour(
            cluster,
            holder,
            hour,
            v["requests"],
            v.get("tokens"),
            int(v["gpus"]),
            v["complete"] == 1,
        )
    return tuple(out[k] for k in sorted(out))
