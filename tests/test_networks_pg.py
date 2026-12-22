"""Networks and GPU power through a scan, and the dashboards' network functions (ADR-0010).

Needs `TTV_TEST_DSN`; skipped otherwise. Cluster snapshots are synthetic (fixture-tested).
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import LiteralString, cast

import pytest

from conftest import DSN, MIGRATIONS, T0, server
from test_engine_clusters_pg import CLUSTER, NODE, FakeKube, FakeThanos, conn, installed, kube
from test_engine_pg import Clock, FakeSource, rows
from test_imports_engine import FakeHandoffs, at, down
from ttv.config import ImportConnection, Policy, Weekday, WorkHours
from ttv.engine import ClusterSources, Engine, ImportSource
from ttv.metrics import EngineMetrics
from ttv.models import GpuPowerNow, ServerScanServer, ThanosSnapshot
from ttv.store import PostgresStore

pytestmark = pytest.mark.skipif(not DSN, reason="TTV_TEST_DSN not set")

H100 = "NVIDIA H100 80GB HBM3"


def thanos(network: str = "network2", watts: float = 350.0) -> ThanosSnapshot:
    """DCGM reporting the node's 8 GPUs, each drawing `watts` of its 700 W rating."""
    gpus = {f"GPU-{i}": GpuPowerNow(NODE, H100, network, watts, 700.0) for i in range(8)}
    return ThanosSnapshot(
        CLUSTER,
        T0,
        {NODE: frozenset(gpus)},
        gpu_power_now=gpus | {"GPU-other": GpuPowerNow("elsewhere", H100, network, 1.0, None)},
    )


def spare() -> ServerScanServer:
    """A second server on the same site, not in a cluster yet."""
    return server(
        id="srv_2", name="ocp4-prod-site1-gpu-02", serial_normalized="cis0002", system_uuid=None
    )


def engine(
    store: PostgresStore,
    policy: Policy,
    source: FakeSource,
    clock: Clock,
    sources: ClusterSources,
    *,
    dry_run: bool = False,
) -> Engine:
    """An engine observing one cluster, keeping power readings for 30 days."""
    return Engine(
        policy=policy,
        source=source,
        store=store,
        metrics=EngineMetrics(),
        dry_run=dry_run,
        unknown_grace_scans=2,
        tombstone_after=timedelta(hours=24),
        clusters=[sources],
        power_history=timedelta(days=30),
        clock=clock,
    )


async def test_a_scan_records_networks_and_power_and_the_filter_follows(
    store: PostgresStore, policy: Policy
) -> None:
    await store.sync_objectives(policy)
    source, clock = FakeSource(), Clock()
    source.answers = [[installed(), spare()]] * 2
    sources = ClusterSources(conn(), FakeKube(kube()), FakeThanos(thanos()))
    e = engine(store, policy, source, clock, sources)
    await e.run_once()
    clock.now = T0 + timedelta(days=31)
    await e.run_once()

    assert await rows(store, "SELECT cluster, network, source FROM cluster_networks") == [
        {"cluster": CLUSTER, "network": "network2", "source": "metrics"}
    ]
    assert await rows(store, "SELECT site, network FROM site_networks") == [
        {"site": "site1", "network": "network2"}
    ]
    power = await rows(
        store,
        "SELECT observed_at, cluster, gpu_model, gpus, watts, rated_gpus, rated_draw, rated_watts"
        " FROM gpu_power_samples",
    )
    assert power == [
        {
            "observed_at": clock.now,
            "cluster": CLUSTER,
            "gpu_model": H100,
            "gpus": 8,
            "watts": 2800.0,
            "rated_gpus": 8,
            "rated_draw": 2800.0,
            "rated_watts": 5600.0,
        }
    ], "the GPU on a node of no cluster is left out, and the 31-day-old scan is pruned"

    scopes = await rows(
        store,
        "SELECT DISTINCT ttv_scope(coalesce(cluster, '(no cluster)'), asset_id) AS scope"
        " FROM capacity_intervals WHERE ended_at IS NULL ORDER BY 1",
    )
    assert [r["scope"] for r in scopes] == [
        "network2/(no cluster)",
        f"network2/{CLUSTER}",
    ]


