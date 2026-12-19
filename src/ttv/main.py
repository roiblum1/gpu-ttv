"""Entry point: `python -m ttv.main` runs the scan loop and the read API (ADR-0001)."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime, timedelta
from importlib.metadata import PackageNotFoundError, version

import psycopg
import structlog
import uvicorn

from ttv.api import LoopHealth, create_app
from ttv.config import (
    ClusterConnection,
    Policy,
    Settings,
    load_clusters,
    load_imports,
    load_policy,
)
from ttv.engine import ClusterSources, Engine, ImportSource
from ttv.export import ExportCollector
from ttv.logs import configure_logging
from ttv.metrics import EngineMetrics
from ttv.pricing.catalog import canonical_gpu_model
from ttv.pricing.importer import prepare_pricing
from ttv.sources.kube import KubeSource
from ttv.sources.pod_metrics import PodMetricsSource
from ttv.sources.remote import RemoteResults
from ttv.sources.serverscan import DetailCache, InMemoryDetailCache, ServerScanSource
from ttv.sources.thanos import ThanosSource
from ttv.store import MIGRATIONS, PostgresStore

log = structlog.get_logger(__name__)


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    """
    Parse command-line flags; everything else comes from `TTV_*` settings.

    Args:
        argv (list[str] | None): Arguments, or None for sys.argv.

    Returns:
        argparse.Namespace: Parsed flags.
    """
    parser = argparse.ArgumentParser(description="GPU Time-to-Value engine")
    parser.add_argument(
        "--once", action="store_true", help="Run one scan, print its summary and exit."
    )
    parser.add_argument(
        "--print-config",
        action="store_true",
        help="Print effective settings (secrets masked) and policy, then exit.",
    )
    return parser.parse_args(argv)


async def _run(args: argparse.Namespace) -> int:
    """
    Wire the engine from settings and run it.

    Args:
        args (argparse.Namespace): Parsed flags.

    Returns:
        int: Process exit code.
    """
    settings = Settings()
    if not settings.serverscan_url:
        print("TTV_SERVERSCAN_URL is required for ttv-engine", file=sys.stderr)
        return 2
    policy = load_policy(settings.policy_file)
    clusters = load_clusters(settings.clusters_file, policy)
    imports = load_imports(settings.clusters_file, settings.network)
    if args.print_config:
        print(
            json.dumps(
                {
                    "settings": settings.redacted(),
                    "policy": policy.model_dump(mode="json"),
                    "clusters": [c.model_dump(mode="json") for c in clusters],
                    "imports": [i.model_dump(mode="json") for i in imports],
                },
                indent=2,
            )
        )
        return 0

    store = await PostgresStore.connect(settings.database_url) if settings.database_url else None
    cache: DetailCache = store if store else InMemoryDetailCache()
    if store:
        applied = await store.migrate(MIGRATIONS)
        log.info("db.migrated", applied=applied)
        while not await store.try_acquire_leadership():
            log.info("engine.standby", reason="another engine holds the leader lock")
            await asyncio.sleep(settings.scan_interval_seconds)
        await store.sync_objectives(policy)
    now = datetime.now(UTC)
    pricing, imported = await prepare_pricing(
        store.conn if store else None, settings.pricing_dir, settings.pricing_snapshot, now
    )
    log.info(
        "pricing.ready",
        directory=str(settings.pricing_dir),
        imported=imported,
        snapshot=pricing.snapshot_id if pricing else None,
        published=pricing.publication_date.isoformat() if pricing else None,
        selected_by=pricing.source if pricing else None,
        priced_models=sorted(pricing.priced) if pricing else [],
    )
    if pricing is None:
        log.warning("pricing.none", effect="every GPU is reported unpriced; no value is shown")
    if store and not settings.dry_run:
        seen = await store.refresh_gpu_aliases(canonical_gpu_model, now)
        log.info("pricing.aliases_refreshed", raw_models=seen)
        cards = await store.refresh_idle_floors(policy.power.idle_floor, now)
        log.info("power.idle_floors_refreshed", card_models=cards)
        hours = policy.work_hours
        await store.write_work_hours(hours, now)
        log.info(
            "work_hours.written",
            time_zone=hours.timezone,
            start_hour=hours.start,
            end_hour=hours.end,
            days=hours.iso_days,
        )

    source = ServerScanSource(
        settings.serverscan_url,
        token=settings.serverscan_token(),
        ca_bundle=str(settings.ca_bundle) if settings.ca_bundle else None,
        timeout_seconds=settings.http_timeout_seconds,
        detail_ttl=settings.detail_ttl,
        detail_max_per_scan=settings.detail_max_per_scan,
        detail_concurrency=settings.detail_concurrency,
        cache=cache,
    )
    cluster_sources = _cluster_sources(settings, policy, clusters)
    import_sources = [
        ImportSource(i, RemoteResults(i, timeout_seconds=settings.cluster_timeout_seconds))
        for i in imports
    ]
    metrics = EngineMetrics()
    exporter = ExportCollector(_release()) if settings.export else None
    if exporter:
        metrics.registry.register(exporter)
    engine = Engine(
        policy=policy,
        source=source,
        store=store,
        metrics=metrics,
        dry_run=settings.dry_run,
        unknown_grace_scans=settings.unknown_grace_scans,
        tombstone_after=settings.tombstone_after,
        clusters=cluster_sources,
        cluster_timeout=settings.cluster_timeout_seconds,
        pricing=pricing,
        power_history=settings.power_history,
        scan_log=settings.scan_log,
        network=settings.network,
        exporter=exporter,
        imports=import_sources,
    )
    log.info(
        "engine.start",
        dry_run=engine.dry_run,
        policy_version=policy.policy_version,
        database=bool(store),
        network=settings.network,
        export=bool(exporter),
        imports=[i.network for i in imports],
        clusters=[c.conn.name for c in cluster_sources],
        unobserved_targets=sorted(policy.target_clusters - {c.name for c in clusters}),
    )
    try:
        if args.once:
            report = await engine.run_once()
            print(
                json.dumps(
                    {
                        "status": report.status,
                        "plan": report.plan_counts,
                        "coverage": report.coverage,
                        "errors": report.errors,
                    }
                )
            )
            return 0 if report.status != "failed" else 1
        interval = settings.scan_interval_seconds
        health = LoopHealth(stall_after=settings.liveness_stall_after)
        app = create_app(engine, timedelta(seconds=interval), health)
        config = uvicorn.Config(
            app, host=settings.api_host, port=settings.api_port, log_config=None
        )
        server = uvicorn.Server(config)
        await asyncio.gather(server.serve(), _loop(engine, interval, store, health))
        return 0
    finally:
        await source.aclose()
        for c in cluster_sources:
            await c.kube.aclose()
            await c.thanos.aclose()
            if c.pod_metrics:
                await c.pod_metrics.aclose()
        for i in import_sources:
            await i.fetcher.aclose()
        if store:
            await store.close()


def _release() -> str:
    """
    This release's version, for `ttv_export_info`.

    Returns:
        str: The installed package version, or `unknown`.
    """
    try:
        return version("gpu-ttv")
    except PackageNotFoundError:
        return "unknown"


def _cluster_sources(
    settings: Settings, policy: Policy, clusters: list[ClusterConnection]
) -> list[ClusterSources]:
    """
    Build the kube, Thanos and vLLM pod-metrics sources of every configured target cluster.

    Args:
        settings (Settings): Runtime settings (deadlines, concurrency).
        policy (Policy): Policy (the request counter to read and the activity window).
        clusters (list[ClusterConnection]): Configured clusters.

    Returns:
        list[ClusterSources]: One entry per cluster.
    """
    return [
        ClusterSources(
            conn=c,
            kube=KubeSource(
                c,
                timeout_seconds=settings.cluster_timeout_seconds,
                owner_concurrency=settings.owner_lookup_concurrency,
            ),
            thanos=ThanosSource(
                c,
                activity_window=policy.allocated_idle.window,
                timeout_seconds=settings.cluster_timeout_seconds,
                power_window=policy.serving.demand_window,
                now_window=timedelta(seconds=settings.scan_interval_seconds),
                rated_watts=policy.power.rated_watts,
                work_hours=policy.work_hours,
            ),
            pod_metrics=PodMetricsSource(
                c,
                metric=policy.serving.metric,
                excluded_finish_reasons=policy.serving.excluded_finish_reasons,
                token_metric=policy.serving.token_metric,
                # inside the engine's own deadline, so a slow pod fails alone (ADR-0009)
                timeout_seconds=0.8 * settings.cluster_timeout_seconds,
                concurrency=settings.owner_lookup_concurrency,
            ),
        )
        for c in clusters
    ]


async def _loop(
    engine: Engine, interval: int, store: PostgresStore | None, health: LoopHealth
) -> None:
    """
    Scan forever; one failed scan never stops the loop, and a lost database is reconnected.

    Args:
        engine (Engine): The engine.
        interval (int): Seconds between scan starts.
        store (PostgresStore | None): The ledger, checked before each scan and after a crash.
        health (LoopHealth): Where the loop reports progress and waits to the probes.
    """
    while True:
        loop_start = asyncio.get_running_loop().time()
        if store and not await store.alive():
            await _recover(store, health)
        try:
            await engine.run_once()
        except Exception:
            log.exception("scan.crashed")
            if store and not await store.alive():
                await _recover(store, health)
        health.beat()
        elapsed = asyncio.get_running_loop().time() - loop_start
        await asyncio.sleep(max(1.0, interval - elapsed))


async def _recover(store: PostgresStore, health: LoopHealth, max_delay: float = 60.0) -> None:
    """
    Reconnect to Postgres and take the leader lock back, retrying with backoff until both work.

    Args:
        store (PostgresStore): The store whose connection was lost.
        health (LoopHealth): Not ready while this runs; each attempt counts as progress.
        max_delay (float): Longest wait between attempts, in seconds.
    """
    log.warning("db.disconnected", effect="no scan until Postgres is back")
    health.wait("database unavailable")
    delay = 1.0
    while True:
        try:
            await store.reconnect()
            if await store.reclaim_leadership():
                break
            health.wait("another engine holds the leader lock")
            log.info("engine.standby", reason="another engine holds the leader lock")
        except (psycopg.Error, OSError) as e:
            health.wait("database unavailable")
            log.warning("db.reconnect_failed", error=str(e), retry_in_seconds=delay)
        health.beat()
        await asyncio.sleep(delay)
        delay = min(2 * delay, max_delay)
    since = health.waiting_since
    health.resume()
    log.info(
        "db.reconnected",
        down_seconds=int((datetime.now(UTC) - since).total_seconds()) if since else None,
    )


def main(argv: list[str] | None = None) -> int:
    """
    Run the engine.

    Args:
        argv (list[str] | None): Arguments, or None for sys.argv.

    Returns:
        int: Exit code.
    """
    configure_logging()
    return asyncio.run(_run(_parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
