"""The daily brief (ADR-0014, brief layout): one page, Outlook-safe, honest, sorted by money."""

from __future__ import annotations

import re
from dataclasses import replace

import pytest

from report_sample import B300, H100, MIN, N1, N2, NOW, H, config, sample
from ttv.report.brief import WIDTH, render_brief, usd_short
from ttv.report.collect import Part, UnusedGroup
from ttv.report.render import html_to_text


def lines() -> list[str]:
    """
    The sample brief's text copy, line by line.

    Returns:
        list[str]: The lines.
    """
    return render_brief(sample(), config()).text.splitlines()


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


def test_headline_subject_and_kpis() -> None:
    out = render_brief(sample(), config())
    assert out.subject == (
        "GPU Time-to-Value daily brief, Monday, 7 December 2026: 68 of 832 GPUs idle"
    )
    text = lines()
    assert (
        "8% of our GPUs are idle with nothing running. Idle time cost at least $40.5K in the "
        "last 24 hours, at AWS prices." in text
    )
    assert (
        "68 of 832 GPUs, on 9 servers. The cost also counts 2 servers that were idle earlier and "
        "are back in use now." in text
    )
    i = text.index("IDLE NOW")
    assert text[i + 1 : i + 3] == ["68 8.2%", "▲ 6 vs yesterday"]
    i = text.index("IDLE COST, LAST 24 H")
    assert text[i + 1 : i + 4] == ["≥ $40.5K", "1,588 GPU-hours", "incl. 2 servers back in use now"]
    i = text.index("MODELS TO REVIEW")
    assert text[i + 1 : i + 3] == ["3 14 GPUs", "loaded, too little traffic"]
    assert "llm / bpod clusters · both networks · last 24 hours · data as of 19:57" in text


@pytest.mark.parametrize(
    ("before", "expected"),
    [(None, "no comparison yet"), (68, "same as yesterday"), (70, "▼ 2 vs yesterday")],
)
def test_idle_now_against_a_day_ago(before: int | None, expected: str) -> None:
    """Before the ledger had data a day ago there is nothing to compare: never "▲ 68"."""
    text = render_brief(sample(idle_day_ago=before), config()).text.splitlines()
    assert text[text.index("IDLE NOW") + 2] == expected


def test_where_the_gpus_are_has_eight_parts_that_sum_to_the_fleet() -> None:
    """The user: "Not ready yet" was unclear, so set up, repair and no data are each named."""
    text = lines()
    assert "WHERE THE 832 GPUS ARE" in text
    pairs = [("In use", "652 78%"), ("Non-production", "20 2.4%"), ("Idle", "68 8.2%"),
             ("Too little traffic", "14 1.7%"), ("Other workloads", "8 1%"),
             ("Being set up", "38 4.6%"), ("In repair", "8 1%"),
             ("No data", "24 2.9%")]  # fmt: skip
    for name, value in pairs:
        assert text[text.index(f"■ {name}") + 1] == value, name
    assert 652 + 20 + 68 + 14 + 8 + 38 + 8 + 24 == 832
    i = text.index("■ No data") + 2
    assert text[i : i + 5] == [  # the user: each meaning on its own line, to make it readable
        "Non-production: on prep/test clusters, or held by a workload whose namespace or name "
        "contains lab/test, whatever it is doing.",
        "Other workloads: running a workload that is not vLLM, such as an ML job or a notebook.",
        "Being set up: not in a cluster yet, node or GPU drivers not ready, a model or job still "
        "starting, or broken hardware not yet in repair.",
        "In repair: in maintenance, or excluded from the count.",
        "No data: no verdict yet: the model has run less than 24 hours, or a source is stale or "
        "unreachable.",
    ]


def test_a_part_the_brief_does_not_know_counts_as_no_data() -> None:
    data = sample(composition=(Part(N1, H100, "in_use", 8), Part(N1, H100, "someday", 8)))
    text = render_brief(data, config()).text.splitlines()
    assert text[text.index("■ No data") + 1] == "8 1%"  # a share of the 832-GPU fleet