@pytest.mark.parametrize(
    ("selected", "visible"),
    [
        (["__all__:network1", "__all__:network2"], {"net1-a", "net2-a", "lost", "(no cluster)"}),
        (["__all__:network1", "__none__"], {"net1-a"}),
        (["__none__", "__all__:network2"], {"net2-a", "(no cluster)"}),
        (["network1/net1-a", "?/lost"], {"net1-a", "lost"}),
        (["__none__", "__none__"], set()),
        ([], {"net1-a", "net2-a", "lost", "(no cluster)"}),
    ],
    ids=["both-all", "only-net1", "only-net2", "explicit", "none", "empty"],
)
async def test_the_dropdown_filter(
    store: PostgresStore, selected: list[str], visible: set[str]
) -> None:
    """Both All = the whole pool, unknown network included; one All = only that network."""
    await store.conn.execute(
        "INSERT INTO cluster_networks VALUES"
        " ('net1-a', 'network1', 'config', now()), ('net2-a', 'network2', 'metrics', now())"
    )
    await store.conn.execute("INSERT INTO site_networks VALUES ('site2', 'network2', now())")
    await store.conn.execute(
        "INSERT INTO assets (asset_id, site, first_observed_at, last_observed_at)"
        " VALUES ('dell:spare', 'site2', now(), now())"
    )
    found = await rows(
        store,
        "SELECT k FROM (VALUES ('net1-a', NULL), ('net2-a', NULL), ('lost', NULL),"
        " ('(no cluster)', 'dell:spare')) AS t (k, a)"
        " WHERE ttv_in_scope(k, a, %(selected)s::text[])",
        selected=selected,
    )
    assert {r["k"] for r in found} == visible


async def test_configured_network_wins_and_dry_run_writes_nothing(
    store: PostgresStore, policy: Policy
) -> None:
    source, clock = FakeSource(), Clock()
    source.answers = [[installed()]] * 2
    configured = conn().model_copy(update={"network": "network1"})
    sources = ClusterSources(configured, FakeKube(kube()), FakeThanos(thanos()))
    await engine(store, policy, source, clock, sources, dry_run=True).run_once()
    assert await rows(store, "SELECT * FROM cluster_networks") == []
    assert await rows(store, "SELECT * FROM gpu_power_samples") == []
    await engine(store, policy, source, clock, sources).run_once()
    assert await rows(store, "SELECT network, source FROM cluster_networks") == [
        {"network": "network1", "source": "config"}
    ]


