"""Read another network's forwarded `ttv_export_*` results from a Thanos querier (ADR-0012)."""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime

import httpx
import structlog

from ttv.config import ImportConnection
from ttv.export import FAMILIES, Handoff, HandoffError, Series, decode, promql
from ttv.sources.http import SourceError, SourceErrorKind, get_json, tls_verify
from ttv.sources.thanos import QUERY_PATH, check_request, parse_vector

log = structlog.get_logger(__name__)


class RemoteResults:
    """GET-only client that reads one network's exported results; never a partial read."""

    def __init__(
        self,
        conn: ImportConnection,
        *,
        timeout_seconds: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """
        Create the client; TLS is verified unless `thanos_insecure_skip_tls_verify` is set.

        Args:
            conn (ImportConnection): Where the forwarded results are and which network they are.
            timeout_seconds (float): Deadline for one whole read.
            transport (httpx.AsyncBaseTransport | None): Test transport; None for the network.

        Raises:
            ValueError: The timeout is not positive or the URL is not absolute.
        """
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self._conn = conn
        self.source = f"import:{conn.network}"
        self._base_url = httpx.URL(conn.thanos_url.rstrip("/"))
        if self._base_url.scheme != "https" or not self._base_url.host:
            raise ValueError(f"{self.source}: thanos_url must be an absolute https URL")
        self._selector = f'{conn.network_label}="{conn.network}"'
        self._timeout = timeout_seconds
        if conn.thanos_insecure_skip_tls_verify:
            log.warning(
                "import.tls_verification_disabled",
                source=self.source,
                url=str(self._base_url),
                effect="route certificate not checked; the reader token can be intercepted",
            )
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            headers={"Accept": "application/json", "User-Agent": "gpu-ttv"},
            timeout=httpx.Timeout(timeout_seconds),
            verify=tls_verify(conn.thanos_ca_bundle, insecure=conn.thanos_insecure_skip_tls_verify),
            transport=transport,
            follow_redirects=False,
            event_hooks={"request": [self._guard]},
        )

    async def _guard(self, request: httpx.Request) -> None:
        """
        Refuse anything but a same-origin GET instant query (httpx request hook).

        Args:
            request (httpx.Request): The outgoing request.

        Raises:
            UnsafeRequestError: The request is not on the allow-list.
        """
        check_request(request.method, request.url, self._base_url)

    async def aclose(self) -> None:
        """Close the HTTP connection pool."""
        await self._client.aclose()

    async def fetch(self, now: datetime) -> Handoff:
        """
        Run one query per exported series family at `now` and decode the results.

        Args:
            now (datetime): Evaluation time, timezone-aware.

        Returns:
            Handoff: The other network's latest results.

        Raises:
            SourceError: The token is unreadable, a query failed, the deadline passed, or the
                series cannot be read as results.
        """
        try:
            token = self._conn.token()
        except (OSError, ValueError) as exc:
            raise SourceError(
                self.source, SourceErrorKind.PERMISSION_DENIED, f"cannot read token: {exc}"
            ) from exc
        headers = {"Authorization": f"Bearer {token}"}
        at = f"{now.astimezone(UTC).timestamp():.3f}"
        started = time.monotonic()
        series: dict[str, list[Series]] = {}
        try:
            async with asyncio.timeout(self._timeout):
                for family in FAMILIES:
                    query = promql(family, self._selector)
                    body = await get_json(
                        self._client,
                        QUERY_PATH,
                        source=self.source,
                        params={"query": query, "time": at, "partial_response": "false"},
                        headers=headers,
                    )
                    series[family] = list(parse_vector(body, source=self.source, query=query)[0])
        except TimeoutError as exc:
            raise SourceError(
                self.source,
                SourceErrorKind.TEMPORARILY_UNAVAILABLE,
                f"read exceeded its {self._timeout:g}s deadline",
            ) from exc
        try:
            handoff = decode(series, network=self._conn.network)
        except HandoffError as exc:
            raise SourceError(self.source, SourceErrorKind.INVALID, str(exc)) from exc
        log.info(
            "import.read",
            network=self._conn.network,
            observed_at=handoff.observed_at.isoformat(),
            assets=len(handoff.decisions),
            carried=len(handoff.carried),
            inconsistent=len(handoff.inconsistent),
            complete=handoff.complete,
            workloads=len(handoff.workloads),
            power_rows=len(handoff.power),
            sender_dry_run=handoff.dry_run,
            duration_s=round(time.monotonic() - started, 3),
        )
        return handoff
