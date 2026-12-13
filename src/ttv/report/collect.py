"""
The report's numbers: read-only queries on the ledger for the last 24 hours (ADR-0014).

Every query is limited to clusters matching `scope.cluster_pattern` (`~*`) and takes `now` as a
parameter, so a test can fix the clock. Money is the selected AWS snapshot's price: a comparison,
never our bill; a missing price leaves the sum a lower bound, never $0.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, LiteralString

import psycopg
from psycopg.rows import dict_row

from ttv.report.config import ReportScope

# Money: the selected AWS snapshot, else the latest published one (as the dashboards choose).

FLEET: LiteralString = """
SELECT coalesce(ttv_network(cluster, asset_id), 'Unknown') AS network,
       count(DISTINCT asset_id) AS servers, sum(gpus) AS gpus
FROM capacity_intervals
WHERE ended_at IS NULL AND cluster ~* %(cf)s
GROUP BY 1
"""

# Where the fleet's GPUs are now, by network and model; the parts sum to the fleet. Test first:
# on a test cluster or held by a test-named workload is test whatever its category, and the idle
# and under-used queries below leave test out, so "Idle" still equals "Idle now" (ADR-0014).
COMPOSITION: LiteralString = """
SELECT coalesce(ttv_network(i.cluster, i.asset_id), 'Unknown') AS network,
       coalesce(ga.canonical, i.gpu_model, 'Unknown model') AS model,
       CASE WHEN i.cluster ~* %(tc)s OR coalesce(i.holder_ref, '') ~* %(tw)s THEN 'test'
            WHEN i.category = 'IDLE' AND i.stage = 'EMPTY' THEN 'empty'
            WHEN i.category = 'IDLE' AND i.reason_code = ANY(%(reasons)s) THEN 'not_served'
            WHEN i.category = 'IDLE' AND i.reason_code = 'LOW_GPU_UTILIZATION' THEN 'low_use'
            WHEN i.category = 'PRODUCTIVE' THEN 'in_use'
            WHEN i.category = 'IDLE' THEN 'setup'
            WHEN i.category = 'NOT_CHARGED' THEN 'repair'
            ELSE 'no_data' END AS part,
       sum(i.gpus) AS gpus
FROM capacity_intervals i
LEFT JOIN gpu_model_aliases ga ON ga.raw_model = i.gpu_model
WHERE i.ended_at IS NULL AND i.cluster ~* %(cf)s
GROUP BY 1, 2, 3
ORDER BY 1, 2, 3
"""

# Empty idle GPUs 24 hours ago, for "vs yesterday"; unknown (NULL) unless a scan had finished by
# then, since an empty ledger would read as zero.
IDLE_DAY_AGO: LiteralString = """
SELECT CASE WHEN EXISTS (
         SELECT 1 FROM scan_runs
         WHERE kind = 'engine' AND status IN ('ok', 'partial')
           AND finished_at <= %(now)s - interval '24 hours')
       THEN (SELECT coalesce(sum(gpus), 0) FROM capacity_intervals
             WHERE category = 'IDLE' AND stage = 'EMPTY' AND cluster ~* %(cf)s
               AND cluster !~* %(tc)s AND coalesce(holder_ref, '') !~* %(tw)s
               AND started_at <= %(now)s - interval '24 hours'
               AND coalesce(ended_at, %(now)s) > %(now)s - interval '24 hours')
       END AS gpus
