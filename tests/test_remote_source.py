"""Reading network2's forwarded results from network1's Thanos (ADR-0012); fixture-tested."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from conftest import T0
from test_export import results
from ttv.config import ImportConnection
from ttv.export import FAMILIES, PREFIX, encode, promql
from ttv.sources.http import SourceError, SourceErrorKind
from ttv.sources.remote import RemoteResults
from ttv.sources.thanos import QUERY_PATH

BASE_URL = "https://thanos-querier.apps.monitoring.network1.test"
TOKEN = "synthetic-import-token-never-log-me"


def import_conn(tmp_path: Path, **overrides: object) -> ImportConnection:
    """network2's results, read with a synthetic token."""
    token = tmp_path / "token"
    token.write_text(TOKEN + "\n")
    base = {"network": "network2", "thanos_url": BASE_URL, "token_file": token}
    return ImportConnection.model_validate(base | overrides)


def answers(missing: str | None = None) -> dict[str, dict]:
    """The Prometheus API answer per family: what `max by` returns for each."""
    out: dict[str, dict] = {}
    for fam in encode(results(), "0.5.0"):
        family = fam.name.removeprefix(PREFIX)
        result = [
            {"metric": dict(s.labels), "value": [T0.timestamp(), repr(s.value)]}
            for s in fam.samples
            if family != missing
        ]
        out[promql(family, 'network="network2"')] = {
            "status": "success",
            "data": {"resultType": "vector", "result": result},
        }
    return out


class Recorder:
    """A MockTransport handler answering by PromQL and keeping every request."""

    def __init__(self, replies: dict[str, dict]) -> None:
        self.replies = replies
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(200, json=self.replies[request.url.params["query"]])


async def test_one_query_per_family_and_the_results_decode(tmp_path: Path) -> None:
    recorder = Recorder(answers())
    source = RemoteResults(
        import_conn(tmp_path), timeout_seconds=5, transport=httpx.MockTransport(recorder)
    )
    got = await source.fetch(T0)
    await source.aclose()

    assert [r.url.params["query"] for r in recorder.requests] == [
        promql(f, 'network="network2"') for f in FAMILIES
    ]
    for r in recorder.requests:
        assert (r.method, r.url.path) == ("GET", QUERY_PATH)
        assert r.headers["Authorization"] == f"Bearer {TOKEN}"
        assert r.url.params["partial_response"] == "false"
    assert set(got.decisions) == {"cisco:n2a", "dell:n2b", "dell:n2c"}
    assert got.complete and got.observed_at == T0


async def test_a_custom_label_selects_the_network(tmp_path: Path) -> None:
    replies = {
        q.replace('network="network2"', 'prom_network="network2"'): a for q, a in answers().items()
    }
    recorder = Recorder(replies)
    conn = import_conn(tmp_path, network_label="prom_network")
    source = RemoteResults(conn, timeout_seconds=5, transport=httpx.MockTransport(recorder))
    assert (await source.fetch(T0)).complete
    await source.aclose()


async def test_no_export_series_is_an_invalid_read(tmp_path: Path) -> None:
    source = RemoteResults(
        import_conn(tmp_path),
        timeout_seconds=5,
        transport=httpx.MockTransport(Recorder(answers(missing="info"))),
    )
    with pytest.raises(SourceError) as caught:
        await source.fetch(T0)
    await source.aclose()
    assert caught.value.kind is SourceErrorKind.INVALID
    assert caught.value.source == "import:network2"
    assert "TTV_EXPORT" in str(caught.value)
    assert TOKEN not in str(caught.value)


async def test_an_empty_token_file_is_permission_denied(tmp_path: Path) -> None:
    conn = import_conn(tmp_path)
    conn.token_file.write_text("\n")
    source = RemoteResults(conn, timeout_seconds=5, transport=httpx.MockTransport(Recorder({})))
    with pytest.raises(SourceError) as caught:
        await source.fetch(T0)
    await source.aclose()
    assert caught.value.kind is SourceErrorKind.PERMISSION_DENIED


@pytest.mark.parametrize(
    "bad",
    [
        {"network": "net work"},
        {"thanos_url": "http://plain.test"},
        {"network_label": "bad-label"},
        {"thanos_ca_bundle": "/ca.crt", "thanos_insecure_skip_tls_verify": True},
        {"max_age": "soon"},
    ],
    ids=["network-name", "not-https", "label-name", "ca-and-insecure", "max-age"],
)
def test_bad_import_settings_are_refused(tmp_path: Path, bad: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        import_conn(tmp_path, **bad)


def test_max_age_reads_durations(tmp_path: Path) -> None:
    assert import_conn(tmp_path, max_age="30m").max_age.total_seconds() == 1800
