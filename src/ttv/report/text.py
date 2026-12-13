"""
Words, numbers and the plain-text copy for the daily brief (ADR-0014).

Unknown is never zero: a missing number reads "No data".
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

from ttv.report.collect import ReportData

FONT = "font-family:'Segoe UI',Arial,sans-serif;"
STALE_SCAN = timedelta(hours=1)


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


def card(model: str) -> str:
    """
    A GPU model as the dashboards name it: without the `NVIDIA ` prefix.

    Args:
        model (str): Canonical or raw model, possibly several comma-separated.

    Returns:
        str: E.g. `H100 80GB`.
    """
    return ", ".join(m.strip().removeprefix("NVIDIA ") for m in model.split(","))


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


class _Text(HTMLParser):
    """
    Collects an HTML body's text, one line per row, block or `<br>`; bars are skipped.

    A table marked `data-inline` only lays out one cell (a number and its mark), so its row
    does not start a new line.
    """

    BREAKS = frozenset({"tr", "div", "p", "br", "table"})

    def __init__(self) -> None:
        """Start empty."""
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.hidden = 0
        self.inline = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """
        Enter a decorative (`aria-hidden`) table, break before `<br>` or `<div>`, separate cells.

        Args:
            tag (str): Tag name.
            attrs (list[tuple[str, str | None]]): Attributes.
        """
        if self.hidden or ("aria-hidden", "true") in attrs:
            self.hidden += tag == "table"
        elif tag == "table" and ("data-inline", "1") in attrs:
            self.inline += 1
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
        elif self.inline and tag in ("tr", "table"):
            self.inline -= tag == "table"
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