def test_gpu_types_come_most_money_lost_first_with_cost_in_the_last_column() -> None:
    """The user: idle cost is the least interesting column, so it is last; sort by money."""
    text = lines()
    i = text.index("BY GPU TYPE")
    assert text[i + 1 : i + 8] == [
        "In fleet Idle now Too little traffic Non-production Idle cost, 24 h",
        "H200 141GB 320 32 10% 8 — $24.6K",
        "B200 180GB 192 16 8.3% 4 — $13.4K",
        "H100 80GB 176 4 2.3% 2 20 $2.5K",
        "B300 288GB 128 16 12% — — not priced",
        "L40S 16 0 — — —",
        "Total 832 68 · 8.2% 14 · 1.7% 20 · 2.4% ≥ $40.5K",
    ]


def test_unpriced_idle_time_sorts_after_priced_money_by_hours() -> None:
    """Its money is unknown, not zero: after every priced type, before types with no idle time."""
    data = sample(
        composition=(Part(N1, H100, "empty", 8), Part(N1, B300, "empty", 8),
                     Part(N1, "NVIDIA A100", "in_use", 64), Part(N2, "NVIDIA L4", "empty", 8)),
        unused=(UnusedGroup(N1, H100, 8, True, 1, 8, 10.0, 50.0, False),
                UnusedGroup(N1, B300, 8, True, 1, 8, 400.0, None, True),
                UnusedGroup(N2, "NVIDIA L4", 8, True, 1, 8, 900.0, None, True)),
    )  # fmt: skip
    text = render_brief(data, config()).text.splitlines()
    i = text.index("BY GPU TYPE")
    assert [ln.split()[0] for ln in text[i + 2 : i + 6]] == ["H100", "L4", "B300", "A100"]


def test_networks_keep_their_order_with_cost_last() -> None:
    text = lines()
    i = text.index("BY NETWORK")
    assert text[i + 1 : i + 4] == [
        "GPUs In use Idle now To review Idle cost, 24 h",
        "network1 512 76% 44 8.6% 2 models $34.4K",
        "network2 320 82% 24 7.5% 1 model ≥ $6.1K",
    ]
    reversed_ = render_brief(sample(), config(networks=[N2, N1])).text
    assert reversed_.index("network2 320") < reversed_.index("network1 512")
    alone = sample(fleet=sample().fleet[:1], unused=sample().unused[:4])
    assert "BY NETWORK" not in render_brief(alone, config()).text  # one network: no table


def test_where_to_act_lists_every_idle_server_then_the_models_to_review() -> None:
    """The user: every idle server, most money lost first; "≥" when it was empty at first sight."""
    text = lines()
    i = text.index("WHERE TO ACT")
    assert text[i + 1 : i + 19] == [
        "1 Reassign or release 9 idle servers",
        "Costliest first. Each cost counts from when the server became empty.",
        "68 GPUs",
        "idle now",
        "Server GPU type Network GPUs Empty for Idle cost so far",
        "gpu-h200-017 H200 141GB network1 8 4 days $24.6K",
        "gpu-h200-021 H200 141GB network1 8 2.5 days $15.4K",
        "gpu-b200-006 B200 180GB network1 8 40 hours $11.2K",
        "gpu-h200-108 H200 141GB network2 8 ≥ 36 hours ≥ $9.2K",
        "gpu-b200-013 B200 180GB network1 8 30 hours $8.4K",
        "gpu-h200-004 H200 141GB network1 8 26 hours $6.7K",
        "gpu-h100-031 H100 80GB network1 4 18 hours $1.4K",
        "gpu-b300-002 B300 288GB network2 8 ≥ 30 hours not priced",
        "gpu-b300-009 B300 288GB network2 8 15 hours not priced",
        "2 Review embed, nllb and contracts",
        "3 models · barely used or no requests in the last 24 hours",
        "14 GPUs",
        "to review",
    ]
    assert text[i + 19].startswith("Costs are what") and (
        "≥ marks a lower bound: a GPU model with no AWS price, or a server already empty when "
        "first seen." in text[i + 19]
    )


