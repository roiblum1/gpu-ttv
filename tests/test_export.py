"""The network handoff format (ADR-0012): encode, forward, decode; synthetic, fixture-tested."""

from __future__ import annotations

import dataclasses
from collections import defaultdict
from collections.abc import Callable, Mapping
from datetime import timedelta

import pytest
from prometheus_client import CollectorRegistry, generate_latest
from prometheus_client.core import Metric

from conftest import T0
from ttv.export import (
    EXPORT_HOURS,
    FAMILIES,
    PREFIX,
    ExportCollector,
    Handoff,
    HandoffError,
    decode,
    encode,
    promql,
)
from ttv.models import Bucket, Category, Decision, Reason, Stage, StageClock
from ttv.networks import PowerRow
from ttv.sources.thanos import Sample
from ttv.store import AssetRow, Milestone, ServingHour, WorkloadRow

H100 = "NVIDIA H100 80GB HBM3"
HOUR = timedelta(hours=1)
QWEN = "team-a/LLMInferenceService/qwen"


def asset(asset_id: str, name: str, gpus: int | None = 8) -> AssetRow:
    """A server-scan row of network2."""
    vendor, serial = asset_id.split(":")
    return AssetRow(
        asset_id=asset_id,
        vendor=vendor,
        serial=serial,
        system_uuid=None,
        name=name,
        model="UCS C845A M8",
        site="site-b",
        gpu_model=H100 if gpus else None,
        gpu_count=gpus,
        source="UCS_CENTRAL",
        aliases={"serverscan_id": f"srv-{serial}", "serverscan_name": name},
    )


def results() -> Handoff:
    """Network2's scan: a served model, idle GPUs, a Redbull server, a CPU server, one carried."""
    serving = Decision(
        "cisco:n2a",
        8,
        (
            Bucket(
                Category.PRODUCTIVE,
                Reason.SERVING_IN_USE,
                2,
                H100,
                holder_ref=QWEN,
                pool="gpu",
                team="team-a",
                evidence={"cluster": "net2-a", "node": "n2a", "requests": 120.0},
                cluster="net2-a",
                node_uid="uid-n2a",
            ),
            Bucket(
                Category.IDLE,
                Reason.NO_WORKLOAD,
                6,
                H100,
                Stage.EMPTY,
                "Samurai",
                flags=("allocated_idle",),
                pool="gpu",
                evidence={"cluster": "net2-a"},
                cluster="net2-a",
                node_uid="uid-n2a",
            ),
        ),
        ("rule trace",),
        {"EMPTY": StageClock(T0 - timedelta(days=2), True, "kube.node_ready")},
        "net2-policy-3",
    )
    redbull = Decision(
        "dell:n2b",
        8,
        (
            Bucket(
                Category.IDLE,
                Reason.NOT_IN_CLUSTER,
                8,
                H100,
                Stage.PROVISIONING,
                "Redbull",
                evidence={"lifecycle_state": "AVAILABLE", "cluster_name": None},
            ),
        ),
        (),
        {"PROVISIONING": StageClock(T0 - timedelta(days=9), False, "serverscan.created_at")},
        "net2-policy-3",
    )
    cpu = Decision("dell:n2c", 0, (), ("no GPUs in inventory",), {}, "net2-policy-3")
    return Handoff(
        observed_at=T0,
        listing_complete=True,
        dry_run=False,
        assets={
            "cisco:n2a": asset("cisco:n2a", "gpu-a"),
            "dell:n2b": asset("dell:n2b", "gpu-b"),
            "dell:n2c": asset("dell:n2c", "cpu-c", gpus=0),
        },
        decisions={"cisco:n2a": serving, "dell:n2b": redbull, "dell:n2c": cpu},
        carried=frozenset({"dell:n2d"}),
        milestones=(
            Milestone("cisco:n2a", "in_serverscan", T0 - timedelta(days=10), False),
            Milestone("cisco:n2a", "node_ready", T0 - timedelta(days=2), True),
        ),
        workloads=(
            WorkloadRow(
                cluster="net2-a",
                holder_ref=QWEN,
                reason="SERVING_IN_USE",
                category="PRODUCTIVE",
                kind="serving",
                runai=False,
                stage=None,
                stage_owner=None,
                gpus=2,
                gpu_models=(H100,),
                requests_window=1500.0,
                window_hours=24.0,
                window_complete=True,
                requests_recent=40.0,
                recent_hours=1.0,
                recent_complete=False,
                requests_per_gpu_hour=31.25,
                gpu_power_avg=0.41,
                gpu_power_work_avg=0.55,
                since=T0 - timedelta(days=1),
                tokens_window=75000.0,
                tokens_recent=2000.0,
                tokens_complete=False,
            ),
            WorkloadRow(
                cluster="net2-a",
                holder_ref="team-b/TrainingWorkload/ft",
                reason="LOW_GPU_UTILIZATION",
                category="IDLE",
                kind="ml",
                runai=True,
                stage="MACHINE_LEARNING",
                stage_owner="Machine Learning",
                gpus=4,
                gpu_models=(H100,),
                gpu_busy_peak=0.02,
                busy_window_hours=6.0,
                gpu_power_peak=0.15,
            ),
        ),
        power=(PowerRow(T0, "net2-a", H100, 8, 2800.0, 8, 2800.0, 5600.0),),
        serving_hours=(
            ServingHour("net2-a", QWEN, T0 - 2 * HOUR, 52.0, 2600.0, 2, True),
            ServingHour("net2-a", QWEN, T0 - HOUR, 40.0, None, 2, False),
        ),
    )