async def test_network2_results_land_in_network1s_database_then_turn_unknown(
    store: PostgresStore, policy: Policy, tmp_path: Path
) -> None:
    """ADR-0012: imported servers get intervals, workloads, power and their own network."""
    await store.sync_objectives(policy)
    source, clock = FakeSource(), Clock()
    source.answers = [[server()]] * 4
    conn_ = ImportConnection(
        network="network2", thanos_url="https://thanos.test", token_file=tmp_path / "t"
    )
    e = Engine(
        policy=policy,
        source=source,
        store=store,
        metrics=EngineMetrics(),
        dry_run=False,
        unknown_grace_scans=2,
        tombstone_after=timedelta(hours=24),
        network="network1",
        imports=[ImportSource(conn_, FakeHandoffs(at(0), down(), down()))],
        clock=clock,
    )
    await e.run_once()

    assert await rows(store, "SELECT asset_id, network, source FROM asset_networks ORDER BY 1") == [
        {"asset_id": "cisco:cis0001", "network": "network1", "source": "local"},
        {"asset_id": "cisco:n2a", "network": "network2", "source": "import"},
        {"asset_id": "dell:n2b", "network": "network2", "source": "import"},
    ], "the CPU server has no GPUs, so no asset row and no network row"
    assert await rows(store, "SELECT cluster, network, source FROM cluster_networks") == [
        {"cluster": "net2-a", "network": "network2", "source": "import"}
    ]
    await store.conn.execute("INSERT INTO site_networks VALUES ('site-b', 'network1', now())")
    scopes = await rows(
        store,
        "SELECT asset_id, reason_code, gpus, stage_entered_at,"
        " ttv_scope(coalesce(cluster, evidence ->> 'cluster', evidence ->> 'cluster_name',"
        " '(no cluster)'), asset_id) AS scope"
        " FROM capacity_intervals WHERE ended_at IS NULL ORDER BY asset_id, reason_code",
    )
    assert [(r["asset_id"], r["reason_code"], r["gpus"], r["scope"]) for r in scopes] == [
        ("cisco:cis0001", "NOT_IN_CLUSTER", 8, "network1/(no cluster)"),
        ("cisco:n2a", "NO_WORKLOAD", 6, "network2/net2-a"),
        ("cisco:n2a", "SERVING_IN_USE", 2, "network2/net2-a"),
        ("dell:n2b", "NOT_IN_CLUSTER", 8, "network2/(no cluster)"),
    ], "a server's own network wins over a site of the same name in the other network"
    assert scopes[-1]["stage_entered_at"] == T0 - timedelta(days=9), "network2's stage clock"
    assert {r["holder_ref"] for r in await rows(store, "SELECT * FROM workloads_now")} == {
        "team-a/LLMInferenceService/qwen",
        "team-b/TrainingWorkload/ft",
    }
    assert await rows(store, "SELECT observed_at, cluster, watts FROM gpu_power_samples") == [
        {"observed_at": T0, "cluster": "net2-a", "watts": 2800.0}
    ]
    assert {
        r["milestone"]
        for r in await rows(store, "SELECT milestone FROM milestones WHERE asset_id = 'cisco:n2a'")
    } == {"first_seen", "in_serverscan", "node_ready"}
    hourly = (
        "SELECT cluster, holder_ref, hour, requests, tokens, gpus, complete, ttv_network(cluster,"
        " NULL) AS network FROM serving_hourly ORDER BY hour"
    )
    assert await rows(store, hourly) == [
        {"cluster": "net2-a", "holder_ref": "team-a/LLMInferenceService/qwen",
         "hour": T0 - timedelta(hours=2), "requests": 52.0, "tokens": 2600.0, "gpus": 2,
         "complete": True, "network": "network2"},
        {"cluster": "net2-a", "holder_ref": "team-a/LLMInferenceService/qwen",
         "hour": T0 - timedelta(hours=1), "requests": 40.0, "tokens": None, "gpus": 2,
         "complete": False, "network": "network2"},
    ], "0.14.0: network2's hourly history lands next to network1's, under network2"  # fmt: skip
    assert [r["tokens_window"] for r in await rows(
        store, "SELECT tokens_window FROM workloads_now WHERE kind = 'serving'"
    )] == [75000.0], "0.14.0: and its output tokens"  # fmt: skip

    for _ in range(2):
        clock.now += timedelta(minutes=5)
        await e.run_once()
    stale = await rows(
        store,
        "SELECT asset_id, category, reason_code, gpus FROM capacity_intervals"
        " WHERE ended_at IS NULL AND asset_id <> 'cisco:cis0001' ORDER BY asset_id",
    )
    assert stale == [
        {"asset_id": "cisco:n2a", "category": "UNKNOWN", "reason_code": "SOURCE_STALE", "gpus": 8},
        {"asset_id": "dell:n2b", "category": "UNKNOWN", "reason_code": "SOURCE_STALE", "gpus": 8},
    ]
    assert await rows(store, "SELECT * FROM workloads_now") == []
    assert len(await rows(store, "SELECT * FROM gpu_power_samples")) == 1
    assert len(await rows(store, hourly)) == 2, "history already written stays"
    assert await rows(store, "SELECT gpu_model, idle_watts, estimated FROM gpu_idle_floors") == [
        {"gpu_model": H100, "idle_watts": 80.0, "estimated": False}
    ], "each card in the readings gets its floor from the policy (the user's H100 value)"
    assert await rows(
        store,
        "SELECT DISTINCT ttv_network(evidence ->> 'cluster_name', asset_id) AS n"
        " FROM capacity_intervals WHERE ended_at IS NULL AND asset_id <> 'cisco:cis0001'",
    ) == [{"n": "network2"}]


async def test_the_upgrade_lets_the_grafana_reader_read_server_networks(
    store: PostgresStore,
) -> None:
    """Migration 0009 copies cluster_networks' SELECT grants, so ttv_network keeps working."""
    await store.conn.execute(
        "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'ttv_test_reader')"
        " THEN CREATE ROLE ttv_test_reader; END IF; END $$"
    )
    await store.conn.execute("REVOKE ALL ON asset_networks FROM ttv_test_reader")
    await store.conn.execute("GRANT SELECT ON cluster_networks TO ttv_test_reader")
    migration = (MIGRATIONS / "0009_asset_networks.sql").read_text()
    await store.conn.execute(cast(LiteralString, migration))  # repo-owned SQL, run again
    assert await rows(
        store,
        "SELECT has_table_privilege('ttv_test_reader', 'asset_networks', 'SELECT') AS ok",
    ) == [{"ok": True}]


