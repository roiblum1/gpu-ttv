"""One engine scan: fetch → identity → classify → ledger plan → apply (ADR-0001)."""

from __future__ import annotations

import asyncio
import dataclasses
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

import structlog

from ttv.classify import SERVERSCAN_SOURCE, ClassifyContext, classify, gpu_count
from ttv.cluster_view import ClusterView, build_cluster_view, clean_hostname, holder_ref
from ttv.config import ClusterConnection, ImportConnection, Policy
from ttv.demand import CounterHistory, PodKey, holder_demand, hour_count
from ttv.export import EXPORT_HOURS, ExportCollector, Handoff
from ttv.gpu_rows import is_serving_pod
from ttv.identity import IdentityConflict, build_assets
from ttv.imports import ImportView, Merged, merge_imports
from ttv.ledger import LedgerPlan, plan
from ttv.metrics import EngineMetrics
from ttv.models import (
    AssetInput,
    ClusterPod,
    CounterSample,
    Decision,
    Demand,
    KubeSnapshot,
    Reason,
    ServerScanServer,
    SourceStatus,
    ThanosSnapshot,
)
from ttv.networks import (
    ClusterPower,
    PowerRow,
    attribute_gpus,
    cluster_network,
    power_rows,
    site_networks,
)
from ttv.pricing.catalog import canonical_gpu_model
from ttv.pricing.importer import PresentPricing
from ttv.scan_log import power_lines, waste_lines, workload_lines
from ttv.sources.http import SourceError
from ttv.sources.pod_metrics import MetricsTarget, PodMetricsRead
from ttv.sources.serverscan import ServerScanError, ServerScanFetch
from ttv.store import (
    AssetRow,
    KnownAsset,
    LedgerState,
    Milestone,
    PostgresStore,
    ServingHour,
    WorkloadRow,
)

log = structlog.get_logger(__name__)
HOURLY_KEEP = timedelta(days=35)  # serving_hourly: five weeks of requests and tokens per hour


class ServerScanFetcher(Protocol):
    """What the engine needs from the server-scan source."""

    async def fetch(self, now: datetime) -> ServerScanFetch:
        """
        Fetch the current server-scan view.

        Args:
            now (datetime): Scan time.

        Returns:
            ServerScanFetch: The fetch result.
        """
        ...


class KubeFetcher(Protocol):
    """What the engine needs from a cluster's kube API source."""

    async def fetch(self, now: datetime) -> KubeSnapshot:
        """
        Read the cluster.

        Args:
            now (datetime): Scan time.

        Returns:
            KubeSnapshot: A complete read.
        """
        ...

    async def aclose(self) -> None:
        """Release connections."""
        ...


class ThanosFetcher(Protocol):
    """What the engine needs from a cluster's Thanos source."""

    async def fetch(self, now: datetime) -> ThanosSnapshot:
        """
        Query the cluster's Thanos querier.

        Args:
            now (datetime): Scan time.

        Returns:
            ThanosSnapshot: A complete read.
        """
        ...

    async def aclose(self) -> None:
        """Release connections."""
        ...


class PodMetricsFetcher(Protocol):
    """What the engine needs from a cluster's vLLM pod-metrics source (ADR-0009)."""

    async def fetch(self, targets: Sequence[MetricsTarget]) -> PodMetricsRead:
        """
        Read each target pod's request counter through the kube API pod proxy.

        Args:
            targets (Sequence[MetricsTarget]): Pods and ports to read.

        Returns:
            PodMetricsRead: Values, per-pod failures, and whether access was denied.
        """
        ...

    async def aclose(self) -> None:
        """Release connections."""
        ...


class HandoffFetcher(Protocol):
    """What the engine needs to read another network's exported results (ADR-0012)."""

    async def fetch(self, now: datetime) -> Handoff:
        """
        Read the other network's latest results.

        Args:
            now (datetime): Scan time.

        Returns:
            Handoff: A complete read.
        """
        ...

    async def aclose(self) -> None:
        """Release connections."""
        ...


@dataclass
class ImportSource:
    """
    Another network whose results this install imports (ADR-0012).

    Attributes:
        conn (ImportConnection): Its configuration.
        fetcher (HandoffFetcher): The read.
        last (Handoff | None): Last good results (kept through short outages).
        changed_at (datetime | None): When, by this install's clock, `observed_at` last moved.
    """

    conn: ImportConnection
    fetcher: HandoffFetcher
    last: Handoff | None = None
    changed_at: datetime | None = None


@dataclass
class ClusterSources:
    """
    The read-only sources of one observed target cluster.

    Attributes:
        conn (ClusterConnection): Its configuration.
        kube (KubeFetcher): Kube API source.
        thanos (ThanosFetcher): Thanos source.
        pod_metrics (PodMetricsFetcher | None): vLLM pod-metrics source; None reads no counter.
        last_kube (KubeSnapshot | None): Last good kube read (kept through short outages).
        last_thanos (ThanosSnapshot | None): Last good Thanos read.
    """

    conn: ClusterConnection
    kube: KubeFetcher
    thanos: ThanosFetcher
    pod_metrics: PodMetricsFetcher | None = None
    last_kube: KubeSnapshot | None = None
    last_thanos: ThanosSnapshot | None = None


@dataclass
class ScanReport:
    """
    What one scan did, for logs, `/readyz` and `/explain`.

    Attributes:
        scan_id (int): Scan id (0 without a database).
        status (str): `ok`, `partial`, `failed` or `dry_run`.
        started_at (datetime): Scan time.
        finished_at (datetime): End time.
        decisions (dict[str, Decision]): Decisions by asset id.
        servers (dict[str, ServerScanServer]): server-scan record by asset id.
        coverage (dict[str, Any]): Counts of what was and was not classified.
        plan_counts (dict[str, int]): Opens, closes and refreshes planned.
        errors (list[str]): Error summaries.
    """

    scan_id: int
    status: str
    started_at: datetime
    finished_at: datetime
    decisions: dict[str, Decision] = field(default_factory=dict)
    servers: dict[str, ServerScanServer] = field(default_factory=dict)
    coverage: dict[str, Any] = field(default_factory=dict)
    plan_counts: dict[str, int] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


