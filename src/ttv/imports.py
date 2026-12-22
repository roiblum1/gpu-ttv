"""Join other networks' imported results to this install's own scan (ADR-0012); pure, no I/O."""

from __future__ import annotations

import dataclasses
from collections import Counter
from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass, field
from datetime import datetime

from ttv.export import Handoff
from ttv.identity import IdentityConflict
from ttv.models import Bucket, Category, Decision, Reason
from ttv.networks import PowerRow
from ttv.store import AssetRow, KnownAsset, Milestone, ServingHour, WorkloadRow


@dataclass(frozen=True)
class ImportView:
    """
    One import as this scan sees it.

    Attributes:
        network (str): The sending network.
        handoff (Handoff | None): Results to use: this scan's, or the last good ones while the
            import has failed fewer than the grace scans; None before any arrived.
        fresh (bool): `handoff` was read this scan.
        failed_scans (int): Consecutive failed reads.
    """

    network: str
    handoff: Handoff | None
    fresh: bool
    failed_scans: int


@dataclass
class Merged:
    """
    What the imports add to this scan.

    Attributes:
        decisions (dict[str, Decision]): Imported servers' decisions.
        carried (set[str]): Imported servers whose intervals stay as they are.
        assets (dict[str, AssetRow]): Imported servers' rows.
        milestones (list[Milestone]): Their first-time facts.
        workloads (list[WorkloadRow]): Their workloads.
        power (list[PowerRow]): Their power rows (fresh imports only, at this scan's time).
        serving_hours (list[ServingHour]): Their served models' recent full hours (fresh imports
            only; ADR-0012, 0.14.0).
        clusters (dict[str, str]): Their cluster → network.
        members (dict[str, str]): Server → network, for every server an import used this scan.
        listed (dict[str, set[str]]): Network → every server it lists, only for fresh results of a
            complete listing (the only ones that may retire a server).
        conflicts (list[IdentityConflict]): Servers listed by this network and another.
        stale (dict[str, int]): Network → servers turned unknown because the import failed.
    """

    decisions: dict[str, Decision] = field(default_factory=dict)
    carried: set[str] = field(default_factory=set)
    assets: dict[str, AssetRow] = field(default_factory=dict)
    milestones: list[Milestone] = field(default_factory=list)
    workloads: list[WorkloadRow] = field(default_factory=list)
    power: list[PowerRow] = field(default_factory=list)
    serving_hours: list[ServingHour] = field(default_factory=list)
    clusters: dict[str, str] = field(default_factory=dict)
    members: dict[str, str] = field(default_factory=dict)
    listed: dict[str, set[str]] = field(default_factory=dict)
    conflicts: list[IdentityConflict] = field(default_factory=list)
    stale: dict[str, int] = field(default_factory=dict)


def merge_imports(
    views: Sequence[ImportView],
    *,
    local: Set[str],
    known: Mapping[str, KnownAsset],
    grace: int,
    now: datetime,
    policy_version: str,
) -> Merged:
    """
    Add each import's servers to this scan; a server this network lists keeps its own record.

    An import that failed `grace` scans in a row turns every server it is known for unknown
    (`SOURCE_STALE`), never zero, and adds no workloads, power or hours.

    Args:
        views (Sequence[ImportView]): The imports, any order.
        local (Set[str]): Servers this install's own server-scan lists.
        known (Mapping[str, KnownAsset]): Recorded server networks (for servers of an import that
            is down since a restart).
        grace (int): `TTV_UNKNOWN_GRACE_SCANS`.
        now (datetime): Scan time.
        policy_version (str): This install's policy, for decisions it makes itself.

    Returns:
        Merged: What the imports add.
    """
    out = Merged()
    for view in sorted(views, key=lambda v: v.network):
        n = view.network
        if view.failed_scans >= grace:
            _stale(out, view, local, known, policy_version)
            continue
        h = view.handoff
        if h is None:
            continue
        for asset_id in sorted(h.decisions):
            if _taken(out, asset_id, n, local):
                continue
            out.decisions[asset_id] = h.decisions[asset_id]
            out.assets[asset_id] = h.assets[asset_id]
            out.members[asset_id] = n
        for asset_id in sorted(h.carried):
            if not _taken(out, asset_id, n, local):
                out.carried.add(asset_id)
                out.members[asset_id] = n
        out.milestones += [
            m
            for m in h.milestones
            if out.members.get(m.asset_id) == n and m.asset_id in h.decisions
        ]
        out.workloads += h.workloads
        out.clusters |= dict.fromkeys(h.clusters(), n)
        if view.fresh:
            out.power += [dataclasses.replace(p, observed_at=now) for p in h.power]
            out.serving_hours += h.serving_hours
            if h.complete and h.listing_complete:
                out.listed[n] = set(h.decisions) | set(h.carried)
    return out


def _taken(out: Merged, asset_id: str, network: str, local: Set[str]) -> bool:
    """
    Whether a server is already this network's or an earlier import's; records the conflict.

    Args:
        out (Merged): The merge so far.
        asset_id (str): The server.
        network (str): The import offering it.
        local (Set[str]): Servers this install lists.

    Returns:
        bool: True when the import's record is skipped.
    """
    owner = "local" if asset_id in local else out.members.get(asset_id)
    if owner is None:
        return False
    out.conflicts.append(
        IdentityConflict("NETWORK_CLAIM", asset_id, tuple(sorted((owner, f"import:{network}"))))
    )
    return True


def _stale(
    out: Merged,
    view: ImportView,
    local: Set[str],
    known: Mapping[str, KnownAsset],
    policy_version: str,
) -> None:
    """
    Turn every server of a failed import unknown, by its last good results or its recorded row.

    Args:
        out (Merged): The merge so far; updated in place.
        view (ImportView): The failed import.
        local (Set[str]): Servers this install lists.
        known (Mapping[str, KnownAsset]): Recorded server networks.
        policy_version (str): This install's policy.
    """
    n = view.network
    last = view.handoff.decisions if view.handoff else {}
    ids = set(last) | {a for a, k in known.items() if k.source == "import" and k.network == n}
    evidence = {"source": f"import:{n}", "failed_scans": view.failed_scans, "imported_from": n}
    count = 0
    for asset_id in sorted(ids - local - set(out.members)):
        if asset_id in last:
            gpus = Counter[str | None]()
            cluster = None
            for b in last[asset_id].buckets:
                gpus[b.gpu_model] += b.gpus
                cluster = cluster or b.cluster or b.evidence.get("cluster_name")
        else:
            k = known[asset_id]
            gpus = Counter({k.gpu_model: k.gpu_count or 0})
            cluster = None
        buckets = tuple(
            Bucket(
                Category.UNKNOWN,
                Reason.SOURCE_STALE,
                g,
                model,
                evidence=evidence | ({"cluster_name": cluster} if cluster else {}),
            )
            for model, g in sorted(gpus.items(), key=lambda x: x[0] or "")
            if g > 0
        )
        if not buckets:
            continue
        out.decisions[asset_id] = Decision(
            asset_id,
            sum(b.gpus for b in buckets),
            buckets,
            (f"import:{n} failed {view.failed_scans} scans in a row: GPUs unknown",),
            {},
            policy_version,
        )
        out.members[asset_id] = n
        count += 1
    if view.handoff:
        out.clusters |= dict.fromkeys(view.handoff.clusters(), n)
    out.stale[n] = count