"""

# Per server: its idle GPUs now (the open interval; NULL = back in work) and its idle GPU-hours
# over the window. Summing interval counts would invent GPUs: an idle stretch is split whenever
# the count changes, so one 8-GPU server can hold 8 + 8 in the window.
UNUSED: LiteralString = """
WITH
snap AS (
  SELECT s.snapshot_id, s.region, coalesce(s.publication_date, s.captured_at) AS published
  FROM pricing_snapshots s
  LEFT JOIN pricing_selection sel ON sel.snapshot_id = s.snapshot_id
  ORDER BY (sel.snapshot_id IS NOT NULL) DESC, s.publication_date DESC NULLS LAST,
           s.captured_at DESC, s.snapshot_id DESC
  LIMIT 1
),
srv AS (
  SELECT i.asset_id,
         coalesce(ttv_network(i.cluster, i.asset_id), 'Unknown') AS network,
         max(coalesce(ga.canonical, i.gpu_model, 'Unknown model')) AS model,
         max(i.gpus) FILTER (WHERE i.ended_at IS NULL) AS idle_now,
         sum(i.gpus * extract(epoch FROM (least(coalesce(i.ended_at, %(now)s), %(now)s)
             - greatest(i.started_at, %(now)s - interval '24 hours'))) / 3600.0) AS gpu_hours,
         max(r.per_gpu_hour_usd) AS price
  FROM capacity_intervals i
  LEFT JOIN gpu_model_aliases ga ON ga.raw_model = i.gpu_model
  LEFT JOIN pricing_rates r ON r.snapshot_id = (SELECT snapshot_id FROM snap)
        AND r.gpu_model = ga.canonical
  WHERE i.category = 'IDLE' AND i.stage = 'EMPTY' AND i.cluster ~* %(cf)s
    AND i.cluster !~* %(tc)s AND coalesce(i.holder_ref, '') !~* %(tw)s
    AND i.started_at <= %(now)s
    AND coalesce(i.ended_at, %(now)s) >= %(now)s - interval '24 hours'
  GROUP BY i.asset_id, i.cluster
)
SELECT network, model, coalesce(idle_now, 0) AS gpus_per_server,
       (idle_now IS NOT NULL) AS still_idle, count(*) AS servers,
       sum(coalesce(idle_now, 0)) AS total_gpus, sum(gpu_hours) AS gpu_hours,
       sum(gpu_hours * price) AS usd, bool_or(price IS NULL) AS unpriced
FROM srv
GROUP BY 1, 2, 3, 4
ORDER BY 1, 4 DESC, 6 DESC, 5 DESC, 2
"""

# Servers on test clusters now: each server's GPUs are the sum of its open intervals (buckets).
TEST_CLUSTERS: LiteralString = """
WITH srv AS (
  SELECT i.asset_id, i.cluster,
         coalesce(ttv_network(i.cluster, i.asset_id), 'Unknown') AS network,
         max(coalesce(ga.canonical, i.gpu_model, 'Unknown model')) AS model,
         sum(i.gpus) AS gpus
  FROM capacity_intervals i
  LEFT JOIN gpu_model_aliases ga ON ga.raw_model = i.gpu_model
  WHERE i.ended_at IS NULL AND i.cluster ~* %(cf)s AND i.cluster ~* %(tc)s
  GROUP BY i.asset_id, i.cluster
)
SELECT network, cluster, model, gpus AS gpus_per_server, count(*) AS servers,
       sum(gpus) AS total_gpus
FROM srv
GROUP BY 1, 2, 3, 4
ORDER BY 1, 2, 6 DESC, 3
"""

# A model is for test when its cluster is a test cluster or its namespace or name says so.
TEST_MODELS: LiteralString = """
WITH w AS (
  SELECT coalesce(ttv_network(cluster, NULL), 'Unknown') AS network, holder_ref, gpus,
         (cluster ~* %(tc)s) AS on_test_cluster, gpu_models
  FROM workloads_now
  WHERE cluster ~* %(cf)s AND (cluster ~* %(tc)s OR holder_ref ~* %(tw)s)
),
kinds AS (
  SELECT w.network, w.holder_ref, w.on_test_cluster,
         string_agg(DISTINCT coalesce(ga.canonical, nullif(g.raw, ''), 'Unknown model'), ', ')
           AS gpu_model
  FROM w
  LEFT JOIN LATERAL unnest(w.gpu_models) AS g (raw) ON true
  LEFT JOIN gpu_model_aliases ga ON ga.raw_model = g.raw
  GROUP BY 1, 2, 3
)
SELECT w.network, w.holder_ref AS workload, sum(w.gpus) AS gpus, w.on_test_cluster, k.gpu_model
FROM w
JOIN kinds k USING (network, holder_ref, on_test_cluster)
GROUP BY 1, 2, 4, 5
ORDER BY 1, 3 DESC, 2
"""

UNDER_USED: LiteralString = """
SELECT coalesce(ttv_network(i.cluster, i.asset_id), 'Unknown') AS network,
       i.holder_ref AS workload,
       max(coalesce(ga.canonical, i.gpu_model, 'Unknown model')) AS model,
       i.reason_code AS reason, sum(i.gpus) AS gpus
FROM capacity_intervals i
LEFT JOIN gpu_model_aliases ga ON ga.raw_model = i.gpu_model
WHERE i.ended_at IS NULL AND i.reason_code = ANY(%(reasons)s) AND i.cluster ~* %(cf)s
  AND i.cluster !~* %(tc)s AND coalesce(i.holder_ref, '') !~* %(tw)s
