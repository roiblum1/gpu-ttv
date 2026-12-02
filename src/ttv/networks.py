"""Networks (ADR-0010): each cluster's and server-scan site's network, and GPU power per cluster."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from ttv.cluster_view import clean_hostname
from ttv.models import GpuPowerNow, ServerScanServer, ThanosSnapshot

UNKNOWN_MODEL = "(unknown)"


@dataclass(frozen=True)
class ClusterPower:
    """
    One cluster's input to the power readings.

    Attributes:
        cluster (str): Configured cluster name.
        snapshot (ThanosSnapshot): This scan's Thanos read (never an older one).
        nodes (frozenset[str] | None): The cluster's node names, cleaned; None when its kube
            API was never read.
    """

    cluster: str
    snapshot: ThanosSnapshot
    nodes: frozenset[str] | None


@dataclass(frozen=True)
class PowerRow:
    """
    One `gpu_power_samples` row: a cluster's GPUs of one model in one scan.

    Attributes:
        observed_at (datetime): Scan time.
        cluster (str): Cluster the GPUs are attributed to.
        gpu_model (str): DCGM model name, `(unknown)` when absent.
        gpus (int): GPUs with a power reading.
        watts (float): Their average power over the scan interval, summed.
        rated_gpus (int): Those of them with a known rated power.
        rated_draw (float): Watts drawn by the rated GPUs.
        rated_watts (float): Rated power of the rated GPUs, summed.
    """

    observed_at: datetime
    cluster: str
    gpu_model: str
    gpus: int
    watts: float
    rated_gpus: int
    rated_draw: float
    rated_watts: float


def attribute_gpus(clusters: Sequence[ClusterPower]) -> dict[str, dict[str, GpuPowerNow]]:
    """
    Give each GPU to exactly one cluster, so a Thanos shared by several clusters counts it once.

    A cluster with a node list keeps the GPUs on its nodes. A cluster without one keeps the rest
    of its own series that no listed node claims. A GPU UUID is counted once.

    Args:
        clusters (Sequence[ClusterPower]): This scan's fresh Thanos reads.

    Returns:
        dict[str, dict[str, GpuPowerNow]]: Cluster → GPU UUID → reading.
    """
    ordered = sorted(clusters, key=lambda c: (c.nodes is None, c.cluster))
    listed = frozenset().union(*(c.nodes for c in ordered if c.nodes is not None))
    claimed: set[str] = set()
    out: dict[str, dict[str, GpuPowerNow]] = {}
    for c in ordered:
        mine = out.setdefault(c.cluster, {})
        for uuid, reading in sorted(c.snapshot.gpu_power_now.items()):
            node = clean_hostname(reading.node) or reading.node
            keep = node in c.nodes if c.nodes is not None else node not in listed
            if keep and uuid not in claimed:
                claimed.add(uuid)
                mine[uuid] = reading
    return out


def cluster_network(
    configured: str | None, readings: Iterable[GpuPowerNow]
) -> tuple[str, str] | None:
    """
    A cluster's network: its configured one, else the most common network label on its GPUs.

    Args:
        configured (str | None): clusters.yaml `network`.
        readings (Iterable[GpuPowerNow]): The cluster's GPUs this scan.

    Returns:
        tuple[str, str] | None: `(network, source)` with source `config` or `metrics`; None when
            neither names one. A tie goes to the alphabetically first label.
    """
    if configured:
        return configured, "config"
    votes = Counter(r.network for r in readings if r.network)
    if not votes:
        return None
    best = max(votes.values())
    return min(n for n, v in votes.items() if v == best), "metrics"


def site_networks(
    servers: Iterable[ServerScanServer], networks: Mapping[str, str]
) -> dict[str, str]:
    """
    The network of each server-scan site whose clustered servers are all in one network.

    Args:
        servers (Iterable[ServerScanServer]): This scan's servers.
        networks (Mapping[str, str]): Cluster → network, every cluster known so far.

    Returns:
        dict[str, str]: Site → network; sites with servers in two networks are left out.
    """
    seen: dict[str, set[str]] = {}
    for s in servers:
        network = networks.get(s.cluster_name or "")
        if s.site_id and s.lifecycle_state == "INSTALLED" and network:
            seen.setdefault(s.site_id, set()).add(network)
    return {site: next(iter(found)) for site, found in seen.items() if len(found) == 1}


def power_rows(now: datetime, gpus: Mapping[str, Mapping[str, GpuPowerNow]]) -> list[PowerRow]:
    """
    Sum each cluster's GPU power per model; GPUs without a valid reading are left out.

    Args:
        now (datetime): Scan time.
        gpus (Mapping[str, Mapping[str, GpuPowerNow]]): `attribute_gpus` output.

    Returns:
        list[PowerRow]: One row per cluster and model, sorted.
    """
    sums: dict[tuple[str, str], list[float]] = {}
    for cluster, readings in gpus.items():
        for r in readings.values():
            if r.watts is None:
                continue
            row = sums.setdefault((cluster, r.model or UNKNOWN_MODEL), [0, 0.0, 0, 0.0, 0.0])
            row[0] += 1
            row[1] += r.watts
            if r.rated_watts:
                row[2] += 1
                row[3] += r.watts
                row[4] += r.rated_watts
    return [
        PowerRow(now, cluster, model, int(n), watts, int(rated_n), draw, rated)
        for (cluster, model), (n, watts, rated_n, draw, rated) in sorted(sums.items())
    ]