class Engine:
    """Runs scans; holds the last good server-scan fetch so a short outage changes nothing."""

    def __init__(
        self,
        *,
        policy: Policy,
        source: ServerScanFetcher,
        store: PostgresStore | None,
        metrics: EngineMetrics,
        dry_run: bool,
        unknown_grace_scans: int,
        tombstone_after: timedelta,
        clusters: Sequence[ClusterSources] = (),
        cluster_timeout: float = 120.0,
        pricing: PresentPricing | None = None,
        power_history: timedelta = timedelta(days=400),
        scan_log: bool = True,
        network: str | None = None,
        exporter: ExportCollector | None = None,
        imports: Sequence[ImportSource] = (),
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """
        Configure the engine.

        Args:
            policy (Policy): Business policy.
            source (ServerScanFetcher): server-scan source.
            store (PostgresStore | None): Ledger; None classifies only (no database).
            metrics (EngineMetrics): Gauges to update.
            dry_run (bool): Classify and plan but never write the ledger.
            unknown_grace_scans (int): Failed scans before a source's assets turn UNKNOWN.
            tombstone_after (timedelta): Absence from complete listings before an asset is retired.
            clusters (Sequence[ClusterSources]): Observed target clusters.
            cluster_timeout (float): Deadline for each cluster source read, in seconds.
            pricing (PresentPricing | None): Present-day snapshot; None prices nothing.
            power_history (timedelta): How long GPU power readings are kept (ADR-0010).
            scan_log (bool): Log each workload, power per network and waste per network every
                scan (ADR-0011).
            network (str | None): This install's network (`TTV_NETWORK`, ADR-0012).
            exporter (ExportCollector | None): Publishes each scan's results for another network.
            imports (Sequence[ImportSource]): Other networks whose results this scan adds.
            clock (Callable[[], datetime]): Time source (tests inject one).
        """
        self.policy = policy
        self.source = source
        self.store = store
        self.metrics = metrics
        self.dry_run = dry_run or store is None
        self.grace = unknown_grace_scans
        self.tombstone_after = tombstone_after
        self.clock = clock
        self.clusters = list(clusters)
        self.cluster_timeout = cluster_timeout
        self.pricing = pricing
        self.power_history = power_history
        self.scan_log = scan_log
        self.network = network
        self.exporter = exporter
        self.imports = list(imports)
        self._fresh_thanos: dict[str, ThanosSnapshot] = {}
        self.last_fetch: ServerScanFetch | None = None
        self.last_report: ScanReport | None = None
        self._failed: dict[str, int] = defaultdict(int)
        self.history = CounterHistory(policy.serving.demand_window + timedelta(hours=1))
        self._history_loaded = False

    async def run_once(self) -> ScanReport:
        """
        Run one complete scan.

        Returns:
            ScanReport: What the scan saw and did.
        """
        started = time.monotonic()
        now = self.clock()
        errors: list[str] = []
        store = self.store
        scan_id = await store.begin_scan("engine", now, dry_run=self.dry_run) if store else 0
        if store and not self._history_loaded:
            self.history.add(await store.load_counter_samples(now - self.history.keep))
            self._history_loaded = True

        (fetch, complete), views, reads = await asyncio.gather(
            self._fetch(now, errors),
            self._read_clusters(now, errors),
            asyncio.gather(
                *(
                    self._read(f"import:{i.conn.network}", i.fetcher.fetch(now))
                    for i in self.imports
                )
            ),
        )
        status = await self._record_source(
            SERVERSCAN_SOURCE, complete, now, errors[-1] if errors else None
        )
        assets, conflicts = build_assets(fetch.servers if fetch else ())
        assets, node_conflicts = _node_claims(assets, set(views))
        conflicts = conflicts + node_conflicts
        ctx = ClassifyContext(
            policy=self.policy,
            sources={SERVERSCAN_SOURCE: status},
            unknown_grace_scans=self.grace,
            clusters=views,
            now=now,
        )
        pending_clusters = {
            name
            for name, v in views.items()
            if not v.unreachable and (v.kube is None or v.thanos is None)
        }

        decisions: dict[str, Decision] = {}
        servers: dict[str, ServerScanServer] = {}
        carry: set[str] = set()
        coverage: Counter[str] = Counter()
        for asset in assets:
            server = asset.serverscan
            assert server is not None
            servers[asset.asset_id] = server
            n = gpu_count(server)
            if (
                server.lifecycle_state == "INSTALLED"
                and server.cluster_name in pending_clusters
                and n
            ):
                coverage["carried_cluster_pending"] += 1
                carry.add(asset.asset_id)
            elif n is None:
                coverage["gpu_inventory_unread"] += 1
                carry.add(asset.asset_id)
            elif n == 0:
                coverage["no_gpus"] += 1
                decisions[asset.asset_id] = _empty(asset.asset_id, self.policy)
            else:
                coverage["gpu_assets"] += 1
                decisions[asset.asset_id] = classify(asset, ctx)
        pending = len(fetch.pending_detail_ids) if fetch else 0
        coverage["pending_detail"] = pending

        state = await store.load_state() if store else LedgerState([], {}, {})
        fresh_complete = complete and fetch is not None and fetch is self.last_fetch
        known_assets = await store.load_asset_networks() if store else {}
        imported = merge_imports(
            await self._import_views(reads, _cluster_names(decisions, self.clusters), now, errors),
            local=set(decisions) | carry,
            known=known_assets,
            grace=self.grace,
            now=now,
            policy_version=self.policy.policy_version,
        )
        conflicts = conflicts + imported.conflicts
        everything = decisions | imported.decisions
        ledger_plan = plan(
            now=now,
            decisions=everything,
            open_intervals=state.open_intervals,
            last_stage=state.last_stage,
            known_assets=set(state.last_observed),
            vanished=self._retired(
                state, known_assets, imported, set(decisions) | carry, fresh_complete, pending, now
            ),
        )
        workloads = _workload_rows(decisions)
        found, power = self._networks_and_power(now)
        self._publish(
            now,
            fresh_complete and pending == 0,
            decisions,
            servers,
            carry,
            workloads,
            power,
            await self._own_hours(now),
        )
        workloads += imported.workloads
        power += imported.power
        if store and imported.serving_hours:  # operating state: dry run too (ADR-0012, 0.14.0)
            await store.record_serving_hours(
                imported.serving_hours, now=now, prune_before=now - HOURLY_KEEP
            )
        known = (
            (await store.load_cluster_networks() if store else {})
            | {c: n for c, (n, _) in found.items()}
            | imported.clusters
        )
        sites = site_networks(servers.values(), known)
        asset_nets = {a: self.network for a in decisions if self.network} | imported.members
        if store and not self.dry_run:
            gpu_ids = {a for a, d in everything.items() if d.buckets}
            await store.apply(
                scan_id,
                ledger_plan,
                assets=[
                    _asset_row(a, servers[a]) if a in servers else imported.assets[a]
                    for a in sorted(gpu_ids)
                    if a in servers or a in imported.assets
                ],
                milestones=[
                    m
                    for a in sorted(gpu_ids)
                    for m in _all_milestones(a, servers, everything, imported, now)
                ],
                conflicts=conflicts,
                resolve_missing_conflicts=fresh_complete,
                now=now,
                gpu_aliases=_aliases(everything),
                workloads=workloads,
            )
            await self._record_networks(
                store,
                now,
                found | {c: (n, "import") for c, n in imported.clusters.items()},
                sites if fresh_complete else None,
                power,
                known,
                {
                    a: (n, "import" if a in imported.members else "local")
                    for a, n in asset_nets.items()
                },
            )
        if self.scan_log:
            self._log_scan(scan_id, workloads, everything, servers, known, sites, power, asset_nets)

        coverage["cluster_sources_failed"] = sum(
            1 for e in errors if e.startswith(("kube:", "thanos:"))
        )
        coverage["imported_assets"] = len(imported.decisions)
        coverage["import_stale_assets"] = sum(imported.stale.values())
        status_text = (
            "dry_run"
            if self.dry_run
            else ("ok" if complete and not errors and pending == 0 else "partial")
        )
        if fetch is None:
            status_text = "failed"
        finished = self.clock()
        report = ScanReport(
            scan_id=scan_id,
            status=status_text,
            started_at=now,
            finished_at=finished,
            decisions=everything,
            servers=servers,
            coverage=dict(coverage) | {"conflicts": len(conflicts)},
            plan_counts=_counts(ledger_plan),
            errors=errors,
        )
        if store:
            await store.finish_scan(
                scan_id, status=status_text, now=finished, coverage=report.coverage, errors=errors
            )
        self._update_metrics(
            report, decisions, conflicts, complete, time.monotonic() - started, errors
        )
        self.last_report = report
        log.info(
            "scan.done",
            scan_id=scan_id,
            status=status_text,
            **report.plan_counts,
            **report.coverage,
        )
        return report

    async def _fetch(self, now: datetime, errors: list[str]) -> tuple[ServerScanFetch | None, bool]:
        """
        Fetch server-scan, falling back to the last good fetch on failure.

        Args:
            now (datetime): Scan time.
            errors (list[str]): Collects error summaries.

        Returns:
            tuple[ServerScanFetch | None, bool]: Fetch to classify; whether it was complete.
        """
        try:
            fetch = await self.source.fetch(now)
        except ServerScanError as exc:
            errors.append(f"serverscan: {exc}")
            log.warning("serverscan.fetch_failed", error=str(exc))
            return self.last_fetch, False
        self.last_fetch = fetch
        return fetch, fetch.listing_complete

    async def _record_source(
        self, name: str, ok: bool, now: datetime, error: str | None
    ) -> SourceStatus:
        """
        Track consecutive failures of one source (in Postgres, or in memory without one).

        Args:
            name (str): Source name, e.g. `serverscan` or `kube:<cluster>`.
            ok (bool): Whether this read was complete.
            now (datetime): Scan time.
            error (str | None): Error summary for a failed read.

        Returns:
            SourceStatus: Health after this scan.
        """
        if self.store:
            return await self.store.record_source(name, ok=ok, now=now, error=error)
        self._failed[name] = 0 if ok else self._failed[name] + 1
        return SourceStatus(name, self._failed[name], now if ok else None)

    async def _read_clusters(self, now: datetime, errors: list[str]) -> dict[str, ClusterView]:
        """
        Read every observed cluster's kube API and Thanos concurrently, each with a deadline.

        A failed read keeps the last good snapshot; the cluster turns unreachable only after
        `unknown_grace_scans` consecutive failures of either source (§20.6).

        Args:
            now (datetime): Scan time.
            errors (list[str]): Collects error summaries.

        Returns:
            dict[str, ClusterView]: One view per observed cluster.
        """
        self._fresh_thanos = {}
        jobs = [self._read(f"kube:{c.conn.name}", c.kube.fetch(now)) for c in self.clusters]
        jobs += [self._read(f"thanos:{c.conn.name}", c.thanos.fetch(now)) for c in self.clusters]
        results = await asyncio.gather(*jobs)
        kube_results, thanos_results = results[: len(self.clusters)], results[len(self.clusters) :]

        failed_by: dict[str, int] = {}
        fresh: dict[str, bool] = {}
        for c, (kube, kube_err), (thanos, thanos_err) in zip(
            self.clusters, kube_results, thanos_results, strict=True
        ):
            if isinstance(kube, KubeSnapshot):
                c.last_kube = kube
            if isinstance(thanos, ThanosSnapshot):
                c.last_thanos = thanos
                self._fresh_thanos[c.conn.name] = thanos
            failed = 0
            for name, err in (
                (f"kube:{c.conn.name}", kube_err),
                (f"thanos:{c.conn.name}", thanos_err),
            ):
                if err:
                    errors.append(err)
                health = await self._record_source(name, err is None, now, err)
                failed = max(failed, health.failed_scans)
            failed_by[c.conn.name] = failed
            fresh[c.conn.name] = isinstance(kube, KubeSnapshot)

        pods = {c.conn.name: self._serving_pods(c) for c in self.clusters}
        reads = await asyncio.gather(
            *(
                self._read_pod_metrics(c, pods[c.conn.name][1] if fresh[c.conn.name] else [])
                for c in self.clusters
            )
        )
        views: dict[str, ClusterView] = {}
        for c, (values, error, attempted) in zip(self.clusters, reads, strict=True):
            if attempted:
                await self._record_source(f"vllm:{c.conn.name}", error is None, now, error)
            serving, counted = pods[c.conn.name]
            demand = await self._serving_demand(c, serving, counted, values, now)
            views[c.conn.name] = build_cluster_view(
                c.conn.name,
                c.last_kube,
                c.last_thanos,
                unreachable=failed_by[c.conn.name] >= self.grace,
                reservation_namespaces=c.conn.reservation_namespaces,
                demand=demand,
            )
        return views

    def _networks_and_power(
        self, now: datetime
    ) -> tuple[dict[str, tuple[str, str]], list[PowerRow]]:
        """
        This scan's cluster networks and GPU power rows, from fresh Thanos reads only (ADR-0010).

        Args:
            now (datetime): Scan time.

        Returns:
            tuple[dict[str, tuple[str, str]], list[PowerRow]]: Cluster → `(network, source)`
                where one is known now, and the power rows.
        """
        inputs = [
            ClusterPower(
                c.conn.name,
                _own_network(snapshot, c.conn.network or self.network),
                frozenset(clean_hostname(n.name) or n.name for n in c.last_kube.nodes)
                if c.last_kube
                else None,
            )
            for c in self.clusters
            if (snapshot := self._fresh_thanos.get(c.conn.name)) is not None
        ]
        gpus = attribute_gpus(inputs)
        networks: dict[str, tuple[str, str]] = {}
        for c in self.clusters:
            configured = c.conn.network or self.network
            found = cluster_network(configured, gpus.get(c.conn.name, {}).values())
            if found:
                networks[c.conn.name] = found
        return networks, power_rows(now, gpus)

    async def _import_views(
        self,
        reads: Sequence[tuple[Any, str | None]],
        local_clusters: set[str],
        now: datetime,
        errors: list[str],
    ) -> list[ImportView]:
        """
        Check each import read (fresh, no cluster name of this network) and track its health.

        A read whose sender's scan time has not moved for `max_age` (by this install's clock,
        so clocks that differ between networks do not matter) counts as failed.

        Args:
            reads (Sequence[tuple[Any, str | None]]): `(handoff or None, error)` per import.
            local_clusters (set[str]): Cluster names this network uses.
            now (datetime): Scan time.
            errors (list[str]): Collects error summaries.

        Returns:
            list[ImportView]: One view per import.
        """
        views: list[ImportView] = []
        for imp, (read, error) in zip(self.imports, reads, strict=True):
            name = f"import:{imp.conn.network}"
            handoff = read if isinstance(read, Handoff) else None
            if handoff is not None:
                clash = sorted(handoff.clusters() & local_clusters)
                if clash:
                    handoff = None
                    error = (
                        f"{name}: cluster names also used in this network: {', '.join(clash)}; "
                        "the pages key clusters by name (ADR-0012)"
                    )
                elif (
                    imp.last is None
                    or imp.changed_at is None
                    or (handoff.observed_at != imp.last.observed_at)
                ):
                    imp.changed_at = now
                elif now - imp.changed_at > imp.conn.max_age:
                    handoff = None
                    error = (
                        f"{name}: results unchanged since {imp.last.observed_at.isoformat()} "
                        f"for over {imp.conn.max_age}; is gpu-ttv in {imp.conn.network} scanning?"
                    )
                if error:
                    log.warning("import.refused", source=name, error=error)
            if handoff is not None:
                imp.last = handoff
            if error:
                errors.append(error)
            health = await self._record_source(name, error is None, now, error)
            views.append(
                ImportView(
                    imp.conn.network, handoff or imp.last, handoff is not None, health.failed_scans
                )
            )
        return views

    def _retired(
        self,
        state: LedgerState,
        known: Mapping[str, KnownAsset],
        imported: Merged,
        listed: set[str],
        fresh_complete: bool,
        pending: int,
        now: datetime,
    ) -> dict[str, datetime]:
        """
        Servers to retire: each network's own, only from its own complete listing.

        Args:
            state (LedgerState): Ledger state with last observations.
            known (Mapping[str, KnownAsset]): Recorded server networks.
            imported (Merged): What the imports added (with their complete listings).
            listed (set[str]): Servers this install's server-scan lists.
            fresh_complete (bool): This install's listing is fresh and complete.
            pending (int): Detail fetches still pending.
            now (datetime): Scan time.

        Returns:
            dict[str, datetime]: Servers to retire, with their last observation time.
        """

        def of(network: str) -> set[str]:
            """
            Servers recorded as another network's.

            Args:
                network (str): The network.

            Returns:
                set[str]: Their ids.
            """
            return {a for a, k in known.items() if k.source == "import" and k.network == network}

        foreign = {a for a, k in known.items() if k.source == "import"} | set(imported.members)
        out: dict[str, datetime] = {}
        if fresh_complete and pending == 0:
            out |= self._vanished(state, listed | foreign, now)
        for network, theirs in imported.listed.items():
            ours = of(network) - listed
            out |= {a: last for a, last in self._vanished(state, theirs, now).items() if a in ours}
        return out

    def _publish(
        self,
        now: datetime,
        listing_complete: bool,
        decisions: Mapping[str, Decision],
        servers: Mapping[str, ServerScanServer],
        carry: set[str],
        workloads: Sequence[WorkloadRow],
        power: Sequence[PowerRow],
        hours: Sequence[ServingHour],
    ) -> None:
        """
        Publish this network's own results as `ttv_export_*` metrics (ADR-0012), dry run included.

        Args:
            now (datetime): Scan time.
            listing_complete (bool): The server-scan listing is fresh and complete.
            decisions (Mapping[str, Decision]): This network's decisions.
            servers (Mapping[str, ServerScanServer]): Their server-scan records.
            carry (set[str]): Listed servers not classified this scan.
            workloads (Sequence[WorkloadRow]): This network's workloads.
            power (Sequence[PowerRow]): This network's power rows.
            hours (Sequence[ServingHour]): This network's served models' recent full hours.
        """
        if self.exporter is None:
            return
        self.exporter.publish(
            Handoff(
                observed_at=now,
                listing_complete=listing_complete,
                dry_run=self.dry_run,
                assets={a: _asset_row(a, servers[a]) for a in decisions},
                decisions=dict(decisions),
                carried=frozenset(carry),
                milestones=tuple(
                    m
                    for a in sorted(decisions)
                    for m in _milestones(a, servers[a], decisions[a], now)
                    if m.milestone != "first_seen"
                ),
                workloads=tuple(workloads),
                power=tuple(power),
                serving_hours=tuple(hours),
            )
        )

    async def _own_hours(self, now: datetime) -> list[ServingHour]:
        """
        This network's own clusters' last `EXPORT_HOURS` full hours, when it exports (ADR-0012).

        Args:
            now (datetime): Scan time.

        Returns:
            list[ServingHour]: The rows; imported clusters' rows are never sent back.
        """
        if self.exporter is None or not self.store:
            return []
        own = {c.conn.name for c in self.clusters}
        since = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=EXPORT_HOURS)
        return [h for h in await self.store.load_serving_hours(since) if h.cluster in own]

    async def _record_networks(
        self,
        store: PostgresStore,
        now: datetime,
        networks: Mapping[str, tuple[str, str]],
        sites: Mapping[str, str] | None,
        power: Sequence[PowerRow],
        known: Mapping[str, str],
        assets: Mapping[str, tuple[str, str]],
    ) -> None:
        """
        Write networks, GPU power and its cards' idle floors (writing scans only, ADR-0010/12).

        Args:
            store (PostgresStore): The database.
            now (datetime): Scan time.
            networks (Mapping[str, tuple[str, str]]): Cluster → `(network, source)` found now.
            sites (Mapping[str, str] | None): Site networks; None (an incomplete server-scan
                listing) keeps the recorded ones.
            power (Sequence[PowerRow]): This scan's power rows.
            known (Mapping[str, str]): Every cluster's network, recorded or found now.
            assets (Mapping[str, tuple[str, str]]): Server → `(network, local|import)`.
        """
        await store.record_networks_and_power(
            clusters=networks,
            sites=sites,
            power=power,
            prune_before=now - self.power_history,
            now=now,
            assets=assets,
            floors={m: self.policy.power.idle_floor(m) for m in {r.gpu_model for r in power}},
        )
        log.info(
            "networks",
            clusters={c: n for c, (n, _) in sorted(networks.items())},
            unknown=sorted(c.conn.name for c in self.clusters if c.conn.name not in known),
            sites=len(sites) if sites is not None else None,
            servers=dict(Counter(n for n, _ in assets.values())),
            power_rows=len(power),
        )

    def _log_scan(
        self,
        scan_id: int,
        workloads: Sequence[WorkloadRow],
        decisions: Mapping[str, Decision],
        servers: Mapping[str, ServerScanServer],
        networks: Mapping[str, str],
        sites: Mapping[str, str],
        power: Sequence[PowerRow],
        assets: Mapping[str, str],
    ) -> None:
        """
        Log each workload's requests and GPU use, power per network and card, and waste per network.

        Written every scan, dry run included, for log forwarding (ADR-0011).

        Args:
            scan_id (int): This scan.
            workloads (Sequence[WorkloadRow]): This scan's workloads.
            decisions (Mapping[str, Decision]): This scan's decisions by asset id.
            servers (Mapping[str, ServerScanServer]): Their server-scan records.
            networks (Mapping[str, str]): Cluster → network.
            sites (Mapping[str, str]): Site → network.
            power (Sequence[PowerRow]): This scan's power rows.
            assets (Mapping[str, str]): Server → its own network.
        """
        for line in workload_lines(workloads, networks):
            log.info("scan.workload", scan_id=scan_id, **line)
        for line in power_lines(power, networks):
            log.info("scan.power", scan_id=scan_id, **line)
        for line in waste_lines(decisions, servers, networks, sites, assets):
            log.info("scan.waste", scan_id=scan_id, **line)

    def _serving_pods(self, c: ClusterSources) -> tuple[list[ClusterPod], list[ClusterPod]]:
        """
        A cluster's GPU-holding pods of served models, and those whose counters are read.

        Args:
            c (ClusterSources): The cluster.

        Returns:
            tuple[list[ClusterPod], list[ClusterPod]]: All serving pods, and the Running ones
            outside `skip_roles` (prefill pods count each request again).
        """
        if c.last_kube is None:
            return [], []
        rules = self.policy.serving
        serving = [
            p
            for p in c.last_kube.pods
            if p.gpus > 0
            and p.namespace not in c.conn.reservation_namespaces
            and is_serving_pod(p, self.policy)
        ]
        counted = [
            p
            for p in serving
            if p.phase == "Running" and p.labels.get(rules.role_label) not in rules.skip_roles
        ]
        return serving, counted

    async def _read_pod_metrics(
        self, c: ClusterSources, pods: Sequence[ClusterPod]
    ) -> tuple[dict[PodKey, tuple[float, float | None]], str | None, bool]:
        """
        Read the pods' counters within the cluster deadline; network only, no database.

        Args:
            c (ClusterSources): The cluster.
            pods (Sequence[ClusterPod]): Running serving pods to read.

        Returns:
            tuple[dict[PodKey, tuple[float, float | None]], str | None, bool]: Request and token
            counters by `(namespace, pod)` (failed pods absent), an error for the
            `vllm:<cluster>` source, and whether a read was attempted.
        """
        if c.pod_metrics is None or not pods:
            return {}, None, False
        port = self.policy.serving.metrics_port
        targets = [MetricsTarget(p.namespace, p.name, port or p.metrics_port or 8000) for p in pods]
        name = f"vllm:{c.conn.name}"
        read, error = await self._read(name, c.pod_metrics.fetch(targets))
        values: dict[PodKey, tuple[float, float | None]] = {}
        if isinstance(read, PodMetricsRead):
            values = {k: (v, read.tokens.get(k)) for k, v in read.values.items()}
            if read.permission_denied:
                error = f"{name}: permission denied; grant get on pods/proxy (gpu-cluster-rbac)"
            elif not values:
                error = f"{name}: no pod's counter could be read ({len(read.failed)} failed)"
        return values, error, True

    async def _serving_demand(
        self,
        c: ClusterSources,
        serving: Sequence[ClusterPod],
        counted: Sequence[ClusterPod],
        values: dict[PodKey, tuple[float, float | None]],
        now: datetime,
    ) -> dict[str, Demand]:
        """
        Keep this scan's counter readings and work out each served model's demand (ADR-0009).

        Readings go to the in-memory history and, also in dry run, to Postgres. A counted pod
        with no reading this scan makes its deployment's windows incomplete.

        Args:
            c (ClusterSources): The cluster.
            serving (Sequence[ClusterPod]): Its serving pods.
            counted (Sequence[ClusterPod]): The ones whose counters were to be read.
            values (dict[PodKey, tuple[float, float | None]]): Request and token counters
                read this scan.
            now (datetime): Scan time.

        Returns:
            dict[str, Demand]: Demand by `holder_ref`; a deployment with no reading is absent.
        """
        rules = self.policy.serving
        samples = [
            CounterSample(
                cluster=c.conn.name,
                namespace=p.namespace,
                pod=p.name,
                holder_ref=holder_ref(p),
                observed_at=now,
                value=values[(p.namespace, p.name)][0],
                pod_started_at=p.started_at,
                restarts=p.restarts,
                tokens=values[(p.namespace, p.name)][1],
            )
            for p in counted
            if (p.namespace, p.name) in values
        ]
        self.history.add(samples)
        self.history.prune(now)
        if self.store:
            await self.store.record_counter_samples(samples, prune_before=now - self.history.keep)

        await self._record_last_hour(c, serving, now)
        pods_of: dict[str, list[PodKey]] = defaultdict(list)
        for p in counted:
            pods_of[holder_ref(p)].append((p.namespace, p.name))
        out: dict[str, Demand] = {}
        for ref in sorted({holder_ref(p) for p in serving}):
            keys = pods_of.get(ref, [])
            demand = holder_demand(
                self.history.for_holder(c.conn.name, ref),
                now=now,
                window=rules.demand_window,
                recent=rules.recent_window,
                read=[k for k in keys if k in values],
                unreadable=[k for k in keys if k not in values],
            )
            if demand is not None:
                out[ref] = demand
        return out

    async def _record_last_hour(
        self, c: ClusterSources, serving: Sequence[ClusterPod], now: datetime
    ) -> None:
        """
        Write each served deployment's counts for the last full clock hour (ADR-0009, 0.12.0).

        Every scan rewrites the same hour, so the row settles once the hour's readings are in.

        Args:
            c (ClusterSources): The cluster.
            serving (Sequence[ClusterPod]): Its serving pods now.
            now (datetime): Scan time.
        """
        if not self.store:
            return
        end = now.replace(minute=0, second=0, microsecond=0)
        start = end - timedelta(hours=1)
        gpus: Counter[str] = Counter()
        for p in serving:
            gpus[holder_ref(p)] += p.gpus
        rows = []
        for ref in self.history.holders(c.conn.name):
            got = hour_count(self.history.for_holder(c.conn.name, ref), start, end)
            if got is not None and (got.complete or got.requests > 0):  # else nothing is known
                rows.append(ServingHour(c.conn.name, ref, start, got.requests, got.tokens,
                                        gpus[ref], got.complete))  # fmt: skip
        await self.store.record_serving_hours(rows, now=now, prune_before=now - HOURLY_KEEP)

    async def _read(self, name: str, job: Any) -> tuple[Any, str | None]:
        """
        Await one cluster source read with the cluster deadline; never raises.

        Args:
            name (str): Source name.
            job (Any): The awaitable fetch.

        Returns:
            tuple[Any, str | None]: The snapshot, or None with an error summary.
        """
        try:
            return await asyncio.wait_for(job, timeout=self.cluster_timeout), None
        except TimeoutError:
            message = f"{name}: deadline of {self.cluster_timeout:.0f}s exceeded"
        except SourceError as exc:
            message = str(exc)
        except Exception as exc:  # one broken cluster source must not stop the scan
            log.exception("cluster.read_crashed", source=name)
            message = f"{name}: {type(exc).__name__}: {exc}"
        log.warning("cluster.read_failed", source=name, error=message)
        return None, message

    def _vanished(
        self, state: LedgerState, present: set[str], now: datetime
    ) -> dict[str, datetime]:
        """
        Assets missing from a complete listing for longer than the tombstone period.

        Args:
            state (LedgerState): Ledger state with last observations.
            present (set[str]): Assets in this listing.
            now (datetime): Scan time.

        Returns:
            dict[str, datetime]: Assets to retire, with their last observation time.
        """
        return {
            asset_id: last
            for asset_id, last in state.last_observed.items()
            if asset_id not in present and now - last > self.tombstone_after
        }

    def _update_metrics(
        self,
        report: ScanReport,
        local: Mapping[str, Decision],
        conflicts: list[IdentityConflict],
        complete: bool,
        duration: float,
        errors: list[str],
    ) -> None:
        """
        Publish this scan's gauges; GPU gauges count this network's own servers only.

        Args:
            report (ScanReport): The scan.
            local (Mapping[str, Decision]): This network's own decisions (imports excluded, so
                summing `ttv_gpus` across networks never counts a server twice).
            conflicts (list[IdentityConflict]): Conflicts seen.
            complete (bool): Whether the server-scan fetch was complete.
            duration (float): Seconds taken.
            errors (list[str]): Error summaries, each prefixed with its source name.
        """
        failed = [] if complete else [(SERVERSCAN_SOURCE, "api")]
        for error in errors:
            source, _, rest = error.partition(":")
            if source in ("kube", "thanos", "import"):
                failed.append((source, rest.split(":", 1)[0]))
        self.metrics.observe_decisions(local, report.servers)
        priced = self.pricing.priced if self.pricing else frozenset()
        self.metrics.observe_unpriced(local, lambda raw: canonical_gpu_model(raw) in priced)
        self.metrics.observe_scan(
            kind="engine",
            complete=complete and report.status in ("ok", "dry_run"),
            finished_at=report.finished_at.timestamp(),
            duration=duration,
            conflicts=len(conflicts),
            unread=report.coverage.get("gpu_inventory_unread", 0),
            pending=report.coverage.get("pending_detail", 0),
            dry_run=self.dry_run,
            failed_sources=failed,
        )


