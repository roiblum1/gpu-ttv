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
)
from ttv.report.config import ReportConfig

NOW = datetime(2026, 12, 7, 18, 0, tzinfo=UTC)  # 20:00 in Israel
H, MIN = timedelta(hours=1), timedelta(minutes=1)
H200 = "NVIDIA H200 141GB"
N1, N2 = "network1", "network2"


def sample(**changes: Any) -> ReportData:
    """
    A report's numbers: network1 512 GPUs, network2 320; 68 GPUs unused now.

    Args:
        **changes (Any): Fields to replace.

    Returns:
        ReportData: The numbers.
    """
    data = ReportData(
        now=NOW,
        fleet=(Fleet(N1, 64, 512), Fleet(N2, 40, 320)),
        composition=(
            Part(N1, "in_use", 390),
            Part(N1, "test", 20),
            Part(N1, "empty", 44),
            Part(N1, "not_served", 10),
            Part(N1, "other_waste", 24),
            Part(N1, "repair", 8),
            Part(N1, "no_data", 16),
            Part(N2, "in_use", 262),
            Part(N2, "empty", 24),
            Part(N2, "not_served", 4),
            Part(N2, "other_waste", 22),
            Part(N2, "no_data", 8),
        ),
        unused=(
            UnusedGroup(N1, "NVIDIA H200 141GB", 8, True, 3, 24, 576.0, 18432.0, False),
            UnusedGroup(N1, "NVIDIA B200 180GB", 8, True, 2, 16, 384.0, 13440.0, False),
            UnusedGroup(N1, "NVIDIA H100 80GB", 4, True, 1, 4, 72.0, 1440.0, False),
            UnusedGroup(N1, "NVIDIA H100 80GB", 0, False, 2, 0, 52.0, 1040.0, False),
            UnusedGroup(N2, "NVIDIA B300 288GB", 8, True, 2, 16, 312.0, None, True),
            UnusedGroup(N2, "NVIDIA H200 141GB", 8, True, 1, 8, 192.0, 6144.0, False),
        ),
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
        top_waste=(
            TopWaste("gpu-h200-017", N1, H200, 8, NOW - 96 * H, False, 768.0, 24576.0),
            TopWaste("gpu-b300-002", N2, "NVIDIA B300 288GB", 8, NOW - 30 * H, True, 240.0, None),
        ),
        price_list=PriceList("us-east-1", datetime(2026, 11, 20, tzinfo=UTC)),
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
            "test_workload_pattern": "lab|test",
        },
    }
    return ReportConfig.model_validate(raw | changes)