GROUP BY 1, 2, 4
ORDER BY 1, 5 DESC, 2
"""

STUCK: LiteralString = """
SELECT coalesce(ttv_network(cluster, asset_id), 'Unknown') AS network, reason_code AS reason,
       count(DISTINCT asset_id) AS servers, sum(gpus) AS gpus
FROM capacity_intervals
WHERE ended_at IS NULL AND cluster ~* %(cf)s
  AND reason_code IN ('NOT_IN_CLUSTER', 'IN_MCE_INVENTORY', 'SOURCE_STALE')
GROUP BY 1, 2
ORDER BY 1, 4 DESC
"""

# The latest power reading of the clusters in scope (one writing scan stamps all its rows alike).
POWER: LiteralString = """
WITH p AS (SELECT * FROM gpu_power_samples WHERE cluster ~* %(cf)s),
latest AS (SELECT max(observed_at) AS at FROM p)
SELECT coalesce(ttv_network(p.cluster, NULL), 'Unknown') AS network, latest.at AS observed_at,
       sum(p.watts) AS watts, sum(p.gpus) AS gpus
FROM p JOIN latest ON p.observed_at = latest.at
GROUP BY 1, 2
"""

HEALTH: LiteralString = """
SELECT id, status, finished_at, coverage
FROM scan_runs
WHERE kind = 'engine' AND finished_at IS NOT NULL
ORDER BY id DESC
LIMIT 1
"""

# Every still-idle empty server, by what its idle time since entering the stage is worth.
TOP_WASTE: LiteralString = """
WITH
snap AS (
  SELECT s.snapshot_id, s.region, coalesce(s.publication_date, s.captured_at) AS published
  FROM pricing_snapshots s
  LEFT JOIN pricing_selection sel ON sel.snapshot_id = s.snapshot_id
  ORDER BY (sel.snapshot_id IS NOT NULL) DESC, s.publication_date DESC NULLS LAST,
           s.captured_at DESC, s.snapshot_id DESC
  LIMIT 1
),
srv AS (
  SELECT i.asset_id, coalesce(a.name, i.asset_id) AS server,
         coalesce(ttv_network(i.cluster, i.asset_id), 'Unknown') AS network,
         max(coalesce(ga.canonical, i.gpu_model, 'Unknown model')) AS model,
         sum(i.gpus) AS gpus,
         min(coalesce(i.stage_entered_at, i.started_at)) AS since,
         bool_or(i.stage_entered_lower_bound) AS since_lower_bound,
         sum(i.gpus * extract(epoch FROM %(now)s - coalesce(i.stage_entered_at, i.started_at))
             / 3600.0) AS gpu_hours,
         max(r.per_gpu_hour_usd) AS price
  FROM capacity_intervals i
  JOIN assets a ON a.asset_id = i.asset_id
  LEFT JOIN gpu_model_aliases ga ON ga.raw_model = i.gpu_model
  LEFT JOIN pricing_rates r ON r.snapshot_id = (SELECT snapshot_id FROM snap)
        AND r.gpu_model = ga.canonical
  WHERE i.ended_at IS NULL AND i.category = 'IDLE' AND i.stage = 'EMPTY' AND i.cluster ~* %(cf)s
    AND i.cluster !~* %(tc)s AND coalesce(i.holder_ref, '') !~* %(tw)s
  GROUP BY i.asset_id, a.name, i.cluster
)
SELECT server, network, model, gpus, since, since_lower_bound, gpu_hours,
       gpu_hours * price AS usd, price IS NULL AS unpriced