def _own_network(snapshot: ThanosSnapshot, network: str | None) -> ThanosSnapshot:
    """
    Drop GPUs labelled with another network from a cluster's power readings (ADR-0012).

    Args:
        snapshot (ThanosSnapshot): The cluster's Thanos read.
        network (str | None): The cluster's network; None keeps every reading.

    Returns:
        ThanosSnapshot: The read without the other network's GPUs.
    """
    if network is None:
        return snapshot
    return dataclasses.replace(
        snapshot,
        gpu_power_now={
            u: r for u, r in snapshot.gpu_power_now.items() if r.network in ("", network)
        },
    )


def _cluster_names(
    decisions: Mapping[str, Decision], clusters: Sequence[ClusterSources]
) -> set[str]:
    """
    Every cluster name this network uses: its configured clusters and those its servers name.

    Args:
        decisions (Mapping[str, Decision]): This network's decisions.
        clusters (Sequence[ClusterSources]): Its configured clusters.

    Returns:
        set[str]: The names.
    """
    names = {c.conn.name for c in clusters}
    for d in decisions.values():
        for b in d.buckets:
            for n in (b.cluster, b.evidence.get("cluster"), b.evidence.get("cluster_name")):
                if isinstance(n, str) and n:
                    names.add(n)
    return names


