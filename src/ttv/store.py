"""Postgres persistence for the ledger, engine state and the server-scan detail cache (ADR-0001)."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, LiteralString, cast

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from ttv.config import Policy, WorkHours
from ttv.identity import IdentityConflict
from ttv.ledger import BucketKey, LastStage, LedgerPlan, OpenInterval
from ttv.models import CounterSample, SourceStatus
from ttv.networks import PowerRow
from ttv.pricing.catalog import CATALOG_VERSION
from ttv.sources.serverscan import CachedDetail

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"
# A card model's idle floor: (watts per GPU or None when unknown, whether the value is estimated).
type IdleFloorValue = tuple[float | None, bool]
# One active engine: a session-level advisory lock on this key (AGENT.md §20.1).
LEADER_LOCK_KEY = 7_211_042_301
_DICT_ROWS: Any = dict_row  # Any: ty mis-resolves psycopg's row-factory overloads
# libpq options set unless the URL sets them: find a dead connection within about a minute, and keep
# an idle one open through firewalls between scans (docs/adr/0007-deployment.md, "Losing Postgres").
CONNECT_DEFAULTS = {
    "connect_timeout": "10",
    "keepalives": "1",
    "keepalives_idle": "30",
    "keepalives_interval": "10",
    "keepalives_count": "3",
    "tcp_user_timeout": "60000",
}
_LEADER_SESSION = "SELECT pid, backend_start FROM pg_stat_activity WHERE pid = pg_backend_pid()"
# Ends this engine's own earlier session if it still holds the leader lock (same pid and start).
_END_OWN_LEADER_SESSION = """
SELECT pg_terminate_backend(a.pid) AS ended
FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid
WHERE l.locktype = 'advisory' AND l.granted AND l.objsubid = 1
  AND ((l.classid::int8 << 32) | l.objid::int8) = %s
  AND a.pid = %s AND a.backend_start = %s AND a.pid <> pg_backend_pid()
"""

_CREATE_MIGRATIONS = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())
"""
_UPSERT_OBJECTIVE = """
INSERT INTO stage_objectives (policy_version, stage, objective) VALUES (%s, %s, %s)
ON CONFLICT (policy_version, stage) DO UPDATE SET objective = EXCLUDED.objective
"""
# Each asset's last staged interval, and whether it worked or was in repair since (ADR-0002).
_LAST_STAGE = """
SELECT l.*, l.ended_at IS NOT NULL AND EXISTS (
         SELECT 1 FROM capacity_intervals w
         WHERE w.asset_id = l.asset_id AND w.category IN ('PRODUCTIVE', 'NOT_CHARGED')
           AND w.started_at >= l.ended_at) AS worked_since
FROM (SELECT DISTINCT ON (asset_id) asset_id, stage, stage_entered_at, stage_entered_lower_bound,
             ended_at
      FROM capacity_intervals
      WHERE stage IS NOT NULL AND stage_entered_at IS NOT NULL
      ORDER BY asset_id, started_at DESC, id DESC) l
"""
_RECORD_SOURCE = """
INSERT INTO source_state (name, failed_scans, last_success_at, last_attempt_at, last_error)
VALUES (%(n)s, CASE WHEN %(ok)s THEN 0 ELSE 1 END,
        CASE WHEN %(ok)s THEN %(now)s END, %(now)s, %(err)s)
ON CONFLICT (name) DO UPDATE SET
    failed_scans = CASE WHEN %(ok)s THEN 0 ELSE source_state.failed_scans + 1 END,
    last_success_at = CASE WHEN %(ok)s THEN %(now)s ELSE source_state.last_success_at END,
    last_attempt_at = %(now)s,
    last_error = %(err)s
RETURNING failed_scans, last_success_at
"""
_FINISH_SCAN = """
UPDATE scan_runs SET finished_at = %s, status = %s, coverage = %s, errors = %s WHERE id = %s
"""
_UPSERT_ASSET = """
INSERT INTO assets (asset_id, aliases, vendor, serial, system_uuid, name, model, site, gpu_model,
                    gpu_count, source, first_observed_at, last_observed_at)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (asset_id) DO UPDATE SET
    aliases = EXCLUDED.aliases, vendor = EXCLUDED.vendor, serial = EXCLUDED.serial,
    system_uuid = EXCLUDED.system_uuid, name = EXCLUDED.name, model = EXCLUDED.model,
    site = EXCLUDED.site, gpu_model = EXCLUDED.gpu_model, gpu_count = EXCLUDED.gpu_count,
    source = EXCLUDED.source, last_observed_at = EXCLUDED.last_observed_at
"""
_CLOSE_INTERVAL = """
UPDATE capacity_intervals SET ended_at = %s, closed_by_scan = %s WHERE id = %s AND ended_at IS NULL
"""
_REFRESH_INTERVAL = """
UPDATE capacity_intervals SET flags = %s, evidence = %s WHERE id = %s AND ended_at IS NULL
"""
_OPEN_INTERVAL = """
INSERT INTO capacity_intervals (asset_id, category, reason_code, stage, stage_owner,
    stage_entered_at, stage_entered_lower_bound, holder_ref, pool, team, gpu_model, gpus, flags,
    started_at, opened_by_scan, evidence, policy_version, cluster, node_uid)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""
_INSERT_MILESTONE = """
INSERT INTO milestones (asset_id, milestone, observed_at, lower_bound, evidence)
VALUES (%s, %s, %s, %s, %s) ON CONFLICT (asset_id, milestone) DO NOTHING
"""
_UPSERT_CONFLICT = """
INSERT INTO identity_conflicts (kind, key, candidates, first_seen, last_seen)
VALUES (%s, %s, %s, %s, %s)
ON CONFLICT (kind, key) WHERE resolved_at IS NULL
DO UPDATE SET candidates = EXCLUDED.candidates, last_seen = EXCLUDED.last_seen
"""
_RESOLVE_MISSING_CONFLICTS = """
UPDATE identity_conflicts SET resolved_at = %s, resolution = %s
WHERE resolved_at IS NULL AND NOT (kind || chr(31) || key = ANY(%s::text[]))
"""
_INTERVALS_FOR = """
SELECT * FROM capacity_intervals WHERE asset_id = %s ORDER BY started_at DESC, id DESC LIMIT %s
"""
_UPSERT_ALIAS = """
INSERT INTO gpu_model_aliases (raw_model, canonical, catalog_version, updated_at)
VALUES (%s, %s, %s, %s)
ON CONFLICT (raw_model) DO UPDATE SET
    canonical = EXCLUDED.canonical, catalog_version = EXCLUDED.catalog_version,
    updated_at = EXCLUDED.updated_at
