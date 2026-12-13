"""The daily brief (ADR-0014, brief layout, 0.10.0): unused, test and total waste, by GPU type."""

from __future__ import annotations

import re
from dataclasses import replace

import pytest

from report_sample import B200, B300, H100, H200, L40S, N1, N2, NOW, H, config, sample
from ttv.report.brief import WIDTH, render_brief, usd_short
from ttv.report.collect import Part, WasteHours
from ttv.report.render import html_to_text


def lines(**changes: object) -> list[str]:
    """
    A brief's text copy, line by line.

    Args:
        **changes (object): Fields of the sample to replace.

    Returns:
        list[str]: The lines.
    """
    return render_brief(sample(**changes), config()).text.splitlines()


def test_short_money_is_a_lower_bound_when_partly_unpriced() -> None:
    assert [usd_short(480.0, False), usd_short(40_496.4, True), usd_short(13_440.0, False),
            usd_short(None, True), usd_short(999_960.0, False),
            usd_short(1_260_000.0, False)] == [
        "$480", "≥ $40.5K", "$13.4K", "not priced", "$1M", "$1.3M",
    ]  # fmt: skip


def test_the_html_is_outlook_safe_and_one_page_wide() -> None:
    html = render_brief(sample(), config()).html
    for banned in ("<style", "<link", "<script", "<img", "display:flex", "display:grid", "@import",
                   "class=", "url("):  # fmt: skip
        assert banned not in html, banned
    assert f'width="{WIDTH}"' in html and "Segoe UI" in html
    assert html.startswith("<div") and "<html" not in html
    assert re.findall(r'href="([^"]+)"', html) == ["https://grafana.example.internal/d/ttv-home"]


def test_subject_and_the_three_numbers() -> None:
    """The user: unused first, then test, then total waste; barely used only in the table."""
    out = render_brief(sample(), config())
    assert out.subject == (
        "GPU Time-to-Value daily brief, Monday, 7 December 2026: 68 GPUs unused, 20 on test, "
        "12% of 832 wasted"
    )
    text = out.text.splitlines()
    assert text[2:13] == [
        "UNUSED", "68 8.2%", "of 832 GPUs", "▲ 6 vs yesterday",
        "TEST", "20 2.4%", "of 832 GPUs",
        "TOTAL WASTE", "102 12%", "unused, test and barely used",
        "≥ $60.6K in 24 h, at AWS prices",
    ]  # fmt: skip
    assert "BARELY USED" not in text
    assert "llm / bpod clusters · both networks · last 24 hours · data as of 19:57" in text


@pytest.mark.parametrize(
    ("before", "expected"),
    [(None, "no comparison yet"), (68, "same as yesterday"), (70, "▼ 2 vs yesterday")],
)
def test_unused_now_against_a_day_ago(before: int | None, expected: str) -> None:
    """Before the ledger had data a day ago there is nothing to compare: never "▲ 68"."""
    text = lines(idle_day_ago=before)
    assert text[text.index("UNUSED") + 3] == expected


def test_gpu_types_come_biggest_first_with_total_waste_and_its_share() -> None:
    """The user: an unused B300 is far worse than an unused H100, so it comes first."""
    text = lines()
    i = text.index("BY GPU TYPE, BIGGEST FIRST")
    assert text[i + 1 : i + 7] == [
        "GPU type Unused Test Barely used Total waste",
        "B300 288GB 16 — — 16 12% of 128",
        "B200 180GB 16 — 4 20 10% of 192",
        "H200 141GB 32 — 8 40 12% of 320",
        "H100 80GB 4 20 2 26 15% of 176",
        "Total 68 20 14 102 12% of 832",
    ]
    assert not any(ln.startswith("L40S") for ln in text)  # nothing wasted: no line
    assert 68 + 20 + 14 == 102


def test_types_sort_by_memory_whatever_order_they_come_in() -> None:
    """Types without a size in their name come after those with one; unknown comes last."""
    composition = (
        Part(N1, "Unknown model", "empty", 8), Part(N1, H100, "empty", 8),
        Part(N1, L40S, "empty", 8), Part(N2, H200, "test", 8), Part(N2, B300, "not_served", 8),
        Part(N1, B200, "in_use", 8),
    )  # fmt: skip
    text = lines(composition=composition)
    i = text.index("GPU type Unused Test Barely used Total waste")
    assert [ln.split()[0] for ln in text[i + 1 : i + 6]] == ["B300", "H200", "H100", "L40S",
                                                            "Unknown"]  # fmt: skip


