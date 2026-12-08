"""
`ttv-report`: the daily manager report from the ledger, by mail (ADR-0014).

One run reads the ledger in a read-only transaction, renders the report (the one-page brief, or
the server wall with `layout: wall`) and sends one mail.
`--dry-run` prints the HTML (or `--format text`) to stdout instead and needs no mail settings.
Exit codes: 0 sent (or printed), 1 database or mail failure, 2 bad settings.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import structlog
from pydantic import ValidationError

from ttv.logs import configure_logging
from ttv.report.brief import render_brief
from ttv.report.collect import collect
from ttv.report.config import load_report_config
from ttv.report.mail import MailError, send
from ttv.report.render import render

DEFAULT_CONFIG = Path("/etc/ttv/report/report.yaml")
STATEMENT_TIMEOUT = "120s"

log = structlog.get_logger()


def _parser() -> argparse.ArgumentParser:
    """
    Build the argument parser.

    Returns:
        argparse.ArgumentParser: The parser.
    """
    parser = argparse.ArgumentParser(prog="ttv-report", description=__doc__)
    parser.add_argument(
        "--dry-run", action="store_true", help="Print the report instead of sending it."
    )
    parser.add_argument(
        "--format", choices=("html", "text"), default="html", help="What --dry-run prints."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path(os.environ.get("TTV_REPORT_FILE") or DEFAULT_CONFIG),
        help="The report's YAML settings (TTV_REPORT_FILE).",
    )
    parser.add_argument(
        "--database-url",
        default=os.environ.get("TTV_DATABASE_URL"),
        help="Ledger DSN (TTV_DATABASE_URL); read only.",
    )
    return parser


def _fail(event: str, code: int, **fields: object) -> int:
    """
    Log why a run stopped (no traceback: the message says enough and holds no secret).

    Args:
        event (str): Log event.
        code (int): Exit code to return.
        **fields (object): Log fields.

    Returns:
        int: `code`.
    """
    log.error(event, **fields)
    return code


def main(argv: Sequence[str] | None = None) -> int:
    """
    Run one report.

    Args:
        argv (Sequence[str] | None): Arguments; None reads `sys.argv`.

    Returns:
        int: 0 sent or printed, 1 database or mail failure, 2 bad settings.
    """
    args = _parser().parse_args(argv)
    configure_logging(sys.stderr if args.dry_run else None)
    try:
        config = load_report_config(args.config)
    except (OSError, ValidationError) as exc:
        return _fail("report.config_invalid", 2, file=str(args.config), error=str(exc))
    if not args.dry_run and config.mail is None:
        log.error("report.config_invalid", file=str(args.config), error="no mail settings")
        return 2
    if not args.database_url:
        log.error("report.config_invalid", error="TTV_DATABASE_URL is not set")
        return 2
    now = datetime.now(UTC)
    try:
        with psycopg.connect(args.database_url, autocommit=True, connect_timeout=30) as conn:
            conn.execute(f"SET statement_timeout = '{STATEMENT_TIMEOUT}'")
            data = collect(conn, config.scope, now)
    except psycopg.Error as exc:
        first = str(exc).splitlines()[0] if str(exc) else ""
        return _fail("report.database_failed", 1, error=f"{type(exc).__name__}: {first}")
    report = (render_brief if config.layout == "brief" else render)(data, config)
    idle = [g for g in data.unused if g.still_idle]
    log.info(
        "report.rendered",
        subject=report.subject,
        layout=config.layout,
        clusters=config.scope.cluster_pattern,
        fleet_gpus=sum(f.gpus for f in data.fleet),
        unused_gpus=sum(g.total_gpus for g in idle),
        unused_gpu_hours=round(sum(g.gpu_hours for g in data.unused), 1),
        test_models=len({(m.network, m.workload) for m in data.test_models}),
        under_used=len({(u.network, u.workload) for u in data.under_used}),
        scan_id=data.health.scan_id if data.health else None,
        html_bytes=len(report.html.encode()),
    )
    if args.dry_run:
        sys.stdout.write(report.html if args.format == "html" else report.text)
        sys.stdout.flush()
        log.info("report.dry_run", result="DRY-RUN", sent=False)
        return 0
    assert config.mail is not None  # checked above
    try:
        sent = send(config.mail, report)
    except MailError as exc:
        return _fail("report.send_failed", 1, result="SEND-FAILED", error=str(exc))
    log.info(
        "report.sent",
        result="SENT-OK",
        status=sent.status,
        recipients=len(config.mail.recipients),
        accepted=sent.accepted,
        rejected=sent.rejected,
        attempts=sent.attempts,
    )
    return 0