WHERE (gpu_model_aliases.canonical, gpu_model_aliases.catalog_version)
      IS DISTINCT FROM (EXCLUDED.canonical, EXCLUDED.catalog_version)
"""
_UPSERT_DETAIL = """
INSERT INTO serverscan_cache (id, row_hash, fetched_at, payload) VALUES (%s, %s, %s, %s)
ON CONFLICT (id) DO UPDATE SET
    row_hash = EXCLUDED.row_hash, fetched_at = EXCLUDED.fetched_at, payload = EXCLUDED.payload
"""

_INSERT_SAMPLE = """
INSERT INTO serving_counter_samples
    (cluster, namespace, pod, holder_ref, observed_at, value, pod_started_at, restarts, tokens)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (cluster, namespace, pod, observed_at) DO UPDATE SET
    value = EXCLUDED.value, restarts = EXCLUDED.restarts, tokens = EXCLUDED.tokens
"""
_LOAD_SAMPLES = """
SELECT cluster, namespace, pod, holder_ref, observed_at, value, pod_started_at, restarts, tokens
FROM serving_counter_samples WHERE observed_at >= %s ORDER BY observed_at
"""
_UPSERT_HOUR = """
INSERT INTO serving_hourly (cluster, holder_ref, hour, requests, tokens, gpus, complete, updated_at)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (cluster, holder_ref, hour) DO UPDATE SET
    requests = EXCLUDED.requests, tokens = EXCLUDED.tokens, gpus = EXCLUDED.gpus,
    complete = EXCLUDED.complete, updated_at = EXCLUDED.updated_at
"""
_UPSERT_CLUSTER_NETWORK = """
INSERT INTO cluster_networks (cluster, network, source, updated_at) VALUES (%s, %s, %s, %s)
ON CONFLICT (cluster) DO UPDATE SET
    network = EXCLUDED.network, source = EXCLUDED.source, updated_at = EXCLUDED.updated_at
"""
_UPSERT_ASSET_NETWORK = """
INSERT INTO asset_networks (asset_id, network, source, updated_at)
SELECT %(asset_id)s, %(network)s, %(source)s, %(now)s
WHERE EXISTS (SELECT 1 FROM assets WHERE asset_id = %(asset_id)s)
ON CONFLICT (asset_id) DO UPDATE SET
    network = EXCLUDED.network, source = EXCLUDED.source, updated_at = EXCLUDED.updated_at
"""
_INSERT_POWER = """
INSERT INTO gpu_power_samples
    (observed_at, cluster, gpu_model, gpus, watts, rated_gpus, rated_draw, rated_watts)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (observed_at, cluster, gpu_model) DO UPDATE SET
    gpus = EXCLUDED.gpus, watts = EXCLUDED.watts, rated_gpus = EXCLUDED.rated_gpus,
    rated_draw = EXCLUDED.rated_draw, rated_watts = EXCLUDED.rated_watts
"""
_UPSERT_IDLE_FLOOR = """
INSERT INTO gpu_idle_floors (gpu_model, idle_watts, estimated, updated_at)
VALUES (%s, %s, %s, %s)
ON CONFLICT (gpu_model) DO UPDATE SET
    idle_watts = EXCLUDED.idle_watts, estimated = EXCLUDED.estimated,
    updated_at = EXCLUDED.updated_at
WHERE (gpu_idle_floors.idle_watts, gpu_idle_floors.estimated)
      IS DISTINCT FROM (EXCLUDED.idle_watts, EXCLUDED.estimated)
"""
_UPSERT_WORK_HOURS = """
INSERT INTO work_hours (id, time_zone, start_hour, end_hour, days, updated_at)
VALUES (true, %s, %s, %s, %s, %s)
ON CONFLICT (id) DO UPDATE SET
    time_zone = EXCLUDED.time_zone, start_hour = EXCLUDED.start_hour,
    end_hour = EXCLUDED.end_hour, days = EXCLUDED.days, updated_at = EXCLUDED.updated_at
