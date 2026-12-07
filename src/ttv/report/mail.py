"""
Send the report through the HTTP mail API (ADR-0014).

One POST of JSON with an `apikey` header to the configured https URL, TLS checked against the
internal CA chain (never disabled). Both `html` and `text` are always sent: without `html` the API
puts the literal word "undefined" in the mail. 2xx with no rejected recipient is success; anything
else fails the run. The one retry is for a request that never reached the API (no connection), so
a run never sends two mails.
"""

from __future__ import annotations

import ssl
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import httpx

from ttv.report.config import MailSettings
from ttv.report.render import Rendered


class MailError(RuntimeError):
    """The mail was not accepted, or the API could not be reached; the message holds no secret."""


@dataclass(frozen=True)
class Sent:
    """
    What the mail API accepted.

    Attributes:
        status (int): HTTP status.
        accepted (int): Recipients accepted.
        rejected (int): Recipients rejected (0 on success).
        attempts (int): Requests sent: 1, or 2 when the first could not connect.
    """

    status: int
    accepted: int
    rejected: int
    attempts: int


def _api_key(settings: MailSettings) -> str:
    """
    Read the API key from its mounted Secret file.

    Args:
        settings (MailSettings): Where the key is.

    Returns:
        str: The key, stripped.

    Raises:
        MailError: The file is missing, unreadable or empty.
    """
    try:
        key = settings.api_key_file.read_text().strip()
    except OSError as exc:
        raise MailError(f"cannot read the mail API key file: {exc.strerror}") from exc
    if not key:
        raise MailError("the mail API key file is empty")
    return key


def _tls(settings: MailSettings) -> ssl.SSLContext:
    """
    A TLS context trusting the internal CA chain only.

    Args:
        settings (MailSettings): Where the chain is.

    Returns:
        ssl.SSLContext: Verification on, hostname checked.

    Raises:
        MailError: The CA file is missing or not PEM.
    """
    try:
        return ssl.create_default_context(cafile=str(settings.ca_file))
    except (OSError, ssl.SSLError) as exc:
        raise MailError(f"cannot load the mail API CA chain {settings.ca_file}: {exc}") from exc


def _count(body: Any, field: str) -> Sequence[Any]:
    """
    A recipient list from the API's answer.

    Args:
        body (Any): Decoded JSON.
        field (str): `accepted` or `rejected`.

    Returns:
        Sequence[Any]: The list; empty when absent.
    """
    value = body.get(field) if isinstance(body, dict) else None
    return value if isinstance(value, list) else []


def send(
    settings: MailSettings,
    report: Rendered,
    *,
    transport: httpx.BaseTransport | None = None,
) -> Sent:
    """
    Send one report to every recipient in one request.

    Args:
        settings (MailSettings): Endpoint, sender, recipients, key and CA files.
        report (Rendered): Subject, HTML and text.
        transport (httpx.BaseTransport | None): Test transport; None for the network.

    Returns:
        Sent: What the API accepted.

    Raises:
        MailError: Not 2xx, a rejected recipient, an unreadable answer, or no connection twice.
    """
    headers = {"apikey": _api_key(settings), "Content-Type": "application/json"}
    payload = {
        "from": settings.sender,
        "to": ",".join(settings.recipients),
        "subject": report.subject,
        "html": report.html,
        "text": report.text,
    }
    verify = _tls(settings)
    with httpx.Client(
        verify=verify,
        timeout=settings.timeout_seconds,
        follow_redirects=False,
        transport=transport,
        headers={"User-Agent": "gpu-ttv-report"},
    ) as client:
        attempts = 0
        while True:
            attempts += 1
            try:
                response = client.post(settings.url, json=payload, headers=headers)
                break
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                if attempts >= 2:
                    raise MailError(
                        f"cannot connect to the mail API: {type(exc).__name__}"
                    ) from exc
            except httpx.HTTPError as exc:
                raise MailError(f"the mail request failed: {type(exc).__name__}") from exc
    if not response.is_success:
        raise MailError(f"the mail API answered HTTP {response.status_code}")
    try:
        body = response.json()
    except ValueError as exc:
        raise MailError(f"the mail API answered HTTP {response.status_code} without JSON") from exc
    rejected = _count(body, "rejected")
    if rejected:
        raise MailError(
            f"the mail API rejected {len(rejected)} of {len(settings.recipients)} recipients"
        )
    return Sent(response.status_code, len(_count(body, "accepted")), 0, attempts)
