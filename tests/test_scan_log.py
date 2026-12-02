"""Per-scan log lines for log forwarding (ADR-0011); synthetic rows, fixture-tested."""

from __future__ import annotations

from datetime import timedelta

import pytest
from structlog.testing import capture_logs

from conftest import T0, server
from test_engine_clusters_pg import (
    CLUSTER,
    NODE,
    FakeKube,
    FakeThanos,
    conn,
    installed,
    kube,
    trainer,
)
from test_engine_pg import Clock, FakeSource
from ttv.config import Policy
from ttv.engine import ClusterSources, Engine
from ttv.metrics import EngineMetrics
from ttv.models import Bucket, Category, Decision, GpuPowerNow, Reason, Stage, ThanosSnapshot
from ttv.networks import PowerRow
from ttv.scan_log import power_lines, status, waste_lines, workload_lines
from ttv.store import WorkloadRow

NETWORKS = {"net1-a": "network1", "net2-a": "network2"}


def workload(
    reason: Reason, category: Category, kind: str = "serving", **kw: object
) -> WorkloadRow:
    """A workload of `team-a/LLMInferenceService/qwen` on 4 GPUs in net1-a."""
    base: dict[str, object] = {
        "cluster": "net1-a",
        "holder_ref": "team-a/LLMInferenceService/qwen",
        "reason": str(reason),
        "category": str(category),
        "kind": kind,
        "runai": False,
        "stage": None,
        "stage_owner": None,
        "gpus": 4,
        "gpu_models": ("NVIDIA H100 80GB HBM3",),
    }
    return WorkloadRow(**(base | kw))  # ty: ignore[invalid-argument-type]


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        (workload(Reason.SERVING_IN_USE, Category.PRODUCTIVE, requests_recent=5.0), "Busy"),
        (
            workload(Reason.SERVING_IN_USE, Category.PRODUCTIVE, requests_recent=0.0),
            "Quiet this hour",
        ),
        (workload(Reason.LOW_USE, Category.IDLE), "Barely used"),
        (workload(Reason.NO_REAL_DEMAND, Category.IDLE), "No requests"),
        (workload(Reason.MODEL_NOT_READY, Category.IDLE), "Not starting"),
        (workload(Reason.TRAFFIC_UNOBSERVED, Category.UNKNOWN), "No data"),
        (workload(Reason.ML_WORKLOAD, Category.PRODUCTIVE, kind="ml"), "Busy"),
        (workload(Reason.LOW_GPU_UTILIZATION, Category.IDLE, kind="ml"), "Barely busy"),
        (workload(Reason.WORKLOAD_NOT_READY, Category.IDLE, kind="ml"), "Not starting"),
    ],
)
def test_status_uses_the_dashboard_words(row: WorkloadRow, expected: str) -> None:
    assert status(row) == expected


def test_a_served_model_logs_its_requests_and_power() -> None:
    row = workload(
        Reason.LOW_USE,
        Category.IDLE,
        stage="SERVING",
        stage_owner="Apply",
        requests_recent=0.0,
        recent_complete=True,
        requests_window=12.4,
        window_hours=24.0,
        window_complete=False,
        requests_per_gpu_hour=0.129,
        gpu_power_avg=0.1234,
        since=T0 - timedelta(days=2),
    )
    [line] = workload_lines([row], NETWORKS)
    assert line == {
        "cluster": "net1-a",
        "network": "network1",
        "namespace": "team-a",
        "workload": "qwen",
        "workload_kind": "LLMInferenceService",
        "kind": "serving",
        "runai": False,
        "status": "Barely used",
        "wasted": True,
        "team": "Apply",
        "reason": "LOW_USE",
        "gpus": 4,
        "gpu_models": ["NVIDIA H100 80GB HBM3"],
        "since": (T0 - timedelta(days=2)).isoformat(),
        "requests_1h": 0.0,
        "requests_1h_complete": True,
        "requests_24h": 12.0,
        "requests_24h_complete": False,
        "requests_window_hours": 24.0,
        "requests_per_gpu_hour": 0.13,
        "gpu_power_avg_pct": 12.3,
    }


def test_a_job_logs_its_gpu_use_and_an_unknown_network() -> None:
    row = workload(
        Reason.ML_WORKLOAD,
        Category.PRODUCTIVE,
        kind="ml",
        cluster="lab",
        holder_ref="team-b/TrainingWorkload/ft",
        runai=True,
        gpu_busy_peak=0.8,
        gpu_power_peak=0.65,
        busy_window_hours=6.0,
    )
    [line] = workload_lines([row], NETWORKS)
    assert (line["network"], line["workload"], line["status"], line["wasted"]) == (
        "unknown",
        "ft",
        "Busy",
        False,
    )
    assert (line["gpu_busy_peak_pct"], line["gpu_power_peak_pct"]) == (80.0, 65.0)
    assert "requests_24h" not in line


