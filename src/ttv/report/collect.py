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

# What a GPU is doing, test first: on a test cluster or held by a test-named workload is test
# whatever its category, so no test GPU is ever unused or barely used (ADR-0014). WASTE uses the
# same rule.
_PARTS: LiteralString = """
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
"""
_BY_PART: LiteralString = """
GROUP BY 1, 2, 3
ORDER BY 1, 2, 3
"""

# Where the fleet's GPUs are now, by network and model; the parts sum to the fleet.
COMPOSITION: LiteralString = _PARTS + "WHERE i.ended_at IS NULL AND i.cluster ~* %(cf)s" + _BY_PART

# The same 24 hours ago, for "vs yesterday": the intervals open at that moment. Unknown (no rows,
# DAY_AGO_KNOWN false) unless a scan had finished by then, since an empty ledger would read as 0.
DAY_AGO_KNOWN: LiteralString = """
SELECT EXISTS (
  SELECT 1 FROM scan_runs
  WHERE kind = 'engine' AND status IN ('ok', 'partial')
    AND finished_at <= %(now)s - interval '24 hours') AS known
"""
COMPOSITION_DAY_AGO: LiteralString = (
    _PARTS
    + "WHERE i.cluster ~* %(cf)s AND i.started_at <= %(now)s - interval '24 hours'"
    + " AND coalesce(i.ended_at, %(now)s) > %(now)s - interval '24 hours'"
    + _BY_PART
)

HEALTH: LiteralString = """
SELECT id, status, finished_at, coverage
FROM scan_runs
WHERE kind = 'engine' AND finished_at IS NOT NULL
ORDER BY id DESC
LIMIT 1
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
    Every number of one brief.

    Attributes:
        now (datetime): The report's time; the window is the 24 hours before it.
        fleet (tuple[Fleet, ...]): Per network.
        composition (tuple[Part, ...]): Per network and model, what its GPUs do now.
        day_ago (tuple[Part, ...] | None): The composition 24 hours earlier; None before the
            ledger had data then.
        health (Health | None): The last finished scan; None before the first.
        price_list (PriceList | None): None when no snapshot is imported.
        waste (tuple[WasteHours, ...]): Unused, test and barely used GPU-hours in the window.
    """

    now: datetime
    fleet: tuple[Fleet, ...]
    composition: tuple[Part, ...]
    day_ago: tuple[Part, ...] | None
    health: Health | None
    price_list: PriceList | None
    waste: tuple[WasteHours, ...]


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
        day_ago = None
        if rows(DAY_AGO_KNOWN)[0]["known"]:
            day_ago = tuple(
                Part(r["network"], r["model"], r["part"], r["gpus"])
                for r in rows(COMPOSITION_DAY_AGO)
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
        day_ago=day_ago,
        health=health,
        price_list=price_list,
        waste=waste,
    )