def _all_milestones(
    asset_id: str,
    servers: Mapping[str, ServerScanServer],
    decisions: Mapping[str, Decision],
    imported: Merged,
    now: datetime,
) -> list[Milestone]:
    """
    A server's first-time facts: from its server-scan record here, or from its import.

    Args:
        asset_id (str): The server.
        servers (Mapping[str, ServerScanServer]): This network's server-scan records.
        decisions (Mapping[str, Decision]): This scan's decisions, imports included.
        imported (Merged): What the imports added.
        now (datetime): Scan time.

    Returns:
        list[Milestone]: The facts; an imported server's `first_seen` is its first import here.
    """
    if asset_id in servers:
        return _milestones(asset_id, servers[asset_id], decisions[asset_id], now)
    return [
        Milestone(
            asset_id,
            "first_seen",
            now,
            lower_bound=True,
            evidence={"source": "ttv-engine", "network": imported.members.get(asset_id)},
        ),
        *(m for m in imported.milestones if m.asset_id == asset_id),
    ]


def _empty(asset_id: str, policy: Policy) -> Decision:
    """
    A decision with no GPUs, which closes any intervals the asset still has open.

    Args:
        asset_id (str): Asset id.
        policy (Policy): Active policy.

    Returns:
        Decision: An empty decision.
    """
    return Decision(
        asset_id,
        0,
        (),
        ("no GPUs in inventory",),
        {},
        policy.policy_version,
    )


