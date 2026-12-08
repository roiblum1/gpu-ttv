"""The daily report's HTML and text (ADR-0014): Outlook-safe, honest, unused in two groups."""

from __future__ import annotations

import re
from dataclasses import replace

import pytest

from report_sample import N1, N2, NOW, H, config, sample
from ttv.report.collect import UnusedGroup
from ttv.report.render import THEMES, html_to_text, kinds, money, num, percent, render, split


def test_numbers_have_separators_and_no_trailing_zero() -> None:
    assert [num(x) for x in (1234.0, 12.5, 3.0, 0.04, None)] == [
        "1,234",
        "12.5",
        "3",
        "0",
        "No data",
    ]
    assert [percent(1, 1000), percent(68, 832), percent(1, 0)] == ["0.1%", "8.2%", None]
    assert [money(40496.4, False), money(480.0, True), money(None, True)] == [
        "$40,496", "≥ $480", "no AWS price",
    ]  # fmt: skip
    assert kinds([("NVIDIA H100 80GB", 8), ("NVIDIA L40S", 4), ("H100 80GB", 8)]) == (
        "16\u00d7 H100 80GB, 4\u00d7 L40S"
    )


def test_the_html_is_outlook_safe() -> None:
    html = render(sample(), config()).html
    for banned in ("<style", "<link", "<script", "<img", "display:flex", "display:grid", "@import",
                   "class=", "url("):  # fmt: skip
        assert banned not in html, banned
    assert 'width="780"' in html and "Segoe UI" in html
    assert html.startswith("<div") and "<html" not in html
    links = re.findall(r'href="([^"]+)"', html)
    assert links == ["https://grafana.example.internal/d/ttv-home"]


def test_kpis_summary_and_subject() -> None:
    out = render(sample(), config())
    assert (
        out.subject
        == "GPU Time-to-Value daily report, Monday, 7 December 2026: 68 of 832 GPUs unused"
    )
    text = out.text
    expected_parts = (
        "832", "on 104 servers", "68", "8.2% of fleet", "≥ $40,496", "1,588 GPU-h at AWS prices",
        "14 GPUs · to check",
        "The largest single waste is gpu-h200-017 (8 GPUs H200 141GB, network1)",
    )  # fmt: skip
    for expected in expected_parts:
        assert expected in text, expected
    assert "DATA AS OF" in text and "19:57" in text  # 17:57 UTC in Israel


def test_unused_is_split_into_nothing_running_and_not_served_enough() -> None:
    """The user: empty servers are clearly the biggest problem; models not served well, to check."""
    lines = render(sample(), config()).text.splitlines()
    first = lines.index("44 GPUs with nothing running clearly unused")
    assert lines[first + 1] == (
        "6 servers · 8.6% of the network · 1,084 GPU-h, $34,352 in the last 24 h"
    )
    assert lines[first + 2] == "3 servers of 8\u00d7 H200 141GB — 576 GPU-h, $18,432"
    assert "2 servers idle part of the day, back in use now (dashed) — 52 GPU-h, $1,040" in lines
    served = lines.index("10 GPUs on models not served enough to check")
    assert lines[served + 1] == "2 models · 2% of the network"
    assert "embed (search) — 8\u00d7 H200 141GB, barely used" in lines
    assert "contracts (legal) — 2\u00d7 H100 80GB, no requests" in lines


def test_the_server_wall_has_a_tile_per_server_and_per_model() -> None:
    """Idea 3, chosen by the user: every idle server a red tile, models outlined, test gray."""
    html = render(sample(), config()).html
    dark = THEMES["dark"]
    filled = f'bgcolor="{dark.red}" style="width:44px;height:44px'
    assert html.count(filled) == 3 + 2 + 1 + 2 + 1  # network1's 6 idle servers, network2's 3
    assert html.count("border:2px dashed") == 2  # back in use
    assert html.count(f"border:2px solid {dark.amber}") == 3  # three models not served enough
    many = (UnusedGroup(N1, "NVIDIA H100 80GB", 8, True, 50, 400, 1200.0, 6000.0, False),)
    crowded = render(sample(unused=many), config())
    assert crowded.html.count(filled) == 39 and "+ 11 more servers" in crowded.text


def test_test_clusters_and_models_show_gpus_by_type() -> None:
    """A test model on a test cluster is on those servers already: counted once (scout)."""
    lines = render(sample(), config()).text.splitlines()
    assert "20 GPUs for test" in lines  # 16 on prep + qwen's 4 elsewhere; not scout's 8 again
    assert (
        "16 on prep/test clusters (16\u00d7 H100 80GB) · 4 more on lab/test models elsewhere · "
        "2 models for test · 3.9% of the network" in lines
    )
    assert "ocp4-llm-prep — 2 servers of 8\u00d7 H100 80GB" in lines
    assert "qwen (llm-lab) — 4\u00d7 H100 80GB, lab/test name" in lines
    assert "scout (inference) — 8\u00d7 H100 80GB, on a test cluster" in lines


