"""Synthetic numbers for the daily report's renderer and mail tests (not a reading of anything)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from ttv.report.collect import (
    Fleet,
    Health,
    Part,
    PriceList,
    ReportData,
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
        day_ago=(  # 24 h earlier: unused 62 (B300 8, B200 20, H200 30, H100 4), test 24
            Part(N2, B300, "empty", 8),
            Part(N1, B200, "empty", 20),
            Part(N1, B200, "test", 8),
            Part(N1, H200, "empty", 30),
            Part(N1, H100, "empty", 4),
            Part(N1, H100, "test", 16),
            Part(N1, H100, "in_use", 156),
        ),
        health=Health(18342, "ok", NOW - 3 * MIN, 0, 312),
        price_list=PriceList("us-east-1", datetime(2026, 11, 20, tzinfo=UTC)),
        waste=(  # unused 1,588 GPU-h, B300 unpriced; test 20 H100 x 24 h; barely used 14 x 24 h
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