def _aliases(decisions: dict[str, Decision]) -> dict[str, str | None]:
    """
    Canonical names of the raw GPU models in this scan's buckets, for `gpu_model_aliases`.

    Args:
        decisions (dict[str, Decision]): Decisions by asset id.

    Returns:
        dict[str, str | None]: Raw model → canonical name (None: unidentified).
    """
    raw = {b.gpu_model for d in decisions.values() for b in d.buckets if b.gpu_model}
    return {model: canonical_gpu_model(model) for model in raw}


def _asset_row(asset_id: str, s: ServerScanServer) -> AssetRow:
    """
    Describe an asset from its server-scan record.

    Args:
        asset_id (str): Asset id.
        s (ServerScanServer): Its record.

    Returns:
        AssetRow: The row to upsert.
    """
    models = Counter(s.gpu_models or ())
    return AssetRow(
        asset_id=asset_id,
        vendor=s.vendor,
        serial=s.serial_normalized,
        system_uuid=s.system_uuid,
        name=s.name,
        model=s.model,
        site=s.site_id,
        gpu_model=models.most_common(1)[0][0] if models else None,
        gpu_count=None if s.gpu_models is None else len(s.gpu_models),
        source=s.source_provider,
        aliases={"serverscan_id": s.id, "serverscan_name": s.name},
    )