def test_each_word_has_one_line_and_no_test_name_is_shown() -> None:
    """The user: explain barely used without going deep; the test words stay out of the mail."""
    text = lines()
    i = text.index("Total 68 20 14 102 12% of 832")
    assert text[i + 1 : i + 5] == [
        "■ Unused: the server is ready, but nothing is running on it.",
        "■ Test: on a test cluster, or running a model that is marked as test.",
        "■ Barely used: a model is loaded and holds the GPUs, but hardly anyone uses it. Over the "
        "last 24 hours it got no requests, or less than one request per GPU per hour, or its GPUs "
        "ran at under a quarter of their power.",
        "■ Total waste: unused, test and barely used together.",
    ]
    out = render_brief(
        sample(),
        config(
            scope={
                "cluster_pattern": "llm|bpod",
                "test_cluster_pattern": "prep|test",
                "test_workload_names": ["lab", "test", "lipper"],
            }
        ),
    )
    assert "lipper" not in out.html and "lab/test" not in out.html  # fmt: skip


def test_no_server_or_model_is_named() -> None:
    """The reader cares that GPUs are unused, not which server; names are in the dashboards."""
    html = render_brief(sample(), config()).html
    for name in ("gpu-h200-017", "gpu-b300-009", "embed", "contracts", "qwen", "ocp4-llm-prep"):
        assert name not in html, name


def test_the_cost_counts_every_waste_part_and_unknown_money_is_never_zero() -> None:
    text = lines()
    assert text[12] == "≥ $60.6K in 24 h, at AWS prices"  # 40,496 + 10,464 + 9,600, some unpriced
    footer = text[-1]
    assert "≥ marks a lower bound: a GPU type with no AWS price." in footer
    assert "24 GPUs have no data yet and are not counted." in footer
    unpriced = (WasteHours("empty", 120.0, None, True), WasteHours("other", 9.0, 1.0, False))
    assert lines(waste=unpriced)[12] == "120 GPU-hours in 24 h, no AWS price"
    priced = (WasteHours("test", 24.0, 480.0, False),)
    text = lines(waste=priced)
    assert text[12] == "$480 in 24 h, at AWS prices" and "lower bound" not in text[-1]
    assert lines(waste=())[12] == "no waste in the last 24 h"


def test_one_gpu_without_data_reads_as_one() -> None:
    composition = (Part(N1, H200, "empty", 8), Part(N1, H200, "no_data", 1))
    assert "1 GPU has no data yet and is not counted." in lines(composition=composition)[-1]


def test_unknown_is_never_zero() -> None:
    """No fleet, no scan: the brief says so instead of showing zeros."""
    data = sample(fleet=(), composition=(), unused=(), under_used=(), top_waste=(), health=None,
                  idle_day_ago=None, waste=())  # fmt: skip
    out = render_brief(data, config())
    assert out.subject.endswith(": no data")
    assert "No engine scan has finished yet: every number below is incomplete." in out.text
    assert "No server of the llm / bpod clusters is in the ledger yet." in out.text
    assert out.text.count("No data") == 3 and "0 of 0" not in out.text
    assert "BY GPU TYPE" not in out.text and "No scan has finished yet." in out.text


def test_old_data_puts_a_warning_at_the_top() -> None:
    health = sample().health
    assert health is not None
    text = lines(health=replace(health, finished_at=NOW - 5 * H))
    assert text[2].startswith("The data may be out of date: the last scan finished Mon 7 Dec")


def test_nothing_wasted() -> None:
    composition = (Part(N1, H200, "in_use", 512), Part(N2, B300, "in_use", 320))
    text = lines(composition=composition, idle_day_ago=0, waste=())
    assert text[3] == "0 0%" and "same as yesterday" in text
    assert "No GPU is unused, on test or barely used right now." in text


def test_the_text_copy_is_the_html_without_tags() -> None:
    out = render_brief(sample(), config())
    assert "<" not in out.text and "&nbsp;" not in out.text and "\xa0" not in out.text
    assert out.text == html_to_text(out.html)


def test_colors_survive_a_dark_mode_repaint() -> None:
    """One light design: no near-white fill but the page and the card, no near-white text."""
    html = render_brief(sample(health=None), config()).html  # with the warning's fill
    fills = set(re.findall(r'bgcolor="(#[0-9a-f]{6})"', html))
    assert fills == {"#f3f4f6", "#ffffff", "#1f3a5f", "#fef3f2"}
    texts = set(re.findall(r"(?<![-\w])color:(#[0-9a-f]{6})", html))
    assert texts >= {"#b42318", "#4e6a92", "#b45309"}
    assert "#9ca3af" not in texts and "#ffffff" not in texts