FROM srv
ORDER BY coalesce(gpu_hours * price, 0) DESC, gpu_hours DESC, server
"""

# GPU-hours in the window of what the brief calls waste, by part, priced; the same test-first
# CASE as COMPOSITION, so its parts match the GPUs counted now (ADR-0014, amendment 0.10.0).
WASTE: LiteralString = """
WITH
snap AS (
  SELECT s.snapshot_id
  FROM pricing_snapshots s
  LEFT JOIN pricing_selection sel ON sel.snapshot_id = s.snapshot_id
  ORDER BY (sel.snapshot_id IS NOT NULL) DESC, s.publication_date DESC NULLS LAST,
           s.captured_at DESC, s.snapshot_id DESC
  LIMIT 1
),
w AS (
  SELECT CASE WHEN i.cluster ~* %(tc)s OR coalesce(i.holder_ref, '') ~* %(tw)s THEN 'test'
              WHEN i.category = 'IDLE' AND i.stage = 'EMPTY' THEN 'empty'
              WHEN i.category = 'IDLE' AND i.reason_code = ANY(%(reasons)s) THEN 'not_served'
              END AS part,
         i.gpus * extract(epoch FROM (least(coalesce(i.ended_at, %(now)s), %(now)s)
             - greatest(i.started_at, %(now)s - interval '24 hours'))) / 3600.0 AS gpu_hours,
         r.per_gpu_hour_usd AS price
  FROM capacity_intervals i
  LEFT JOIN gpu_model_aliases ga ON ga.raw_model = i.gpu_model
  LEFT JOIN pricing_rates r ON r.snapshot_id = (SELECT snapshot_id FROM snap)
        AND r.gpu_model = ga.canonical
  WHERE i.cluster ~* %(cf)s AND i.started_at <= %(now)s
    AND coalesce(i.ended_at, %(now)s) > %(now)s - interval '24 hours'
)
SELECT part, sum(gpu_hours) AS gpu_hours, sum(gpu_hours * price) AS usd,
       bool_or(price IS NULL) AS unpriced
