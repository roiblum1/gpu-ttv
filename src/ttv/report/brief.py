"""
The daily brief: the report on one page for senior managers (ADR-0014, the brief layout).

Outlook's rules as in `render`: inline styles, nested tables, no style blocks, Segoe UI; 680 px.
One light design that each client's dark mode repaints, so its accents are mid-tones that read on
white and on black, and no text sits on a colored fill. Unknown is never zero: "No data", "not
priced", "≥ $X".
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from ttv.report.collect import ReportData, TopWaste, UnusedGroup
from ttv.report.config import ReportConfig
from ttv.report.render import (
    FONT,
    REASON_WORDS,
    Rendered,
    card,
    esc,
    html_to_text,
    local_day,
    network_order,
    num,
    parts,
    percent,
    plural,
    split,
    staleness,
)

WIDTH = 680
SIDE = 36  # the mail's side margins
INNER = WIDTH - 2 * SIDE
PAGE, CARD, RULE = "#f3f4f6", "#ffffff", "#e5e7eb"
INK, TEXT, MUTED = "#111827", "#374151", "#6b7280"
BRAND, RED, AMBER, GREEN, WARN_BG = "#1f3a5f", "#b42318", "#b45309", "#067647", "#fef3f2"
UP, DOWN, SQUARE, DASH = "&#9650;", "&#9660;", "&#9632;", "&mdash;"
MODELS_NAMED = 3
# The fleet bar: (composition part, label, color); a part it does not know counts as no data.
GROUPS = (
    ("in_use", "In use", "#2f6097"),
    ("test", "Non-production", "#8aa1c1"),
    ("empty", "Idle", RED),
    ("not_served", "Too little traffic", "#d97706"),
    ("low_use", "Other workloads", "#eab308"),
    ("setup", "Being set up", "#7c6fc4"),
    ("repair", "In repair", "#64748b"),
    ("no_data", "No data", "#bfc5ce"),
)
LEGEND_COLUMNS = 4
TYPE_COLUMNS = (("", 20), ("In fleet", 12), ("Idle now", 15), ("Too little traffic", 19),
                ("Non-production", 16), ("Idle cost, 24 h", 18))  # fmt: skip
NETWORK_COLUMNS = (("", 20), ("GPUs", 12), ("In use", 12), ("Idle now", 18), ("To review", 18),
                   ("Idle cost, 24 h", 20))  # fmt: skip
SERVER_COLUMNS = (("Server", 22), ("GPU type", 17), ("Network", 14), ("GPUs", 9), ("Empty for", 17),
                  ("Idle cost so far", 21))  # fmt: skip


@dataclass(frozen=True)
class TypeRow:
    """
    One GPU type's line in "By GPU type".

    Attributes:
        name (str): The type as the dashboards name it, e.g. `H200 141GB`.
        fleet (int): Its GPUs now.
        idle (int): Idle with nothing running now.
        little (int): On models with too little traffic.
        test (int): Non-production.
        hours (float): Idle GPU-hours in the last 24 hours.
        usd (float | None): Their AWS price; None when not priced.
        unpriced (bool): `usd` is a lower bound.
    """

    name: str
    fleet: int
    idle: int
    little: int
    test: int
    hours: float
    usd: float | None
    unpriced: bool

    def key(self) -> tuple[int, float, int, str]:
        """
        The sort key: most money lost first, then unpriced idle time by hours, then no idle time.

        Returns:
            tuple[int, float, int, str]: The key.
        """
        if self.usd is not None:
            return (0, -self.usd, -self.fleet, self.name)
        if self.hours > 0:
            return (1, -self.hours, -self.fleet, self.name)
        return (2, 0.0, -self.fleet, self.name)


@dataclass(frozen=True)
class Review:
    """
    A model with too little traffic: its under-used rows merged.

    Attributes:
        name (str): The model's name.
        network (str): Network.
        gpus (int): GPUs it holds.
        reasons (frozenset[str]): Its reason codes.
    """

    name: str
    network: str
    gpus: int
    reasons: frozenset[str]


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


def priced(groups: Iterable[UnusedGroup]) -> tuple[float | None, bool]:
    """
    The AWS price of some idle servers' GPU-hours.

    Args:
        groups (Iterable[UnusedGroup]): The servers.

    Returns:
        tuple[float | None, bool]: The priced sum (None when nothing is priced) and whether
            some are unpriced.
    """
    rows = list(groups)
    usds = [g.usd for g in rows if g.usd is not None]
    return (sum(usds) if usds else None, any(g.unpriced for g in rows))


def and_list(items: Sequence[str]) -> str:
    """
    Items as a phrase: `a`, `a and b`, `a, b and c`.

    Args:
        items (Sequence[str]): The items.

    Returns:
        str: The phrase.
    """
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} and {items[-1]}"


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


def red_count(gpus: int, whole: int) -> str:
    """
    Idle GPUs now: red with their share, or a muted 0.

    Args:
        gpus (int): Idle GPUs.
        whole (int): The GPUs they are a share of.

    Returns:
        str: Cell HTML.
    """
    if not gpus:
        return f'<span style="color:{MUTED};">0</span>'
    share = percent(gpus, whole) or ""
    return (
        f'<span style="color:{RED};">{esc(num(gpus))}</span> '
        f'<span style="color:{MUTED};font-size:12px;">{esc(share)}</span>'
    )


def cost_cell(hours: float, usd: float | None, unpriced: bool) -> str:
    """
    Idle cost in the last 24 hours: short money, `not priced`, or a dash for no idle time.

    Args:
        hours (float): Idle GPU-hours.
        usd (float | None): Their priced part.
        unpriced (bool): Some are unpriced.

    Returns:
        str: Cell HTML.
    """
    if hours <= 0:
        return DASH
    if usd is None:
        return f'<span style="color:{MUTED};">not priced</span>'
    return esc(usd_short(usd, unpriced))


class _Brief:
    """Turns `ReportData` into the brief; one instance per report."""

    def __init__(self, data: ReportData, config: ReportConfig) -> None:
        """
        Total the numbers, merge the models to review and order the networks.

        Args:
            data (ReportData): The numbers.
            config (ReportConfig): Scope words, networks, zone, Grafana URL.
        """
        self.d, self.c = data, config
        self.zone = ZoneInfo(config.timezone)
        self.scope = config.scope
        self.known = bool(data.fleet)
        self.gpus = sum(f.gpus for f in data.fleet)
        self.servers = sum(f.servers for f in data.fleet)
        idle = [g for g in data.unused if g.still_idle]
        self.idle = sum(g.total_gpus for g in idle)
        self.idle_servers = sum(g.servers for g in idle)
        self.back = sum(g.servers for g in data.unused if not g.still_idle)
        self.hours = sum(g.gpu_hours for g in data.unused)
        self.usd, self.unpriced = priced(data.unused)
        merged: dict[tuple[str, str], tuple[int, frozenset[str]]] = {}
        for u in data.under_used:
            gpus, reasons = merged.get((u.network, u.workload), (0, frozenset()))
            merged[(u.network, u.workload)] = (gpus + u.gpus, reasons | {u.reason})
        self.reviews = sorted(
            (Review(parts(w)[0], n, g, r) for (n, w), (g, r) in merged.items()),
            key=lambda r: (-r.gpus, r.name, r.network),
        )
        self.review_gpus = sum(r.gpus for r in self.reviews)
        seen = {f.network for f in data.fleet} | {g.network for g in data.unused}
        self.networks = network_order(config.networks, seen)

    def totals(self, *, network: str | None = None, model: str | None = None) -> dict[str, int]:
        """
        GPUs now in each part of the fleet bar.

        Args:
            network (str | None): One network; None for all.
            model (str | None): One GPU type (as `card` names it); None for all.

        Returns:
            dict[str, int]: GPUs per `GROUPS` key.
        """
        out = {key: 0 for key, *_ in GROUPS}
        for p in self.d.composition:
            if (network is None or p.network == network) and (
                model is None or card(p.model) == model
            ):
                out[p.part if p.part in out else "no_data"] += p.gpus
        return out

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

    def headline(self) -> str:
        """
        The takeaway in one or two sentences, and the numbers behind it.

        Returns:
            str: Its row.
        """
        if not self.known:
            big = f"No server of the {self.scope.clusters} clusters is in the ledger yet."
            sub = "Every number below is No data until the engine has scanned them."
        else:
            if self.idle:
                share = 100 * self.idle / self.gpus
                big = (f"{num(round(share))}%" if share >= 0.5 else "Under 1%") + (
                    " of our GPUs are idle with nothing running."
                )
                sub = (f"{num(self.idle)} of {num(self.gpus)} GPUs, on "
                       f"{plural(self.idle_servers, 'server')}.")  # fmt: skip
            else:
                big = "No GPU is idle with nothing running right now."
                sub = f"{num(self.gpus)} GPUs on {plural(self.servers, 'server')} in scope."
            if self.hours > 0 and self.usd is None:
                big += (f" Idle time in the last 24 hours: {num(self.hours)} GPU-hours, "
                        "with no AWS price.")  # fmt: skip
            elif self.hours > 0:
                bound = "at least " if self.unpriced else ""
                big += (f" Idle time cost {bound}{usd_short(self.usd, False)} in the last 24 "
                        "hours, at AWS prices.")  # fmt: skip
            if self.back:
                one = self.back == 1
                sub += (f" The cost also counts {plural(self.back, 'server')} that "
                        f"{'was' if one else 'were'} idle earlier and {'is' if one else 'are'} "
                        "back in use now.")  # fmt: skip
        return section(
            f'<div style="{style(23, INK, weight=600, extra="line-height:31px;")}">{esc(big)}</div>'
            f'<div style="{style(14, TEXT, extra="line-height:21px;padding-top:8px;")}">'
            f"{esc(sub)}</div>",
            top=22,
        )

    def delta(self) -> str:
        """
        Idle GPUs now against 24 hours ago.

        Returns:
            str: HTML, e.g. a red up-arrow and 6, "vs yesterday".
        """
        before = self.d.idle_day_ago
        if before is None:
            return "no comparison yet"
        diff = self.idle - before
        if diff > 0:
            return f'<span style="color:{RED};">{UP} {diff:,}</span> vs yesterday'
        if diff < 0:
            return f'<span style="color:{GREEN};">{DOWN} {-diff:,}</span> vs yesterday'
        return "same as yesterday"

    def kpis(self) -> str:
        """
        Four numbers: GPUs in scope, idle now, idle cost in 24 hours, models to review.

        Returns:
            str: Its row.
        """
        small = f'style="font-size:15px;font-weight:400;color:{MUTED};"'
        if self.known:
            idle_color = RED if self.idle else INK
            share = percent(self.idle, self.gpus) or ""
            cost = usd_short(self.usd, self.unpriced) if self.hours > 0 else "$0"
            cost_subs = [esc(f"{num(self.hours)} GPU-hours")]
            if self.back:
                cost_subs.append(esc(f"incl. {plural(self.back, 'server')} back in use now"))
            idle = (f'<span style="color:{idle_color};">{esc(num(self.idle))}</span>'
                    f" <span {small}>{esc(share)}</span>")  # fmt: skip
            models = (f"{len(self.reviews)} <span {small}>"
                      f"{esc(plural(self.review_gpus, 'GPU'))}</span>")  # fmt: skip
            servers = esc(plural(self.servers, "server"))
            cells = [
                ("21%", "GPUs in scope", esc(num(self.gpus)), [servers]),
                ("22%", "Idle now", idle, [self.delta()]),
                ("31%", "Idle cost, last 24 h", esc(cost), cost_subs),
                ("26%", "Models to review", models,
                 ["loaded, too little traffic" if self.reviews else "none today"]),
            ]  # fmt: skip
        else:
            cells = [("21%", "GPUs in scope", "No data", []), ("22%", "Idle now", "No data", []),
                     ("31%", "Idle cost, last 24 h", "No data", []),
                     ("26%", "Models to review", "No data", [])]  # fmt: skip
        out = []
        for i, (width, title, value, subs) in enumerate(cells):
            pad = "16px 12px 16px 0" if i == 0 else "16px 0 16px 12px" if i == 3 else "16px 12px"
            rule = f"border-left:1px solid {RULE};" if i else ""
            lines = "".join(f'<div style="{style(12, MUTED)}">{s}</div>' for s in subs)
            big = style(28, INK, weight=600, extra="line-height:36px;padding-top:4px;")
            out.append(
                f'<td width="{width}" valign="top" style="padding:{pad};{rule}">'
                f'<div style="{style(10, MUTED, weight=600, extra="letter-spacing:1.2px;")}">'
                f"{esc(title.upper())}</div>"
                f'<div style="{big}white-space:nowrap;">{value}</div>{lines}</td>'
            )
        edges = f"border-top:1px solid {RULE};border-bottom:1px solid {RULE};"
        return section(table([f"<tr>{''.join(out)}</tr>"], edges), top=24)

    def fleet_bar(self) -> str:
        """
        Where the GPUs are: one stacked bar of eight parts, its legend and the parts' meaning.

        Returns:
            str: Its row; "" without a fleet.
        """
        if not self.known:
            return ""
        totals = self.totals()
        widths = split([totals[key] for key, *_ in GROUPS], INNER)
        segments = "".join(
            f'<td width="{w}" height="14" bgcolor="{color}" style="width:{w}px;height:14px;'
            f'background:{color};font-size:0;line-height:0;">&nbsp;</td>'
            for (_, _, color), w in zip(GROUPS, widths, strict=True)
            if w
        )
        bar = (
            f'<table role="presentation" aria-hidden="true" width="{INNER}" cellpadding="0" '
            f'cellspacing="0" border="0" style="border-collapse:collapse;width:{INNER}px;">'
            f"<tr>{segments}</tr></table>"
        )
        cells = [
            f'<td width="{100 // LEGEND_COLUMNS}%" valign="top" style="padding:0 10px 10px 0;">'
            f'<div style="{style(12, TEXT)}"><span style="color:{color};font-size:14px;">'
            f"{SQUARE}</span> {esc(name)}</div>"
            f'<div style="{style(12, MUTED)}"><b style="font-size:14px;'
            f'color:{RED if key == "empty" else INK};">{esc(num(totals[key]))}</b> '
            f"{esc(percent(totals[key], self.gpus) or '')}</div></td>"
            for key, name, color in GROUPS
        ]
        legend = [
            f"<tr>{''.join(cells[i : i + LEGEND_COLUMNS])}</tr>"
            for i in range(0, len(cells), LEGEND_COLUMNS)
        ]
        meanings = (
            ("Non-production", f"on {self.scope.words(self.scope.test_cluster_pattern)} clusters, "
             "or held by a workload whose namespace or name contains "
             f"{self.scope.words(self.scope.test_workload_pattern)}, whatever it is doing."),
            ("Other workloads", "running a workload that is not vLLM, such as an ML job or a "
             "notebook."),
            ("Being set up", "not in a cluster yet, node or GPU drivers not ready, a model or job "
             "still starting, or broken hardware not yet in repair."),
            ("In repair", "in maintenance, or excluded from the count."),
            ("No data", "no verdict yet: the model has run less than 24 hours, or a source is "
             "stale or unreachable."),
        )  # fmt: skip
        look = style(11, MUTED, extra="line-height:16px;padding-top:3px;")
        lines = "".join(
            f'<div style="{look}"><b style="color:{TEXT};">{esc(name)}:</b> {esc(meaning)}</div>'
            for name, meaning in meanings
        )
        return section(
            label(f"Where the {num(self.gpus)} GPUs are")
            + bar
            + table(legend, "margin-top:12px;")
            + f'<div style="padding-top:4px;">{lines}</div>'
        )

    def type_rows(self) -> list[TypeRow]:
        """
        Every GPU type now or idle in the window, most money lost first.

        Returns:
            list[TypeRow]: The lines.
        """
        names = {card(p.model) for p in self.d.composition} | {card(g.model) for g in self.d.unused}
        rows = []
        for name in names:
            t = self.totals(model=name)
            groups = [g for g in self.d.unused if card(g.model) == name]
            usd, unpriced = priced(groups)
            hours = sum(g.gpu_hours for g in groups)
            rows.append(TypeRow(name, sum(t.values()), t["empty"], t["not_served"], t["test"],
                                hours, usd, unpriced))  # fmt: skip
        return sorted(rows, key=TypeRow.key)

    def by_type(self) -> str:
        """
        One line per GPU type: fleet, idle now, too little traffic, non-production, idle cost.

        Returns:
            str: Its row; "" without any type.
        """
        rows = self.type_rows()
        if not rows:
            return ""
        lines = [head_row(TYPE_COLUMNS)]
        for i, r in enumerate(rows):
            little = (
                f'<span style="color:{AMBER};">{esc(num(r.little))}</span>' if r.little else DASH
            )
            lines.append(body_row([esc(r.name), esc(num(r.fleet)), red_count(r.idle, r.fleet),
                                   little, esc(num(r.test)) if r.test else DASH,
                                   cost_cell(r.hours, r.usd, r.unpriced)],
                                  last=i == len(rows) - 1))  # fmt: skip
        little = sum(r.little for r in rows)
        test = sum(r.test for r in rows)
        lines.append(total_row([
            "Total", esc(num(self.gpus)),
            esc(f"{num(self.idle)} · {percent(self.idle, self.gpus) or '0%'}"),
            esc(f"{num(little)} · {percent(little, self.gpus) or '0%'}"),
            esc(f"{num(test)} · {percent(test, self.gpus) or '0%'}"),
            cost_cell(self.hours, self.usd, self.unpriced),
        ]))  # fmt: skip
        return section(label("By GPU type") + table(lines))

    def by_network(self) -> str:
        """
        One line per network, in the configured order; only with two networks or more.

        Returns:
            str: Its row, or "".
        """
        if len(self.networks) < 2:
            return ""
        fleet = {f.network: f.gpus for f in self.d.fleet}
        lines = [head_row(NETWORK_COLUMNS)]
        for i, n in enumerate(self.networks):
            gpus, t = fleet.get(n, 0), self.totals(network=n)
            groups = [g for g in self.d.unused if g.network == n]
            usd, unpriced = priced(groups)
            reviews = sum(1 for r in self.reviews if r.network == n)
            lines.append(body_row([esc(n), esc(num(gpus)), esc(percent(t["in_use"], gpus) or "—"),
                                   red_count(t["empty"], gpus),
                                   esc(plural(reviews, "model")) if reviews else DASH,
                                   cost_cell(sum(g.gpu_hours for g in groups), usd, unpriced)],
                                  last=i == len(self.networks) - 1))  # fmt: skip
        return section(label("By network") + table(lines))

    def age(self, w: TopWaste) -> str:
        """
        How long a server has been empty, e.g. `4 days`; `≥ 30 hours` when empty at first sight.

        Args:
            w (TopWaste): The server.

        Returns:
            str: The span.
        """
        hours = max((self.d.now - w.since).total_seconds() / 3600, 0.0)
        if hours < 1 and not w.since_lower_bound:
            return "under an hour"
        span = (plural(max(round(hours), 1), "hour") if hours < 48
                else f"{num(round(hours / 24, 1))} days")  # fmt: skip
        return ("≥ " if w.since_lower_bound else "") + span

    def idle_table(self) -> str:
        """
        Every idle server, most money lost first: priced by AWS price, then unpriced by GPU-hours.

        Returns:
            str: The table; its costs count from when each server became empty.
        """
        servers = sorted(self.d.top_waste, key=lambda w: (w.usd is None, -(w.usd or 0.0),
                                                          -w.gpu_hours, w.server))  # fmt: skip
        lines = [head_row(SERVER_COLUMNS, left=3)]
        for i, w in enumerate(servers):
            cost = (f'<span style="color:{MUTED};">not priced</span>' if w.usd is None
                    else esc(usd_short(w.usd, w.since_lower_bound)))  # fmt: skip
            lines.append(body_row([esc(w.server), esc(card(w.model)), esc(w.network),
                                   esc(num(w.gpus)), esc(self.age(w)), cost],
                                  last=i == len(servers) - 1, left=3))  # fmt: skip
        return table(lines)

    def actions(self) -> str:
        """
        Where to act: every idle server, costliest first, then the models to review.

        Returns:
            str: Its row.
        """
        items: list[tuple[str, str, str, str, str]] = []  # title, sub, value, unit, table
        if self.d.top_waste:
            servers = len(self.d.top_waste)
            gpus = sum(w.gpus for w in self.d.top_waste)
            sub = "Costliest first. Each cost counts from when the server became empty."
            items.append((esc(f"Reassign or release {plural(servers, 'idle server')}"), esc(sub),
                          plural(gpus, "GPU"), "idle now", self.idle_table()))  # fmt: skip
        if self.reviews:
            names = [f"<b>{esc(r.name)}</b>" for r in self.reviews[:MODELS_NAMED]]
            if len(self.reviews) > MODELS_NAMED:
                names.append(f"{len(self.reviews) - MODELS_NAMED} more")
            words = sorted({REASON_WORDS.get(x, "too little traffic")
                            for r in self.reviews for x in r.reasons})  # fmt: skip
            sub = (f"{plural(len(self.reviews), 'model')} · {' or '.join(words)} "
                   "in the last 24 hours")  # fmt: skip
            items.append((f"Review {and_list(names)}", esc(sub),
                          plural(self.review_gpus, "GPU"), "to review", ""))  # fmt: skip
        if not items:
            nothing = ("Nothing to act on: no server is empty and no model is short of traffic."
                       if self.known else "No data.")  # fmt: skip
            return section(label("Where to act") + f'<div style="{style(14, TEXT)}">'
                           f"{esc(nothing)}</div>")  # fmt: skip
        rows = []
        for i, (title, sub, value, unit, below) in enumerate(items, start=1):
            bottom = f"border-bottom:1px solid {RULE};" if i == len(items) else ""
            edge = f"border-top:1px solid {RULE};" + ("" if below else bottom)
            number = style(14, BRAND, weight=600, extra=f"padding:10px 0;{edge}")
            words = style(14, INK, extra=f"line-height:20px;padding:10px 0;{edge}")
            amount = style(14, INK, weight=600)
            rows.append(
                f'<tr><td width="26" valign="top" style="{number}">{i}</td>'
                f'<td valign="top" style="{words}">{title}'
                f'<div style="{style(12, MUTED, extra="line-height:18px;")}">{sub}</div></td>'
                f'<td align="right" valign="top" style="padding:10px 0 10px 12px;{edge}'
                f'white-space:nowrap;"><div style="{amount}">{esc(value)}</div>'
                f'<div style="{style(12, MUTED)}">{esc(unit)}</div></td></tr>'
            )
            if below:
                rows.append(f'<tr><td style="{bottom}">&nbsp;</td>'
                            f'<td colspan="2" style="padding:0 0 12px 0;{bottom}">{below}</td>'
                            "</tr>")  # fmt: skip
        return section(label("Where to act") + table(rows))

    def footer(self) -> str:
        """
        Where the money comes from, the last scan and the dashboards link.

        Returns:
            str: Its row.
        """
        pl = self.d.price_list
        if pl:
            published = pl.published.astimezone(self.zone)
            prices = f"AWS on-demand ({pl.region}, {published.day} {published:%b %Y} price list)"
        else:
            prices = "AWS on-demand (no price list imported)"
        h = self.d.health
        if h is None:
            scan = "no scan has finished yet"
        else:
            scan = f"last scan #{h.scan_id}, {h.status}"
            if h.failed_sources:
                scan += f", {plural(h.failed_sources, 'failed source')}"
        text = (
            f"Costs are what the same GPUs would cost on {prices}: a comparison, not our bill. "
            "≥ marks a lower bound: a GPU model with no AWS price, or a server already empty "
            f"when first seen. Measured by the gpu-ttv platform from DCGM, Kubernetes and "
            f"server-scan; {scan}."
        )
        link = ""
        if self.c.grafana_url:
            url = self.c.grafana_url.rstrip("/") + "/d/ttv-home"
            link = (f' &nbsp;<a href="{esc(url)}" style="color:{BRAND};text-decoration:underline;">'
                    "Full detail in the dashboards</a>")  # fmt: skip
        return (
            f'<tr><td style="padding:22px {SIDE}px 26px {SIDE}px;">'
            f'<div style="{style(11, MUTED, extra="line-height:17px;")}">{esc(text)}{link}</div>'
            "</td></tr>"
        )

    def subject(self) -> str:
        """
        The mail subject.

        Returns:
            str: E.g. `GPU Time-to-Value daily brief, Monday, 7 December 2026: 68 of 832 GPUs
                idle`.
        """
        tail = f"{num(self.idle)} of {num(self.gpus)} GPUs idle" if self.known else "no data"
        return f"GPU Time-to-Value daily brief, {local_day(self.d.now, self.zone)}: {tail}"

    def body(self) -> str:
        """
        The whole HTML body.

        Returns:
            str: A `<div>` holding the 680 px table.
        """
        rows = [self.masthead(), self.warning(), self.headline(), self.kpis(), self.fleet_bar(),
                self.by_type(), self.by_network(), self.actions(), self.footer()]  # fmt: skip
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