def test_power_is_summed_per_network_and_card() -> None:
    rows = [
        PowerRow(T0, "net1-a", "NVIDIA B200", 8, 5600.0, 8, 5600.0, 8000.0),
        PowerRow(T0, "net1-b", "NVIDIA B200", 8, 2400.0, 8, 2400.0, 8000.0),
        PowerRow(T0, "net2-a", "NVIDIA B200", 4, 1200.0, 0, 0.0, 0.0),
    ]
    assert power_lines(rows, NETWORKS | {"net1-b": "network1"}) == [
        {
            "network": "network1",
            "card": "NVIDIA B200",
            "gpus": 16,
            "power_kw": 8.0,
            "avg_watts_per_gpu": 500.0,
            "share_of_rated_pct": 50.0,
            "clusters": ["net1-a", "net1-b"],
        },
        {
            "network": "network2",
            "card": "NVIDIA B200",
            "gpus": 4,
            "power_kw": 1.2,
            "avg_watts_per_gpu": 300.0,
            "share_of_rated_pct": None,
            "clusters": ["net2-a"],
        },
    ]


def test_waste_per_network_puts_servers_not_in_a_cluster_on_their_site() -> None:
    def decision(asset: str, *buckets: Bucket) -> Decision:
        return Decision(asset, sum(b.gpus for b in buckets), buckets, (), {}, "test")

    decisions = {
        "a": decision(
            "a",
            Bucket(Category.PRODUCTIVE, Reason.ML_WORKLOAD, 2, None, cluster="net1-a"),
            Bucket(
                Category.IDLE, Reason.NO_WORKLOAD, 6, None, Stage.EMPTY, "Samurai", cluster="net1-a"
            ),
        ),
        "b": decision(
            "b",
            Bucket(Category.IDLE, Reason.NOT_IN_CLUSTER, 8, None, Stage.PROVISIONING, "Redbull"),
        ),
        "c": decision(
            "c",
            Bucket(
                Category.UNKNOWN,
                Reason.CLUSTER_NOT_OBSERVED,
                4,
                None,
                evidence={"cluster_name": "lab"},
            ),
        ),
    }
    servers = {"a": server(site_id="tlv"), "b": server(site_id="tlv"), "c": server(site_id="jlm")}
    assert waste_lines(decisions, servers, NETWORKS, {"tlv": "network1"}) == [
        {
            "network": "network1",
            "gpus": 16,
            "in_use": 2,
            "wasted": 14,
            "no_data": 0,
            "not_counted": 0,
            "by_team": {"Redbull": 8, "Samurai": 6},
        },
        {
            "network": "unknown",
            "gpus": 4,
            "in_use": 0,
            "wasted": 0,
            "no_data": 4,
            "not_counted": 0,
            "by_team": {},
        },
    ]


@pytest.mark.parametrize("enabled", [True, False])
async def test_a_dry_run_scan_logs_its_workloads_power_and_waste(
    policy: Policy, enabled: bool
) -> None:
    gpus = {
        f"GPU-{i}": GpuPowerNow(NODE, "NVIDIA H100 80GB HBM3", "network2", 350.0, 700.0)
        for i in range(8)
    }
    snapshot = ThanosSnapshot(
        CLUSTER,
        T0,
        {NODE: frozenset(gpus)},
        activity_by_pod={("team-a", "train-0"): 0.8},
        gpu_power_now=gpus,
    )
    source = FakeSource()
    source.answers = [[installed()]]
    engine = Engine(
        policy=policy,
        source=source,
        store=None,
        metrics=EngineMetrics(),
        dry_run=True,
        unknown_grace_scans=2,
        tombstone_after=timedelta(hours=24),
        clusters=[ClusterSources(conn(), FakeKube(kube(trainer())), FakeThanos(snapshot))],
        scan_log=enabled,
        clock=Clock(),
    )
    with capture_logs() as events:
        await engine.run_once()
    names = ("scan.workload", "scan.power", "scan.waste")
    lines = {e["event"]: e for e in events if e["event"] in names}
    if not enabled:
        assert lines == {}
        return
    assert {k: lines["scan.workload"][k] for k in ("network", "workload", "status", "gpus")} == {
        "network": "network2",
        "workload": "ft",
        "status": "Busy",
        "gpus": 2,
    }
    assert (lines["scan.power"]["power_kw"], lines["scan.power"]["share_of_rated_pct"]) == (
        2.8,
        50.0,
    )
    assert {k: lines["scan.waste"][k] for k in ("network", "in_use", "wasted", "by_team")} == {
        "network": "network2",
        "in_use": 2,
        "wasted": 6,
        "by_team": {"Samurai": 6},
    }
