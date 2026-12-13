"""Synthetic numbers for the daily report's renderer and mail tests (not a reading of anything)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from ttv.report.collect import (
    Fleet,
    Health,
    ModelForTest,
    Part,
    Power,
    PriceList,
    ReportData,
    ServersOnTestCluster,
    Stuck,
    TopWaste,
    UnderUsed,
    UnusedGroup,
    WasteHours,
)
from ttv.report.config import ReportConfig

NOW = datetime(2026, 12, 7, 18, 0, tzinfo=UTC)  # 20:00 in Israel
H, MIN = timedelta(hours=1), timedelta(minutes=1)
H200, B200, B300 = "NVIDIA H200 141GB", "NVIDIA B200 180GB", "NVIDIA B300 288GB"
H100, L40S = "NVIDIA H100 80GB", "NVIDIA L40S"
N1, N2 = "network1", "network2"


def sample(**changes: Any) -> ReportData:
    """
    A report's numbers: network1 512 GPUs, network2 320; 68 GPUs unused now, 62 a day ago.

    By type: H200 320, B200 192, H100 176, B300 128 (unpriced), L40S 16.

    Args:
        **changes (Any): Fields to replace.

    Returns:
        ReportData: The numbers.
    """
    data = ReportData(
        now=NOW,
        fleet=(Fleet(N1, 64, 512), Fleet(N2, 40, 320)),
        composition=(
            Part(N1, H200, "in_use", 144),
            Part(N1, H200, "empty", 24),
            Part(N1, H200, "not_served", 8),
            Part(N1, H200, "setup", 8),
            Part(N1, H200, "repair", 8),
            Part(N1, B200, "in_use", 96),
            Part(N1, B200, "empty", 16),
            Part(N1, B200, "setup", 8),
            Part(N1, B200, "no_data", 8),
            Part(N1, H100, "in_use", 134),
            Part(N1, H100, "test", 20),
            Part(N1, H100, "empty", 4),
            Part(N1, H100, "not_served", 2),
            Part(N1, H100, "low_use", 8),
            Part(N1, H100, "no_data", 8),
            Part(N1, L40S, "in_use", 16),
            Part(N2, B300, "in_use", 104),
            Part(N2, B300, "empty", 16),
            Part(N2, B300, "setup", 8),
            Part(N2, H200, "in_use", 98),
            Part(N2, H200, "empty", 8),
            Part(N2, H200, "setup", 14),
            Part(N2, H200, "no_data", 8),
            Part(N2, B200, "in_use", 60),
            Part(N2, B200, "not_served", 4),
        ),
        unused=(
            UnusedGroup(N1, "NVIDIA H200 141GB", 8, True, 3, 24, 576.0, 18432.0, False),
            UnusedGroup(N1, "NVIDIA B200 180GB", 8, True, 2, 16, 384.0, 13440.0, False),
            UnusedGroup(N1, "NVIDIA H100 80GB", 4, True, 1, 4, 72.0, 1440.0, False),
            UnusedGroup(N1, "NVIDIA H100 80GB", 0, False, 2, 0, 52.0, 1040.0, False),
            UnusedGroup(N2, "NVIDIA B300 288GB", 8, True, 2, 16, 312.0, None, True),
            UnusedGroup(N2, "NVIDIA H200 141GB", 8, True, 1, 8, 192.0, 6144.0, False),
        ),
        idle_day_ago=62,
        test_clusters=(
            ServersOnTestCluster(N1, "ocp4-llm-prep", "NVIDIA H100 80GB", 8, 2, 16),
            ServersOnTestCluster(N2, "ocp4-bpod-test", "NVIDIA H200 141GB", 8, 1, 8),
        ),
        test_models=(
            ModelForTest(N1, "llm-lab/LLMInferenceService/qwen", 4, False, "NVIDIA H100 80GB"),
            ModelForTest(N1, "inference/LLMInferenceService/scout", 8, True, "NVIDIA H100 80GB"),
            ModelForTest(N2, "bpod-test/InferenceService/mistral", 2, True, "NVIDIA H200 141GB"),
        ),
        under_used=(
            UnderUsed(N1, "search/LLMInferenceService/embed", "NVIDIA H200 141GB", "LOW_USE", 8),
            UnderUsed(
                N1, "legal/InferenceService/contracts", "NVIDIA H100 80GB", "NO_REAL_DEMAND", 2
            ),
            UnderUsed(N2, "translate/LLMInferenceService/nllb", "NVIDIA B200 180GB", "LOW_USE", 4),
        ),
        stuck=(Stuck(N2, "IN_MCE_INVENTORY", 2, 16),),
        power=(
            Power(N1, NOW - 4 * MIN, 241_300.0, 512),
            Power(N2, NOW - 4 * MIN, 158_900.0, 320),
        ),
        health=Health(18342, "ok", NOW - 3 * MIN, 0, 312),
        top_waste=(  # the nine idle servers, costliest first ($32 H200, $35 B200, $20 H100)
            TopWaste("gpu-h200-017", N1, H200, 8, NOW - 96 * H, False, 768.0, 24576.0),
            TopWaste("gpu-h200-021", N1, H200, 8, NOW - 60 * H, False, 480.0, 15360.0),
            TopWaste("gpu-b200-006", N1, B200, 8, NOW - 40 * H, False, 320.0, 11200.0),
            TopWaste("gpu-h200-108", N2, H200, 8, NOW - 36 * H, True, 288.0, 9216.0),
            TopWaste("gpu-b200-013", N1, B200, 8, NOW - 30 * H, False, 240.0, 8400.0),
            TopWaste("gpu-h200-004", N1, H200, 8, NOW - 26 * H, False, 208.0, 6656.0),
            TopWaste("gpu-h100-031", N1, H100, 4, NOW - 18 * H, False, 72.0, 1440.0),
            TopWaste("gpu-b300-002", N2, B300, 8, NOW - 30 * H, True, 240.0, None),
            TopWaste("gpu-b300-009", N2, B300, 8, NOW - 15 * H, False, 120.0, None),
        ),
        price_list=PriceList("us-east-1", datetime(2026, 11, 20, tzinfo=UTC)),
        waste=(  # unused as above; test 20 H100 x 24 h; barely used 8 H200, 2 H100, 4 B200 x 24 h
            WasteHours("empty", 1588.0, 40496.0, True),
            WasteHours("not_served", 336.0, 10464.0, False),
            WasteHours("test", 480.0, 9600.0, False),
        ),
    )
    return replace(data, **changes)


def config(**changes: Any) -> ReportConfig:
    """
    The report's settings for these numbers, without mail.

    Args:
        **changes (Any): Top-level settings to replace.

    Returns:
        ReportConfig: The settings.
    """
    raw: dict[str, Any] = {
        "timezone": "Asia/Jerusalem",
        "networks": [N1, N2],
        "grafana_url": "https://grafana.example.internal",
        "scope": {
            "cluster_pattern": "llm|bpod",
            "test_cluster_pattern": "prep|test",
            "test_workload_names": ["lab", "test"],
        },
    }
    return ReportConfig.model_validate(raw | changes)
