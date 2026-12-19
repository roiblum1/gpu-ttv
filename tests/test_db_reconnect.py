"""Losing Postgres: the loop reconnects and takes the leader lock back, and the probes say so.

The unit tests use stand-ins; the `integration` tests need `TTV_TEST_DSN` (a throwaway database).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import cast

import httpx
import psycopg
import pytest
from psycopg.conninfo import make_conninfo
from pydantic import ValidationError

import ttv.main
from conftest import DSN
from ttv.api import LoopHealth, create_app
from ttv.config import Settings
from ttv.engine import Engine, ScanReport
from ttv.metrics import EngineMetrics
from ttv.store import LEADER_LOCK_KEY, PostgresStore

pg = pytest.mark.skipif(not DSN, reason="TTV_TEST_DSN not set")


class Stop(BaseException):
    """Ends `_loop` from inside a patched sleep; `_loop` catches only Exception."""


class FakeStore:
    """A store whose connection and lock answers the test scripts."""

    def __init__(self, alive: list[bool], reconnects: list[bool], leads: list[bool]) -> None:
        """
        Script the answers, consumed in order.

        Args:
            alive (list[bool]): Answers of `alive`.
            reconnects (list[bool]): Whether each `reconnect` works (False raises).
            leads (list[bool]): Answers of `reclaim_leadership`.
        """
        self.answers = {"alive": alive, "reconnect": reconnects, "lead": leads}
        self.calls: list[str] = []

    async def alive(self) -> bool:
        """
        Answer the next scripted liveness.

        Returns:
            bool: The scripted answer.
        """
        self.calls.append("alive")
        return self.answers["alive"].pop(0)

    async def reconnect(self) -> None:
        """
        Work or fail as scripted.

        Raises:
            psycopg.OperationalError: When the script says this attempt fails.
        """
        self.calls.append("reconnect")
        if not self.answers["reconnect"].pop(0):
            raise psycopg.OperationalError("connection refused")

    async def reclaim_leadership(self) -> bool:
        """
        Answer the next scripted lock attempt.

        Returns:
            bool: The scripted answer.
        """
        self.calls.append("lead")
        return self.answers["lead"].pop(0)


class FakeEngine:
    """An engine whose scans fail as scripted."""

    def __init__(self, store: FakeStore, crashes: list[bool]) -> None:
        """
        Script the scans.

        Args:
            store (FakeStore): Where scans are recorded.
            crashes (list[bool]): Whether each scan raises.
        """
        self.store = store
        self.crashes = crashes

    async def run_once(self) -> None:
        """
        Record a scan, raising when the script says so.

        Raises:
            psycopg.OperationalError: When the script says this scan crashes.
        """
        self.store.calls.append("scan")
        if self.crashes.pop(0):
            raise psycopg.OperationalError("server closed the connection unexpectedly")


def sleeps(monkeypatch: pytest.MonkeyPatch, stop_after: float | None = None) -> list[float]:
    """
    Replace `asyncio.sleep` in `ttv.main` by a recorder.

    Args:
        monkeypatch (pytest.MonkeyPatch): The fixture.
        stop_after (float | None): Raise `Stop` on the first sleep this long or longer.

    Returns:
        list[float]: Every requested delay, in order.
    """
    seen: list[float] = []

    async def fake(delay: float) -> None:
        seen.append(delay)
        if stop_after is not None and delay >= stop_after:
            raise Stop

    monkeypatch.setattr(ttv.main.asyncio, "sleep", fake)
    return seen


async def get(path: str, health: LoopHealth, report: ScanReport | None = None) -> httpx.Response:
    """
    GET a probe from an API around a stand-in engine.

    Args:
        path (str): `/healthz` or `/readyz`.
        health (LoopHealth): The loop's state.
        report (ScanReport | None): The engine's last scan.

    Returns:
        httpx.Response: The answer.
    """
    engine = SimpleNamespace(last_report=report, dry_run=True, store=None, metrics=EngineMetrics())
    app = create_app(cast(Engine, engine), timedelta(minutes=5), health)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://engine") as client:
        return await client.get(path)


def fresh_report() -> ScanReport:
    """
    A good scan that has just finished.

    Returns:
        ScanReport: The report.
    """
    now = datetime.now(UTC)
    return ScanReport(scan_id=1, status="ok", started_at=now, finished_at=now, decisions={})


@pytest.mark.unit
async def test_liveness_fails_only_when_the_loop_stalls() -> None:
    health = LoopHealth(stall_after=timedelta(minutes=30))
    assert (await get("/healthz", health)).status_code == 200

    health.last_progress = datetime.now(UTC) - timedelta(minutes=31)
    response = await get("/healthz", health)
    assert response.status_code == 503
    assert response.json()["status"] == "stalled"


@pytest.mark.unit
async def test_readiness_fails_while_the_database_is_lost_and_recovers_after() -> None:
    health = LoopHealth(stall_after=timedelta(minutes=30))
    health.wait("database unavailable")
    response = await get("/readyz", health, fresh_report())
    assert response.status_code == 503
    assert response.json()["reason"] == "database unavailable"

    health.resume()
    assert (await get("/readyz", health, fresh_report())).status_code == 200


@pytest.mark.unit
async def test_recover_retries_with_backoff_then_waits_for_the_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = sleeps(monkeypatch)
    store = FakeStore(alive=[], reconnects=[False, False, True, True], leads=[False, True])
    health = LoopHealth(stall_after=timedelta(minutes=30))
    before = health.last_progress

    await ttv.main._recover(cast(PostgresStore, store), health, max_delay=3.0)

    assert store.calls == ["reconnect", "reconnect", "reconnect", "lead", "reconnect", "lead"]
    assert seen == [1.0, 2.0, 3.0]
    assert health.waiting_for is None
    assert health.waiting_since is None
    assert health.last_progress > before


@pytest.mark.unit
async def test_loop_reconnects_before_a_scan_and_right_after_a_scan_that_lost_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleeps(monkeypatch, stop_after=100)
    store = FakeStore(alive=[False, False], reconnects=[True, True], leads=[True, True])
    engine = FakeEngine(store, crashes=[True])

    with pytest.raises(Stop):
        await ttv.main._loop(
            cast(Engine, engine), 300, cast(PostgresStore, store), LoopHealth(timedelta(hours=1))
        )

    assert store.calls == ["alive", "reconnect", "lead", "scan", "alive", "reconnect", "lead"]


@pytest.mark.unit
def test_the_liveness_window_must_span_two_scans(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TTV_SCAN_INTERVAL_SECONDS", "300")
    monkeypatch.setenv("TTV_LIVENESS_STALL_AFTER", "45m")
    settings = Settings(_env_file=None)
    assert settings.liveness_stall_after == timedelta(minutes=45)

    monkeypatch.setenv("TTV_LIVENESS_STALL_AFTER", "9m")
    with pytest.raises(ValidationError, match="two scan intervals"):
        Settings(_env_file=None)


async def lock_holders() -> list[int]:
    """
    The backends that hold the leader lock.

    Returns:
        list[int]: Their pids.
    """
    assert DSN
    async with await psycopg.AsyncConnection.connect(DSN, autocommit=True) as conn:
        rows = await (
            await conn.execute(
                "SELECT pid FROM pg_locks WHERE locktype = 'advisory' AND granted"
                " AND objsubid = 1 AND ((classid::int8 << 32) | objid::int8) = %s",
                (LEADER_LOCK_KEY,),
            )
        ).fetchall()
    return [r[0] for r in rows]


@pg
@pytest.mark.integration
async def test_connect_sets_keepalives_unless_the_url_sets_them(store: PostgresStore) -> None:
    params = store.conn.info.get_parameters()
    assert params["keepalives_idle"] == "30"
    assert params["tcp_user_timeout"] == "60000"

    assert DSN
    own = await PostgresStore.connect(make_conninfo(DSN, keepalives_idle="5"))
    try:
        assert own.conn.info.get_parameters()["keepalives_idle"] == "5"
    finally:
        await own.close()


@pg
@pytest.mark.integration
async def test_a_terminated_session_is_reconnected_and_leads_again(
    store: PostgresStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleeps(monkeypatch)
    assert await store.try_acquire_leadership()
    old_pid = store.conn.info.backend_pid
    assert DSN
    async with await psycopg.AsyncConnection.connect(DSN, autocommit=True) as admin:
        await admin.execute("SELECT pg_terminate_backend(%s)", (old_pid,))

    assert not await store.alive()
    health = LoopHealth(stall_after=timedelta(minutes=30))
    await ttv.main._recover(store, health)

    assert await store.alive()
    assert store.conn.info.backend_pid != old_pid
    assert await lock_holders() == [store.conn.info.backend_pid]
    assert health.waiting_for is None


@pg
@pytest.mark.integration
async def test_reclaim_ends_this_engines_own_lost_session(store: PostgresStore) -> None:
    assert await store.try_acquire_leadership()
    lost = store.conn  # the server still has this session and its lock
    assert DSN
    store.conn = await PostgresStore._open(DSN)
    try:
        assert await store.reclaim_leadership()

        assert await lock_holders() == [store.conn.info.backend_pid]
        with pytest.raises(psycopg.OperationalError):
            await lost.execute("SELECT 1")
    finally:
        await lost.close()


@pg
@pytest.mark.integration
async def test_reclaim_never_ends_another_engines_session(store: PostgresStore) -> None:
    assert await store.try_acquire_leadership()
    await store.reconnect()  # its own session is gone; now another engine takes the lock
    assert DSN
    async with await psycopg.AsyncConnection.connect(DSN, autocommit=True) as other:
        await other.execute("SELECT pg_advisory_lock(%s)", (LEADER_LOCK_KEY,))

        assert not await store.reclaim_leadership()

        assert await lock_holders() == [other.info.backend_pid]
        await other.execute("SELECT 1")


@pg
@pytest.mark.integration
async def test_alive_is_false_once_the_connection_is_closed(store: PostgresStore) -> None:
    assert await store.alive()
    await store.conn.close()
    assert not await store.alive()
