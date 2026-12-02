"""Per-scan log lines for log forwarding (ADR-0011): workloads, GPU power, waste per network."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from ttv.models import Category, Decision, Reason, ServerScanServer
from ttv.networks import PowerRow
from ttv.store import WorkloadRow

UNKNOWN_NETWORK = "unknown"
_SERVING_STATUS = {
    str(Reason.LOW_USE): "Barely used",
    str(Reason.NO_REAL_DEMAND): "No requests",
    str(Reason.MODEL_NOT_READY): "Not starting",
}
_ML_STATUS = {
    str(Reason.LOW_GPU_UTILIZATION): "Barely busy",
    str(Reason.WORKLOAD_NOT_READY): "Not starting",
}
_CATEGORY_STATUS = {
    str(Category.PRODUCTIVE): "In use",
    str(Category.IDLE): "Wasted",
    str(Category.NOT_CHARGED): "Not counted",
}


def _pct(share: float | None) -> float | None:
    """
    A 0-1 share as a percentage with one decimal.

    Args:
        share (float | None): The share.

    Returns:
        float | None: The percentage, or None.
    """
    return None if share is None else round(100 * share, 1)


def _round(value: float | None, digits: int = 2) -> float | None:
    """
    Round a value that may be missing.

    Args:
        value (float | None): The value.
        digits (int): Decimal places.

    Returns:
        float | None: The rounded value, or None.
    """
    return None if value is None else round(value, digits)


def status(row: WorkloadRow) -> str:
    """
    A workload's status in the words of the Apply and Machine Learning pages.

    Args:
        row (WorkloadRow): The workload.

    Returns:
        str: E.g. `Busy`, `Quiet this hour`, `Barely used`, `No requests`, `No data`.
    """
    if row.kind == "serving":
        if row.reason == str(Reason.SERVING_IN_USE) and row.requests_recent is not None:
            return "Busy" if row.requests_recent > 0 else "Quiet this hour"
        if row.reason in _SERVING_STATUS:
            return _SERVING_STATUS[row.reason]
    elif row.kind == "ml":
        if row.reason in _ML_STATUS:
            return _ML_STATUS[row.reason]
        if row.category == str(Category.PRODUCTIVE):
            return "Busy"
    return _CATEGORY_STATUS.get(row.category, "No data")


def workload_lines(
    rows: Sequence[WorkloadRow], networks: Mapping[str, str]
) -> list[dict[str, Any]]:
    """
    One line per GPU-holding workload: requests for served models, GPU use for the rest.

    Args:
        rows (Sequence[WorkloadRow]): This scan's workloads.
        networks (Mapping[str, str]): Cluster → network.

    Returns:
        list[dict[str, Any]]: The `scan.workload` fields, in `rows` order.
    """
    out: list[dict[str, Any]] = []
    for r in rows:
        namespace, kind, name = [*r.holder_ref.split("/", 2), "", ""][:3]
        line: dict[str, Any] = {
            "cluster": r.cluster,
            "network": networks.get(r.cluster, UNKNOWN_NETWORK),
            "namespace": namespace,
            "workload": name,
            "workload_kind": kind,
            "kind": r.kind,
            "runai": r.runai,
            "status": status(r),
            "wasted": r.category == str(Category.IDLE),
            "team": r.stage_owner,
            "reason": r.reason,
            "gpus": r.gpus,
            "gpu_models": list(r.gpu_models),
            "since": r.since.isoformat() if r.since else None,
        }
        if r.kind == "serving":
            line |= {
                "requests_1h": _round(r.requests_recent, 0),
                "requests_1h_complete": r.recent_complete,
                "requests_24h": _round(r.requests_window, 0),
                "requests_24h_complete": r.window_complete,
                "requests_window_hours": _round(r.window_hours, 1),
                "requests_per_gpu_hour": _round(r.requests_per_gpu_hour),
                "gpu_power_avg_pct": _pct(r.gpu_power_avg),
            }
        else:
            line |= {
                "gpu_busy_peak_pct": _pct(r.gpu_busy_peak),
                "gpu_power_peak_pct": _pct(r.gpu_power_peak),
                "busy_window_hours": _round(r.busy_window_hours, 1),
            }
        out.append(line)
    return out


def power_lines(power: Sequence[PowerRow], networks: Mapping[str, str]) -> list[dict[str, Any]]:
    """
    One line per network and GPU card: this scan's power, summed over the network's clusters.

    Args:
        power (Sequence[PowerRow]): This scan's power rows.
        networks (Mapping[str, str]): Cluster → network.

    Returns:
        list[dict[str, Any]]: The `scan.power` fields, sorted by network and card.
    """
    sums: dict[tuple[str, str], list[Any]] = {}
    for p in power:
        key = (networks.get(p.cluster, UNKNOWN_NETWORK), p.gpu_model)
        s = sums.setdefault(key, [0, 0.0, 0.0, 0.0, set()])
        s[0] += p.gpus
        s[1] += p.watts
        s[2] += p.rated_draw
        s[3] += p.rated_watts
        s[4].add(p.cluster)
    return [
        {
            "network": network,
            "card": card,
            "gpus": gpus,
            "power_kw": round(watts / 1000, 2),
            "avg_watts_per_gpu": round(watts / gpus, 1),
            "share_of_rated_pct": round(100 * draw / rated, 1) if rated else None,
            "clusters": sorted(clusters),
        }
        for (network, card), (gpus, watts, draw, rated, clusters) in sorted(sums.items())
    ]


def waste_lines(
    decisions: Mapping[str, Decision],
    servers: Mapping[str, ServerScanServer],
    networks: Mapping[str, str],
    sites: Mapping[str, str],
    assets: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """
    One line per network: GPUs by category now, and wasted GPUs per team.

    A row takes its cluster's network, else its server's own (ADR-0012), else, for a server not
    in a cluster, its site's (ADR-0010); else it is `unknown`.

    Args:
        decisions (Mapping[str, Decision]): This scan's decisions by asset id.
        servers (Mapping[str, ServerScanServer]): Their server-scan records.
        networks (Mapping[str, str]): Cluster → network.
        sites (Mapping[str, str]): Site → network.
        assets (Mapping[str, str] | None): Server → its own network.

    Returns:
        list[dict[str, Any]]: The `scan.waste` fields, sorted by network.
    """
    totals: dict[str, dict[str, Any]] = {}
    for asset_id, d in decisions.items():
        server = servers.get(asset_id)
        for b in d.buckets:
            cluster = b.cluster or b.evidence.get("cluster") or b.evidence.get("cluster_name")
            network = networks.get(cluster) if cluster else None
            if network is None:
                network = (assets or {}).get(asset_id)
            if network is None and not cluster and server and server.site_id:
                network = sites.get(server.site_id)
            t = totals.setdefault(
                network or UNKNOWN_NETWORK,
                {
                    "gpus": 0,
                    "in_use": 0,
                    "wasted": 0,
                    "no_data": 0,
                    "not_counted": 0,
                    "by_team": {},
                },
            )
            t["gpus"] += b.gpus
            if b.category is Category.PRODUCTIVE:
                t["in_use"] += b.gpus
            elif b.category is Category.IDLE:
                t["wasted"] += b.gpus
                team = b.stage_owner or "unowned"
                t["by_team"][team] = t["by_team"].get(team, 0) + b.gpus
            elif b.category is Category.UNKNOWN:
                t["no_data"] += b.gpus
            else:
                t["not_counted"] += b.gpus
    return [
        {"network": network} | t | {"by_team": dict(sorted(t["by_team"].items()))}
        for network, t in sorted(totals.items())
    ]
