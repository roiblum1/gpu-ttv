"""
The daily brief: one page for senior managers (ADR-0014, the brief layout, amended in 0.10.0).

Three numbers (unused, test, total waste) and one table by GPU type, biggest GPU first, with one
line per word; no server or model names. Outlook's rules as in `render`: inline styles, nested
tables, no style blocks, Segoe UI; 680 px. One light design that each client's dark mode repaints,
so accents are mid-tones and no text sits on a colored fill. Unknown is never zero.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from ttv.report.collect import ReportData
from ttv.report.config import ReportConfig
from ttv.report.render import (
    FONT,
    Rendered,
    card,
    esc,
    html_to_text,
    local_day,
    network_order,
    num,
    percent,
    plural,
    staleness,
)

WIDTH = 680
SIDE = 36  # the mail's side margins
PAGE, CARD, RULE = "#f3f4f6", "#ffffff", "#e5e7eb"
INK, TEXT, MUTED = "#111827", "#374151", "#6b7280"
BRAND, RED, AMBER, TEST, GREEN, WARN_BG = (
    "#1f3a5f", "#b42318", "#b45309", "#4e6a92", "#067647", "#fef3f2"
)  # fmt: skip
UP, DOWN, SQUARE, DASH = "&#9650;", "&#9660;", "&#9632;", "&mdash;"
# What the brief counts as waste: (composition part, word, color), in the order managers read.
PARTS = (("empty", "Unused", RED), ("test", "Test", TEST), ("not_served", "Barely used", AMBER))
WASTE_PARTS = frozenset(key for key, _, _ in PARTS)
TYPE_COLUMNS = (("GPU type", 24), ("Unused", 15), ("Test", 15), ("Barely used", 18),
                ("Total waste", 28))  # fmt: skip
MEANINGS = (
    ("Unused", RED, "the server is ready, but nothing is running on it."),
    ("Test", TEST, "on a test cluster, or running a model that is marked as test."),
    ("Barely used", AMBER, "a model is loaded and holds the GPUs, but hardly anyone uses it. Over "
     "the last 24 hours it got no requests, or less than one request per GPU per hour, or its "
     "GPUs ran at under a quarter of their power."),
    ("Total waste", INK, "unused, test and barely used together."),
)  # fmt: skip
GB = re.compile(r"(\d+)\s*GB", re.IGNORECASE)


@dataclass(frozen=True)
class TypeRow:
    """
    One GPU type's line: its GPUs now in each waste part.

    Attributes:
        name (str): The type as the dashboards name it, e.g. `B300 288GB`.
        fleet (int): Its GPUs now.
        unused (int): Ready, nothing running.
        test (int): On a test cluster or held by a test workload.
        barely (int): Held by a model with too little traffic.
    """

    name: str
    fleet: int
    unused: int
    test: int
    barely: int

    @property
    def waste(self) -> int:
        """
        Unused, test and barely used together.

        Returns:
            int: GPUs.
        """
        return self.unused + self.test + self.barely

    def key(self) -> tuple[int, int, int, str]:
        """
        Biggest GPU first, by the memory in its name; types without one, then unknown, last.

        Returns:
            tuple[int, int, int, str]: The sort key.
        """
        size = GB.search(self.name)
        unknown = int(self.name.lower().startswith("unknown"))
        return (unknown, -int(size.group(1)) if size else 0, -self.fleet, self.name)


def usd_short(usd: float | None, unpriced: bool) -> str:
    """
    An AWS-price amount in short form; a lower bound when part of it is unpriced.

    Args:
        usd (float | None): The priced part; None when nothing is priced.
        unpriced (bool): Some GPUs have no price.

    Returns:
        str: E.g. `$480`, `≥ $40.5K`, `$1.2M`; `not priced` for None.
    """
    if usd is None:
        return "not priced"
    bound = "≥ " if unpriced else ""
    if round(usd) < 1000:
        return f"{bound}${round(usd):,}"
    if round(usd / 1000, 1) < 1000:
        return f"{bound}${num(round(usd / 1000, 1))}K"
    return f"{bound}${num(round(usd / 1_000_000, 1))}M"


def style(size: int, color: str, *, weight: int = 400, extra: str = "") -> str:
    """
    An inline text style.

    Args:
        size (int): Font size, px.
        color (str): Text color.
        weight (int): Font weight.
        extra (str): More declarations.

    Returns:
        str: The `style` value.
    """
    bold = f"font-weight:{weight};" if weight != 400 else ""
    return f"{FONT}font-size:{size}px;color:{color};{bold}{extra}"


def label(text: str) -> str:
    """
    A section's small capitals label.

    Args:
        text (str): The label.

    Returns:
        str: The `<div>`.
    """
    look = style(10, MUTED, weight=600, extra="letter-spacing:1.2px;padding-bottom:6px;")
    return f'<div style="{look}">{esc(text.upper())}</div>'


def table(rows: Iterable[str], extra: str = "") -> str:
    """
    A full-width layout table.

    Args:
        rows (Iterable[str]): Its `<tr>`s.
        extra (str): More style declarations.

    Returns:
        str: The table.
    """
    return (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        f'style="border-collapse:collapse;width:100%;{extra}">{"".join(rows)}</table>'
    )


def section(inner: str, top: int = 26) -> str:
    """
    A row of the mail holding one block, with the side margins.

    Args:
        inner (str): The block.
        top (int): Space above, px.

    Returns:
        str: The `<tr>`.
    """
    return f'<tr><td style="padding:{top}px {SIDE}px 0 {SIDE}px;">{inner}</td></tr>'


def head_row(columns: Sequence[tuple[str, int]], left: int = 1) -> str:
    """
    A table's column names.

    Args:
        columns (Sequence[tuple[str, int]]): Name and width in percent.
        left (int): How many leading columns are left aligned; the rest are right aligned.

    Returns:
        str: The `<tr>`.
    """
    look = style(11, MUTED, extra=f"padding:6px 0;border-bottom:1px solid {RULE};")
    cells = "".join(
        f'<td width="{width}%" align="{"left" if i < left else "right"}" style="{look}">'
        f"{esc(name) if name else '&nbsp;'}</td>"
        for i, (name, width) in enumerate(columns)
    )
    return f"<tr>{cells}</tr>"


def body_row(values: Sequence[str], last: bool, left: int = 1) -> str:
    """
    A table's line: the first value bold, the leading `left` values on the left, the rest right.

    Args:
        values (Sequence[str]): Cell HTML, already escaped.
        last (bool): No rule under it.
        left (int): How many leading values are left aligned.

    Returns:
        str: The `<tr>`.
    """
    rule = "" if last else f"border-bottom:1px solid {RULE};"
    cells = "".join(
        f'<td align="{"left" if i < left else "right"}" style="'
        f"{style(14, INK, weight=600 if i == 0 else 400, extra=f'padding:9px 0;{rule}')}"
        f'{"padding-right:8px;" if i < left else "white-space:nowrap;"}">{value}</td>'
        for i, value in enumerate(values)
    )
    return f"<tr>{cells}</tr>"


def total_row(values: Sequence[str]) -> str:
    """
    A table's total line, small and muted under a rule.

    Args:
        values (Sequence[str]): Cell HTML, already escaped.

    Returns:
        str: The `<tr>`.
    """
    look = style(12, MUTED, extra=f"padding:8px 0;border-top:1px solid {RULE};white-space:nowrap;")
    cells = "".join(
        f'<td align="{"left" if i == 0 else "right"}" style="{look}">{value}</td>'
        for i, value in enumerate(values)
    )
    return f"<tr>{cells}</tr>"


def colored(gpus: int, color: str) -> str:
    """
    A count in its part's color, or a dash for none.

    Args:
        gpus (int): GPUs.
        color (str): The part's color.

    Returns:
        str: Cell HTML.
    """
    if not gpus:
        return DASH
    return f'<span style="color:{color};font-weight:600;">{esc(num(gpus))}</span>'


def share(gpus: int, whole: int) -> str:
    """
    A total with its share of a whole, e.g. `56 18% of 320`.

    Args:
        gpus (int): The total.
        whole (int): What it is a share of.

    Returns:
        str: Cell HTML.
    """
    return (
        f'<b>{esc(num(gpus))}</b> <span style="color:{MUTED};font-size:12px;">'
        f"{esc(percent(gpus, whole) or '0%')} of {esc(num(whole))}</span>"
    )


class _Brief:
    """Turns `ReportData` into the brief; one instance per report."""

    def __init__(self, data: ReportData, config: ReportConfig) -> None:
        """
        Total the parts and the waste cost, and order the networks.

        Args:
            data (ReportData): The numbers.
            config (ReportConfig): Scope words, networks, zone, Grafana URL.
        """
        self.d, self.c = data, config
        self.zone = ZoneInfo(config.timezone)
        self.scope = config.scope
        self.known = bool(data.fleet)
        self.gpus = sum(f.gpus for f in data.fleet)
        totals: dict[str, int] = {}
        for p in data.composition:
            totals[p.part] = totals.get(p.part, 0) + p.gpus
        self.unused = totals.get("empty", 0)
        self.test = totals.get("test", 0)
        self.barely = totals.get("not_served", 0)
        self.waste = self.unused + self.test + self.barely
        self.no_data = totals.get("no_data", 0)
        hours = [w for w in data.waste if w.part in WASTE_PARTS]
        self.hours = sum(w.gpu_hours for w in hours)
        usds = [w.usd for w in hours if w.usd is not None]
        self.usd = sum(usds) if usds else None
        self.unpriced = any(w.unpriced for w in hours)
        seen = {f.network for f in data.fleet}
        self.networks = network_order(config.networks, seen)

    def masthead(self) -> str:
        """
        The top rule, the brief's name and date, and what it covers.

        Returns:
            str: Its rows.
        """
        n = len(self.networks)
        networks = ("both networks" if n == 2 else f"{n} networks" if n > 2
                    else self.networks[0] if n else "no network")  # fmt: skip
        h = self.d.health
        as_of = f"data as of {h.finished_at.astimezone(self.zone):%H:%M}" if h else "no scan yet"
        sub = f"{self.scope.clusters} clusters · {networks} · last 24 hours · {as_of}"
        name = (
            f'<td style="{style(11, BRAND, weight=600, extra="letter-spacing:1.6px;")}">'
            "GPU TIME-TO-VALUE &nbsp;|&nbsp; DAILY BRIEF</td>"
            f'<td align="right" style="{style(12, MUTED)}">'
            f"{esc(local_day(self.d.now, self.zone))}</td>"
        )
        return (
            f'<tr><td height="4" bgcolor="{BRAND}" style="height:4px;background:{BRAND};'
            'font-size:0;line-height:0;">&nbsp;</td></tr>'
            f'<tr><td style="padding:22px {SIDE}px 0 {SIDE}px;">{table([f"<tr>{name}</tr>"])}'
            f'<div style="{style(12, MUTED, extra="padding-top:4px;")}">{esc(sub)}</div></td></tr>'
        )

    def warning(self) -> str:
        """
        A red line when the data may be old.

        Returns:
            str: Its row, or "" when the data is fresh.
        """
        text = staleness(self.d, self.zone)
        if text is None:
            return ""
        look = style(13, RED, weight=600, extra=f"background:{WARN_BG};padding:10px 14px;"
                                                f"border-left:3px solid {RED};")  # fmt: skip
        return section(table([f'<tr><td bgcolor="{WARN_BG}" style="{look}">{esc(text)}</td></tr>']),
                       top=18)  # fmt: skip

    def delta(self) -> str:
        """
        Unused GPUs now against 24 hours ago.

        Returns:
            str: HTML, e.g. a red up-arrow and 6, "vs yesterday".
        """
        before = self.d.idle_day_ago
        if before is None:
            return "no comparison yet"
        diff = self.unused - before
        if diff > 0:
            return f'<span style="color:{RED};">{UP} {diff:,}</span> vs yesterday'
        if diff < 0:
            return f'<span style="color:{GREEN};">{DOWN} {-diff:,}</span> vs yesterday'
        return "same as yesterday"

    def cost(self) -> str:
        """
        What the waste's GPU-hours in the last 24 hours would cost at AWS prices.

        Returns:
            str: E.g. `≥ $60.6K in 24 h, at AWS prices`; GPU-hours when nothing is priced.
        """
        if self.hours <= 0:
            return "no waste in the last 24 h"
        if self.usd is None:
            return f"{num(round(self.hours))} GPU-hours in 24 h, no AWS price"
        return f"{usd_short(self.usd, self.unpriced)} in 24 h, at AWS prices"

    def kpis(self) -> str:
        """
        Three numbers: unused, test and total waste, each with its share of the fleet.

        Returns:
            str: Its row.
        """
        small = f'style="font-size:15px;font-weight:400;color:{MUTED};"'

        def big(gpus: int, color: str) -> str:
            """
            A count, in its color when not zero, and its share of the fleet.

            Args:
                gpus (int): GPUs.
                color (str): The part's color.

            Returns:
                str: HTML.
            """
            return (f'<span style="color:{color if gpus else INK};">{esc(num(gpus))}</span> '
                    f"<span {small}>{esc(percent(gpus, self.gpus) or '0%')}</span>")  # fmt: skip

        if self.known:
            of = esc(f"of {num(self.gpus)} GPUs")
            cells = [
                ("30%", "Unused", big(self.unused, RED), [of, self.delta()]),
                ("30%", "Test", big(self.test, TEST), [of]),
                ("40%", "Total waste", big(self.waste, INK),
                 [esc("unused, test and barely used"), esc(self.cost())]),
            ]  # fmt: skip
        else:
            cells = [("30%", "Unused", "No data", []), ("30%", "Test", "No data", []),
                     ("40%", "Total waste", "No data", [])]  # fmt: skip
        out = []
        for i, (width, title, value, subs) in enumerate(cells):
            pad = ("16px 12px 16px 0" if i == 0 else "16px 0 16px 12px" if i == len(cells) - 1
                   else "16px 12px")  # fmt: skip
            rule = f"border-left:1px solid {RULE};" if i else ""
            lines = "".join(f'<div style="{style(12, MUTED)}">{s}</div>' for s in subs)
            number = style(28, INK, weight=600, extra="line-height:36px;padding-top:4px;")
            out.append(
                f'<td width="{width}" valign="top" style="padding:{pad};{rule}">'
                f'<div style="{style(10, MUTED, weight=600, extra="letter-spacing:1.2px;")}">'
                f"{esc(title.upper())}</div>"
                f'<div style="{number}white-space:nowrap;">{value}</div>{lines}</td>'
            )
        edges = f"border-top:1px solid {RULE};border-bottom:1px solid {RULE};"
        return section(table([f"<tr>{''.join(out)}</tr>"], edges), top=22)

    def type_rows(self) -> list[TypeRow]:
        """
        Every GPU type with unused, test or barely used GPUs now, biggest GPU first.

        Returns:
            list[TypeRow]: The lines.
        """
        by_type: dict[str, dict[str, int]] = {}
        for p in self.d.composition:
            t = by_type.setdefault(card(p.model), {})
            t[p.part] = t.get(p.part, 0) + p.gpus
        rows = [TypeRow(name, sum(t.values()), t.get("empty", 0), t.get("test", 0),
                        t.get("not_served", 0)) for name, t in by_type.items()]  # fmt: skip
        return sorted((r for r in rows if r.waste), key=TypeRow.key)

    def by_type(self) -> str:
        """
        One line per GPU type with waste, a total, and one line explaining each word.

        Returns:
            str: Its row.
        """
        if not self.known:
            text = f"No server of the {self.scope.clusters} clusters is in the ledger yet."
            return section(f'<div style="{style(14, TEXT)}">{esc(text)}</div>')
        rows = self.type_rows()
        if not rows:
            text = "No GPU is unused, on test or barely used right now."
            return section(
                label("By GPU type") + f'<div style="{style(14, TEXT)}">{esc(text)}</div>'
            )
        lines = [head_row(TYPE_COLUMNS)]
        for i, r in enumerate(rows):
            lines.append(body_row([esc(r.name), colored(r.unused, RED), colored(r.test, TEST),
                                   colored(r.barely, AMBER), share(r.waste, r.fleet)],
                                  last=i == len(rows) - 1))  # fmt: skip
        whole = f"{percent(self.waste, self.gpus) or '0%'} of {num(self.gpus)}"
        total = f'<b style="color:{INK};font-size:13px;">{esc(num(self.waste))}</b> {esc(whole)}'
        lines.append(total_row(["Total", esc(num(self.unused)), esc(num(self.test)),
                                esc(num(self.barely)), total]))  # fmt: skip
        look = style(12, MUTED, extra="line-height:18px;padding-top:4px;")
        meanings = "".join(
            f'<div style="{look}"><span style="color:{color};font-size:13px;">{SQUARE}</span> '
            f'<b style="color:{TEXT};">{esc(word)}:</b> {esc(meaning)}</div>'
            for word, color, meaning in MEANINGS
        )
        return section(label("By GPU type, biggest first") + table(lines)
                       + f'<div style="padding-top:10px;">{meanings}</div>')  # fmt: skip

    def footer(self) -> str:
        """
        Where the money comes from, what is not counted, the last scan and the dashboards link.

        Returns:
            str: Its row.
        """
        pl = self.d.price_list
        if pl:
            published = pl.published.astimezone(self.zone)
            prices = f"AWS on-demand ({pl.region}, {published.day} {published:%b %Y} price list)"
        else:
            prices = "AWS on-demand (no price list imported)"
        text = f"Costs are what the same GPUs would cost on {prices}: a comparison, not our bill."
        if self.unpriced:
            text += " ≥ marks a lower bound: a GPU type with no AWS price."
        if self.no_data:
            one = self.no_data == 1
            text += (f" {plural(self.no_data, 'GPU')} {'has' if one else 'have'} no data yet "
                     f"and {'is' if one else 'are'} not counted.")  # fmt: skip
        h = self.d.health
        if h is None:
            text += " No scan has finished yet."
        else:
            text += f" Last scan #{h.scan_id}, {h.status}"
            if h.failed_sources:
                text += f", {plural(h.failed_sources, 'failed source')}"
            text += "."
        link = ""
        if self.c.grafana_url:
            url = self.c.grafana_url.rstrip("/") + "/d/ttv-home"
            link = (f' &nbsp;<a href="{esc(url)}" style="color:{BRAND};text-decoration:underline;">'
                    "Details in the dashboards</a>")  # fmt: skip
        return (
            f'<tr><td style="padding:22px {SIDE}px 26px {SIDE}px;">'
            f'<div style="{style(11, MUTED, extra="line-height:17px;")}">{esc(text)}{link}</div>'
            "</td></tr>"
        )

    def subject(self) -> str:
        """
        The mail subject.

        Returns:
            str: E.g. `GPU Time-to-Value daily brief, Monday, 7 December 2026: 68 GPUs unused,
                20 on test, 12% of 832 wasted`.
        """
        day = local_day(self.d.now, self.zone)
        if not self.known:
            return f"GPU Time-to-Value daily brief, {day}: no data"
        wasted = percent(self.waste, self.gpus) or "0%"
        return (f"GPU Time-to-Value daily brief, {day}: {plural(self.unused, 'GPU')} unused, "
                f"{num(self.test)} on test, {wasted} of {num(self.gpus)} wasted")  # fmt: skip

    def body(self) -> str:
        """
        The whole HTML body.

        Returns:
            str: A `<div>` holding the 680 px table.
        """
        rows = [self.masthead(), self.warning(), self.kpis(), self.by_type(), self.footer()]
        inner = (
            f'<table role="presentation" width="{WIDTH}" cellpadding="0" cellspacing="0" '
            f'border="0" bgcolor="{CARD}" style="border-collapse:collapse;width:{WIDTH}px;'
            f'max-width:{WIDTH}px;background:{CARD};border:1px solid {RULE};">'
            f"{''.join(r for r in rows if r)}</table>"
        )
        return (
            f'<div style="margin:0;padding:32px 0;background:{PAGE};{FONT}">'
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
            f'bgcolor="{PAGE}" style="border-collapse:collapse;width:100%;background:{PAGE};">'
            f'<tr><td align="center" style="padding:0 12px;">{inner}</td></tr></table></div>'
        )


def render_brief(data: ReportData, config: ReportConfig) -> Rendered:
    """
    Render one report as the brief.

    Args:
        data (ReportData): The numbers.
        config (ReportConfig): Scope words, networks, zone, Grafana URL.

    Returns:
        Rendered: Subject, HTML and text.
    """
    brief = _Brief(data, config)
    body = brief.body()
    return Rendered(subject=brief.subject(), html=body, text=html_to_text(body))