def _node_claims(
    assets: list[AssetInput], observed: set[str]
) -> tuple[list[AssetInput], list[IdentityConflict]]:
    """
    Mark assets that claim the same node of an observed cluster as conflicting (§5).

    Args:
        assets (list[AssetInput]): Assets from server-scan.
        observed (set[str]): Observed cluster names.

    Returns:
        tuple[list[AssetInput], list[IdentityConflict]]: Assets (claimants marked) and the
        `NODE_CLAIM` conflicts.
    """
    claims: dict[str, list[str]] = defaultdict(list)
    for asset in assets:
        s = asset.serverscan
        if s and s.lifecycle_state == "INSTALLED" and s.cluster_name in observed:
            name = clean_hostname(s.reported_name or s.name)
            if name:
                claims[f"{s.cluster_name}/{name}"].append(asset.asset_id)
    shared = {key: ids for key, ids in claims.items() if len(ids) > 1}
    if not shared:
        return assets, []
    by_asset = {a: key for key, ids in shared.items() for a in ids}
    marked = [
        dataclasses.replace(
            a,
            conflict=a.conflict
            or f"node {by_asset[a.asset_id]} also claimed by "
            + ", ".join(i for i in shared[by_asset[a.asset_id]] if i != a.asset_id),
        )
        if a.asset_id in by_asset
        else a
        for a in assets
    ]
    conflicts = [IdentityConflict("NODE_CLAIM", k, tuple(sorted(v))) for k, v in shared.items()]
    return marked, conflicts