def test_idle_servers_sort_by_money_whatever_order_they_come_in() -> None:
    """Priced first by AWS price, then unpriced by GPU-hours: unknown money is never zero."""
    top = sample().top_waste
    shuffled = (top[8], top[3], top[0], top[7], top[5], top[1], top[6], top[4], top[2])
    text = render_brief(sample(top_waste=shuffled, under_used=()), config()).text.splitlines()
    i = text.index("Server GPU type Network GPUs Empty for Idle cost so far")
    assert [ln.split()[0] for ln in text[i + 1 : i + 10]] == [w.server for w in top]
    assert "2 Review" not in "\n".join(text)  # no model to review: the servers are the only item


def test_one_idle_server_and_hours_under_one() -> None:
    w = replace(sample().top_waste[0], since=NOW - 20 * MIN, gpu_hours=2.7, usd=86.4)
    text = render_brief(sample(top_waste=(w,)), config()).text
    assert "1 Reassign or release 1 idle server" in text
    assert "gpu-h200-017 H200 141GB network1 8 under an hour $86" in text


def test_unknown_is_never_zero() -> None:
    """No fleet, no scan: the brief says so instead of showing zeros."""
    data = sample(fleet=(), composition=(), unused=(), under_used=(), top_waste=(), health=None,
                  idle_day_ago=None)  # fmt: skip
    out = render_brief(data, config())
    assert out.subject.endswith(": no data")
    assert "No engine scan has finished yet: every number below is incomplete." in out.text
    assert "No server of the llm / bpod clusters is in the ledger yet." in out.text
    assert out.text.count("No data") >= 4 and "0 of 0" not in out.text
    assert "BY GPU TYPE" not in out.text and "WHERE THE" not in out.text


def test_old_data_puts_a_warning_at_the_top() -> None:
    health = sample().health
    assert health is not None
    out = render_brief(sample(health=replace(health, finished_at=NOW - 5 * H)), config())
    text = out.text.splitlines()
    assert text[2].startswith("The data may be out of date: the last scan finished Mon 7 Dec")


def test_no_idle_server_and_no_idle_time() -> None:
    data = sample(unused=(), top_waste=(), under_used=(), idle_day_ago=0)
    text = render_brief(data, config()).text
    assert "No GPU is idle with nothing running right now." in text
    assert "832 GPUs on 104 servers in scope." in text and "Idle time cost" not in text
    assert "Nothing to act on: no server is empty and no model is short of traffic." in text


def test_names_are_escaped() -> None:
    bad = sample().under_used[0]
    data = sample(under_used=(replace(bad, workload="x/Kind/<img src=x onerror=alert(1)>"),))
    html = render_brief(data, config()).html
    assert "<img" not in html and "&lt;img src=x onerror=alert(1)&gt;" in html


def test_the_text_copy_is_the_html_without_tags_or_bars() -> None:
    out = render_brief(sample(), config())
    assert "<" not in out.text and "&nbsp;" not in out.text and "\xa0" not in out.text
    assert out.text == html_to_text(out.html)
    assert out.html.count('aria-hidden="true"') == 1  # the fleet bar


def test_colors_survive_a_dark_mode_repaint() -> None:
    """One light design: no near-white fill but the page and the card, no near-white text."""
    html = render_brief(sample(), config()).html
    fills = set(re.findall(r'bgcolor="(#[0-9a-f]{6})"', html))
    assert fills <= {"#f3f4f6", "#ffffff", "#1f3a5f", "#2f6097", "#8aa1c1", "#b42318",
                     "#d97706", "#eab308", "#7c6fc4", "#64748b", "#bfc5ce", "#fef3f2"}  # fmt: skip
    texts = set(re.findall(r"(?<![-\w])color:(#[0-9a-f]{6})", html))
    assert "#9ca3af" not in texts and "#ffffff" not in texts
