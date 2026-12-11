"""
Stage episodes end with work or repair, in the engine's state and in `ttv-repair-episodes`.

Needs `TTV_TEST_DSN`; skipped otherwise. One server's history from the 2026-12-09 incident: empty,
a model for 2.8 days, empty again with the old clock carried over; another only went UNKNOWN.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any, LiteralString, cast

import psycopg
import pytest
import structlog
from psycopg.rows import dict_row

from conftest import DSN, MIGRATIONS
from ttv import repair
from ttv.ledger import LastStage
from ttv.store import LEADER_LOCK_KEY, PostgresStore

pytestmark = pytest.mark.skipif(not DSN, reason="TTV_TEST_DSN not set")

H = timedelta(hours=1)
DEC6 = datetime(2026, 12, 6, 14, 57, tzinfo=UTC)
BACK = datetime(2026, 12, 9, 10, 44, tzinfo=UTC)
WORKED, GAP = "dell:srv0001", "dell:srv0002"
type Conn = psycopg.Connection[dict[str, Any]]

_ROWS = (
    (WORKED, "IDLE", "NO_WORKLOAD", "EMPTY", DEC6, True, DEC6, DEC6 + 25 * H / 60),
    (WORKED, "PRODUCTIVE", "SERVING_IN_USE", None, None, False, DEC6 + 25 * H / 60, BACK),
    (WORKED, "IDLE", "NO_WORKLOAD", "EMPTY", DEC6, True, BACK, None),
    (GAP, "IDLE", "NO_WORKLOAD", "EMPTY", DEC6, False, DEC6, DEC6 + H),
    (GAP, "UNKNOWN", "SOURCE_STALE", None, None, False, DEC6 + H, DEC6 + 3 * H),
    (GAP, "IDLE", "NO_WORKLOAD", "EMPTY", DEC6, False, DEC6 + 3 * H, None),
)


def _seed(conn: Conn) -> None:
    """
    Write the two servers and their intervals into a freshly migrated database.

    Args:
        conn (Conn): Autocommit connection.
    """
    for asset in (WORKED, GAP):
        conn.execute(
            "INSERT INTO assets (asset_id, vendor, serial, name, gpu_model, gpu_count,"
            " first_observed_at, last_observed_at) VALUES (%s, 'dell', %s, %s, 'H200', 8, %s, %s)",
            (asset, asset[5:], f"gpu-{asset[5:]}", DEC6, BACK + H),
        )
    for asset, category, reason, stage, entered, lower, start, end in _ROWS:
        conn.execute(
            "INSERT INTO capacity_intervals (asset_id, category, reason_code, stage,"
            " stage_entered_at, stage_entered_lower_bound, gpu_model, gpus, started_at, ended_at,"
            " policy_version) VALUES (%s, %s, %s, %s, %s, %s, 'H200', 8, %s, %s, 'fixture-1')",
            (asset, category, reason, stage, entered, lower, start, end),
        )


@pytest.fixture
def ledger() -> Iterator[Conn]:
    """
    A migrated database holding the two servers.

    Yields:
        Conn: An autocommit connection.
    """
    assert DSN
    with psycopg.Connection[dict[str, Any]].connect(
        DSN, autocommit=True, row_factory=dict_row
    ) as conn:
        conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
        for path in sorted(MIGRATIONS.glob("*.sql")):
            conn.execute(cast(LiteralString, path.read_text()))  # repo-owned SQL
        _seed(conn)
        yield conn


@pytest.fixture
def restore_logging() -> Iterator[None]:
    """`ttv-repair-episodes` configures logging for the process; put it back afterwards."""
    handlers = logging.getLogger().handlers[:]
    yield
    logging.getLogger().handlers[:] = handlers
    structlog.reset_defaults()


def _starts(conn: Conn) -> dict[str, tuple[datetime, bool]]:
    """
    The open intervals' episode starts.

    Args:
        conn (Conn): Connection.

    Returns:
        dict[str, tuple[datetime, bool]]: Start and lower bound, by asset.
    """
    rows = conn.execute(
        "SELECT asset_id, stage_entered_at, stage_entered_lower_bound FROM capacity_intervals"
        " WHERE ended_at IS NULL"
    ).fetchall()
    return {r["asset_id"]: (r["stage_entered_at"], r["stage_entered_lower_bound"]) for r in rows}


async def _last_stage(dsn: str) -> dict[str, LastStage]:
    """
    What the engine reads as each asset's last staged interval.

    Args:
        dsn (str): Database.

    Returns:
        dict[str, LastStage]: By asset.
    """
    store = await PostgresStore.connect(dsn)
    try:
        return (await store.load_state()).last_stage
    finally:
        await store.close()


async def test_the_engine_sees_work_or_repair_since_the_last_stage(ledger: Conn) -> None:
    """The scans that saw each server go back to EMPTY, before the new interval was written."""
    assert DSN
    ledger.execute("DELETE FROM capacity_intervals WHERE ended_at IS NULL")
    last = await _last_stage(DSN)
    assert last[WORKED] == LastStage("EMPTY", DEC6, True, worked_since=True)  # the model ran
    assert last[GAP] == LastStage("EMPTY", DEC6, False, worked_since=False)  # only UNKNOWN
    ledger.execute(
        "INSERT INTO capacity_intervals (asset_id, category, reason_code, gpu_model, gpus,"
        " started_at, policy_version) VALUES (%s, 'NOT_CHARGED', 'MAINTENANCE', 'H200', 8, %s,"
        " 'fixture-1')",
        (GAP, DEC6 + 3 * H),
    )
    assert (await _last_stage(DSN))[GAP].worked_since is True  # in repair since


@pytest.mark.usefixtures("restore_logging")
def test_dry_run_lists_the_fix_and_writes_nothing(
    ledger: Conn, capsys: pytest.CaptureFixture[str]
) -> None:
    before = _starts(ledger)
    assert repair.main(["--database-url", DSN or ""]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[1].split() == [
        "gpu-srv0001", "EMPTY", "2026-12-09", "10:44Z", "≥", "2026-12-06", "14:57Z",
        "2026-12-09", "10:44Z",
    ]  # fmt: skip
    assert out[2] == "1 intervals on 1 servers: 1 get a new start, 0 only lose or gain the ≥."
    assert out[3].startswith("Dry run: nothing written.")
    assert _starts(ledger) == before


@pytest.mark.usefixtures("restore_logging")
def test_apply_refuses_while_an_engine_runs_then_fixes_and_is_idempotent(
    ledger: Conn, capsys: pytest.CaptureFixture[str]
) -> None:
    assert DSN
    with psycopg.connect(DSN, autocommit=True) as engine:
        engine.execute("SELECT pg_advisory_lock(%s)", (LEADER_LOCK_KEY,))
        assert repair.main(["--apply", "--database-url", DSN]) == 1
    assert _starts(ledger)[WORKED] == (DEC6, True)
    assert repair.main(["--apply", "--database-url", DSN]) == 0
    assert _starts(ledger) == {GAP: (DEC6, False), WORKED: (BACK, False)}
    capsys.readouterr()
    assert repair.main(["--database-url", DSN]) == 0
    assert capsys.readouterr().out.startswith("Nothing to change")
