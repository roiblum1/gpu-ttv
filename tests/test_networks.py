"""Networks and GPU power rows (ADR-0010); synthetic readings, fixture-tested."""

from __future__ import annotations

from datetime import timedelta

import pytest

from conftest import T0, server
from ttv.config import Settings
from ttv.models import GpuPowerNow, ServerScanServer, ThanosSnapshot
from ttv.networks import (
    UNKNOWN_MODEL,
    ClusterPower,
    PowerRow,
    attribute_gpus,
    cluster_network,
    power_rows,
    site_networks,
)


def reading(
    node: str = "gpu-a",
    *,
    model: str = "NVIDIA B200",
    network: str = "network1",
    watts: float | None = 700.0,
    rated: float | None = 1000.0,
) -> GpuPowerNow:
    """One GPU's present power."""
    return GpuPowerNow(node, model, network, watts, rated)


def snapshot(cluster: str, **gpus: GpuPowerNow) -> ThanosSnapshot:
    """A Thanos read holding only present power, keyed by GPU UUID."""
    return ThanosSnapshot(cluster=cluster, fetched_at=T0, gpu_power_now=gpus)


def located(site: str | None, cluster: str | None, state: str = "INSTALLED") -> ServerScanServer:
    """A server-scan record on a site, in a cluster or not."""
    return server(site_id=site, cluster_name=cluster, lifecycle_state=state)


def test_each_cluster_keeps_the_gpus_on_its_own_nodes() -> None:
    """A Thanos shared by two clusters returns both clusters' GPUs; each is counted once."""
    shared = {"GPU-1": reading("gpu-a.net1.example"), "GPU-2": reading("gpu-b", network="network2")}
    out = attribute_gpus(
        [
            ClusterPower("net1-a", snapshot("net1-a", **shared), frozenset({"gpu-a"})),
            ClusterPower("net2-a", snapshot("net2-a", **shared), frozenset({"gpu-b"})),
        ]
    )
    assert {c: sorted(g) for c, g in out.items()} == {"net1-a": ["GPU-1"], "net2-a": ["GPU-2"]}


def test_a_cluster_without_a_node_list_keeps_only_unclaimed_gpus() -> None:
    out = attribute_gpus(
        [
            ClusterPower(
                "b-unlisted", snapshot("b", **{"GPU-1": reading(), "GPU-2": reading("x")}), None
            ),
            ClusterPower("a-listed", snapshot("a", **{"GPU-1": reading()}), frozenset({"gpu-a"})),
        ]
    )
    assert {c: sorted(g) for c, g in out.items()} == {
        "a-listed": ["GPU-1"],
        "b-unlisted": ["GPU-2"],
    }


@pytest.mark.parametrize(
    ("configured", "networks", "expected"),
    [
        ("network1", ["network2", "network2"], ("network1", "config")),
        (None, ["network2", "network2", "network1"], ("network2", "metrics")),
        (None, ["b", "a"], ("a", "metrics")),
        (None, ["", ""], None),
        (None, [], None),
    ],
    ids=["config-wins", "majority", "tie-alphabetical", "no-label", "no-gpus"],
)
def test_cluster_network(
    configured: str | None, networks: list[str], expected: tuple[str, str] | None
) -> None:
    assert cluster_network(configured, [reading(network=n) for n in networks]) == expected


def test_a_site_gets_a_network_only_when_its_clustered_servers_agree() -> None:
    networks = {"net1-a": "network1", "net1-b": "network1", "net2-a": "network2"}
    servers = [
        located("tlv", "net1-a"),
        located("tlv", "net1-b"),
        located("tlv", None, "AVAILABLE"),
        located("hfa", "net1-a"),
        located("hfa", "net2-a"),
        located("jlm", "unknown-cluster"),
        located(None, "net2-a"),
    ]
    assert site_networks(servers, networks) == {"tlv": "network1"}


def test_power_rows_sum_per_cluster_and_model() -> None:
    gpus = {
        "net1-a": {
            "GPU-1": reading(),
            "GPU-2": reading(watts=500.0),
            "GPU-3": reading(rated=None, watts=100.0),
            "GPU-4": reading(watts=None),
            "GPU-5": reading(model="", rated=None, watts=50.0),
        }
    }
    assert power_rows(T0, gpus) == [
        PowerRow(T0, "net1-a", UNKNOWN_MODEL, 1, 50.0, 0, 0.0, 0.0),
        PowerRow(T0, "net1-a", "NVIDIA B200", 3, 1300.0, 2, 1200.0, 2000.0),
    ]


def test_power_rows_of_nothing_is_nothing() -> None:
    assert power_rows(T0, {"net1-a": {}}) == []


def test_power_history_is_a_duration_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TTV_POWER_HISTORY", "30d")
    assert Settings(_env_file=None).power_history == timedelta(days=30)
    monkeypatch.delenv("TTV_POWER_HISTORY")
    assert Settings(_env_file=None).power_history == timedelta(days=400)