WHERE (work_hours.time_zone, work_hours.start_hour, work_hours.end_hour, work_hours.days)
      IS DISTINCT FROM (EXCLUDED.time_zone, EXCLUDED.start_hour, EXCLUDED.end_hour, EXCLUDED.days)
"""
_INSERT_WORKLOAD = """
INSERT INTO workloads_now (cluster, holder_ref, reason_code, category, kind, runai, stage,
    stage_owner, gpus, gpu_models, requests_window, window_hours, window_complete, requests_recent,
    recent_hours, recent_complete, requests_per_gpu_hour, gpu_busy_peak, busy_window_hours,
    gpu_power_peak, gpu_power_avg, gpu_power_work_avg, since, updated_at, scan_id, tokens_window,
    tokens_recent, tokens_complete)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
    %s, %s, %s, %s, %s, %s)
"""


@dataclass(frozen=True)
class ServingHour:
    """
    One served deployment's requests and output tokens in one clock hour (`serving_hourly`).

    Attributes:
        cluster (str): Target cluster.
        holder_ref (str): `namespace/Kind/name`.
        hour (datetime): Start of the hour.
        requests (float): Requests.
        tokens (float | None): Output tokens; None without token readings.
        gpus (int): GPUs the deployment held when written.
        complete (bool): Every pod's counter was read before and inside the hour.
    """

    cluster: str
    holder_ref: str
    hour: datetime
    requests: float
    tokens: float | None
    gpus: int
    complete: bool


@dataclass(frozen=True)
class WorkloadRow:
    """
    One GPU-holding workload for `workloads_now` (ADR-0009), summed over its buckets.

    Attributes:
        cluster (str): Target cluster.
        holder_ref (str): `namespace/Kind/name`.
        reason (str): Reason code.
        category (str): Category.
        kind (str): `serving`, `ml` or `unresolved`.
        runai (bool): A Run:ai workload.
        stage (str | None): Stage when idle.
        stage_owner (str | None): Team when idle.
        gpus (int): GPUs it holds with this reason.
        gpu_models (tuple[str, ...]): GPU models.
        requests_window (float | None): Serving: requests in the demand window.
        window_hours (float | None): Hours `requests_window` covers: the demand window, or
            less while the history fills or the model is younger.
        window_complete (bool | None): False when `requests_window` is a lower bound.
        requests_recent (float | None): Serving: requests in the recent window.
        recent_hours (float | None): Recent window, hours.
        recent_complete (bool | None): False when `requests_recent` is a lower bound.
        requests_per_gpu_hour (float | None): Serving: requests per GPU per hour.
        gpu_busy_peak (float | None): ML: highest GPU activity (0-1) over the busy window.
        busy_window_hours (float | None): ML: that window, hours.
        gpu_power_peak (float | None): ML: highest power, as a share of rated, over that window.
        gpu_power_avg (float | None): Serving: mean power share over the demand window.
        gpu_power_work_avg (float | None): Serving: the same over the last work day of work
            time (ADR-0013).
        since (datetime | None): Oldest pod start.
        tokens_window (float | None): Serving: output tokens in the demand window.
        tokens_recent (float | None): Serving: output tokens in the recent window.
        tokens_complete (bool | None): False when `tokens_window` is a lower bound.
    """

    cluster: str
    holder_ref: str
    reason: str
    category: str
    kind: str
    runai: bool
    stage: str | None
    stage_owner: str | None
    gpus: int
    gpu_models: tuple[str, ...]
    requests_window: float | None = None
    window_hours: float | None = None
    window_complete: bool | None = None
    requests_recent: float | None = None
    recent_hours: float | None = None
    recent_complete: bool | None = None
    requests_per_gpu_hour: float | None = None
    gpu_busy_peak: float | None = None
    busy_window_hours: float | None = None
    gpu_power_peak: float | None = None
    gpu_power_avg: float | None = None
    gpu_power_work_avg: float | None = None
    since: datetime | None = None
    tokens_window: float | None = None
    tokens_recent: float | None = None
    tokens_complete: bool | None = None


@dataclass(frozen=True)
class AssetRow:
    """
    One asset's descriptive fields, upserted each scan it is observed.

    Attributes:
        asset_id (str): Asset id.
        vendor (str): Vendor.
        serial (str): Normalised serial.
        system_uuid (str | None): System UUID.
        name (str): server-scan name.
        model (str | None): Server model.
        site (str | None): Site.
        gpu_model (str | None): Most common GPU model.
        gpu_count (int | None): GPU count; None when unread.
        source (str): Source provider.
        aliases (dict[str, Any]): Source ids.
    """

    asset_id: str
    vendor: str
    serial: str
    system_uuid: str | None
    name: str
    model: str | None
    site: str | None
    gpu_model: str | None
    gpu_count: int | None
    source: str
    aliases: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Milestone:
    """
    A first-time fact about an asset; never overwritten once recorded.

    Attributes:
        asset_id (str): Asset id.
        milestone (str): Name, e.g. `first_seen`.
        observed_at (datetime): When it happened, or a lower bound.
        lower_bound (bool): Whether it may have happened earlier.
        evidence (dict[str, Any]): Source of the fact.
    """

    asset_id: str
    milestone: str
    observed_at: datetime
    lower_bound: bool
    evidence: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class KnownAsset:
    """
    A server's recorded network (ADR-0012).

    Attributes:
        network (str): Its network.
        source (str): `local` (this install's server-scan) or `import` (another network's).
        gpu_count (int | None): Its last recorded GPU count.
        gpu_model (str | None): Its last recorded most common GPU model.
    """

    network: str
    source: str
    gpu_count: int | None
    gpu_model: str | None


@dataclass(frozen=True)
class LedgerState:
    """
    What the planner needs from the ledger before a scan.

    Attributes:
        open_intervals (list[OpenInterval]): Open intervals.
        last_stage (dict[str, LastStage]): Each asset's most recent staged interval.
        last_observed (dict[str, datetime]): Known assets and when each was last observed.
    """

    open_intervals: list[OpenInterval]
    last_stage: dict[str, LastStage]
    last_observed: dict[str, datetime]


class PostgresStore:
    """The ledger in Postgres; one connection, which also holds the leader lock."""

    def __init__(
        self, conn: psycopg.AsyncConnection[dict[str, Any]], conninfo: str | None = None
    ) -> None:
        """
        Wrap an open connection.

        Args:
            conn (psycopg.AsyncConnection[dict[str, Any]]): Connection with dict rows.
            conninfo (str | None): How to open it again; None disables `reconnect`.
        """
        self.conn = conn
        self.conninfo = conninfo
        self.leader_session: tuple[int, datetime] | None = None

    @staticmethod
    async def _open(conninfo: str) -> psycopg.AsyncConnection[dict[str, Any]]:
        """
        Open an autocommit connection with `CONNECT_DEFAULTS` where the URL does not set them.

        Args:
            conninfo (str): libpq connection string or URL.

        Returns:
            psycopg.AsyncConnection[dict[str, Any]]: The connection.
        """
        given = conninfo_to_dict(conninfo)
        defaults = {k: v for k, v in CONNECT_DEFAULTS.items() if k not in given}
        conn = await psycopg.AsyncConnection.connect(
            make_conninfo(conninfo, **defaults), row_factory=_DICT_ROWS, autocommit=True
        )
        return cast("psycopg.AsyncConnection[dict[str, Any]]", conn)

    @classmethod
    async def connect(cls, conninfo: str) -> PostgresStore:
        """
        Open a connection.

        Args:
            conninfo (str): libpq connection string or URL.

        Returns:
            PostgresStore: The store.
        """
        return cls(await cls._open(conninfo), conninfo)

    async def close(self) -> None:
        """Close the connection, releasing the leader lock."""
        await self.conn.close()

    async def alive(self, timeout_seconds: float = 10.0) -> bool:
        """
        Check that the connection still answers a query.

        Args:
            timeout_seconds (float): How long to wait for the answer.

        Returns:
            bool: False when the connection is closed, broken, fails or does not answer in time.
        """
        if self.conn.closed or self.conn.broken:
            return False
        try:
            await asyncio.wait_for(self.conn.execute("SELECT 1"), timeout_seconds)
        except (psycopg.Error, OSError, TimeoutError):
            return False
        return True

    async def reconnect(self) -> None:
        """
        Replace the connection with a new one; the leader lock is not carried over.

        Raises:
            RuntimeError: If the store was not opened with `connect`.
            psycopg.OperationalError: If Postgres cannot be reached.
        """
        if self.conninfo is None:
            raise RuntimeError("this store was not opened with connect() and cannot reconnect")
        with contextlib.suppress(psycopg.Error, OSError):
            await self.conn.close()
        self.conn = await self._open(self.conninfo)

    async def _all(self, sql: LiteralString, params: Any = None) -> list[dict[str, Any]]:
        """
        Run a query and return every row.

        Args:
            sql (LiteralString): Query.
            params (Any): Parameters.

        Returns:
            list[dict[str, Any]]: Rows.
        """
        return list(await (await self.conn.execute(sql, params)).fetchall())

    async def _one(self, sql: LiteralString, params: Any = None) -> dict[str, Any]:
        """
        Run a query that returns exactly one row.

        Args:
            sql (LiteralString): Query.
            params (Any): Parameters.

        Returns:
            dict[str, Any]: The row.

        Raises:
            RuntimeError: If no row came back.
        """
        row = await (await self.conn.execute(sql, params)).fetchone()
        if row is None:
            raise RuntimeError("query returned no row")
        return row

    async def migrate(self, directory: Path) -> list[str]:
        """
        Apply `*.sql` files in name order that are not yet recorded.

        Args:
            directory (Path): Migrations directory.

        Returns:
            list[str]: Versions applied now.
        """
        applied: list[str] = []
        async with self.conn.transaction():
            await self.conn.execute("SELECT pg_advisory_xact_lock(%s)", (LEADER_LOCK_KEY + 1,))
            await self.conn.execute(_CREATE_MIGRATIONS)
            done = {r["version"] for r in await self._all("SELECT version FROM schema_migrations")}
            for path in sorted(directory.glob("*.sql")):
                if path.stem in done:
                    continue
                await self.conn.execute(cast(LiteralString, path.read_text()))  # repo-owned SQL
                await self.conn.execute(
                    "INSERT INTO schema_migrations (version) VALUES (%s)", (path.stem,)
                )
                applied.append(path.stem)
        return applied

    async def try_acquire_leadership(self) -> bool:
        """
        Take the engine's session-level leader lock if no other process holds it.

        Returns:
            bool: True if this connection now holds the lock.
        """
        row = await self._one("SELECT pg_try_advisory_lock(%s) AS ok", (LEADER_LOCK_KEY,))
        if not row["ok"]:
            return False
        session = await self._one(_LEADER_SESSION)
        self.leader_session = (session["pid"], session["backend_start"])
        return True

    async def reclaim_leadership(self) -> bool:
        """
        Take the leader lock on a new connection, ending this engine's own lost session first.

        Postgres may keep a session whose network path died, and its lock, for hours.

        Returns:
            bool: True if this connection now holds the lock.
        """
        if await self.try_acquire_leadership():
            return True
        if self.leader_session is None:
            return False
        pid, started = self.leader_session
        ended = await self._all(_END_OWN_LEADER_SESSION, (LEADER_LOCK_KEY, pid, started))
        if not any(r["ended"] for r in ended):
            return False
        for _ in range(50):  # the ended session releases the lock within moments
            await asyncio.sleep(0.1)
            if await self.try_acquire_leadership():
                return True
        return False

    async def sync_objectives(self, policy: Policy) -> None:
        """
        Record the policy's stage objectives under its version (idempotent).

        Args:
            policy (Policy): The active policy.
        """
        async with self.conn.transaction():
            for stage, objective in policy.stage_objectives.items():
                await self.conn.execute(
                    _UPSERT_OBJECTIVE, (policy.policy_version, str(stage), objective)
                )

    async def load_state(self) -> LedgerState:
        """
        Read open intervals, each asset's last staged interval, and known assets.

        Returns:
            LedgerState: The state.
        """
        open_rows = await self._all(
            "SELECT * FROM capacity_intervals WHERE ended_at IS NULL ORDER BY id"
        )
        last_stage = {
            r["asset_id"]: LastStage(
                r["stage"], r["stage_entered_at"], r["stage_entered_lower_bound"], r["worked_since"]
            )
            for r in await self._all(_LAST_STAGE)
        }
        assets = await self._all("SELECT asset_id, last_observed_at FROM assets")
        return LedgerState(
            [interval_from_row(r) for r in open_rows],
            last_stage,
            {r["asset_id"]: r["last_observed_at"] for r in assets},
        )

    async def source_status(self, name: str) -> SourceStatus:
        """
        Read one source's health.

        Args:
            name (str): Source name.

        Returns:
            SourceStatus: Its health; a never-seen source has zero failures.
        """
        rows = await self._all("SELECT * FROM source_state WHERE name = %s", (name,))
        if not rows:
            return SourceStatus(name, 0, None)
        return SourceStatus(name, rows[0]["failed_scans"], rows[0]["last_success_at"])

    async def record_source(
        self, name: str, *, ok: bool, now: datetime, error: str | None = None
    ) -> SourceStatus:
        """
        Record one fetch attempt and return the updated health.

        Args:
            name (str): Source name.
            ok (bool): Whether the fetch was complete.
            now (datetime): Attempt time.
            error (str | None): Error summary for a failed fetch.

        Returns:
            SourceStatus: Health after this attempt.
        """
        row = await self._one(_RECORD_SOURCE, {"n": name, "ok": ok, "now": now, "err": error})
        return SourceStatus(name, row["failed_scans"], row["last_success_at"])

    async def begin_scan(self, kind: str, now: datetime, *, dry_run: bool) -> int:
        """
        Record the start of a scan.

        Args:
            kind (str): Scan kind, e.g. `engine`.
            now (datetime): Start time.
            dry_run (bool): Whether this scan writes nothing to the ledger.

        Returns:
            int: Scan id.
        """
        row = await self._one(
            "INSERT INTO scan_runs (kind, started_at, status) VALUES (%s, %s, %s) RETURNING id",
            (kind, now, "dry_run" if dry_run else "running"),
        )
        return int(row["id"])

    async def finish_scan(
        self,
        scan_id: int,
        *,
        status: str,
        now: datetime,
        coverage: dict[str, Any],
        errors: list[str],
    ) -> None:
        """
        Record the end of a scan.

        Args:
            scan_id (int): Scan id.
            status (str): `ok`, `partial`, `failed` or `dry_run`.
            now (datetime): End time.
            coverage (dict[str, Any]): Coverage counts.
            errors (list[str]): Error summaries.
        """
        await self.conn.execute(
            _FINISH_SCAN, (now, status, Jsonb(coverage), Jsonb(errors), scan_id)
        )

    async def apply(
        self,
        scan_id: int,
        ledger_plan: LedgerPlan,
        *,
        assets: Sequence[AssetRow],
        milestones: Sequence[Milestone],
        conflicts: Sequence[IdentityConflict],
        resolve_missing_conflicts: bool,
        now: datetime,
        gpu_aliases: Mapping[str, str | None] | None = None,
        workloads: Sequence[WorkloadRow] | None = None,
    ) -> None:
        """
        Write one scan's changes atomically, so a crash leaves the ledger as it was.

        Args:
            scan_id (int): Scan id.
            ledger_plan (LedgerPlan): Interval changes.
            assets (Sequence[AssetRow]): Assets observed this scan.
            milestones (Sequence[Milestone]): First-time facts; existing ones are kept.
            conflicts (Sequence[IdentityConflict]): Conflicts seen this scan.
            resolve_missing_conflicts (bool): Resolve open conflicts not seen (complete listings).
            now (datetime): Scan time.
            gpu_aliases (Mapping[str, str | None] | None): Raw GPU models seen → canonical name.
            workloads (Sequence[WorkloadRow] | None): When given, replaces `workloads_now`.
        """
        async with self.conn.transaction():
            if workloads is not None:
                await self.conn.execute("DELETE FROM workloads_now")
                for w in workloads:
                    await self.conn.execute(_INSERT_WORKLOAD, _workload_params(w, now, scan_id))
            await self._upsert_aliases(gpu_aliases or {}, now)
            for a in assets:
                await self.conn.execute(_UPSERT_ASSET, _asset_params(a, now))
            for c in ledger_plan.closes:
                await self.conn.execute(_CLOSE_INTERVAL, (c.ended_at, scan_id, c.interval_id))
            for r in ledger_plan.refreshes:
                await self.conn.execute(
                    _REFRESH_INTERVAL, (list(r.flags), Jsonb(dict(r.evidence)), r.interval_id)
                )
            for o in ledger_plan.opens:
                b = o.bucket
                await self.conn.execute(
                    _OPEN_INTERVAL,
                    (
                        o.asset_id,
                        str(b.category),
                        str(b.reason),
                        str(b.stage) if b.stage else None,
                        b.stage_owner,
                        o.stage_entered_at,
                        o.stage_entered_lower_bound,
                        b.holder_ref,
                        b.pool,
                        b.team,
                        b.gpu_model,
                        b.gpus,
                        list(b.flags),
                        o.started_at,
                        scan_id,
                        Jsonb(dict(b.evidence)),
                        o.policy_version,
                        b.cluster,
                        b.node_uid,
                    ),
                )
            for m in milestones:
                await self.conn.execute(
                    _INSERT_MILESTONE,
                    (m.asset_id, m.milestone, m.observed_at, m.lower_bound, Jsonb(m.evidence)),
                )
            for c in conflicts:
                await self.conn.execute(
                    _UPSERT_CONFLICT, (c.kind, c.key, Jsonb(list(c.candidates)), now, now)
                )
            if resolve_missing_conflicts:
                seen = [f"{c.kind}\x1f{c.key}" for c in conflicts]
                await self.conn.execute(
                    _RESOLVE_MISSING_CONFLICTS, (now, Jsonb({"auto": "no longer observed"}), seen)
                )

    async def record_counter_samples(
        self, samples: Sequence[CounterSample], *, prune_before: datetime
    ) -> None:
        """
        Store this scan's serving counter readings and drop expired ones (also in dry run).

        Each statement commits on its own: no transaction, because the scan's other reads
        share this connection concurrently, and a reading needs no atomicity with the others.

        Args:
            samples (Sequence[CounterSample]): Readings.
            prune_before (datetime): Readings older than this are deleted.
        """
        for c in samples:
            await self.conn.execute(
                _INSERT_SAMPLE,
                (
                    c.cluster,
                    c.namespace,
                    c.pod,
                    c.holder_ref,
                    c.observed_at,
                    c.value,
                    c.pod_started_at,
                    c.restarts,
                    c.tokens,
                ),
            )
        await self.conn.execute(
            "DELETE FROM serving_counter_samples WHERE observed_at < %s", (prune_before,)
        )

    async def load_counter_samples(self, since: datetime) -> list[CounterSample]:
        """
        Serving counter readings since a time, oldest first (to refill memory after a restart).

        Args:
            since (datetime): Earliest reading.

        Returns:
            list[CounterSample]: The readings.
        """
        return [
            CounterSample(
                cluster=r["cluster"],
                namespace=r["namespace"],
                pod=r["pod"],
                holder_ref=r["holder_ref"],
                observed_at=r["observed_at"],
                value=r["value"],
                pod_started_at=r["pod_started_at"],
                restarts=r["restarts"],
                tokens=r["tokens"],
            )
            for r in await self._all(_LOAD_SAMPLES, (since,))
        ]

    async def load_serving_hours(self, since: datetime) -> list[ServingHour]:
        """
        Served deployments' hourly counts from `since` on, oldest first (ADR-0012 export).

        Args:
            since (datetime): First hour start to include.

        Returns:
            list[ServingHour]: The rows.
        """
        return [
            ServingHour(
                r["cluster"],
                r["holder_ref"],
                r["hour"],
                r["requests"],
                r["tokens"],
                r["gpus"],
                r["complete"],
            )
            for r in await self._all(
                "SELECT cluster, holder_ref, hour, requests, tokens, gpus, complete"
                " FROM serving_hourly WHERE hour >= %s ORDER BY hour, cluster, holder_ref",
                (since,),
            )
        ]

    async def record_serving_hours(
        self, hours: Sequence[ServingHour], *, now: datetime, prune_before: datetime
    ) -> None:
        """
        Store served deployments' counts for one clock hour; drop expired hours (also in dry run).

        Args:
            hours (Sequence[ServingHour]): The counts.
            now (datetime): Scan time.
            prune_before (datetime): Hours starting before this are deleted.
        """
        for h in hours:
            await self.conn.execute(
                _UPSERT_HOUR,
                (h.cluster, h.holder_ref, h.hour, h.requests, h.tokens, h.gpus, h.complete, now),
            )
        await self.conn.execute("DELETE FROM serving_hourly WHERE hour < %s", (prune_before,))

    async def load_cluster_networks(self) -> dict[str, str]:
        """
        Every cluster's network recorded so far (ADR-0010).

        Returns:
            dict[str, str]: Cluster → network.
        """
        rows = await self._all("SELECT cluster, network FROM cluster_networks")
        return {r["cluster"]: r["network"] for r in rows}

    async def load_asset_networks(self) -> dict[str, KnownAsset]:
        """
        Every server's recorded network, with its last GPU count and model (ADR-0012).

        Returns:
            dict[str, KnownAsset]: Asset id → its network.
        """
        rows = await self._all(
            "SELECT n.asset_id, n.network, n.source, a.gpu_count, a.gpu_model "
            "FROM asset_networks n JOIN assets a USING (asset_id)"
        )
        return {
            r["asset_id"]: KnownAsset(r["network"], r["source"], r["gpu_count"], r["gpu_model"])
            for r in rows
        }

    async def record_networks_and_power(
        self,
        *,
        clusters: Mapping[str, tuple[str, str]],
        sites: Mapping[str, str] | None,
        power: Sequence[PowerRow],
        prune_before: datetime,
        now: datetime,
        assets: Mapping[str, tuple[str, str]] | None = None,
        floors: Mapping[str, IdleFloorValue] | None = None,
    ) -> None:
        """
        Store this scan's cluster, site and server networks and GPU power, in one transaction.

        Args:
            clusters (Mapping[str, tuple[str, str]]): Cluster → `(network, source)` found now;
                clusters not in it keep their recorded network.
            sites (Mapping[str, str] | None): Every site's network, replacing the table; None
                (an incomplete server-scan listing) leaves it as it is.
            power (Sequence[PowerRow]): This scan's readings.
            prune_before (datetime): Readings older than this are deleted.
            now (datetime): Scan time.
            assets (Mapping[str, tuple[str, str]] | None): Server → `(network, source)`; servers
                without an `assets` row are skipped, others keep their recorded network.
            floors (Mapping[str, IdleFloorValue] | None): Idle floor of each card model in
                `power`, from the policy (ADR-0010).
        """
        async with self.conn.transaction():
            await self._upsert_floors(floors or {}, now)
            for cluster, (network, source) in sorted(clusters.items()):
                await self.conn.execute(_UPSERT_CLUSTER_NETWORK, (cluster, network, source, now))
            for asset_id, (network, source) in sorted((assets or {}).items()):
                await self.conn.execute(
                    _UPSERT_ASSET_NETWORK,
                    {"asset_id": asset_id, "network": network, "source": source, "now": now},
                )
            if sites is not None:
                await self.conn.execute("DELETE FROM site_networks")
                for site, network in sorted(sites.items()):
                    await self.conn.execute(
                        "INSERT INTO site_networks (site, network, updated_at) VALUES (%s, %s, %s)",
                        (site, network, now),
                    )
            for r in power:
                await self.conn.execute(
                    _INSERT_POWER,
                    (
                        r.observed_at,
                        r.cluster,
                        r.gpu_model,
                        r.gpus,
                        r.watts,
                        r.rated_gpus,
                        r.rated_draw,
                        r.rated_watts,
                    ),
                )
            await self.conn.execute(
                "DELETE FROM gpu_power_samples WHERE observed_at < %s", (prune_before,)
            )

    async def _upsert_floors(self, floors: Mapping[str, IdleFloorValue], now: datetime) -> None:
        """
        Record each card model's idle floor; unchanged rows keep their `updated_at`.

        Args:
            floors (Mapping[str, IdleFloorValue]): DCGM model name → `(watts, estimated)`.
            now (datetime): Time of a change.
        """
        for model, (watts, estimated) in sorted(floors.items()):
            await self.conn.execute(_UPSERT_IDLE_FLOOR, (model, watts, estimated, now))

    async def refresh_idle_floors(
        self, floor: Callable[[str], IdleFloorValue], now: datetime
    ) -> int:
        """
        Re-read every recorded card model's idle floor from the policy (startup).

        Args:
            floor (Callable[[str], IdleFloorValue]): DCGM model name → `(watts, estimated)`.
            now (datetime): Time of a change.

        Returns:
            int: Card models seen.
        """
        rows = await self._all(
            "SELECT gpu_model FROM gpu_idle_floors"
            " UNION SELECT DISTINCT gpu_model FROM gpu_power_samples"
        )
        floors = {r["gpu_model"]: floor(r["gpu_model"]) for r in rows}
        async with self.conn.transaction():
            await self._upsert_floors(floors, now)
        return len(floors)

    async def write_work_hours(self, hours: WorkHours, now: datetime) -> None:
        """
        Record this install's work time for the pages (startup; ADR-0013).

        Args:
            hours (WorkHours): `policy.work_hours`.
            now (datetime): Time of a change; unchanged hours keep their `updated_at`.
        """
        async with self.conn.transaction():
            await self.conn.execute(
                _UPSERT_WORK_HOURS,
                (hours.timezone, hours.start, hours.end, hours.iso_days, now),
            )

    async def _upsert_aliases(self, aliases: Mapping[str, str | None], now: datetime) -> None:
        """
        Record raw GPU model → canonical name under the current catalogue version.

        Args:
            aliases (Mapping[str, str | None]): Raw model → canonical name (None: unidentified).
            now (datetime): Time of a change; unchanged rows keep their `updated_at`.
        """
        for raw, canonical in sorted(aliases.items()):
            await self.conn.execute(_UPSERT_ALIAS, (raw, canonical, CATALOG_VERSION, now))

    async def refresh_gpu_aliases(
        self, canonicalize: Callable[[str], str | None], now: datetime
    ) -> int:
        """
        Re-canonicalise every raw GPU model in the ledger (startup; catalogue upgrades).

        Args:
            canonicalize (Callable[[str], str | None]): Raw model → canonical name.
            now (datetime): Time of a change.

        Returns:
            int: Raw models seen.
        """
        rows = await self._all(
            "SELECT DISTINCT gpu_model FROM capacity_intervals WHERE gpu_model IS NOT NULL"
        )
        aliases = {r["gpu_model"]: canonicalize(r["gpu_model"]) for r in rows}
        async with self.conn.transaction():
            await self._upsert_aliases(aliases, now)
        return len(aliases)

    async def intervals_for(self, asset_id: str, limit: int = 50) -> list[dict[str, Any]]:
        """
        Return an asset's most recent intervals, for `/explain`.

        Args:
            asset_id (str): Asset id.
            limit (int): Maximum rows.

        Returns:
            list[dict[str, Any]]: Interval rows, newest first.
        """
        return await self._all(_INTERVALS_FOR, (asset_id, limit))

    async def get_many(self, ids: Sequence[str]) -> dict[str, CachedDetail]:
        """
        Read cached server-scan details.

        Args:
            ids (Sequence[str]): server-scan ids.

        Returns:
            dict[str, CachedDetail]: Cached entries by id.
        """
        if not ids:
            return {}
        rows = await self._all("SELECT * FROM serverscan_cache WHERE id = ANY(%s)", (list(ids),))
        return {
            r["id"]: CachedDetail(r["id"], r["row_hash"], r["fetched_at"], r["payload"])
            for r in rows
        }

    async def put_many(self, entries: Sequence[CachedDetail]) -> None:
        """
        Store fetched server-scan details.

        Args:
            entries (Sequence[CachedDetail]): Entries to upsert.
        """
        async with self.conn.transaction():
            for e in entries:
                await self.conn.execute(
                    _UPSERT_DETAIL, (e.id, e.row_hash, e.fetched_at, Jsonb(e.payload))
                )


def _asset_params(a: AssetRow, now: datetime) -> tuple[Any, ...]:
    """
    Parameters for the asset upsert.

    Args:
        a (AssetRow): The asset.
        now (datetime): Scan time (first and last observation for a new asset).

    Returns:
        tuple[Any, ...]: Parameters in `_UPSERT_ASSET` order.
    """
    return (
        a.asset_id,
        Jsonb(a.aliases),
        a.vendor,
        a.serial,
        a.system_uuid,
        a.name,
        a.model,
        a.site,
        a.gpu_model,
        a.gpu_count,
        a.source,
        now,
        now,
    )


def interval_from_row(r: dict[str, Any]) -> OpenInterval:
    """
    Convert a `capacity_intervals` row into an OpenInterval (open or not).

    Args:
        r (dict[str, Any]): The row.

    Returns:
        OpenInterval: The interval.
    """
    key = BucketKey(
        category=r["category"],
        reason_code=r["reason_code"],
        stage_owner=r["stage_owner"] or "",
        holder_ref=r["holder_ref"] or "",
        pool=r["pool"] or "",
        team=r["team"] or "",
        gpu_model=r["gpu_model"] or "",
        gpus=r["gpus"],
    )
    return OpenInterval(
        id=r["id"],
        asset_id=r["asset_id"],
        key=key,
        stage=r["stage"],
        stage_entered_at=r["stage_entered_at"],
        stage_entered_lower_bound=r["stage_entered_lower_bound"],
        started_at=r["started_at"],
        flags=tuple(r["flags"] or ()),
        evidence=r["evidence"] or {},
    )


def _workload_params(w: WorkloadRow, now: datetime, scan_id: int) -> tuple[Any, ...]:
    """
    Insert parameters of one `workloads_now` row.

    Args:
        w (WorkloadRow): The row.
        now (datetime): Scan time.
        scan_id (int): Scan id.

    Returns:
        tuple[Any, ...]: Parameters in `_INSERT_WORKLOAD` order.
    """
    return (
        w.cluster,
        w.holder_ref,
        w.reason,
        w.category,
        w.kind,
        w.runai,
        w.stage,
        w.stage_owner,
        w.gpus,
        list(w.gpu_models),
        w.requests_window,
        w.window_hours,
        w.window_complete,
        w.requests_recent,
        w.recent_hours,
        w.recent_complete,
        w.requests_per_gpu_hour,
        w.gpu_busy_peak,
        w.busy_window_hours,
        w.gpu_power_peak,
        w.gpu_power_avg,
        w.gpu_power_work_avg,
        w.since,
        now,
        scan_id,
        w.tokens_window,
        w.tokens_recent,
        w.tokens_complete,
    )
