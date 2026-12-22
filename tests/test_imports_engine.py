"""Network1's scan with network2's imported results joined in (ADR-0012); fixture-tested."""

from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from structlog.testing import capture_logs

from conftest import T0, server
from test_engine_pg import Clock, FakeSource
from test_export import H100, results
from ttv.config import ImportConnection, Policy
from ttv.engine import Engine, ImportSource
from ttv.export import ExportCollector, Handoff
from ttv.imports import ImportView, merge_imports
from ttv.metrics import EngineMetrics
from ttv.models import Category, GpuPowerNow, Reason, ServerScanServer, ThanosSnapshot
from ttv.sources.http import SourceError, SourceErrorKind
from ttv.store import KnownAsset, LedgerState

NETWORK1_SERVER = "cisco:cis0001"


class FakeHandoffs:
    """Network2's results as network1 reads them: scripted answers, the last one repeats."""

    def __init__(self, *answers: Handoff | Exception) -> None:
        self.answers = list(answers)

    async def fetch(self, now: datetime) -> Handoff:
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def aclose(self) -> None:
        """Nothing to close."""


def down() -> SourceError:
    """The forwarded results cannot be read."""
    return SourceError("import:network2", SourceErrorKind.TEMPORARILY_UNAVAILABLE, "synthetic")


def at(minutes: int) -> Handoff:
    """Network2's results from a scan `minutes` after T0."""
    return dataclasses.replace(results(), observed_at=T0 + timedelta(minutes=minutes))


def network1(
    policy: Policy,
    handoffs: FakeHandoffs,
    clock: Clock,
    *servers: ServerScanServer,
    exporter: ExportCollector | None = None,
) -> Engine:
    """Network1's engine: one AVAILABLE server of its own, importing network2."""
    source = FakeSource()
    source.answers = [list(servers) or [server()]] * 10
    conn = ImportConnection(
        network="network2", thanos_url="https://thanos.test", token_file=Path("/unused")
    )
    return Engine(
        policy=policy,
        source=source,
        store=None,
        metrics=EngineMetrics(),
        dry_run=True,
        unknown_grace_scans=2,
        tombstone_after=timedelta(hours=24),
        network="network1",
        exporter=exporter,
        imports=[ImportSource(conn, handoffs)],
        clock=clock,
    )


async def test_network2_servers_join_network1s_scan_and_logs(policy: Policy) -> None:
    clock = Clock()
    engine = network1(policy, FakeHandoffs(at(0)), clock)
    with capture_logs() as events:
        report = await engine.run_once()

    assert set(report.decisions) == {NETWORK1_SERVER, "cisco:n2a", "dell:n2b", "dell:n2c"}
    assert report.coverage["imported_assets"] == 3
    waste = {e["network"]: e for e in events if e["event"] == "scan.waste"}
    assert (waste["network1"]["wasted"], waste["network1"]["by_team"]) == (8, {"Redbull": 8})
    assert (waste["network2"]["in_use"], waste["network2"]["wasted"]) == (2, 14)
    assert waste["network2"]["by_team"] == {"Redbull": 8, "Samurai": 6}
    served = [e for e in events if e["event"] == "scan.workload" and e["network"] == "network2"]
    assert {e["workload"]: e["status"] for e in served} == {"qwen": "Busy", "ft": "Barely busy"}
    power = [e for e in events if e["event"] == "scan.power"]
    assert [(e["network"], e["card"], e["power_kw"]) for e in power] == [("network2", H100, 2.8)]

    gpus = [
        s.value
        for m in engine.metrics.registry.collect()
        if m.name == "ttv_gpus"
        for s in m.samples
    ]
    assert sum(gpus) == 8, "ttv_gpus counts this network's own servers only"


async def test_a_failed_import_keeps_the_last_results_then_turns_unknown(policy: Policy) -> None:
    clock = Clock()
    engine = network1(policy, FakeHandoffs(at(0), down(), down()), clock)
    first = await engine.run_once()
    clock.now += timedelta(minutes=5)
    kept = await engine.run_once()
    clock.now += timedelta(minutes=5)
    stale = await engine.run_once()

    assert kept.decisions["cisco:n2a"] == first.decisions["cisco:n2a"]
    assert kept.errors and kept.errors[-1].startswith("import:network2")
    buckets = stale.decisions["cisco:n2a"].buckets
    assert [(b.category, b.reason, b.gpus, b.gpu_model) for b in buckets] == [
        (Category.UNKNOWN, Reason.SOURCE_STALE, 8, H100)
    ], "never zero: the GPUs stay, as No data"
    assert buckets[0].evidence["cluster_name"] == "net2-a"
    assert "dell:n2c" not in stale.decisions, "a server without GPUs has nothing to be unknown"
    assert stale.coverage["import_stale_assets"] == 2