def _milestones(
    asset_id: str, s: ServerScanServer, decision: Decision, now: datetime
) -> list[Milestone]:
    """
    First-time facts from server-scan and from this scan's classification.

    Args:
        asset_id (str): Asset id.
        s (ServerScanServer): Its server-scan record.
        decision (Decision): Its decision (carries cluster milestones).
        now (datetime): Scan time.

    Returns:
        list[Milestone]: `first_seen`, `in_serverscan` when known, and the decision's facts.
    """
    result = [
        Milestone(asset_id, "first_seen", now, lower_bound=True, evidence={"source": "ttv-engine"})
    ]
    if s.created_at is not None:
        result.append(
            Milestone(
                asset_id,
                "in_serverscan",
                s.created_at,
                lower_bound=False,
                evidence={"source": "serverscan.created_at"},
            )
        )
    for fact in decision.milestones:
        at = fact.at if fact.at is not None and fact.at <= now else now
        result.append(Milestone(asset_id, fact.name, at, fact.lower_bound, dict(fact.evidence)))
    return result


def _counts(ledger_plan: LedgerPlan) -> dict[str, int]:
    """
    Summarise a plan for logs.

    Args:
        ledger_plan (LedgerPlan): The plan.

    Returns:
        dict[str, int]: Opens, closes and refreshes.
    """
    return {
        "opens": len(ledger_plan.opens),
        "closes": len(ledger_plan.closes),
        "refreshes": len(ledger_plan.refreshes),
    }