FROM w
WHERE part IS NOT NULL
GROUP BY part
ORDER BY part
"""

PRICE_LIST: LiteralString = """
WITH
snap AS (
  SELECT s.snapshot_id, s.region, coalesce(s.publication_date, s.captured_at) AS published
  FROM pricing_snapshots s
  LEFT JOIN pricing_selection sel ON sel.snapshot_id = s.snapshot_id
  ORDER BY (sel.snapshot_id IS NOT NULL) DESC, s.publication_date DESC NULLS LAST,
           s.captured_at DESC, s.snapshot_id DESC
  LIMIT 1
)
SELECT region, published FROM snap
"""


@dataclass(frozen=True)
class Fleet:
    """
    A network's servers and GPUs now, in the report's clusters: the denominator of every share.

    Attributes:
        network (str): Network, or `Unknown`.
        servers (int): Servers with an open interval.
        gpus (int): Their GPUs.
    """

    network: str
    servers: int
    gpus: int


@dataclass(frozen=True)
class Part:
    """
    Some of a network's GPUs of one model now, by what they do.

    Attributes:
        network (str): Network.
        model (str): GPU model (canonical, else raw, else `Unknown model`).
        part (str): test, empty, not_served, low_use, in_use, setup, repair or no_data.
        gpus (int): GPUs.
    """

    network: str
    model: str
    part: str
    gpus: int


@dataclass(frozen=True)
class UnusedGroup:
    """
    Servers of one network and model with the same idle GPUs now (0: back in work).

    Attributes:
        network (str): Network.
        model (str): GPU model.
        gpus_per_server (int): Idle GPUs on each server now; 0 when back in work.
        still_idle (bool): The servers are idle now.
        servers (int): Servers.
        total_gpus (int): Idle GPUs now.
        gpu_hours (float): Idle GPU-hours in the last 24 hours.
        usd (float | None): Their AWS price; None when none of them is priced.
        unpriced (bool): Some are not priced: `usd` is a lower bound.
    """

    network: str
    model: str
    gpus_per_server: int
    still_idle: bool
    servers: int
    total_gpus: int
    gpu_hours: float
    usd: float | None
    unpriced: bool


@dataclass(frozen=True)
class ServersOnTestCluster:
    """
    Servers of one test cluster with the same model and GPU count.

    Attributes:
        network (str): Network.
        cluster (str): Test cluster.
        model (str): GPU model.
        gpus_per_server (int): GPUs on each server.
        servers (int): Servers.
        total_gpus (int): Their GPUs.
    """

    network: str
    cluster: str
    model: str
    gpus_per_server: int
    servers: int
    total_gpus: int


@dataclass(frozen=True)
class ModelForTest:
    """
    A workload that is for test.

    Attributes:
        network (str): Network.
        workload (str): `namespace/Kind/name`.
        gpus (int): GPUs it holds.
        on_test_cluster (bool): It runs on a test cluster (else its name says test).
        gpu_model (str): Its GPU models, comma-separated (`Unknown model` when not known).
    """

    network: str
    workload: str
    gpus: int
    on_test_cluster: bool
    gpu_model: str


@dataclass(frozen=True)
class UnderUsed:
    """
    A workload whose GPUs are wasted for one of the under-used reasons.

    Attributes:
        network (str): Network.
        workload (str): `namespace/Kind/name`.
        model (str): GPU model.
        reason (str): Reason code.
        gpus (int): GPUs.
    """

    network: str
    workload: str
    model: str
    reason: str
    gpus: int


@dataclass(frozen=True)
class Stuck:
    """
    Servers of a network waiting outside a cluster, or without fresh data.

    Attributes:
        network (str): Network.
        reason (str): NOT_IN_CLUSTER, IN_MCE_INVENTORY or SOURCE_STALE.
        servers (int): Servers.
        gpus (int): GPUs.
    """

    network: str
    reason: str
    servers: int
    gpus: int


@dataclass(frozen=True)
class Power:
    """
    A network's power at the latest reading.

    Attributes:
        network (str): Network.
        observed_at (datetime): When it was read.
        watts (float): Watts.
        gpus (int): GPUs reporting.
    """

    network: str
    observed_at: datetime
    watts: float
    gpus: int


@dataclass(frozen=True)
class Health:
    """
    The last finished engine scan.

    Attributes:
        scan_id (int): Its id.
        status (str): ok, partial, failed or dry_run.
        finished_at (datetime): When it finished.
        failed_sources (int | None): Cluster sources that failed; None when not recorded.
        imported_assets (int | None): Servers imported from the other network; None when not.
    """

    scan_id: int
    status: str
    finished_at: datetime
    failed_sources: int | None
    imported_assets: int | None


@dataclass(frozen=True)
class TopWaste:
    """
    A still-idle empty server, by what its idle time since entering the stage is worth.

    Attributes:
        server (str): Server name.
        network (str): Network.
        model (str): GPU model.
        gpus (int): Idle GPUs.
        since (datetime): When it became empty.
        since_lower_bound (bool): It was empty before we first saw it.
        gpu_hours (float): Idle GPU-hours since then.
        usd (float | None): Their AWS price; None when unpriced.
    """

    server: str
    network: str
    model: str
    gpus: int
    since: datetime
    since_lower_bound: bool
    gpu_hours: float
    usd: float | None


@dataclass(frozen=True)
class PriceList:
    """
    The AWS price list the money comes from.

    Attributes:
        region (str): AWS region.
        published (datetime): Publication date.
    """

    region: str
    published: datetime


@dataclass(frozen=True)
class WasteHours:
    """
    One part of the brief's waste over the window: GPU-hours and their AWS price.

    Attributes:
        part (str): `empty` (unused), `test` or `not_served` (barely used), as in `Part`.
        gpu_hours (float): GPU-hours in the last 24 hours.
        usd (float | None): Their AWS price; None when none is priced.
        unpriced (bool): Some of them have no price, so `usd` is a lower bound.
    """

    part: str
    gpu_hours: float
    usd: float | None
    unpriced: bool


@dataclass(frozen=True)
class ReportData:
    """
    Every number of one report.

    Attributes:
        now (datetime): The report's time; the window is the 24 hours before it.
        fleet (tuple[Fleet, ...]): Per network.
        composition (tuple[Part, ...]): Per network and model, what its GPUs do now.
        unused (tuple[UnusedGroup, ...]): Idle empty servers in the window.
        idle_day_ago (int | None): Empty idle GPUs 24 hours ago; None before the ledger had data.
        test_clusters (tuple[ServersOnTestCluster, ...]): Servers on test clusters now.
        test_models (tuple[ModelForTest, ...]): Workloads for test.
        under_used (tuple[UnderUsed, ...]): Under-used workloads.
        stuck (tuple[Stuck, ...]): Servers waiting or without fresh data.
        power (tuple[Power, ...]): Power at the latest reading.
        health (Health | None): The last finished scan; None before the first.
        top_waste (tuple[TopWaste, ...]): Every idle empty server, costliest first.
        price_list (PriceList | None): None when no snapshot is imported.
        waste (tuple[WasteHours, ...]): Unused, test and barely used GPU-hours in the window.
    """

    now: datetime
    fleet: tuple[Fleet, ...]
    composition: tuple[Part, ...]
    unused: tuple[UnusedGroup, ...]
    idle_day_ago: int | None
    test_clusters: tuple[ServersOnTestCluster, ...]
    test_models: tuple[ModelForTest, ...]
    under_used: tuple[UnderUsed, ...]
    stuck: tuple[Stuck, ...]
    power: tuple[Power, ...]
    health: Health | None
    top_waste: tuple[TopWaste, ...]
    price_list: PriceList | None
    waste: tuple[WasteHours, ...] = ()


def _num(value: Any) -> float | None:
    """
    A numeric column as float (Postgres numeric arrives as Decimal).

    Args:
        value (Any): The value.

    Returns:
        float | None: The float, or None.
    """
    return None if value is None else float(value)


def _int(value: Any) -> int | None:
    """
    An optional JSON count as int.

    Args:
        value (Any): The value from `coverage`.

    Returns:
        int | None: The count, or None when absent or not a number.
    """
    return int(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def collect(conn: psycopg.Connection[Any], scope: ReportScope, now: datetime) -> ReportData:
    """
    Run every query in one read-only transaction.

    Args:
        conn (psycopg.Connection[Any]): Ledger connection.
        scope (ReportScope): Patterns and reasons.
        now (datetime): The report's time, timezone-aware.

    Returns:
        ReportData: The numbers.

    Raises:
        psycopg.Error: A query failed.
    """
    params: Mapping[str, Any] = {
        "cf": scope.cluster_pattern,
        "tc": scope.test_cluster_pattern,
        "tw": scope.test_workload_pattern,
        "reasons": [str(r) for r in scope.underutilized_reasons],
        "now": now,
    }
    conn.read_only = True
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:

        def rows(sql: LiteralString) -> Sequence[dict[str, Any]]:
            """
            Run one query with the report's parameters.

            Args:
                sql (LiteralString): The query.

            Returns:
                Sequence[dict[str, Any]]: Its rows.
            """
            cur.execute(sql, params)
            return cur.fetchall()

        fleet = tuple(Fleet(r["network"], r["servers"], r["gpus"]) for r in rows(FLEET))
        composition = tuple(
            Part(r["network"], r["model"], r["part"], r["gpus"]) for r in rows(COMPOSITION)
        )
        unused = tuple(
            UnusedGroup(
                r["network"], r["model"], r["gpus_per_server"], r["still_idle"], r["servers"],
                r["total_gpus"], float(r["gpu_hours"]), _num(r["usd"]), r["unpriced"],
            )
            for r in rows(UNUSED)
        )  # fmt: skip
        idle_day_ago = rows(IDLE_DAY_AGO)[0]["gpus"]
        test_clusters = tuple(
            ServersOnTestCluster(
                r["network"], r["cluster"], r["model"], r["gpus_per_server"], r["servers"],
                r["total_gpus"],
            )
            for r in rows(TEST_CLUSTERS)
        )  # fmt: skip
        test_models = tuple(
            ModelForTest(
                r["network"], r["workload"], r["gpus"], r["on_test_cluster"], r["gpu_model"]
            )
            for r in rows(TEST_MODELS)
        )
        under_used = tuple(
            UnderUsed(r["network"], r["workload"] or "unknown workload", r["model"], r["reason"],
                      r["gpus"])
            for r in rows(UNDER_USED)
        )  # fmt: skip
        stuck = tuple(
            Stuck(r["network"], r["reason"], r["servers"], r["gpus"]) for r in rows(STUCK)
        )
        power = tuple(
            Power(r["network"], r["observed_at"], float(r["watts"]), r["gpus"]) for r in rows(POWER)
        )
        health_rows = rows(HEALTH)
        health = None
        if health_rows:
            h = health_rows[0]
            coverage = h["coverage"] or {}
            health = Health(
                h["id"], h["status"], h["finished_at"],
                _int(coverage.get("cluster_sources_failed")),
                _int(coverage.get("imported_assets")),
            )  # fmt: skip
        top_waste = tuple(
            TopWaste(
                r["server"], r["network"], r["model"], r["gpus"], r["since"],
                bool(r["since_lower_bound"]), float(r["gpu_hours"]), _num(r["usd"]),
            )
            for r in rows(TOP_WASTE)
        )  # fmt: skip
        listed = rows(PRICE_LIST)
        price_list = PriceList(listed[0]["region"], listed[0]["published"]) if listed else None
        waste = tuple(
            WasteHours(r["part"], float(r["gpu_hours"]), _num(r["usd"]), r["unpriced"])
            for r in rows(WASTE)
        )
    return ReportData(
        now=now,
        fleet=fleet,
        composition=composition,
        unused=unused,
        idle_day_ago=None if idle_day_ago is None else int(idle_day_ago),
        test_clusters=test_clusters,
        test_models=test_models,
        under_used=under_used,
        stuck=stuck,
        power=power,
        health=health,
        top_waste=top_waste,
        price_list=price_list,
        waste=waste,
    )
