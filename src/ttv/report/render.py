"""
The report as Outlook-safe HTML and its plain-text copy (ADR-0014).

Outlook's rules: inline styles only, nested tables for layout and bars, no flex, grid, external
images or web fonts; 780 px wide, Segoe UI. Every background is set on its table or cell
(`bgcolor` too) and every text has its color, so the dark theme stays dark in every client.
Gradients, rounded corners and shadows are a bonus where the client draws them; Outlook desktop
shows the solid fallback. Unknown is never zero: a missing number reads "No data", an unpriced
cost "no AWS price", a partly priced one "≥ $X".
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

from ttv.report.collect import ModelForTest, ReportData, UnderUsed
from ttv.report.config import ReportConfig, ReportScope

FONT = "font-family:'Segoe UI',Arial,sans-serif;"
WIDTH = 780
INNER = 692  # a panel's content width: 780 - 2 x 28 margin - 2 x 16 padding
BAR = 120
TILE, WIDE_TILE = 44, 104  # a server's tile and a model's
NARROW_ROW, WIDE_ROW = 13, 6  # tiles per row
NARROW_CAP, WIDE_CAP = 39, 12  # tiles shown at most
MAX_LINES = 8
TIMES = "\u00d7"  # the multiplication sign, as in "8x H200"
DOT = "\u25cf"  # a status's colored dot
STALE_SCAN = timedelta(hours=1)
FRESH_POWER = timedelta(minutes=30)
REASON_WORDS = {
    "LOW_USE": "barely used",
    "NO_REAL_DEMAND": "no requests",
    "NOT_IN_CLUSTER": "not in a cluster yet",
    "IN_MCE_INVENTORY": "waiting in the cluster inventory",
    "SOURCE_STALE": "without fresh data (a source is stale)",
}
type Share = Callable[[int], float | None]  # GPUs → share of a network's fleet


@dataclass(frozen=True)
class Theme:
    """
    The mail's colors.

    Attributes:
        page (str): Around the mail.
        card (str): The mail's background.
        panel (str): Panels.
        border (str): Panel borders and row rules.
        text (str): Body text.
        strong (str): Headings and bold numbers.
        muted (str): Details.
        faint (str): Labels, percentages, the footer.
        track (str): A bar's empty part.
        header (str): The title area (Outlook desktop's solid fallback).
        header_image (str): The title area's gradient elsewhere.
        header_sub (str): Text on the title area.
        note (str): The summary's background.
        warn_bg (str): The out-of-date line's background.
        blue (str): First network, links.
        orange (str): Second network.
        red (str): Nothing running.
        amber (str): Not served enough.
        gray (str): Waiting servers.
        cyan (str): For test: test clusters and models.
        green (str): In use.
        violet (str): Other idle GPUs.
        repair (str): In repair.
        no_data (str): No data.
        on_accent (str): Text on a colored pill or badge.
        medals (tuple[str, str, str]): The leaderboard's first three badges.
    """

    page: str
    card: str
    panel: str
    border: str
    text: str
    strong: str
    muted: str
    faint: str
    track: str
    header: str
    header_image: str
    header_sub: str
    note: str
    warn_bg: str
    blue: str
    orange: str
    red: str
    amber: str
    gray: str
    cyan: str
    green: str
    violet: str
    repair: str
    no_data: str
    on_accent: str
    medals: tuple[str, str, str]


THEMES = {
    "dark": Theme(
        page="#070b16", card="#0d1424", panel="#131c30", border="#1f2a44", text="#d3dcea",
        strong="#ffffff", muted="#8fa0bb", faint="#5f6f8a", track="#1c2740", header="#0b1a3a",
        header_image="linear-gradient(135deg,#1d4ed8 0%,#1e3a8a 38%,#0b1a3a 78%,#0d1424 100%)",
        header_sub="#a9bfe3", note="#111d36", warn_bg="#3a1420", blue="#5b9dff",
        orange="#ff9152", red="#ff5d6c", amber="#ffc145", gray="#8b9ab0", cyan="#38bdf8",
        green="#34d399",
        violet="#a78bfa", repair="#64748b", no_data="#3b4a66", on_accent="#0b1120",
        medals=("#ffc145", "#c9d3e0", "#e09a6b"),
    ),
    "light": Theme(
        page="#eef2f7", card="#ffffff", panel="#f8fafc", border="#e2e8f0", text="#1f2d3d",
        strong="#0f172a", muted="#5a6b7d", faint="#8899aa", track="#e6ebf1", header="#1a365d",
        header_image="linear-gradient(135deg,#2d6cdf 0%,#1a365d 60%,#13294b 100%)",
        header_sub="#c9d6ea", note="#f0f5fd", warn_bg="#fdecea", blue="#2d6cdf",
        orange="#e8734a", red="#d64545", amber="#c9930a", gray="#8899aa", cyan="#0891b2",
        green="#12a37a",
        violet="#7c5cdb", repair="#94a3b8", no_data="#cbd5e1", on_accent="#ffffff",
        medals=("#e0a800", "#a7b1bf", "#c87941"),
    ),
}  # fmt: skip
PARTS = (
    ("in_use", "In use"),
    ("test", "For test"),
    ("empty", "Nothing running"),
    ("not_served", "Not served enough"),
    ("other_waste", "Other idle"),
    ("repair", "In repair"),
    ("no_data", "No data"),
)
MERGED = {"setup": "other_waste", "low_use": "other_waste"}  # the brief's parts the wall merges


@dataclass(frozen=True)
class Rendered:
    """
    One report, ready to send.

    Attributes:
        subject (str): Mail subject.
        html (str): The HTML body (a `<div>`, inline styles only).
        text (str): The same content as plain text.
    """

    subject: str
    html: str
    text: str


# --- words and numbers ------------------------------------------------------------------------


def num(value: float | None) -> str:
    """
    A number with thousands separators and no trailing `.0`.

    Args:
        value (float | None): The number.

    Returns:
        str: E.g. `1,234`, `12.5`; `No data` for None.
    """
    if value is None:
        return "No data"
    rounded = round(value, 1)
    if rounded == int(rounded):
        return f"{int(rounded):,}"
    return f"{rounded:,.1f}"


def money(usd: float | None, unpriced: bool) -> str:
    """
    An AWS-price amount in whole dollars; a lower bound when part of it is unpriced.

    Args:
        usd (float | None): The priced part; None when nothing is priced.
        unpriced (bool): Some GPUs have no price.

    Returns:
        str: E.g. `$1,234`, `≥ $480`, `no AWS price`.
    """
    if usd is None:
        return "no AWS price"
    return f"{'≥ ' if unpriced else ''}${round(usd):,}"


def percent(part: float, whole: float) -> str | None:
    """
    A share as a percentage, one decimal below 10%.

    Args:
        part (float): The part.
        whole (float): The whole.

    Returns:
        str | None: E.g. `12%`, `0.5%`; None when the whole is 0.
    """
    if whole <= 0:
        return None
    value = 100 * part / whole
    return f"{num(round(value, 1) if value < 10 else round(value))}%"


def plural(count: int, word: str, many: str | None = None) -> str:
    """
    A count and a noun.

    Args:
        count (int): The count.
        word (str): Singular.
        many (str | None): Plural; default `word + "s"`.

    Returns:
        str: E.g. `1 server`, `3 servers`.
    """
    return f"{count:,} {word if count == 1 else (many or word + 's')}"


def parts(workload: str) -> tuple[str, str]:
    """
    A workload's name and namespace from `namespace/Kind/name`.

    Args:
        workload (str): The holder reference.

    Returns:
        tuple[str, str]: Name and namespace (the whole reference and "" when not in that form).
    """
    bits = workload.split("/")
    return (bits[-1], bits[0]) if len(bits) >= 3 else (workload, "")


def card(model: str) -> str:
    """
    A GPU model as the dashboards name it: without the `NVIDIA ` prefix.

    Args:
        model (str): Canonical or raw model, possibly several comma-separated.

    Returns:
        str: E.g. `H100 80GB`.
    """
    return ", ".join(m.strip().removeprefix("NVIDIA ") for m in model.split(","))


def kinds(counts: Iterable[tuple[str, int]]) -> str:
    """
    GPUs by type, most first: count, multiplication sign, model; commas between types.

    Args:
        counts (Iterable[tuple[str, int]]): `(model, gpus)` pairs; a model may repeat.

    Returns:
        str: The summary; "" when there are none.
    """
    total: dict[str, int] = {}
    for model, gpus in counts:
        total[card(model)] = total.get(card(model), 0) + gpus
    ordered = sorted(total.items(), key=lambda kv: (-kv[1], kv[0]))
    return ", ".join(f"{n:,}{TIMES} {m}" for m, n in ordered if n)


def short(name: str, limit: int = 17) -> str:
    """
    A name cut to fit a wide tile.

    Args:
        name (str): The name.
        limit (int): Characters at most.

    Returns:
        str: The name, or its start and an ellipsis.
    """
    return name if len(name) <= limit else name[: limit - 1] + "…"


def esc(text: object) -> str:
    """
    HTML-escape any value.

    Args:
        text (object): The value.

    Returns:
        str: Safe for an element's text or an attribute.
    """
    return html.escape(str(text), quote=True)


def local_time(at: datetime, zone: ZoneInfo) -> str:
    """
    A time in the report's zone, e.g. `Mon 1 Dec, 14:00`.

    Args:
        at (datetime): The time.
        zone (ZoneInfo): The report's zone.

    Returns:
        str: The local time.
    """
    local = at.astimezone(zone)
    return f"{local:%a} {local.day} {local:%b}, {local:%H:%M}"


def local_day(at: datetime, zone: ZoneInfo) -> str:
    """
    A day in the report's zone, e.g. `Monday, 7 December 2026`.

    Args:
        at (datetime): A time on that day.
        zone (ZoneInfo): The report's zone.

    Returns:
        str: The local date.
    """
    local = at.astimezone(zone)
    return f"{local:%A}, {local.day} {local:%B %Y}"


def staleness(data: ReportData, zone: ZoneInfo) -> str | None:
    """
    Why the numbers may be old: no finished scan, the last over an hour old, or it failed.

    Args:
        data (ReportData): The numbers.
        zone (ZoneInfo): The report's zone.

    Returns:
        str | None: The warning; None when the data is fresh.
    """
    h = data.health
    if h is None:
        return "No engine scan has finished yet: every number below is incomplete."
    if data.now - h.finished_at > STALE_SCAN:
        hours = (data.now - h.finished_at).total_seconds() / 3600
        return (
            "The data may be out of date: the last scan finished "
            f"{local_time(h.finished_at, zone)}, {num(hours)} hours before this report."
        )
    if h.status == "failed":
        return f"The last scan (#{h.scan_id}) failed: the numbers are from earlier scans."
    return None


def network_order(configured: Sequence[str], seen: Iterable[str]) -> list[str]:
    """
    The networks to show: configured ones first, in their order, then others, `Unknown` last.

    Args:
        configured (Sequence[str]): `networks` from the settings.
        seen (Iterable[str]): Networks that have numbers.

    Returns:
        list[str]: The order.
    """
    found = set(seen)
    named = [n for n in configured if n in found]
    others = sorted(n for n in found if n not in configured and n != "Unknown")
    return named + others + (["Unknown"] if "Unknown" in found else [])


# --- building blocks --------------------------------------------------------------------------


def cells(th: Theme, segments: Sequence[tuple[int, str]], width: int, height: int) -> str:
    """
    A bar of colored segments as a nested table; decorative only.

    Args:
        th (Theme): Colors.
        segments (Sequence[tuple[int, str]]): `(width px, color)`, left to right.
        width (int): Full width, px; the rest is the empty track.
        height (int): Height, px.

    Returns:
        str: The table (`aria-hidden`, skipped by the text copy).
    """
    used = sum(w for w, _ in segments)
    filled = [*segments, (width - used, th.track)] if used < width else list(segments)
    tds = "".join(
        f'<td width="{w}" height="{height}" bgcolor="{c}" style="width:{w}px;height:{height}px;'
        f'background:{c};font-size:0;line-height:0;mso-line-height-rule:exactly;">&nbsp;</td>'
        for w, c in filled
        if w > 0
    )
    return (
        f'<table role="presentation" aria-hidden="true" width="{width}" cellpadding="0" '
        f'cellspacing="0" border="0" style="border-collapse:separate;width:{width}px;'
        f'border-radius:{height // 2 + 1}px;overflow:hidden;"><tr>{tds}</tr></table>'
    )


def bar(th: Theme, fraction: float | None, color: str, width: int = BAR) -> str:
    """
    A one-color bar.

    Args:
        th (Theme): Colors.
        fraction (float | None): 0-1; None draws nothing.
        color (str): Fill color.
        width (int): Full width, px.

    Returns:
        str: The bar, or a space.
    """
    if fraction is None:
        return "&nbsp;"
    share = min(max(fraction, 0.0), 1.0)
    filled = max(round(width * share), 4) if share > 0 else 0
    return cells(th, [(filled, color)] if filled else [], width, 8)


def split(counts: Sequence[int], width: int) -> list[int]:
    """
    Pixel widths of a stacked bar's segments: every non-zero part visible, the total exact.

    Args:
        counts (Sequence[int]): GPUs per part.
        width (int): Full width, px.

    Returns:
        list[int]: Width per part (0 for an empty part).
    """
    total = sum(counts)
    if total <= 0:
        return [0 for _ in counts]
    raw = [max(round(width * c / total), 3) if c else 0 for c in counts]
    biggest = max(range(len(raw)), key=lambda i: raw[i])
    raw[biggest] += width - sum(raw)
    return raw


def pill(th: Theme, words: str, color: str) -> str:
    """
    A small colored label.

    Args:
        th (Theme): Colors.
        words (str): The label.
        color (str): Its background.

    Returns:
        str: The `<span>`.
    """
    return (
        f'<span style="background:{color};color:{th.on_accent};font-size:10px;font-weight:700;'
        f"letter-spacing:0.6px;text-transform:uppercase;padding:2px 8px;border-radius:9px;"
        f'white-space:nowrap;">{esc(words)}</span>'
    )


def tile(
    th: Theme,
    top: str,
    bottom: str,
    color: str,
    *,
    outline: bool = False,
    dashed: bool = False,
    wide: bool = False,
) -> str:
    """
    One tile of a server wall: a server (narrow) or a model (wide), its GPUs on top.

    Args:
        th (Theme): Colors.
        top (str): Large line, e.g. the GPUs.
        bottom (str): Small line, e.g. the GPU type or the model.
        color (str): Fill, or the outline's color.
        outline (bool): Outlined instead of filled.
        dashed (bool): A dashed outline (servers back in use).
        wide (bool): A model's tile, wide enough for its name.

    Returns:
        str: The `<td>`.
    """  # fmt: skip
    width = WIDE_TILE if wide else TILE
    if outline:
        fill, ink, sub = th.panel, color, th.muted
        edge = f"border:2px {'dashed' if dashed else 'solid'} {color};"
    else:
        fill, ink, sub, edge = color, th.on_accent, th.on_accent, ""
    return (
        f'<td style="padding:0 6px 6px 0;"><table role="presentation" cellpadding="0" '
        f'cellspacing="0" border="0"><tr><td width="{width}" height="44" align="center" '
        f'valign="middle" bgcolor="{fill}" style="width:{width}px;height:44px;background:{fill};'
        f'{edge}border-radius:8px;{FONT}">'
        f'<div style="font-size:15px;line-height:17px;font-weight:800;color:{ink};">'
        f"{esc(top)}</div>"
        f'<div style="font-size:9px;line-height:12px;font-weight:600;color:{sub};">{esc(bottom)}'
        f"</div></td></tr></table></td>"
    )


def wall(th: Theme, tiles: Sequence[str], per_row: int, cap: int, noun: str) -> str:
    """
    Tiles in rows, at most `cap`, then how many more; decorative (the legend says it in words).

    Args:
        th (Theme): Colors.
        tiles (Sequence[str]): `tile()` cells.
        per_row (int): Tiles per row.
        cap (int): Tiles shown at most.
        noun (str): What a tile is, for "+ N more servers".

    Returns:
        str: The wall, or "" without tiles.
    """
    if not tiles:
        return ""
    shown = tiles[:cap]
    rows = "".join(
        "<tr>" + "".join(shown[i : i + per_row]) + "</tr>" for i in range(0, len(shown), per_row)
    )
    more = len(tiles) - len(shown)
    extra = (
        f'<div style="{FONT}font-size:12px;color:{th.muted};padding:0 0 6px 0;">'
        f"+ {more:,} more {esc(noun if more == 1 else noun + 's')}</div>"
        if more > 0
        else ""
    )
    return (
        f'<table role="presentation" aria-hidden="true" cellpadding="0" cellspacing="0" '
        f'border="0">{rows}</table>{extra}'
    )


def legend(th: Theme, lines: Sequence[tuple[str, str]]) -> str:
    """
    A wall's legend: one line per group, each after a small colored square.

    Args:
        th (Theme): Colors.
        lines (Sequence[tuple[str, str]]): `(color, text)`; the text is escaped HTML.

    Returns:
        str: The table, or "" without lines.
    """
    if not lines:
        return ""
    shown = list(lines[:MAX_LINES])
    if len(lines) > MAX_LINES:
        shown.append((th.track, esc(f"… and {plural(len(lines) - MAX_LINES, 'more line')}")))
    rows = "".join(
        f'<tr><td width="14" valign="top" style="padding:7px 8px 3px 0;">'
        f'<table role="presentation" aria-hidden="true" cellpadding="0" cellspacing="0" '
        f'border="0"><tr><td width="8" height="8" bgcolor="{color}" style="width:8px;height:8px;'
        f'background:{color};border-radius:2px;font-size:0;line-height:0;">&nbsp;</td></tr>'
        f"</table></td>"
        f'<td style="{FONT}font-size:12px;line-height:18px;color:{th.muted};padding:3px 0;">'
        f"{text}</td></tr>"
        for color, text in shown
    )
    return f'<table role="presentation" cellpadding="0" cellspacing="0" border="0">{rows}</table>'


def note(th: Theme, text: str) -> str:
    """
    A muted full-width row inside a section.

    Args:
        th (Theme): Colors.
        text (str): Escaped.

    Returns:
        str: The `<tr>`.
    """
    return (
        f'<tr><td colspan="4" style="{FONT}font-size:12px;color:{th.muted};'
        f'padding:5px 16px 5px 30px;">{text}</td></tr>'
    )


def gap(height: int, colspan: int = 4) -> str:
    """
    An empty row of a fixed height.

    Args:
        height (int): Height, px.
        colspan (int): Columns it spans.

    Returns:
        str: The `<tr>`.
    """
    return (
        f'<tr><td colspan="{colspan}" style="height:{height}px;line-height:{height}px;'
        f'font-size:0;">&nbsp;</td></tr>'
    )


def panel(th: Theme, rows: Iterable[str], edge: str | None = None) -> str:
    """
    A rounded panel holding rows, with an optional colored left edge.

    Args:
        th (Theme): Colors.
        rows (Iterable[str]): Its `<tr>`s.
        edge (str | None): Left edge color.

    Returns:
        str: The table.
    """
    left = f"border-left:4px solid {edge};" if edge else ""
    return (
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        f'bgcolor="{th.panel}" style="border-collapse:separate;width:100%;background:{th.panel};'
        f'border:1px solid {th.border};{left}border-radius:12px;">{"".join(rows)}</table>'
    )


def strip(rows: Iterable[str]) -> str:
    """
    A plain full-width layout table.

    Args:
        rows (Iterable[str]): Its `<tr>`s.

    Returns:
        str: The table.
    """
    return (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        f'style="border-collapse:collapse;width:100%;">{"".join(rows)}</table>'
    )


# --- the report -------------------------------------------------------------------------------


class _Report:
    """Turns `ReportData` into the mail's parts; one instance per report."""

    def __init__(self, data: ReportData, config: ReportConfig) -> None:
        """
        Total the numbers and order the networks.

        Args:
            data (ReportData): The numbers.
            config (ReportConfig): Scope words, networks, zone, theme, Grafana URL.
        """
        self.d, self.c = data, config
        self.t = THEMES[config.theme]
        self.zone = ZoneInfo(config.timezone)
        self.scope = config.scope
        self.fleet = {f.network: f for f in data.fleet}
        self.total_gpus = sum(f.gpus for f in data.fleet)
        self.total_servers = sum(f.servers for f in data.fleet)
        idle = [g for g in data.unused if g.still_idle]
        self.unused_gpus = sum(g.total_gpus for g in idle)
        self.unused_servers = sum(g.servers for g in idle)
        self.unused_hours = sum(g.gpu_hours for g in data.unused)
        priced = [g.usd for g in data.unused if g.usd is not None]
        self.unused_usd = sum(priced) if priced else None
        self.unused_unpriced = any(g.unpriced for g in data.unused)
        self.models = {(m.network, m.workload) for m in data.test_models}
        self.model_gpus = sum(m.gpus for m in data.test_models)
        self.under = {(u.network, u.workload) for u in data.under_used}
        self.under_gpus = sum(u.gpus for u in data.under_used)
        seen = {f.network for f in data.fleet} | {g.network for g in data.unused}
        self.networks = network_order(config.networks, seen)

    def strong(self, text: object) -> str:
        """
        Escaped text in bold, in the theme's strongest color.

        Args:
            text (object): The value.

        Returns:
            str: The `<b>`.
        """
        return f'<b style="color:{self.t.strong};">{esc(text)}</b>'

    def color(self, network: str) -> str:
        """
        A network's color: the first configured blue, the second orange, the rest gray.

        Args:
            network (str): Network.

        Returns:
            str: The color.
        """
        named, t = self.c.networks, self.t
        if network not in named:
            return t.gray
        return {0: t.blue, 1: t.orange}.get(named.index(network), t.gray)

    def part_color(self, part: str) -> str:
        """
        The color of one part of the fleet.

        Args:
            part (str): A `PARTS` key.

        Returns:
            str: The color.
        """
        t = self.t
        return {"in_use": t.green, "test": t.cyan, "empty": t.red, "not_served": t.amber,
                "other_waste": t.violet, "repair": t.repair}.get(part, t.no_data)  # fmt: skip

    def composition(self, network: str | None = None) -> list[tuple[str, str, int]]:
        """
        What the GPUs do now, in `PARTS` order, empty parts left out.

        Args:
            network (str | None): One network; None for the whole fleet.

        Returns:
            list[tuple[str, str, int]]: `(part, label, gpus)`.
        """
        totals = {key: 0 for key, _ in PARTS}
        for p in self.d.composition:
            if network is None or p.network == network:
                part = MERGED.get(p.part, p.part)
                totals[part if part in totals else "no_data"] += p.gpus
        return [(key, label, totals[key]) for key, label in PARTS if totals[key]]

    def when(self, at: datetime) -> str:
        """
        A time in the report's zone, e.g. `Mon 1 Dec, 14:00`.

        Args:
            at (datetime): The time.

        Returns:
            str: The local time.
        """
        return local_time(at, self.zone)

    def day(self) -> str:
        """
        The report's day, e.g. `Monday, 7 December 2026`.

        Returns:
            str: The local date.
        """
        return local_day(self.d.now, self.zone)

    def block(self, inner: str, top: int = 16) -> str:
        """
        A row of the mail holding one block, with the mail's side margins.

        Args:
            inner (str): The block.
            top (int): Space above, px.

        Returns:
            str: The `<tr>`.
        """
        return f'<tr><td style="padding:{top}px 28px 0 28px;">{inner}</td></tr>'

    # --- top of the mail --------------------------------------------------------------------

    def header(self) -> str:
        """
        The hero: title, the GPUs with nothing running in large type, and their daily cost.

        Returns:
            str: Its row.
        """
        t = self.t
        networks = ("both networks" if len(self.networks) >= 2
                    else self.networks[0] if self.networks else "no network")  # fmt: skip
        sub = f"{self.day()} · {self.scope.clusters} clusters · {networks} · last 24 hours"
        h = self.d.health
        as_of = f"{h.finished_at.astimezone(self.zone):%H:%M}" if h else "—"
        known = bool(self.d.fleet)
        share = percent(self.unused_gpus, self.total_gpus) or "0%"
        big = num(self.unused_gpus) if known else "—"
        big_words = "GPUs have nothing running right now" if known else "No data in scope"
        if known:
            big_sub = (
                f"{share} of the {num(self.total_gpus)} GPUs, on "
                f"{plural(self.unused_servers, 'server')}"
            )
        else:
            big_sub = f"no server of the {self.scope.clusters} clusters is in the ledger"
        cost = money(self.unused_usd, self.unused_unpriced) if known else "No data"
        top = (
            f'<tr><td style="padding:24px 30px 0 30px;">'
            f'<div style="{FONT}font-size:11px;font-weight:700;letter-spacing:2.6px;'
            f'color:{t.header_sub};">GPU TIME-TO-VALUE &nbsp;·&nbsp; DAILY REPORT</div>'
            f'<div style="{FONT}font-size:13px;line-height:18px;color:{t.header_sub};'
            f'padding-top:6px;">{esc(sub)}</div></td>'
            f'<td width="130" align="right" valign="top" style="padding:22px 30px 0 0;">'
            f'<div style="{FONT}font-size:10px;font-weight:700;letter-spacing:1.4px;'
            f'color:{t.header_sub};">DATA AS OF</div>'
            f'<div style="{FONT}font-size:22px;font-weight:600;color:#ffffff;">{esc(as_of)}</div>'
            f"</td></tr>"
        )
        hero = (
            f'<tr><td valign="bottom" style="padding:22px 0 30px 30px;">'
            f'<div style="{FONT}font-size:76px;line-height:78px;font-weight:800;color:{t.red};'
            f'letter-spacing:-2px;">{esc(big)}</div>'
            f'<div style="{FONT}font-size:18px;line-height:24px;font-weight:600;color:#ffffff;'
            f'padding-top:6px;">{esc(big_words)}</div>'
            f'<div style="{FONT}font-size:13px;line-height:18px;color:{t.header_sub};'
            f'padding-top:3px;">{esc(big_sub)}</div></td>'
            f'<td width="270" valign="bottom" align="right" style="padding:22px 30px 32px 0;">'
            f'<div style="{FONT}font-size:11px;font-weight:700;letter-spacing:1.4px;'
            f'color:{t.header_sub};">WASTE PER DAY · AWS PRICES</div>'
            f'<div style="{FONT}font-size:40px;line-height:46px;font-weight:700;color:#ffffff;'
            f'padding-top:4px;white-space:nowrap;">{esc(cost)}</div>'
            f'<div style="{FONT}font-size:13px;line-height:18px;color:{t.header_sub};">'
            f"{esc(num(self.unused_hours))} idle GPU-hours in the last 24 h</div></td></tr>"
        )
        return (
            f'<tr><td bgcolor="{t.header}" style="background-color:{t.header};'
            f'background-image:{t.header_image};padding:0;">{strip([top])}{strip([hero])}'
            f"</td></tr>"
        )

    def warning(self) -> str:
        """
        A red line when the data may be old: no finished scan, or the last over an hour old.

        Returns:
            str: Its row, or "" when the data is fresh.
        """
        t, text = self.t, staleness(self.d, self.zone)
        if text is None:
            return ""
        return (
            f'<tr><td bgcolor="{t.warn_bg}" style="background:{t.warn_bg};{FONT}font-size:13px;'
            f'color:{t.red};padding:12px 30px;font-weight:600;">{esc(text)}</td></tr>'
        )

    def fleet_panel(self) -> str:
        """
        Where the fleet's GPUs are now: one stacked bar and its legend.

        Returns:
            str: Its row, or "" without a fleet.
        """
        t, parts_ = self.t, self.composition()
        if not parts_:
            return ""
        total = sum(g for _, _, g in parts_)
        widths = split([g for _, _, g in parts_], INNER)
        colors = [self.part_color(k) for k, _, _ in parts_]
        stacked = cells(t, list(zip(widths, colors, strict=True)), INNER, 18)
        chips = [
            f'<td width="33%" valign="top" style="padding:12px 0 0 0;">'
            f'<table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>'
            f'<td width="10" height="10" bgcolor="{self.part_color(key)}" style="width:10px;'
            f"height:10px;background:{self.part_color(key)};border-radius:3px;font-size:0;"
            f'line-height:0;">&nbsp;</td>'
            f'<td style="{FONT}font-size:12px;color:{t.muted};padding-left:8px;">{esc(label)}</td>'
            f"</tr></table>"
            f'<div style="{FONT}font-size:18px;font-weight:700;color:{t.strong};'
            f'padding:2px 0 0 18px;">'
            f"{esc(num(gpus))}"
            f'<span style="font-size:12px;font-weight:400;color:{t.faint};">'
            f"&nbsp;&nbsp;{esc(percent(gpus, total) or '')}</span></div></td>"
            for key, label, gpus in parts_
        ]
        rows_of_three = [
            "<tr>" + "".join(chips[i : i + 3]) + "</tr>" for i in range(0, len(chips), 3)
        ]
        rows = [
            f'<tr><td style="{FONT}padding:16px 16px 0 16px;">'
            f'<span style="font-size:15px;font-weight:700;color:{t.strong};">'
            f"Where the {esc(num(total))} GPUs are now</span>"
            f'<span style="font-size:12px;color:{t.muted};">&nbsp;&nbsp;{esc(self.scope.clusters)}'
            f" clusters, both networks</span></td></tr>",
            f'<tr><td style="padding:12px 16px 0 16px;">{stacked}</td></tr>',
            f'<tr><td style="padding:0 16px 16px 16px;">{strip(rows_of_three)}</td></tr>',
        ]
        return self.block(panel(t, rows), top=22)

    def kpis(self) -> str:
        """
        The five KPI cards, equal width and height.

        Returns:
            str: Their row.
        """
        t, known = self.t, bool(self.d.fleet)
        share = percent(self.unused_gpus, self.total_gpus)
        cards = [
            (f"GPUs · {self.scope.clusters}", num(self.total_gpus) if known else "No data",
             f"on {plural(self.total_servers, 'server')}" if known else "none in scope", t.blue),
            ("Unused today", num(self.unused_gpus) if known else "No data",
             f"{share} of fleet" if share else "—", t.red),
            ("Waste / day", money(self.unused_usd, self.unused_unpriced) if known else "No data",
             f"{num(self.unused_hours)} GPU-h at AWS prices", t.red),
            ("Models for test", num(len(self.models)), f"on {plural(self.model_gpus, 'GPU')}",
             t.cyan),
            ("Under-used", num(len(self.under)), f"{plural(self.under_gpus, 'GPU')} · to check",
             t.amber),
        ]  # fmt: skip
        tds = "".join(
            f'<td width="20%" valign="top" style="width:20%;padding:0 5px;">'
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
            f'bgcolor="{t.panel}" style="border-collapse:separate;background:{t.panel};'
            f'border:1px solid {t.border};border-radius:12px;">'
            f'<tr><td height="3" bgcolor="{color}" style="height:3px;background:{color};'
            f"font-size:0;"
            f'line-height:0;border-radius:12px 12px 0 0;">&nbsp;</td></tr>'
            f'<tr><td height="88" valign="top" style="{FONT}height:88px;'
            f'padding:12px 12px 10px 13px;">'
            f'<div style="font-size:10px;line-height:14px;font-weight:700;color:{t.faint};'
            f'text-transform:uppercase;letter-spacing:1px;white-space:nowrap;">{esc(label)}</div>'
            f'<div style="font-size:26px;line-height:34px;font-weight:700;color:{color};'
            f'padding-top:5px;white-space:nowrap;">{esc(value)}</div>'
            f'<div style="font-size:11px;line-height:15px;color:{t.muted};">{esc(sub)}</div>'
            f"</td></tr></table></td>"
            for label, value, sub, color in cards
        )
        return f'<tr><td style="padding:16px 23px 0 23px;">{strip([f"<tr>{tds}</tr>"])}</td></tr>'

    def summary(self) -> str:
        """
        The executive summary paragraph, key numbers in bold.

        Returns:
            str: Its row.
        """
        s, t, b = self.scope, self.t, self.strong
        if not self.d.fleet:
            text = esc(
                f"No server of the {s.clusters} clusters is in the ledger now. Check the report's "
                "cluster pattern and that the engine's scans write the ledger."
            )
        else:
            share = percent(self.unused_gpus, self.total_gpus) or "0%"
            models, under = len(self.models), len(self.under)
            sentences = [
                f"The {esc(s.clusters)} clusters hold {b(plural(self.total_gpus, 'GPU'))} on "
                f"{esc(plural(self.total_servers, 'server'))}.",
                f"{b(plural(self.unused_gpus, 'GPU'))} ({esc(share)} of the fleet) on "
                f"{esc(plural(self.unused_servers, 'server'))} have nothing running right now, "
                "the clearest waste."
                if self.unused_gpus else "No server has idle GPUs with nothing running now.",
                "Over the last 24 hours idle empty GPUs added up to "
                f"{b(num(self.unused_hours) + ' GPU-hours')}, "
                f"{b(money(self.unused_usd, self.unused_unpriced))} at AWS prices."
                if self.d.unused else "No GPU sat empty in the last 24 hours.",
                f"{b(plural(under, 'model'))} on {esc(plural(self.under_gpus, 'GPU'))} "
                f"{'is' if under == 1 else 'are'} not served enough, to check; "
                f"{b(plural(models, 'model'))} {'is' if models == 1 else 'are'} for test, "
                f"on {esc(plural(self.model_gpus, 'GPU'))}.",
            ]  # fmt: skip
            if self.d.top_waste:
                w = self.d.top_waste[0]
                since = ("before " if w.since_lower_bound else "") + self.when(w.since)
                sentences.append(
                    f"The largest single waste is {b(w.server)} "
                    f"({esc(plural(w.gpus, 'GPU'))} {esc(card(w.model))}, {esc(w.network)}), "
                    f"empty since {esc(since)}: {esc(num(w.gpu_hours))} GPU-hours, "
                    f"{b(money(w.usd, w.usd is None))}."
                )
            text = " ".join(sentences)
        box = (
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
            f'bgcolor="{t.note}" style="border-collapse:separate;background:{t.note};'
            f'border:1px solid {t.border};border-left:4px solid {t.blue};border-radius:12px;"><tr>'
            f'<td style="{FONT}font-size:14px;line-height:23px;color:{t.text};padding:16px 20px;">'
            f'<div style="font-size:11px;font-weight:700;letter-spacing:1.4px;color:{t.blue};'
            f'padding-bottom:6px;">IN SHORT</div>{text}</td></tr></table>'
        )
        return self.block(box, top=18)

    # --- per network ------------------------------------------------------------------------

    def network(self, network: str) -> str:
        """
        One network's section: its fleet bar, then a server wall per group (ADR-0014).

        Args:
            network (str): Network.

        Returns:
            str: Its row.
        """
        t, color = self.t, self.color(network)
        fleet = self.fleet.get(network)
        gpus = fleet.gpus if fleet else 0
        stats = [f"{plural(gpus, 'GPU')} on {plural(fleet.servers, 'server')}" if fleet
                 else "no servers in scope now", self.power_words(network)]  # fmt: skip
        head = (
            f'<tr><td style="{FONT}padding:16px 16px 4px 16px;">'
            f'<span style="font-size:18px;font-weight:700;color:{t.strong};">{esc(network)}'
            f"</span></td>"
            f'<td align="right" style="{FONT}font-size:12px;color:{t.muted};'
            f'padding:16px 16px 4px 16px;">{esc(" · ".join(stats))}</td></tr>'
        )
        rows = [f'<tr><td style="padding:0;">{strip([head])}</td></tr>']
        parts_ = self.composition(network)
        if parts_:
            width = INNER - 4
            widths = split([g for _, _, g in parts_], width)
            colors = [self.part_color(k) for k, _, _ in parts_]
            stacked = cells(t, list(zip(widths, colors, strict=True)), width, 8)
            total = sum(g for _, _, g in parts_)
            key = "&nbsp; ".join(
                f'<span style="white-space:nowrap;">'
                f'<span style="color:{self.part_color(k)};font-size:16px;line-height:16px;">'
                f"{DOT}</span>&nbsp;"
                f'<b style="color:{t.text};font-weight:600;">{esc(percent(g, total))}</b> '
                f"{esc(label.lower())}</span>"
                for k, label, g in parts_
            )
            rows.append(
                f'<tr><td style="padding:8px 16px 0 16px;">{stacked}'
                f'<div style="{FONT}font-size:11px;line-height:20px;color:{t.muted};'
                f'padding-top:6px;">{key}</div></td></tr>'
            )
        rows += self.empty_wall(network, gpus)
        rows += self.not_served_wall(network, gpus)
        rows += self.test_wall(network, gpus)
        rows += self.waiting(network)
        rows.append(gap(16, 1))
        return self.block(panel(t, rows, edge=color), top=20)

    def heading(self, color: str, big: str, words: str, sub: str, tag: str | None = None) -> str:
        """
        A group's heading: a big colored number, its words, an optional pill, a muted line.

        Args:
            color (str): The group's color.
            big (str): The number.
            words (str): What it counts.
            sub (str): The muted line, escaped HTML.
            tag (str | None): Pill words.

        Returns:
            str: The `<tr>`.
        """
        t = self.t
        badge = f"&nbsp;&nbsp;{pill(t, tag, color)}" if tag else ""
        return (
            f'<tr><td style="{FONT}padding:20px 16px 8px 16px;">'
            f'<span style="font-size:26px;line-height:30px;font-weight:800;color:{color};">'
            f"{esc(big)}</span>"
            f'<span style="font-size:14px;font-weight:600;color:{t.strong};">&nbsp; {esc(words)}'
            f"</span>{badge}"
            f'<div style="font-size:12px;line-height:17px;color:{t.muted};padding-top:3px;">'
            f"{sub}</div></td></tr>"
        )

    def wall_rows(self, walls: Sequence[str], lines: Sequence[tuple[str, str]]) -> list[str]:
        """
        A group's walls and legend as rows.

        Args:
            walls (Sequence[str]): `wall()` blocks, each possibly "".
            lines (Sequence[tuple[str, str]]): Legend lines.

        Returns:
            list[str]: Rows.
        """
        rows = [f'<tr><td style="padding:0 10px 0 16px;">{w}</td></tr>' for w in walls if w]
        key = legend(self.t, lines)
        if key:
            rows.append(f'<tr><td style="padding:4px 16px 0 16px;">{key}</td></tr>')
        return rows

    def empty_wall(self, network: str, fleet_gpus: int) -> list[str]:
        """
        UNUSED, first group: one red tile per server with nothing running (clear waste).

        Servers idle part of the day and back in use now get a dashed tile.

        Args:
            network (str): Network.
            fleet_gpus (int): The network's GPUs, for the share.

        Returns:
            list[str]: Rows.
        """
        t = self.t
        groups = [g for g in self.d.unused if g.network == network]
        idle = [g for g in groups if g.still_idle]
        back = [g for g in groups if not g.still_idle]
        gpus, servers = sum(g.total_gpus for g in idle), sum(g.servers for g in idle)
        priced = [g.usd for g in groups if g.usd is not None]
        cost = money(sum(priced) if priced else None, any(g.unpriced for g in groups))
        hours = sum(g.gpu_hours for g in groups)
        share = percent(gpus, fleet_gpus) or "—"
        sub = (f"{esc(plural(servers, 'server'))} · {esc(share)} of the network · "
               f"{esc(num(hours))} GPU-h, {self.strong(cost)} in the last 24 h" if groups
               else "None in the last 24 hours")  # fmt: skip
        word = "GPU" if gpus == 1 else "GPUs"
        rows = [self.heading(t.red, num(gpus), f"{word} with nothing running", sub,
                             "clearly unused")]  # fmt: skip
        tiles = [tile(t, str(g.gpus_per_server), card(g.model).split()[0], t.red)
                 for g in idle for _ in range(g.servers)]  # fmt: skip
        tiles += [tile(t, "back", card(g.model).split()[0], t.red, outline=True, dashed=True)
                  for g in back for _ in range(g.servers)]  # fmt: skip
        lines = [
            (t.red, f"{self.strong(plural(g.servers, 'server'))} of {g.gpus_per_server}{TIMES} "
                    f"{esc(card(g.model))} — {esc(num(g.gpu_hours))} GPU-h, "
                    f"{esc(money(g.usd, g.unpriced))}")
            for g in idle
        ]  # fmt: skip
        if back:
            back_priced = [g.usd for g in back if g.usd is not None]
            back_cost = money(sum(back_priced) if back_priced else None,
                              any(g.unpriced for g in back))  # fmt: skip
            lines.append((t.muted, esc(
                f"{plural(sum(g.servers for g in back), 'server')} idle part of the day, back in "
                f"use now (dashed) — {num(sum(g.gpu_hours for g in back))} GPU-h, {back_cost}"
            )))  # fmt: skip
        return rows + self.wall_rows([wall(t, tiles, NARROW_ROW, NARROW_CAP, "server")], lines)

    def not_served_wall(self, network: str, fleet_gpus: int) -> list[str]:
        """
        UNUSED, second group: one outlined tile per model not served enough (to check).

        Args:
            network (str): Network.
            fleet_gpus (int): The network's GPUs, for the share.

        Returns:
            list[str]: Rows.
        """
        t = self.t
        items: Sequence[UnderUsed] = [u for u in self.d.under_used if u.network == network]
        gpus = sum(u.gpus for u in items)
        models = len({u.workload for u in items})
        sub = esc(f"{plural(models, 'model')} · {percent(gpus, fleet_gpus) or '—'} of the network")
        word = "GPU" if gpus == 1 else "GPUs"
        rows = [self.heading(t.amber, num(gpus), f"{word} on models not served enough", sub,
                             "to check")]  # fmt: skip
        tiles = [tile(t, num(u.gpus), short(parts(u.workload)[0]), t.amber, outline=True, wide=True)
                 for u in items]  # fmt: skip
        lines = []
        for u in items:
            name, namespace = parts(u.workload)
            where = f" ({namespace})" if namespace else ""
            words = REASON_WORDS.get(u.reason, u.reason.lower().replace("_", " "))
            lines.append((t.amber, f"{self.strong(name)}{esc(where)} — {u.gpus:,}{TIMES} "
                                   f"{esc(card(u.model))}, {esc(words)}"))  # fmt: skip
        return rows + self.wall_rows([wall(t, tiles, WIDE_ROW, WIDE_CAP, "model")], lines)

    def test_wall(self, network: str, fleet_gpus: int) -> list[str]:
        """
        FOR TEST: a tile per server on a test cluster, an outlined one per model for test.

        A model for test that runs on a test cluster is on those servers already: the total adds
        only the test models running elsewhere.

        Args:
            network (str): Network.
            fleet_gpus (int): The network's GPUs, for the share.

        Returns:
            list[str]: Rows.
        """
        t = self.t
        groups = [g for g in self.d.test_clusters if g.network == network]
        models: Sequence[ModelForTest] = [m for m in self.d.test_models if m.network == network]
        on_clusters = sum(g.total_gpus for g in groups)
        elsewhere = sum(m.gpus for m in models if not m.on_test_cluster)
        total = on_clusters + elsewhere
        clusters = ReportScope.words(self.scope.test_cluster_pattern)
        names = ReportScope.words(self.scope.test_workload_pattern)
        types = kinds((g.model, g.total_gpus) for g in groups)
        sub = esc(
            f"{num(on_clusters)} on {clusters} clusters"
            + (f" ({types})" if types else "")
            + (f" · {num(elsewhere)} more on {names} models elsewhere" if elsewhere else "")
            + f" · {plural(len(models), 'model')} for test"
            + f" · {percent(total, fleet_gpus) or '—'} of the network"
        )
        rows = [self.heading(t.cyan, num(total), f"{'GPU' if total == 1 else 'GPUs'} for test",
                             sub)]  # fmt: skip
        servers = [tile(t, str(g.gpus_per_server), card(g.model).split()[0], t.cyan)
                   for g in groups for _ in range(g.servers)]  # fmt: skip
        boxes = [tile(t, num(m.gpus), short(parts(m.workload)[0]), t.cyan, outline=True, wide=True)
                 for m in models]  # fmt: skip
        lines = [
            (t.cyan, f"{self.strong(g.cluster)} — {esc(plural(g.servers, 'server'))} of "
                     f"{g.gpus_per_server}{TIMES} {esc(card(g.model))}")
            for g in groups
        ]  # fmt: skip
        for m in models:
            name, namespace = parts(m.workload)
            why = "on a test cluster" if m.on_test_cluster else f"{names} name"
            gpu = (f"{m.gpus:,}{TIMES} {card(m.gpu_model)}" if "," not in m.gpu_model
                   else f"{plural(m.gpus, 'GPU')} ({card(m.gpu_model)})")  # fmt: skip
            where = f" ({namespace})" if namespace else ""
            lines.append((t.cyan, f"{self.strong(name)}{esc(where)} — {esc(gpu)}, {esc(why)}"))
        walls = [wall(t, servers, NARROW_ROW, NARROW_CAP, "server"),
                 wall(t, boxes, WIDE_ROW, WIDE_CAP, "model")]  # fmt: skip
        return rows + self.wall_rows(walls, lines)

    def waiting(self, network: str) -> list[str]:
        """
        Servers waiting: not in a cluster, in the cluster inventory, or without fresh data.

        Args:
            network (str): Network.

        Returns:
            list[str]: One muted row per reason; none when nothing waits.
        """
        t = self.t
        return [
            f'<tr><td style="{FONT}font-size:12px;color:{t.muted};padding:16px 16px 0 16px;">'
            f'<span style="font-weight:700;color:{t.gray};letter-spacing:1px;">WAITING</span>'
            f"&nbsp;&nbsp;{esc(plural(s.servers, 'server'))} "
            f"{esc(REASON_WORDS.get(s.reason, s.reason.lower().replace('_', ' ')))} · "
            f"{esc(plural(s.gpus, 'GPU'))}</td></tr>"
            for s in self.d.stuck
            if s.network == network
        ]

    def power_words(self, network: str) -> str:
        """
        A network's power now, or why it is not known.

        Args:
            network (str): Network.

        Returns:
            str: E.g. `56.3 kW now`, `no power reading`.
        """
        reading = next((p for p in self.d.power if p.network == network), None)
        if reading is None:
            return "no power reading"
        if self.d.now - reading.observed_at > FRESH_POWER:
            return f"power last read {self.when(reading.observed_at)}"
        return f"{num(reading.watts / 1000)} kW now"

    # --- bottom of the mail -----------------------------------------------------------------

    def leaderboard(self) -> str:
        """
        The top five wasted servers: medal badges, cost, and a red bar scaled to the largest.

        Returns:
            str: Its row.
        """
        t, top = self.t, self.d.top_waste[:5]
        rows = [
            f'<tr><td colspan="3" style="{FONT}padding:16px 16px 12px 16px;'
            f'border-bottom:1px solid {t.border};">'
            f'<span style="font-size:18px;font-weight:700;color:{t.strong};">'
            f"Top 5 wasted servers</span>"
            f'<span style="font-size:12px;color:{t.muted};">&nbsp;&nbsp;empty and idle now, '
            f"counted since they became empty</span></td></tr>"
        ]
        if not top:
            rows.append(note(t, esc("No server is empty and idle right now.")))
        priced = [w.usd for w in top if w.usd is not None]
        scale = max(priced) if priced else max((w.gpu_hours for w in top), default=0)
        for rank, w in enumerate(top, start=1):
            since = ("before " if w.since_lower_bound else "") + self.when(w.since)
            value = w.usd if priced else w.gpu_hours
            fraction = (value or 0) / scale if scale else None
            rule = f"border-top:1px solid {t.border};" if rank > 1 else ""
            badge_bg = t.medals[rank - 1] if rank <= 3 else t.track
            badge_ink = t.on_accent if rank <= 3 else t.muted
            badge = (
                f'<table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>'
                f'<td width="30" height="30" align="center" valign="middle" bgcolor="{badge_bg}" '
                f'style="width:30px;height:30px;background:{badge_bg};border-radius:15px;{FONT}'
                f'font-size:14px;font-weight:800;color:{badge_ink};">{rank}</td></tr></table>'
            )
            rows.append(
                f'<tr><td width="46" valign="top" style="padding:14px 0 14px 16px;{rule}">'
                f"{badge}</td>"
                f'<td valign="top" style="{FONT}font-size:13px;line-height:20px;color:{t.text};'
                f'padding:14px 8px;{rule}">{self.strong(w.server)}'
                f'<span style="color:{t.muted};"> · {esc(plural(w.gpus, "GPU"))} '
                f"{esc(card(w.model))} · {esc(w.network)}</span><br>"
                f'<span style="font-size:12px;color:{t.faint};">empty since {esc(since)}</span>'
                f"</td>"
                f'<td width="190" valign="top" align="right" style="{FONT}font-size:13px;'
                f'line-height:20px;color:{t.text};padding:14px 16px;{rule}">'
                f'<span style="font-size:16px;">{self.strong(money(w.usd, w.usd is None))}</span>'
                f'<span style="color:{t.muted};"> · {esc(num(w.gpu_hours))} GPU-h</span>'
                f'<div style="padding-top:7px;">{bar(t, fraction, t.red, 170)}</div></td></tr>'
            )
        return self.block(panel(t, rows), top=24)

    def footer(self) -> str:
        """
        Where the numbers come from, platform health and the dashboards link.

        Returns:
            str: Its row.
        """
        t = self.t
        if self.d.price_list:
            published = self.d.price_list.published.astimezone(self.zone)
            prices = (f"AWS on-demand prices ({self.d.price_list.region}, price list of "
                      f"{published.day} {published:%b %Y})")  # fmt: skip
        else:
            prices = "AWS on-demand prices (no price list imported)"
        source = (
            "Generated by the gpu-ttv platform from measured data (DCGM, Kubernetes, "
            f"server-scan). Money is what the same GPUs would cost at {prices}: a comparison, "
            "not our bill. Costs are lower bounds (≥) when models are unpriced."
        )
        h = self.d.health
        if h is None:
            health = "Platform health: no finished scan"
        else:
            health = f"Platform health: scan #{h.scan_id} {h.status}"
            if h.failed_sources is not None:
                health += f" · {plural(h.failed_sources, 'failed source')}"
            if h.imported_assets is not None:
                other = self.c.networks[1] if len(self.c.networks) > 1 else "imported"
                health += f" · {num(h.imported_assets)} {other} assets imported"
        footer = f"{esc(source)}<br>{esc(health)}"
        if self.c.grafana_url:
            url = self.c.grafana_url.rstrip("/") + "/d/ttv-home"
            footer += (f' · Full dashboards → <a href="{esc(url)}" style="color:{t.blue};'
                       f'text-decoration:none;">{esc(url)}</a>')  # fmt: skip
        return (
            f'<tr><td style="{FONT}font-size:11px;line-height:17px;color:{t.faint};'
            f'padding:26px 30px 30px 30px;">{footer}</td></tr>'
        )

    def subject(self) -> str:
        """
        The mail subject.

        Returns:
            str: E.g. `GPU Time-to-Value daily report, Monday, 7 December 2026: 24 of 512 GPUs
                unused`.
        """
        if not self.d.fleet:
            tail = "no data"
        else:
            tail = f"{num(self.unused_gpus)} of {num(self.total_gpus)} GPUs unused"
        return f"GPU Time-to-Value daily report, {self.day()}: {tail}"

    def body(self) -> str:
        """
        The whole HTML body.

        Returns:
            str: A `<div>` holding the 780 px table.
        """
        t = self.t
        rows = [self.header(), self.warning(), self.fleet_panel(), self.kpis(), self.summary()]
        rows += [self.network(n) for n in self.networks]
        rows += [self.leaderboard(), self.footer()]
        inner = (
            f'<table role="presentation" width="{WIDTH}" cellpadding="0" cellspacing="0" '
            f'border="0" bgcolor="{t.card}" style="border-collapse:separate;width:{WIDTH}px;'
            f"max-width:{WIDTH}px;background:{t.card};border:1px solid {t.border};"
            f'border-radius:16px;overflow:hidden;box-shadow:0 12px 40px rgba(0,0,0,0.35);">'
            f"{''.join(r for r in rows if r)}</table>"
        )
        return (
            f'<div style="margin:0;padding:28px 0;background:{t.page};{FONT}">'
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
            f'bgcolor="{t.page}" style="border-collapse:collapse;width:100%;background:{t.page};">'
            f'<tr><td align="center" style="padding:0 12px;">{inner}</td></tr></table></div>'
        )


class _Text(HTMLParser):
    """Collects an HTML body's text, one line per row, block or `<br>`; bars are skipped."""

    BREAKS = frozenset({"tr", "div", "p", "br", "table"})

    def __init__(self) -> None:
        """Start empty."""
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """
        Enter a decorative (`aria-hidden`) table, break before `<br>` or `<div>`, separate cells.

        Args:
            tag (str): Tag name.
            attrs (list[tuple[str, str | None]]): Attributes.
        """
        if self.hidden or ("aria-hidden", "true") in attrs:
            self.hidden += tag == "table"
        elif tag in ("br", "div"):
            self.out.append("\n")
        elif tag == "td":
            self.out.append("  ")

    def handle_endtag(self, tag: str) -> None:
        """
        Leave a decorative table, or break the line after a row or block.

        Args:
            tag (str): Tag name.
        """
        if self.hidden:
            self.hidden -= tag == "table"
        elif tag in self.BREAKS:
            self.out.append("\n")

    def handle_data(self, data: str) -> None:
        """
        Keep the text outside decorative tables.

        Args:
            data (str): Text between tags.
        """
        if not self.hidden:
            self.out.append(data)


def html_to_text(body: str) -> str:
    """
    The HTML with its tags stripped: the mail's plain-text part.

    Args:
        body (str): The HTML.

    Returns:
        str: Text, one line per row, no blank lines.
    """
    parser = _Text()
    parser.feed(body)
    parser.close()
    lines = (re.sub(r"[ \t\xa0]+", " ", ln).strip() for ln in "".join(parser.out).split("\n"))
    return "\n".join(ln for ln in lines if ln) + "\n"


def render(data: ReportData, config: ReportConfig) -> Rendered:
    """
    Render one report.

    Args:
        data (ReportData): The numbers.
        config (ReportConfig): Scope words, networks, zone, theme, Grafana URL.

    Returns:
        Rendered: Subject, HTML and text.
    """
    report = _Report(data, config)
    body = report.body()
    return Rendered(subject=report.subject(), html=body, text=html_to_text(body))