def forwarded(
    families: list[Metric],
    *,
    twins: bool = True,
    drop: Callable[[str, Mapping[str, str]], bool] | None = None,
) -> dict[str, list[Sample]]:
    """
    What network1's import queries return: the forwarding adds `network` (and a replica twin),
    and `max by (<family labels>)` collapses them again.
    """
    out: dict[str, list[Sample]] = {}
    for fam in families:
        family = fam.name.removeprefix(PREFIX)
        keep = FAMILIES[family]
        grouped: dict[tuple[str, ...], float] = defaultdict(lambda: float("-inf"))
        for s in fam.samples:
            if drop and drop(family, s.labels):
                continue
            for replica in ("a", "b") if twins else ("a",):
                raw = s.labels | {"network": "network2", "prometheus_replica": replica}
                key = tuple(raw.get(n, "") for n in keep)
                grouped[key] = max(grouped[key], s.value)
        out[family] = [
            Sample({n: v for n, v in zip(keep, k, strict=True) if v}, value)
            for k, value in grouped.items()
        ]
    return out


def _key(b: Bucket) -> tuple[object, ...]:
    """Every bucket field but evidence."""
    return (b.category, b.reason, b.gpus, b.gpu_model, b.stage, b.stage_owner, b.flags,
            b.holder_ref, b.pool, b.team, b.cluster, b.node_uid)  # fmt: skip


def test_a_scan_survives_the_trip_with_every_field_the_pages_use() -> None:
    sent = results()
    got = decode(forwarded(encode(sent, "0.5.0")), network="network2")

    assert (got.observed_at, got.listing_complete, got.dry_run, got.complete) == (
        T0,
        True,
        False,
        True,
    )
    assert got.carried == {"dell:n2d"} and got.inconsistent == frozenset()
    assert set(got.decisions) == {"cisco:n2a", "dell:n2b", "dell:n2c"}
    for asset_id, d in sent.decisions.items():
        back = got.decisions[asset_id]
        assert back.expected_gpus == d.expected_gpus
        assert back.policy_version == "net2-policy-3"
        assert back.stage_clocks == d.stage_clocks
        assert [_key(b) for b in back.buckets] == [_key(b) for b in d.buckets]
    assert got.decisions["cisco:n2a"].buckets[0].evidence == {
        "cluster": "net2-a",
        "imported_from": "network2",
    }, "only the evidence the pages read crosses; the rest stays in network2's /explain"
    assert got.decisions["dell:n2b"].buckets[0].evidence == {"imported_from": "network2"}
    a = got.assets["cisco:n2a"]
    assert (a.vendor, a.serial, a.name, a.site, a.gpu_model, a.gpu_count, a.source) == (
        "cisco",
        "n2a",
        "gpu-a",
        "site-b",
        H100,
        8,
        "UCS_CENTRAL",
    )
    assert a.aliases == {
        "serverscan_id": "srv-n2a",
        "serverscan_name": "gpu-a",
        "network": "network2",
    }
    assert [(m.asset_id, m.milestone, m.observed_at, m.lower_bound) for m in got.milestones] == [
        (m.asset_id, m.milestone, m.observed_at, m.lower_bound) for m in sent.milestones
    ]
    assert got.workloads == sent.workloads, "0.14.0: output tokens cross too"
    assert got.power == sent.power
    assert got.serving_hours == sent.serving_hours, "0.14.0: the hourly history crosses"
    assert got.clusters() == {"net2-a"}