def test_networks_keep_their_colors_and_order() -> None:
    html = render(sample(), config()).html
    dark = THEMES["dark"]
    edge = "border-left:4px solid {}"
    assert html.index(edge.format(dark.blue)) < html.index(edge.format(dark.orange))
    assert html.index(">network1<") < html.index(">network2<")
    reversed_ = render(sample(), config(networks=[N2, N1])).html
    assert reversed_.index(">network2<") < reversed_.index(">network1<")


def test_at_most_eight_legend_lines_then_how_many_more() -> None:
    groups = tuple(
        UnusedGroup(N1, f"Model {i}", 8, True, 1, 8, 24.0, 240.0, False) for i in range(11)
    )
    text = render(sample(unused=groups), config()).text
    assert "… and 3 more lines" in text
    assert text.count("1 server of 8\u00d7 Model") == 8


def test_unknown_is_never_zero() -> None:
    """No fleet, no scan, stale power: the mail says so instead of showing zeros."""
    out = render(sample(fleet=(), unused=(), health=None, power=(), top_waste=()), config())
    assert out.subject.endswith(": no data")
    assert "No data" in out.text and "No engine scan has finished yet" in out.text
    assert "no power reading" not in out.text  # no network section without servers
    health = sample().health
    assert health is not None
    stale = render(sample(health=replace(health, finished_at=NOW - 5 * H)), config())
    assert (
        "The data may be out of date: the last scan finished Mon 7 Dec, 15:00, 5 hours"
        in stale.text
    )
    old_power = sample().power[0]
    late = render(sample(power=(replace(old_power, observed_at=NOW - 2 * H),)), config())
    assert "power last read Mon 7 Dec, 18:00" in late.text and "no power reading" in late.text


def test_names_are_escaped() -> None:
    bad = sample().under_used[0]
    data = sample(under_used=(replace(bad, workload="x/Kind/<img src=x onerror=alert(1)>"),))
    html = render(data, config()).html
    assert "<img" not in html and "&lt;img src=x onerror=alert(1)&gt;" in html


@pytest.mark.parametrize("field", ["html", "text"])
def test_the_text_copy_is_the_html_without_tags_or_bars(field: str) -> None:
    out = render(sample(), config())
    if field == "text":
        assert "<" not in out.text and "&nbsp;" not in out.text and "\xa0" not in out.text
        assert out.text == html_to_text(out.html)
    else:
        assert out.html.count('aria-hidden="true"') > 10  # bars, left out of the text


def test_unpriced_costs_are_lower_bounds() -> None:
    text = render(sample(), config()).text
    assert "2 servers of 8\u00d7 B300 288GB — 312 GPU-h, no AWS price" in text
    assert "3 servers · 7.5% of the network · 504 GPU-h, ≥ $6,144 in the last 24 h" in text
    assert "gpu-b200-013 ·" in text and "gpu-h200-004" not in text  # the wall keeps its top five
    unpriced = render(sample(top_waste=sample().top_waste[-2:]), config()).text
    assert "gpu-b300-002 · 8 GPUs B300 288GB · network2" in unpriced
    assert "no AWS price · 240 GPU-h" in unpriced
    assert "empty since before Sun 6 Dec, 14:00" in unpriced
    assert N2 in text


def test_where_the_gpus_are_adds_up_to_the_fleet() -> None:
    """One stacked bar for the fleet and one per network; its parts sum to the fleet."""
    text = render(sample(), config()).text
    assert "Where the 832 GPUs are now" in text
    for label, value in (("In use", "652 78%"), ("For test", "20 2.4%"),
                         ("Nothing running", "68 8.2%"), ("Not served enough", "14 1.7%"),
                         ("Other idle", "46 5.5%"), ("In repair", "8 1%"),
                         ("No data", "24 2.9%")):  # fmt: skip
        assert f"{label}\n{value}" in text, label
    dot = "\u25cf"
    assert (
        f"{dot} 76% in use {dot} 3.9% for test {dot} 8.6% nothing running {dot} 2% not served"
        in text
    )
    html = render(sample(), config()).html
    dark = THEMES["dark"]
    for color in (dark.green, dark.cyan, dark.red, dark.amber, dark.violet):
        assert f'<span style="color:{color};font-size:16px;line-height:16px;">{dot}</span>' in html
    assert split([652, 20, 68, 14, 46, 8, 24], 692) == [541, 17, 57, 12, 38, 7, 20]
    assert sum(split([1, 999], 100)) == 100 and split([1, 999], 100)[0] == 3  # always visible
    assert split([0, 0], 100) == [0, 0]


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_both_themes_paint_every_background(theme: str) -> None:
    """Dark stays dark in every client: the page, the mail and every panel carry bgcolor."""
    colors = THEMES[theme]
    html = render(sample(), config(theme=theme)).html
    for color in (colors.page, colors.card, colors.panel, colors.header):
        assert f'bgcolor="{color}"' in html, color
    assert f"background-image:{colors.header_image}" in html


def test_the_theme_is_dark_unless_set() -> None:
    assert config().theme == "dark"
    with pytest.raises(ValueError, match="theme"):
        config(theme="neon")
