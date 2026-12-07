"""The report's mail API client (ADR-0014): one POST, both bodies, TLS pinned, honest failures."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from ttv.report.config import MailSettings
from ttv.report.mail import MailError, send
from ttv.report.render import Rendered

KEY = "synthetic-mail-key-never-log-me"
URL = "https://mail-api.example.internal/mail/send"
CA = Path(__file__).parent / "fixtures" / "report" / "synthetic-ca.pem"
REPORT = Rendered(subject="Daily report", html="<div><b>68</b> GPUs</div>", text="68 GPUs\n")
Reply = Callable[[httpx.Request], httpx.Response]


def settings(tmp_path: Path, **changes: Any) -> MailSettings:
    key = tmp_path / "api-key"
    key.write_text(KEY + "\n")
    raw = {
        "url": URL,
        "from": "gpu-ttv@example.internal",
        "recipients": ["a@example.internal", "b@example.internal"],
        "api_key_file": key,
        "ca_file": CA,
    }
    return MailSettings.model_validate(raw | changes)


class FakeApi:
    """Answers each POST in turn; records what was sent."""

    def __init__(self, *replies: Reply) -> None:
        self.replies = list(replies)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.replies.pop(0)(request)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)


def accepted(*rejected: str) -> Reply:
    body = {"accepted": ["a@example.internal", "b@example.internal"], "rejected": list(rejected)}
    return lambda _request: httpx.Response(201, json=body)


def no_connection(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("connection refused", request=request)


def test_one_post_with_the_key_both_bodies_and_comma_separated_recipients(tmp_path: Path) -> None:
    api = FakeApi(accepted())
    sent = send(settings(tmp_path), REPORT, transport=api.transport())
    assert (sent.status, sent.accepted, sent.rejected, sent.attempts) == (201, 2, 0, 1)
    [request] = api.requests
    assert (request.method, str(request.url)) == ("POST", URL)
    assert request.headers["apikey"] == KEY
    assert request.headers["content-type"] == "application/json"
    assert json.loads(request.content) == {
        "from": "gpu-ttv@example.internal",
        "to": "a@example.internal,b@example.internal",
        "subject": "Daily report",
        "html": "<div><b>68</b> GPUs</div>",
        "text": "68 GPUs\n",
    }


@pytest.mark.parametrize(
    ("reply", "message"),
    [
        (accepted("b@example.internal"), "rejected 1 of 2 recipients"),
        (lambda _r: httpx.Response(403, json={"error": "sender not registered"}), "HTTP 403"),
        (lambda _r: httpx.Response(500, text="boom"), "HTTP 500"),
        (lambda _r: httpx.Response(201, text="not json"), "without JSON"),
    ],
    ids=["rejected", "forbidden", "server-error", "not-json"],
)
def test_anything_but_2xx_with_nothing_rejected_fails_and_is_not_retried(
    tmp_path: Path, reply: Reply, message: str
) -> None:
    api = FakeApi(reply)
    with pytest.raises(MailError, match=message) as error:
        send(settings(tmp_path), REPORT, transport=api.transport())
    assert len(api.requests) == 1
    assert KEY not in str(error.value)


def test_a_request_that_never_connected_is_retried_once(tmp_path: Path) -> None:
    api = FakeApi(no_connection, accepted())
    assert send(settings(tmp_path), REPORT, transport=api.transport()).attempts == 2
    twice = FakeApi(no_connection, no_connection, accepted())
    with pytest.raises(MailError, match="cannot connect"):
        send(settings(tmp_path), REPORT, transport=twice.transport())
    assert len(twice.requests) == 2


def test_a_timeout_after_sending_is_not_retried(tmp_path: Path) -> None:
    """The API may have sent the mail already: a retry could send it twice."""

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("no answer", request=request)

    api = FakeApi(slow, accepted())
    with pytest.raises(MailError, match="ReadTimeout"):
        send(settings(tmp_path), REPORT, transport=api.transport())
    assert len(api.requests) == 1


def test_key_and_ca_files_must_be_usable(tmp_path: Path) -> None:
    empty = settings(tmp_path)
    empty.api_key_file.write_text("\n")
    with pytest.raises(MailError, match="key file is empty"):
        send(empty, REPORT, transport=FakeApi().transport())
    with pytest.raises(MailError, match="cannot read the mail API key file"):
        send(
            settings(tmp_path, api_key_file=tmp_path / "nope"),
            REPORT,
            transport=FakeApi().transport(),
        )
    not_pem = tmp_path / "ca.pem"
    not_pem.write_text("not a certificate")
    with pytest.raises(MailError, match="CA chain"):
        send(settings(tmp_path, ca_file=not_pem), REPORT, transport=FakeApi().transport())
    with pytest.raises(MailError, match="CA chain"):
        send(
            settings(tmp_path, ca_file=tmp_path / "missing.pem"),
            REPORT,
            transport=FakeApi().transport(),
        )


@pytest.mark.parametrize(
    "change",
    [
        {"url": "http://mail-api.example.internal/mail/send"},
        {"recipients": []},
        {"recipients": ["a@example.internal,b@example.internal"]},
        {"from": "not-an-address"},
    ],
    ids=["plain-http", "no-recipients", "comma-inside", "bad-sender"],
)
def test_bad_mail_settings_are_refused(tmp_path: Path, change: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        settings(tmp_path, **change)