def _workload_rows(decisions: dict[str, Decision]) -> list[WorkloadRow]:
    """
    Every GPU-holding workload in this scan's buckets, for `workloads_now` (ADR-0009).

    Args:
        decisions (dict[str, Decision]): Decisions by asset id.

    Returns:
        list[WorkloadRow]: One row per (cluster, workload, reason), GPUs summed over nodes.
    """
    rows: dict[tuple[str, str, str], WorkloadRow] = {}
    for d in decisions.values():
        for b in d.buckets:
            if b.holder_ref is None or b.cluster is None or b.reason is Reason.NO_WORKLOAD:
                continue
            e = b.evidence
            key = (b.cluster, b.holder_ref, str(b.reason))
            since = _parse_time(e.get("started_at"))
            busy = e.get("gpu_busy_peak")
            row = rows.get(key)
            if row is None:
                kind = "unresolved" if b.reason is Reason.HOLDER_UNRESOLVED else e.get("kind")
                rows[key] = WorkloadRow(
                    cluster=b.cluster,
                    holder_ref=b.holder_ref,
                    reason=str(b.reason),
                    category=str(b.category),
                    kind=kind if kind in ("serving", "ml") else "unresolved",
                    runai=bool(e.get("runai")),
                    stage=str(b.stage) if b.stage else None,
                    stage_owner=b.stage_owner,
                    gpus=b.gpus,
                    gpu_models=(b.gpu_model,) if b.gpu_model else (),
                    requests_window=e.get("requests"),
                    window_hours=e.get("covered_hours", e.get("window_hours")),
                    window_complete=e.get("complete"),
                    requests_recent=e.get("recent_requests"),
                    recent_hours=e.get("recent_hours"),
                    recent_complete=e.get("recent_complete"),
                    requests_per_gpu_hour=e.get("requests_per_gpu_hour"),
                    gpu_busy_peak=busy,
                    busy_window_hours=e.get("busy_window_hours"),
                    gpu_power_peak=e.get("gpu_power_peak"),
                    gpu_power_avg=e.get("gpu_power_avg"),
                    gpu_power_work_avg=e.get("gpu_power_work_avg"),
                    since=since,
                    tokens_window=e.get("tokens"),
                    tokens_recent=e.get("recent_tokens"),
                    tokens_complete=e.get("tokens_complete"),
                )
                continue
            models = row.gpu_models
            if b.gpu_model and b.gpu_model not in models:
                models = (*models, b.gpu_model)
            peaks = [x for x in (row.gpu_busy_peak, busy) if x is not None]
            powers = [x for x in (row.gpu_power_peak, e.get("gpu_power_peak")) if x is not None]
            starts = [x for x in (row.since, since) if x is not None]
            rows[key] = dataclasses.replace(
                row,
                gpus=row.gpus + b.gpus,
                gpu_models=models,
                gpu_busy_peak=max(peaks) if peaks else None,
                gpu_power_peak=max(powers) if powers else None,
                since=min(starts) if starts else None,
            )
    return [rows[k] for k in sorted(rows)]


def _parse_time(value: Any) -> datetime | None:
    """
    An ISO timestamp from evidence, or None.

    Args:
        value (Any): The evidence value.

    Returns:
        datetime | None: The time.
    """
    return datetime.fromisoformat(value) if isinstance(value, str) else None