async def test_a_start_refreshes_every_recorded_cards_floor(store: PostgresStore) -> None:
    """A floor changed in the policy applies to every reading of that card, old ones included."""
    await store.conn.execute(
        "INSERT INTO gpu_power_samples (observed_at, cluster, gpu_model, gpus, watts, rated_gpus,"
        " rated_draw, rated_watts) VALUES (%s, 'c1', 'Tesla T4', 4, 160, 4, 160, 280),"
        " (%s, 'c1', '(unknown)', 2, 200, 0, 0, 0)",
        (T0, T0),
    )
    await store.conn.execute(
        "INSERT INTO gpu_idle_floors VALUES"
        " ('NVIDIA L4', 16, true, %s), ('Tesla T4', 10, true, %s)",
        (T0, T0),
    )
    floors = {"Tesla T4": (9.0, False), "NVIDIA L4": (16.0, True)}
    later = T0 + timedelta(days=1)
    assert await store.refresh_idle_floors(lambda m: floors.get(m, (None, False)), later) == 3
    assert await rows(store, 'SELECT * FROM gpu_idle_floors ORDER BY gpu_model COLLATE "C"') == [
        {"gpu_model": "(unknown)", "idle_watts": None, "estimated": False, "updated_at": later},
        {"gpu_model": "NVIDIA L4", "idle_watts": 16.0, "estimated": True, "updated_at": T0},
        {"gpu_model": "Tesla T4", "idle_watts": 9.0, "estimated": False, "updated_at": later},
    ]


async def test_the_upgrade_lets_the_grafana_reader_read_the_idle_floors(
    store: PostgresStore,
) -> None:
    """Migration 0010 copies gpu_power_samples' SELECT grants, so the power page keeps working."""
    await store.conn.execute(
        "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'ttv_test_reader')"
        " THEN CREATE ROLE ttv_test_reader; END IF; END $$"
    )
    await store.conn.execute("REVOKE ALL ON gpu_idle_floors FROM ttv_test_reader")
    await store.conn.execute("GRANT SELECT ON gpu_power_samples TO ttv_test_reader")
    migration = (MIGRATIONS / "0010_idle_floors.sql").read_text()
    await store.conn.execute(cast(LiteralString, migration))  # repo-owned SQL, run again
    assert await rows(
        store,
        "SELECT has_table_privilege('ttv_test_reader', 'gpu_idle_floors', 'SELECT') AS ok",
    ) == [{"ok": True}]


async def test_a_start_writes_the_work_hours_once(store: PostgresStore) -> None:
    """The policy's work hours go to work_hours; an unchanged start keeps updated_at (ADR-0013)."""
    later = T0 + timedelta(days=1)
    await store.write_work_hours(WorkHours(), T0)
    await store.write_work_hours(WorkHours(), later)
    expected = {"time_zone": "Asia/Jerusalem", "start_hour": 8, "end_hour": 20,
                "days": [1, 2, 3, 4, 5, 6, 7], "updated_at": T0}  # fmt: skip
    query = "SELECT time_zone, start_hour, end_hour, days, updated_at FROM work_hours"
    assert await rows(store, query) == [expected]
    days = frozenset({Weekday.SUN, Weekday.MON, Weekday.TUE, Weekday.WED, Weekday.THU})
    hours = WorkHours(start=9, end=18, days=days)
    await store.write_work_hours(hours, later)
    changed = {**expected, "start_hour": 9, "end_hour": 18, "days": [1, 2, 3, 4, 7]}
    assert await rows(store, query) == [{**changed, "updated_at": later}]


async def test_the_upgrade_lets_the_grafana_reader_read_the_work_hours(
    store: PostgresStore,
) -> None:
    """Migration 0011 copies gpu_power_samples' SELECT grants, so the power page keeps working."""
    await store.conn.execute(
        "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'ttv_test_reader')"
        " THEN CREATE ROLE ttv_test_reader; END IF; END $$"
    )
    await store.conn.execute("REVOKE ALL ON work_hours FROM ttv_test_reader")
    await store.conn.execute("GRANT SELECT ON gpu_power_samples TO ttv_test_reader")
    migration = (MIGRATIONS / "0011_work_hours.sql").read_text()
    await store.conn.execute(cast(LiteralString, migration))  # repo-owned SQL, run again
    assert await rows(
        store, "SELECT has_table_privilege('ttv_test_reader', 'work_hours', 'SELECT') AS ok"
    ) == [{"ok": True}]
