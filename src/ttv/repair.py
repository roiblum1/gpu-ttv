"""
`ttv-repair-episodes`: re-date the stage episodes that the ledger carried across work.

Before 0.9.2, a server that went back to a stage after running a workload or after repair kept
its old episode start (ADR-0002, amendment 2026-12-11). This replays every server's intervals
with the current rule and prints each stored start that differs. Nothing is written without
`--apply`, which needs the engine stopped: it takes the engine's leader lock.
Exit codes: 0 done (or nothing to change), 1 database failure or an engine running, 2 bad settings.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from datetime import datetime
from typing import Any, TextIO

import psycopg
import structlog
from psycopg.rows import dict_row

from ttv.ledger import EpisodeFix, Recorded, replay_episodes
from ttv.logs import configure_logging
from ttv.store import LEADER_LOCK_KEY, interval_from_row

STATEMENT_TIMEOUT = "300s"

_HISTORY = """
SELECT i.*, a.name AS server
FROM capacity_intervals i LEFT JOIN assets a USING (asset_id)
ORDER BY i.asset_id, i.started_at, i.id
"""
# Only rows still as read: the engine is stopped, so this guards against nothing else racing.
_UPDATE = """
UPDATE capacity_intervals SET stage_entered_at = %s, stage_entered_lower_bound = %s
WHERE id = %s AND stage_entered_at = %s AND stage_entered_lower_bound = %s
"""

log = structlog.get_logger()


def _parser() -> argparse.ArgumentParser:
    """
    Build the argument parser.

    Returns:
        argparse.ArgumentParser: The parser.
    """
    parser = argparse.ArgumentParser(prog="ttv-repair-episodes", description=__doc__)
    parser.add_argument(
        "--apply", action="store_true", help="Write the new starts (the engine must be stopped)."
    )
    parser.add_argument(
        "--database-url",
        default=os.environ.get("TTV_DATABASE_URL"),
        help="Ledger DSN (TTV_DATABASE_URL).",
    )
    return parser


def _when(value: tuple[datetime, bool]) -> str:
    """
    Format an episode start, with "≥" when it is a lower bound.

    Args:
        value (tuple[datetime, bool]): `(stage_entered_at, lower_bound)`.

    Returns:
        str: E.g. `≥ 2026-12-06 14:57Z`.
    """
    at, lower = value
    return ("≥ " if lower else "") + at.strftime("%Y-%m-%d %H:%MZ")


def _print(fixes: Sequence[EpisodeFix], names: dict[str, str], applied: bool, out: TextIO) -> None:
    """
    Print one line per interval to change, then a summary.

    Args:
        fixes (Sequence[EpisodeFix]): The changes.
        names (dict[str, str]): Server name by asset id.
        applied (bool): Whether they were written.
        out (TextIO): Where to print.
    """
    if not fixes:
        print("Nothing to change: every episode start already follows the rule.", file=out)
        return
    print(f"{'Server':<24} {'Stage':<17} {'Interval opened':<18} {'Episode start was':<20} "
          "Episode start now", file=out)  # fmt: skip
    for f in fixes:
        server = names.get(f.asset_id) or f.asset_id
        opened = f.started_at.strftime("%Y-%m-%d %H:%MZ")
        print(f"{server:<24} {f.stage:<17} {opened:<18} {_when(f.stored):<20} "
              f"{_when(f.replayed)}", file=out)  # fmt: skip
    moved = sum(f.stored[0] != f.replayed[0] for f in fixes)
    servers = len({f.asset_id for f in fixes})
    print(f"{len(fixes)} intervals on {servers} servers: {moved} get a new start, "
          f"{len(fixes) - moved} only lose or gain the ≥.", file=out)  # fmt: skip
    print("Written." if applied else "Dry run: nothing written. Run again with --apply, with "
          "the engine stopped.", file=out)  # fmt: skip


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
    Replay the ledger's episode starts, and write the differences with `--apply`.

    Args:
        argv (Sequence[str] | None): Arguments; None reads `sys.argv`.

    Returns:
        int: 0 done, 1 database failure or an engine running, 2 bad settings.
    """
    args = _parser().parse_args(argv)
    configure_logging(sys.stderr)
    if not args.database_url:
        return _fail("repair.config_invalid", 2, error="TTV_DATABASE_URL is not set")
    try:
        with psycopg.Connection[dict[str, Any]].connect(
            args.database_url, autocommit=True, connect_timeout=30, row_factory=dict_row
        ) as conn:
            conn.execute(f"SET statement_timeout = '{STATEMENT_TIMEOUT}'")
            if args.apply:
                row = conn.execute("SELECT pg_try_advisory_lock(%s) AS ok", (LEADER_LOCK_KEY,))
                if not (got := row.fetchone()) or not got["ok"]:
                    return _fail(
                        "repair.engine_running", 1, hint="scale the engine to 0, then run again"
                    )
            else:
                conn.read_only = True
            rows = conn.execute(_HISTORY).fetchall()
            fixes = replay_episodes([Recorded(interval_from_row(r), r["ended_at"]) for r in rows])
            written = 0
            if args.apply and fixes:
                with conn.transaction():
                    for f in fixes:
                        cur = conn.execute(_UPDATE, (*f.replayed, f.interval_id, *f.stored))
                        written += cur.rowcount
    except psycopg.Error as exc:
        first = str(exc).splitlines()[0] if str(exc) else ""
        return _fail("repair.database_failed", 1, error=f"{type(exc).__name__}: {first}")
    _print(fixes, {r["asset_id"]: r["server"] for r in rows}, args.apply, sys.stdout)
    log.info(
        "repair.done",
        applied=args.apply,
        intervals=len(fixes),
        written=written,
        servers=len({f.asset_id for f in fixes}),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