async def test_results_that_stop_moving_count_as_failed(policy: Policy) -> None:
    clock = Clock()
    engine = network1(policy, FakeHandoffs(at(0)), clock)
    await engine.run_once()
    clock.now += timedelta(minutes=10)
    still = await engine.run_once()
    clock.now += timedelta(minutes=10)
    with capture_logs() as events:
        frozen = await engine.run_once()

    assert not still.errors, "within max_age the same scan is fine"
    assert any("unchanged since" in e for e in frozen.errors)
    assert any(e["event"] == "import.refused" for e in events)
    assert frozen.decisions["cisco:n2a"].buckets[0].reason is not Reason.SOURCE_STALE, (
        "one refused read keeps the last results within the grace scans"
    )


async def test_a_cluster_name_both_networks_use_refuses_the_import(policy: Policy) -> None:
    clash = server(lifecycle_state="INSTALLED", cluster_name="net2-a")
    report = await network1(policy, FakeHandoffs(at(0)), Clock(), clash).run_once()
    assert set(report.decisions) == {NETWORK1_SERVER}
    assert any("cluster names also used in this network: net2-a" in e for e in report.errors)


async def test_a_server_both_networks_list_keeps_this_networks_record(policy: Policy) -> None:
    both = server(vendor="cisco", serial_normalized="n2a")
    report = await network1(policy, FakeHandoffs(at(0)), Clock(), both).run_once()
    assert report.decisions["cisco:n2a"].buckets[0].reason is Reason.NOT_IN_CLUSTER
    assert not any(t.startswith("imported") for t in report.decisions["cisco:n2a"].trace)
    assert report.coverage["conflicts"] == 1


async def test_an_install_exports_only_its_own_servers(policy: Policy) -> None:
    exporter = ExportCollector("0.5.0")
    engine = network1(policy, FakeHandoffs(at(0)), Clock(), exporter=exporter)
    await engine.run_once()
    exported = {
        s.labels["asset_id"]
        for fam in exporter.collect()
        if fam.name == "ttv_export_asset"
        for s in fam.samples
    }
    assert exported == {NETWORK1_SERVER}


def test_power_readings_labelled_with_another_network_are_left_out() -> None:
    from ttv.engine import _own_network

    mixed = ThanosSnapshot(
        "net1-a",
        T0,
        {},
        gpu_power_now={
            "GPU-1": GpuPowerNow("n1", H100, "network1", 300.0, 700.0),
            "GPU-2": GpuPowerNow("n2", H100, "network2", 300.0, 700.0),
            "GPU-3": GpuPowerNow("n3", H100, "", 300.0, 700.0),
        },
    )
    assert set(_own_network(mixed, "network1").gpu_power_now) == {"GPU-1", "GPU-3"}
    assert _own_network(mixed, None) is mixed


def test_a_server_retires_only_from_its_own_networks_complete_listing(policy: Policy) -> None:
    clock = Clock()
    engine = network1(policy, FakeHandoffs(at(0)), clock)
    old = T0 - timedelta(days=3)
    state = LedgerState([], {}, {"cisco:gone1": old, "dell:gone2": old, "dell:n2b": old})
    known = {
        "dell:gone2": KnownAsset("network2", "import", 8, H100),
        "dell:n2b": KnownAsset("network2", "import", 8, H100),
    }
    complete = merge_imports(
        [ImportView("network2", at(0), True, 0)],
        local=set(),
        known=known,
        grace=2,
        now=T0,
        policy_version="test-1",
    )
    assert engine._retired(state, known, complete, set(), True, 0, T0) == {
        "cisco:gone1": old,
        "dell:gone2": old,
    }
    assert engine._retired(state, known, complete, set(), False, 0, T0) == {"dell:gone2": old}

    partial = merge_imports(
        [ImportView("network2", dataclasses.replace(at(0), complete=False), True, 0)],
        local=set(),
        known=known,
        grace=2,
        now=T0,
        policy_version="test-1",
    )
    assert engine._retired(state, known, partial, set(), False, 0, T0) == {}


@pytest.mark.parametrize("fresh", [True, False])
def test_power_and_hours_come_from_fresh_reads_only(fresh: bool) -> None:
    merged = merge_imports(
        [ImportView("network2", at(0), fresh, 0 if fresh else 1)],
        local=set(),
        known={},
        grace=2,
        now=T0 + timedelta(minutes=7),
        policy_version="test-1",
    )
    assert [p.observed_at for p in merged.power] == ([T0 + timedelta(minutes=7)] if fresh else [])
    assert len(merged.serving_hours) == (2 if fresh else 0), "hours, like power, only when read"
    assert len(merged.workloads) == 2, "workloads stay through a short outage, like kube reads"


def test_an_import_down_since_a_restart_turns_its_recorded_servers_unknown() -> None:
    merged = merge_imports(
        [ImportView("network2", None, False, 2)],
        local=set(),
        known={
            "dell:n2b": KnownAsset("network2", "import", 8, H100),
            "dell:cpu": KnownAsset("network2", "import", 0, None),
            "cisco:mine": KnownAsset("network1", "local", 8, H100),
        },
        grace=2,
        now=T0,
        policy_version="test-1",
    )
    assert set(merged.decisions) == {"dell:n2b"}
    assert merged.members == {"dell:n2b": "network2"}