def test_a_server_whose_buckets_miss_its_gpus_is_carried_not_classified() -> None:
    """Mid-way through a change some series may lag; that server's intervals just stay."""
    lagging = forwarded(
        encode(results(), "0.5.0"),
        drop=lambda f, labels: f == "bucket" and labels.get("reason") == "NO_WORKLOAD",
    )
    got = decode(lagging, network="network2")
    assert "cisco:n2a" not in got.decisions
    assert got.carried == {"cisco:n2a", "dell:n2d"}
    assert got.inconsistent == {"cisco:n2a"}
    assert not got.complete, "an incomplete read never retires a server"


def test_a_server_seen_twice_or_with_an_unknown_reason_is_carried() -> None:
    series = forwarded(encode(results(), "0.5.0"))
    row = next(s for s in series["asset"] if s.labels["asset_id"] == "dell:n2b")
    series["asset"].append(Sample({**row.labels, "site": "moved"}, row.value))
    bucket = next(s for s in series["bucket"] if s.labels["asset_id"] == "cisco:n2a")
    series["bucket"].remove(bucket)
    series["bucket"].append(Sample({**bucket.labels, "reason": "A_NEWER_REASON"}, bucket.value))
    got = decode(series, network="network2")
    assert got.inconsistent == {"dell:n2b", "cisco:n2a"}
    assert set(got.decisions) == {"dell:n2c"}


def test_a_missing_carried_series_keeps_the_rest_but_marks_it_incomplete() -> None:
    got = decode(
        forwarded(encode(results(), "0.5.0"), drop=lambda f, _: f == "carried"),
        network="network2",
    )
    assert set(got.decisions) == {"cisco:n2a", "dell:n2b", "dell:n2c"}
    assert not got.complete


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda s: s.pop("info"), "is TTV_EXPORT on there"),
        (
            lambda s: s.update(info=[Sample({"format": "1", "version": "0.6.0"}, 1.0)]),
            "exports format ['1']",  # a 0.6 network2: upgrade both together (ADR-0013)
        ),
        (lambda s: s.update(scan=[]), "sent no observed_at"),
    ],
    ids=["no-export", "other-format", "no-scan-time"],
)
def test_results_that_cannot_be_read_fail_the_import(
    change: Callable[[dict[str, list[Sample]]], object], message: str
) -> None:
    series = forwarded(encode(results(), "0.5.0"))
    change(series)
    with pytest.raises(HandoffError, match=message.replace("[", r"\[").replace("]", r"\]")):
        decode(series, network="network2")


def test_workload_and_power_rows_with_missing_or_impossible_fields_are_dropped() -> None:
    series = forwarded(
        encode(results(), "0.5.0"),
        drop=lambda f, labels: (
            (f == "workload" and labels.get("kind") == "ml" and labels.get("field") == "gpus")
            or (f == "power" and labels.get("field") == "rated_watts")
        ),
    )
    got = decode(series, network="network2")
    assert [w.kind for w in got.workloads] == ["serving"]
    assert got.power == ()


def test_labels_avoid_the_names_a_scrape_or_a_forwarding_sets() -> None:
    reserved = {"job", "instance", "namespace", "pod", "service", "endpoint", "container"}
    reserved |= {"cluster", "network", "prometheus", "prometheus_replica", "le", "quantile"}
    assert not {label for labels in FAMILIES.values() for label in labels} & reserved


