"""
The daily report's numbers from a real ledger (ADR-0014), and `ttv-report` end to end.

Needs `TTV_TEST_DSN`; skipped otherwise. Synthetic ledger, rates obviously synthetic
($10, $12 and $5 per GPU-hour; the B300 unpriced). Clusters: llm-site1 and llm-prep (a test
cluster) in network1, bpod-site2 in network2, and ocp4-other, outside the report's scope.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, LiteralString, cast

import psycopg
import pytest
import structlog
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from conftest import DSN, MIGRATIONS
from ttv.report import cli
from ttv.report.collect import (
    Fleet,
    ModelForTest,
    Part,
    Power,
    ReportData,
    ServersOnTestCluster,
    Stuck,
    UnderUsed,
    UnusedGroup,
    WasteHours,
    collect,
)
from ttv.report.config import ReportScope
from ttv.report.mail import Sent

pytestmark = pytest.mark.skipif(not DSN, reason="TTV_TEST_DSN not set")

H, M = timedelta(hours=1), timedelta(minutes=1)
N1, N2 = "network1", "network2"
LLM, PREP, BPOD, OTHER = "ocp4-llm-site1", "ocp4-llm-prep", "ocp4-bpod-site2", "ocp4-other"
H200, B200, H100, B300 = "NVIDIA H200", "NVIDIA B200", "NVIDIA H100 80GB HBM3", "NVIDIA B300"
CANONICAL = {H200: ("NVIDIA H200 141GB", "10"), B200: ("NVIDIA B200 180GB", "12"),
             H100: ("NVIDIA H100 80GB", "5"), B300: ("NVIDIA B300 288GB", None)}  # fmt: skip
SCOPE = ReportScope(
    cluster_pattern="llm|bpod",
    test_cluster_pattern="prep|test",
    test_workload_names=["lab", "test"],
)
type Conn = psycopg.Connection[dict[str, Any]]


def _interval(conn: Conn, asset: str, category: str, reason: str, gpus: int, start: datetime,
              end: datetime | None = None, *, cluster: str, stage: str | None = None,
              entered: datetime | None = None, lb: bool = False, holder: str | None = None,
              model: str) -> None:  # fmt: skip
    """
    Insert one ledger interval.

    Args:
        conn (Conn): Connection.
        asset (str): Asset id.
        category (str): Category.
        reason (str): Reason code.
        gpus (int): GPUs.
        start (datetime): Start.
        end (datetime | None): End; None while open.
        cluster (str): Cluster.
        stage (str | None): Stage when idle.
        entered (datetime | None): Stage entry.
        lb (bool): Stage entry is a lower bound.
        holder (str | None): Workload.
        model (str): Raw GPU model.
    """
    conn.execute(
        "INSERT INTO capacity_intervals (asset_id, category, reason_code, stage,"
        " stage_entered_at, stage_entered_lower_bound, cluster, holder_ref, gpu_model, gpus,"
        " started_at, ended_at, policy_version) VALUES"
        " (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'fixture-1')",
        (asset, category, reason, stage, entered, lb, cluster, holder, model, gpus, start, end),
    )


def _seed(conn: Conn, now: datetime) -> None:
    """
    The synthetic ledger.

    network1: gpu-a1 (H200) empty 48 h; gpu-a2 (B200) 4 idle for 8 h then 8 idle for 12 h, one
    8-GPU server whose idle stretch was split; gpu-a3 (H100) empty until 6 h ago, back in work;
    gpu-a5 (H100) on the test cluster; gpu-a6 (H100) holding two under-used models. network2:
    gpu-a4 (B300, unpriced) empty 5 h; gpu-a8 waiting in the cluster inventory. gpu-a7 is idle on
    ocp4-other, outside the scope.

    Args:
        conn (Conn): Connection to a freshly migrated database.
        now (datetime): Seed time.
    """
    for i, model in enumerate((H200, B200, H100, B300, H100, H100, H200, H200), start=1):
        conn.execute(
            "INSERT INTO assets (asset_id, vendor, serial, name, gpu_model, gpu_count,"
            " first_observed_at, last_observed_at) VALUES (%s, 'dell', %s, %s, %s, 8, %s, %s)",
            (f"dell:a{i}", f"a{i}", f"gpu-a{i}", model, now - 200 * H, now - 5 * M),
        )
    iv = _interval
    iv(
        conn,
        "dell:a1",
        "PRODUCTIVE",
        "ML_WORKLOAD",
        8,
        now - 100 * H,
        now - 48 * H,
        cluster=LLM,
        holder="team/Deployment/old",
        model=H200,
    )
    iv(
        conn,
        "dell:a1",
        "IDLE",
        "NO_WORKLOAD",
        8,
        now - 48 * H,
        cluster=LLM,
        stage="EMPTY",
        entered=now - 48 * H,
        model=H200,
    )
    iv(
        conn,
        "dell:a2",
        "IDLE",
        "NO_WORKLOAD",
        4,
        now - 20 * H,
        now - 12 * H,
        cluster=LLM,
        stage="EMPTY",
        entered=now - 20 * H,
        model=B200,
    )
    iv(
        conn,
        "dell:a2",
        "PRODUCTIVE",
        "ML_WORKLOAD",
        4,
        now - 20 * H,
        now - 12 * H,
        cluster=LLM,
        holder="team/Deployment/job",
        model=B200,
    )
    iv(
        conn,
        "dell:a2",
        "IDLE",
        "NO_WORKLOAD",
        8,
        now - 12 * H,
        cluster=LLM,
        stage="EMPTY",
        entered=now - 20 * H,
        model=B200,
    )
    iv(
        conn,
        "dell:a3",
        "IDLE",
        "NO_WORKLOAD",
        8,
        now - 30 * H,
        now - 6 * H,
        cluster=LLM,
        stage="EMPTY",
        entered=now - 30 * H,
        model=H100,
    )
    iv(
        conn,
        "dell:a3",
        "PRODUCTIVE",
        "ML_WORKLOAD",
        8,
        now - 6 * H,
        cluster=LLM,
        holder="team/Deployment/batch",
        model=H100,
    )
    iv(
        conn,
        "dell:a4",
        "IDLE",
        "NO_WORKLOAD",
        8,
        now - 5 * H,
        cluster=BPOD,
        stage="EMPTY",
        entered=now - 5 * H,
        lb=True,
        model=B300,
    )
    iv(
        conn,
        "dell:a5",
        "PRODUCTIVE",
        "SERVING_IN_USE",
        8,
        now - 30 * H,
        cluster=PREP,
        holder="inference/LLMInferenceService/scout",
        model=H100,
    )
    iv(
        conn,
        "dell:a6",
        "IDLE",
        "LOW_USE",
        4,
        now - 30 * H,
        cluster=LLM,
        stage="SERVING",
        entered=now - 30 * H,
        holder="llm/LLMInferenceService/chat",
        model=H100,
    )
    iv(
        conn,
        "dell:a6",
        "IDLE",
        "NO_REAL_DEMAND",
        4,
        now - 30 * H,
        cluster=LLM,
        stage="SERVING",
        entered=now - 30 * H,
        holder="legal/InferenceService/contracts",
        model=H100,
    )
    iv(
        conn,
        "dell:a7",
        "IDLE",
        "NO_WORKLOAD",
        8,
        now - 48 * H,
        cluster=OTHER,
        stage="EMPTY",
        entered=now - 48 * H,
        model=H200,
    )
    iv(conn, "dell:a8", "IDLE", "IN_MCE_INVENTORY", 8, now - 10 * H, cluster=BPOD,
       stage="PROVISIONING", entered=now - 10 * H, model=H200)  # fmt: skip
    for cluster, network in ((LLM, N1), (PREP, N1), (OTHER, N1), (BPOD, N2)):
        conn.execute(
            "INSERT INTO cluster_networks (cluster, network, source, updated_at)"
            " VALUES (%s, %s, 'config', %s)",
            (cluster, network, now - 5 * M),
        )
    for cluster, holder, gpus, models in (
        (PREP, "inference/LLMInferenceService/scout", 8, [H100]),
        (LLM, "llm-lab/LLMInferenceService/qwen", 4, [H100]),
        (LLM, "llm/LLMInferenceService/chat", 4, [H100]),
        (LLM, "test-ns/Deployment/thing", 2, []),
        (OTHER, "lab/LLMInferenceService/elsewhere", 2, [H200]),
    ):
        conn.execute(
            "INSERT INTO workloads_now (cluster, holder_ref, reason_code, category, kind, gpus,"
            " gpu_models, updated_at, since) VALUES (%s, %s, 'SERVING_IN_USE', 'PRODUCTIVE',"
            " 'serving', %s, %s, %s, %s)",
            (cluster, holder, gpus, models, now - 5 * M, now - 30 * H),
        )
    conn.execute(
        "INSERT INTO pricing_snapshots (snapshot_id, provider, region, purchase_option,"
        " captured_at, effective_at, checksum, parser_version, currency, publication_date)"
        " VALUES ('aws-fixture', 'aws', 'us-east-1', 'OnDemand', %s, %s, %s, 'fixture', 'USD', %s)",
        (now - 30 * 24 * H, now - 30 * 24 * H, "0" * 64, now - 30 * 24 * H),
    )
    conn.execute(
        "INSERT INTO pricing_selection (snapshot_id, selected_at, source)"
        " VALUES ('aws-fixture', %s, 'fixture')",
        (now - 24 * H,),
    )
    for raw, (canonical, rate) in CANONICAL.items():
        conn.execute(
            "INSERT INTO gpu_model_aliases (raw_model, canonical, catalog_version, updated_at)"
            " VALUES (%s, %s, 'fixture', %s)",
            (raw, canonical, now - 24 * H),
        )
        conn.execute(
            "INSERT INTO pricing_rates (snapshot_id, gpu_model, per_gpu_hour_usd, mapping, reason)"
            " VALUES ('aws-fixture', %s, %s, %s, 'synthetic')",
            (canonical, rate, "exact" if rate else "unpriced"),
        )
    for at, cluster, gpus, watts in ((now - 5 * M, LLM, 32, 10_000), (now - 5 * M, PREP, 8, 2_000),
                                     (now - 5 * M, BPOD, 16, 5_000), (now - 5 * M, OTHER, 8, 9_999),
                                     (now - 65 * M, LLM, 32, 1)):  # fmt: skip
        conn.execute(
            "INSERT INTO gpu_power_samples (observed_at, cluster, gpu_model, gpus, watts,"
            " rated_gpus, rated_draw, rated_watts) VALUES (%s, %s, %s, %s, %s, 0, 0, 0)",
            (at, cluster, H100, gpus, watts),
        )
    for kind, finished, coverage in (
        ("engine", now - 30 * H, {}),
        ("engine", now - 70 * M, {}),
        ("engine", now - 3 * M, {"cluster_sources_failed": 1, "imported_assets": 40}),
        ("pricing", now - 1 * M, {}),
    ):
        conn.execute(
            "INSERT INTO scan_runs (kind, started_at, finished_at, status, coverage)"
            " VALUES (%s, %s, %s, 'ok', %s)",
            (kind, finished - M, finished, Jsonb(coverage)),
        )


@pytest.fixture(scope="module")
def ledger() -> Iterator[tuple[Conn, datetime]]:
    """
    A migrated database holding the synthetic ledger.

    Yields:
        tuple[Conn, datetime]: An autocommit connection and the seed time.
    """
    assert DSN
    now = datetime.now(UTC).replace(microsecond=0)
    with psycopg.Connection[dict[str, Any]].connect(
        DSN, autocommit=True, row_factory=dict_row
    ) as conn:
        conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
        for path in sorted(MIGRATIONS.glob("*.sql")):
            conn.execute(cast(LiteralString, path.read_text()))  # repo-owned SQL
        with conn.transaction():
            _seed(conn, now)
        yield conn, now


@pytest.fixture(scope="module")
def data(ledger: tuple[Conn, datetime]) -> ReportData:
    _, now = ledger
    with psycopg.connect(DSN or "", autocommit=True) as fresh:
        got = collect(fresh, SCOPE, now)
        assert fresh.read_only is True  # the report never writes
    return got


def test_the_fleet_is_only_the_clusters_in_scope(data: ReportData) -> None:
    assert sorted(data.fleet, key=lambda f: f.network) == [Fleet(N1, 5, 40), Fleet(N2, 2, 16)]


def test_where_the_gpus_are_sums_to_the_fleet(data: ReportData) -> None:
    b200, h100, h200, b300 = (CANONICAL[m][0] for m in (B200, H100, H200, B300))
    assert data.composition == (
        Part(N1, b200, "empty", 8), Part(N1, h100, "in_use", 8), Part(N1, h100, "not_served", 8),
        Part(N1, h100, "test", 8), Part(N1, h200, "empty", 8),
        Part(N2, b300, "empty", 8), Part(N2, h200, "setup", 8),
    )  # fmt: skip
    for fleet in data.fleet:
        assert sum(p.gpus for p in data.composition if p.network == fleet.network) == fleet.gpus


def test_unused_takes_each_servers_idle_gpus_now_not_the_sum_of_its_intervals(
    data: ReportData,
) -> None:
    """The spec's trap: gpu-a2's idle stretch was split (4 then 8 GPUs); it has 8, not 12."""
    rounded = [
        replace(g, gpu_hours=round(g.gpu_hours, 6), usd=None if g.usd is None else round(g.usd, 6))
        for g in data.unused
    ]
    assert rounded == [
        UnusedGroup(N1, "NVIDIA B200 180GB", 8, True, 1, 8, 128.0, 1536.0, False),
        UnusedGroup(N1, "NVIDIA H200 141GB", 8, True, 1, 8, 192.0, 1920.0, False),
        UnusedGroup(N1, "NVIDIA H100 80GB", 0, False, 1, 0, 144.0, 720.0, False),
        UnusedGroup(N2, "NVIDIA B300 288GB", 8, True, 1, 8, 40.0, None, True),
    ]
    assert all(g.gpus_per_server <= 8 for g in data.unused)


def test_unused_today_equals_the_open_empty_intervals(
    ledger: tuple[Conn, datetime], data: ReportData
) -> None:
    """Acceptance criterion 4."""
    conn, _ = ledger
    [row] = conn.execute(
        "SELECT sum(gpus) AS n FROM capacity_intervals WHERE ended_at IS NULL"
        " AND category = 'IDLE' AND stage = 'EMPTY' AND cluster ~* 'llm|bpod'"
    ).fetchall()
    assert sum(g.total_gpus for g in data.unused if g.still_idle) == row["n"] == 24


def test_idle_a_day_ago_is_unknown_before_the_ledger_had_data(
    ledger: tuple[Conn, datetime], data: ReportData
) -> None:
    """gpu-a1 and gpu-a3 were empty 24 hours ago; 7 hours earlier no scan had finished yet."""
    _, now = ledger
    assert data.idle_day_ago == 16
    with psycopg.connect(DSN or "", autocommit=True) as fresh:
        assert collect(fresh, SCOPE, now - 7 * H).idle_day_ago is None


def test_test_clusters_models_under_used_and_waiting(data: ReportData) -> None:
    assert data.test_clusters == (ServersOnTestCluster(N1, PREP, "NVIDIA H100 80GB", 8, 1, 8),)
    assert data.test_models == (
        ModelForTest(N1, "inference/LLMInferenceService/scout", 8, True, "NVIDIA H100 80GB"),
        ModelForTest(N1, "llm-lab/LLMInferenceService/qwen", 4, False, "NVIDIA H100 80GB"),
        ModelForTest(N1, "test-ns/Deployment/thing", 2, False, "Unknown model"),
    )
    assert data.under_used == (
        UnderUsed(N1, "legal/InferenceService/contracts", "NVIDIA H100 80GB", "NO_REAL_DEMAND", 4),
        UnderUsed(N1, "llm/LLMInferenceService/chat", "NVIDIA H100 80GB", "LOW_USE", 4),
    )
    assert data.stuck == (Stuck(N2, "IN_MCE_INVENTORY", 1, 8),)


def test_power_health_leaderboard_and_price_list(
    ledger: tuple[Conn, datetime], data: ReportData
) -> None:
    _, now = ledger
    assert sorted(data.power, key=lambda p: p.network) == [
        Power(N1, now - 5 * M, 12_000.0, 40), Power(N2, now - 5 * M, 5_000.0, 16),
    ]  # fmt: skip
    assert data.health is not None
    assert (data.health.status, data.health.failed_sources, data.health.imported_assets) == (
        "ok",
        1,
        40,
    )
    assert data.health.finished_at == now - 3 * M
    top = [
        (t.server, t.gpus, round(t.gpu_hours), t.usd, t.since_lower_bound) for t in data.top_waste
    ]
    assert top == [("gpu-a1", 8, 384, pytest.approx(3840), False),
                   ("gpu-a2", 8, 160, pytest.approx(1920), False),
                   ("gpu-a4", 8, 40, None, True)]  # fmt: skip
    assert data.price_list is not None and data.price_list.region == "us-east-1"


def test_waste_hours_count_unused_test_and_barely_used_in_the_window(data: ReportData) -> None:
    """
    The brief's cost: test first (gpu-a5 on the prep cluster), then empty, then too little traffic.

    gpu-a3's empty stretch counts its last 18 hours in the window; gpu-a7 is out of scope.
    """
    rounded = [
        replace(w, gpu_hours=round(w.gpu_hours, 6), usd=None if w.usd is None else round(w.usd, 6))
        for w in data.waste
    ]
    assert rounded == [
        WasteHours("empty", 192 + 128 + 144 + 40.0, 1920 + 1536 + 720.0, True),
        WasteHours("not_served", 96 + 96.0, 480 + 480.0, False),
        WasteHours("test", 192.0, 960.0, False),
    ]


def test_test_workload_names_are_plain_words(ledger: tuple[Conn, datetime]) -> None:
    """A name with `-` or `.` matches as written; `qwen` alone marks the lab model test."""
    _, now = ledger
    scope = SCOPE.model_copy(update={"test_workload_names": ["no.such-name", "qwen"]})
    assert scope.test_workload_pattern == r"no\.such\-name|qwen"
    with psycopg.connect(DSN or "", autocommit=True) as fresh:
        models = collect(fresh, scope, now).test_models
    assert [m.workload for m in models] == [
        "inference/LLMInferenceService/scout",
        "llm-lab/LLMInferenceService/qwen",
    ]
    for bad in (["lab|test"], [".*"], [""], []):
        with pytest.raises(ValueError):
            ReportScope.model_validate(SCOPE.model_dump() | {"test_workload_names": bad})


def test_test_comes_first_and_every_idle_server_is_listed(ledger: tuple[Conn, datetime]) -> None:
    """
    The user: test GPUs are test whatever they do, never idle or to review; all idle servers.

    gpu-t1 is empty on the prep cluster and gpu-t2 holds a lab model with low use: both test.
    gpu-t3 is an ML job barely using its GPUs, gpu-t4 in maintenance, gpu-t5..t7 empty H200s.
    """
    conn, now = ledger
    extra = [("t1", H200), ("t2", H100), ("t3", H100), ("t4", B200), ("t5", H200), ("t6", H200),
             ("t7", H200)]  # fmt: skip
    try:
        for name, model in extra:
            conn.execute(
                "INSERT INTO assets (asset_id, vendor, serial, name, gpu_model, gpu_count,"
                " first_observed_at, last_observed_at) VALUES (%s, 'dell', %s, %s, %s, 8, %s, %s)",
                (f"dell:{name}", name, f"gpu-{name}", model, now - 200 * H, now - 5 * M),
            )
        _interval(conn, "dell:t1", "IDLE", "NO_WORKLOAD", 8, now - 40 * H, cluster=PREP,
                  stage="EMPTY", entered=now - 40 * H, model=H200)  # fmt: skip
        _interval(conn, "dell:t2", "IDLE", "LOW_USE", 4, now - 30 * H, cluster=LLM,
                  stage="SERVING", entered=now - 30 * H, holder="llm-lab/LLMInferenceService/qwen",
                  model=H100)  # fmt: skip
        _interval(conn, "dell:t3", "IDLE", "LOW_GPU_UTILIZATION", 8, now - 9 * H, cluster=LLM,
                  stage="MACHINE_LEARNING", entered=now - 9 * H, holder="research/Job/train",
                  model=H100)  # fmt: skip
        _interval(conn, "dell:t4", "NOT_CHARGED", "MAINTENANCE", 8, now - 9 * H, cluster=LLM,
                  model=B200)  # fmt: skip
        for name, hours in (("t5", 10), ("t6", 20), ("t7", 30)):
            _interval(conn, f"dell:{name}", "IDLE", "NO_WORKLOAD", 8, now - hours * H,
                      cluster=LLM, stage="EMPTY", entered=now - hours * H, model=H200)  # fmt: skip
        with psycopg.connect(DSN or "", autocommit=True) as fresh:
            got = collect(fresh, SCOPE, now)
    finally:
        conn.execute("DELETE FROM capacity_intervals WHERE asset_id LIKE 'dell:t%'")
        conn.execute("DELETE FROM assets WHERE asset_id LIKE 'dell:t%'")
    b200, h100, h200 = (CANONICAL[m][0] for m in (B200, H100, H200))
    parts = {Part(N1, h200, "test", 8), Part(N1, h100, "test", 12), Part(N1, h100, "low_use", 8),
             Part(N1, b200, "repair", 8), Part(N1, h200, "empty", 32)}  # fmt: skip
    assert parts <= set(got.composition)
    assert [(t.server, t.usd and round(t.usd)) for t in got.top_waste] == [
        ("gpu-a1", 3840), ("gpu-t7", 2400), ("gpu-a2", 1920), ("gpu-t6", 1600), ("gpu-t5", 800),
        ("gpu-a4", None),
    ]  # fmt: skip
    assert sum(g.total_gpus for g in got.unused if g.still_idle) == 48  # 24 + t5..t7, not t1
    assert got.idle_day_ago == 24  # gpu-a1, gpu-a3 and gpu-t7; not gpu-t1 on the prep cluster
    assert "llm-lab/LLMInferenceService/qwen" not in {u.workload for u in got.under_used}


@pytest.fixture
def restore_logging() -> Iterator[None]:
    """`ttv-report` configures logging for the process; put it back afterwards."""
    handlers = logging.getLogger().handlers[:]
    yield
    logging.getLogger().handlers[:] = handlers
    structlog.reset_defaults()


def _settings(tmp_path: Path, *, mail: bool, layout: str | None = None) -> Path:
    raw: dict[str, Any] = {
        "networks": [N1, N2],
        "scope": {"cluster_pattern": "llm|bpod", "test_cluster_pattern": "prep|test",
                  "test_workload_names": ["lab", "test"]},
    }  # fmt: skip
    if layout:
        raw["layout"] = layout
    if mail:
        key = tmp_path / "api-key"
        key.write_text("synthetic-mail-key-never-log-me\n")
        raw["mail"] = {
            "url": "https://mail-api.example.internal/mail/send",
            "from": "gpu-ttv@example.internal",
            "recipients": ["a@example.internal"],
            "api_key_file": str(key),
            "ca_file": "tests/fixtures/report/synthetic-ca.pem",
        }
    path = tmp_path / "report.yaml"
    path.write_text(json.dumps(raw))
    return path


@pytest.mark.usefixtures("ledger", "restore_logging")
def test_dry_run_prints_the_brief_and_sends_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "send", lambda *_a, **_k: pytest.fail("a dry run must not send"))
    args = ["--dry-run", "--format", "text", "--config", str(_settings(tmp_path, mail=False))]
    assert cli.main([*args, "--database-url", DSN or ""]) == 0
    out, err = capsys.readouterr()
    text = out.splitlines()
    assert "▲ 8 vs yesterday" in text  # 24 unused now, 16 a day ago
    assert "≥ $6.1K in 24 h, at AWS prices" in text  # 4,176 unused + 960 test + 960 barely used
    i = text.index("BY GPU TYPE, BIGGEST FIRST")
    assert text[i + 2 : i + 7] == [
        "B300 288GB 8 — — 8 100% of 8", "B200 180GB 8 — — 8 100% of 8",
        "H200 141GB 8 — — 8 50% of 16", "H100 80GB — 8 8 16 67% of 24",
        "Total 24 8 8 40 71% of 56",
    ]  # fmt: skip
    assert "gpu-a1" not in out and "contracts" not in out  # no server or model names
    events = [json.loads(line) for line in err.splitlines()]
    assert events[0]["event"] == "report.rendered" and events[0]["layout"] == "brief"


@pytest.mark.usefixtures("ledger", "restore_logging")
def test_dry_run_prints_the_wall_and_sends_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "send", lambda *_a, **_k: pytest.fail("a dry run must not send"))
    settings = _settings(tmp_path, mail=False, layout="wall")
    args = ["--dry-run", "--format", "text", "--config", str(settings)]
    assert cli.main([*args, "--database-url", DSN or ""]) == 0
    out, err = capsys.readouterr()
    assert "16 GPUs with nothing running clearly unused" in out
    assert "8 GPUs with nothing running clearly unused" in out
    assert "ocp4-llm-prep — 1 server of 8\u00d7 H100 80GB" in out
    assert "14 GPUs for test" in out  # 8 on llm-prep + qwen 4 + thing 2; scout's 8 once
    events = [json.loads(line) for line in err.splitlines()]
    assert [e["event"] for e in events] == ["report.rendered", "report.dry_run"]
    assert events[0]["unused_gpus"] == 24 and events[0]["fleet_gpus"] == 56


@pytest.mark.usefixtures("ledger", "restore_logging")
def test_a_send_logs_sent_ok_and_never_the_key(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[str] = []

    def fake_send(settings: Any, report: Any) -> Sent:
        sent.append(report.subject)
        return Sent(201, 1, 0, 1)

    monkeypatch.setattr(cli, "send", fake_send)
    config = _settings(tmp_path, mail=True)
    assert cli.main(["--config", str(config), "--database-url", DSN or ""]) == 0
    out, _ = capsys.readouterr()
    assert "synthetic-mail-key-never-log-me" not in out and (DSN or "x") not in out
    [line] = [json.loads(x) for x in out.splitlines() if '"report.sent"' in x]
    assert (line["result"], line["accepted"], line["rejected"], line["recipients"]) == (
        "SENT-OK", 1, 0, 1,
    )  # fmt: skip
    assert len(sent) == 1 and sent[0].endswith("24 GPUs unused, 8 on test, 71% of 56 wasted")


@pytest.mark.usefixtures("restore_logging")
def test_bad_settings_stop_before_the_database(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["--config", str(_settings(tmp_path, mail=False)), "--database-url", "x"]) == 2
    out, _ = capsys.readouterr()
    assert '"error": "no mail settings"' in out