def test_the_import_query_keeps_only_the_family_labels() -> None:
    assert promql("power", 'network="network2"') == (
        'max by (ttv_cluster, gpu_model, field) (ttv_export_power{network="network2"})'
    )


def test_a_scrape_sees_the_last_published_scan_whole() -> None:
    registry = CollectorRegistry()
    collector = ExportCollector("0.5.0")
    registry.register(collector)
    assert b"ttv_export_" not in generate_latest(registry)

    collector.publish(results())
    first = generate_latest(registry).decode()
    assert 'ttv_export_info{format="3",version="0.5.0"} 1.0' in first
    assert 'asset_id="dell:n2b"' in first
    assert 'ttv_export_carried{asset_id="dell:n2d"} 1.0' in first

    second = results()
    collector.publish(
        Handoff(
            second.observed_at + timedelta(minutes=5),
            True,
            False,
            {"cisco:n2a": second.assets["cisco:n2a"]},
            {"cisco:n2a": second.decisions["cisco:n2a"]},
        )
    )
    text = generate_latest(registry).decode()
    assert 'asset_id="dell:n2b"' not in text, "a server gone from the scan leaves the page"
    assert 'ttv_export_scan{field="assets"} 1.0' in text


def test_the_hourly_history_keeps_one_series_per_slot_whatever_the_hour() -> None:
    """A slot label, not the hour, so network2's Prometheus sees no new series every hour."""

    def slots(start: int) -> set[tuple[str, str]]:
        hours = tuple(
            ServingHour("net2-a", QWEN, T0 + (start + i) * HOUR, 1.0, None, 2, True)
            for i in range(EXPORT_HOURS)
        )
        sent = dataclasses.replace(results(), serving_hours=hours)
        fam = next(f for f in encode(sent, "0.14.0") if f.name == PREFIX + "serving_hour")
        return {(s.labels["slot"], s.labels["field"]) for s in fam.samples}

    assert len(slots(0)) == EXPORT_HOURS * 4, "hour, requests, gpus, complete; no tokens known"
    assert slots(0) == slots(1) == slots(EXPORT_HOURS), "the same series, hour after hour"


def test_a_format_2_sender_is_still_read_without_tokens_or_hours() -> None:
    """A 0.14 network1 reads a 0.13 network2, so network1 can be upgraded first."""
    series = forwarded(encode(results(), "0.14.0"))
    series["info"] = [Sample({"format": "2", "version": "0.13.2"}, 1.0)]
    series.pop("serving_hour")
    series["workload"] = [
        s for s in series["workload"] if not s.labels["field"].startswith("tokens")
    ]
    got = decode(series, network="network2")
    assert got.serving_hours == ()
    assert [w.tokens_window for w in got.workloads] == [None, None]
    assert set(got.decisions) == {"cisco:n2a", "dell:n2b", "dell:n2c"}


def test_hours_with_missing_or_impossible_fields_are_dropped() -> None:
    series = forwarded(
        encode(results(), "0.14.0"),
        drop=lambda f, labels: f == "serving_hour"
        and labels.get("field") == "gpus"
        and labels.get("slot") == str(int((T0 - HOUR).timestamp()) // 3600 % EXPORT_HOURS),
    )
    series["serving_hour"].append(
        Sample({"ttv_cluster": "net2-a", "holder_ref": "x/y/z", "slot": "0", "field": "hour"},
               (T0 + timedelta(minutes=30)).timestamp())
    )  # fmt: skip
    for field, value in (("requests", 3.0), ("gpus", 1.0), ("complete", 1.0)):
        series["serving_hour"].append(
            Sample({"ttv_cluster": "net2-a", "holder_ref": "x/y/z", "slot": "0", "field": field},
                   value)
        )  # fmt: skip
    got = decode(series, network="network2")
    assert [(h.hour, h.requests) for h in got.serving_hours] == [(T0 - 2 * HOUR, 52.0)], (
        "a row without its GPUs, or an hour that does not start on the hour, is dropped"
    )
