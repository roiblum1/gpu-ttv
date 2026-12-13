"""The report's settings: scope patterns, mail endpoint and recipients (ADR-0014)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ttv.models import Reason


def _regex(value: str) -> str:
    """
    Refuse a pattern Python cannot compile (Postgres `~*` reads the same simple syntax).

    Args:
        value (str): The pattern.

    Returns:
        str: The pattern, unchanged.

    Raises:
        ValueError: It does not compile.
    """
    try:
        re.compile(value)
    except re.error as exc:
        raise ValueError(f"not a valid regex: {exc}") from exc
    return value


class ReportScope(BaseModel):
    """
    Which clusters and workloads the report covers; patterns match case-insensitively (`~*`).

    Attributes:
        cluster_pattern (str): Clusters in the report; every number is limited to them.
        test_cluster_pattern (str): Of those, the test clusters.
        test_workload_names (list[str]): Words that mark a workload as for test when its
            namespace or name contains one (any case, anywhere).
        underutilized_reasons (list[Reason]): Reason codes counted as under-used.
        label (str | None): The clusters' name in the mail; None: the pattern, `|` as ` / `.
    """

    model_config = ConfigDict(extra="forbid")

    cluster_pattern: str = Field(min_length=1)
    test_cluster_pattern: str = Field(min_length=1)
    test_workload_names: list[str] = Field(min_length=1)
    underutilized_reasons: list[Reason] = Field(
        default_factory=lambda: [Reason.LOW_USE, Reason.NO_REAL_DEMAND], min_length=1
    )
    label: str | None = None

    _patterns = field_validator("cluster_pattern", "test_cluster_pattern")(_regex)

    @field_validator("test_workload_names")
    @classmethod
    def _names(cls, value: list[str]) -> list[str]:
        """
        Accept only plain words, as Kubernetes names use them, so none acts as a pattern.

        Args:
            value (list[str]): The words.

        Returns:
            list[str]: The words, stripped.

        Raises:
            ValueError: A word is empty or holds anything but letters, digits, `.`, `_` or `-`.
        """
        out = [v.strip() for v in value]
        bad = [v for v in out if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", v)]
        if bad:
            raise ValueError(f"not plain words (letters, digits, . _ -): {bad}")
        return out

    @property
    def test_workload_pattern(self) -> str:
        """
        The test words as one case-insensitive pattern for Postgres `~*`.

        Returns:
            str: E.g. `lab|test|lipper`; `.` and `-` escaped.
        """
        return "|".join(re.escape(n) for n in self.test_workload_names)

    @property
    def clusters(self) -> str:
        """
        The clusters' name in the mail, e.g. `llm / bpod`.

        Returns:
            str: `label`, else the cluster pattern with `|` as ` / `.
        """
        return self.label or self.cluster_pattern.replace("|", " / ")

    @staticmethod
    def words(pattern: str) -> str:
        """
        A pattern as words for a sentence, e.g. `prep|test` → `prep/test`.

        Args:
            pattern (str): The pattern.

        Returns:
            str: Its alternatives joined by `/`.
        """
        return pattern.replace("|", "/")


class MailSettings(BaseModel):
    """
    The HTTP mail API (ADR-0014): POST JSON with an `apikey` header, TLS checked against `ca_file`.

    Attributes:
        url (str): The send endpoint; https only.
        sender (str): `from`: the address the API key is registered with.
        recipients (list[str]): Addresses, sent comma-separated in `to`.
        api_key_file (Path): File holding the API key (a mounted Secret).
        ca_file (Path): PEM chain of the internal CA that signs the endpoint.
        timeout_seconds (float): Per request.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    url: str = Field(pattern=r"^https://[^\s/]+")
    sender: str = Field(alias="from", min_length=3, pattern=r"^[^@\s,]+@[^@\s,]+$")
    recipients: list[str] = Field(min_length=1)
    api_key_file: Path
    ca_file: Path
    timeout_seconds: float = Field(default=30.0, gt=0, le=300)

    @field_validator("recipients")
    @classmethod
    def _addresses(cls, value: list[str]) -> list[str]:
        """
        Refuse anything that is not a single address (a comma would split it in `to`).

        Args:
            value (list[str]): The recipients.

        Returns:
            list[str]: The recipients, stripped.

        Raises:
            ValueError: An entry is not one address.
        """
        out = [v.strip() for v in value]
        bad = [v for v in out if not re.fullmatch(r"[^@\s,]+@[^@\s,]+", v)]
        if bad:
            raise ValueError(f"{len(bad)} recipient(s) are not one e-mail address each")
        return out


class ReportConfig(BaseModel):
    """
    Everything `ttv-report` needs besides the database DSN (`TTV_DATABASE_URL`).

    Attributes:
        timezone (str): Dates and times in the mail.
        layout (Literal["brief", "wall"]): `brief`, one page for senior managers, or `wall`, the
            server wall per network.
        theme (Literal["dark", "light"]): The wall layout's colors; the brief has one light
            design that each client's dark mode repaints.
        networks (list[str]): Network order: the first is drawn blue, the second orange.
        grafana_url (str | None): Grafana's base URL, for the footer link.
        scope (ReportScope): What the report covers.
        mail (MailSettings | None): Where it goes; needed unless `--dry-run`.
    """

    model_config = ConfigDict(extra="forbid")

    timezone: str = "Asia/Jerusalem"
    layout: Literal["brief", "wall"] = "brief"
    theme: Literal["dark", "light"] = "dark"
    networks: list[str] = Field(default_factory=list)
    grafana_url: str | None = Field(default=None, pattern=r"^https?://")
    scope: ReportScope
    mail: MailSettings | None = None

    @field_validator("timezone")
    @classmethod
    def _zone(cls, value: str) -> str:
        """
        Refuse a time zone the image's time-zone data does not know.

        Args:
            value (str): The zone.

        Returns:
            str: The zone, unchanged.

        Raises:
            ValueError: Unknown zone.
        """
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown time zone {value!r}") from exc
        return value


def load_report_config(path: Path) -> ReportConfig:
    """
    Read and validate the report's YAML file (the chart's `-report` ConfigMap).

    Args:
        path (Path): The file.

    Returns:
        ReportConfig: The settings.

    Raises:
        OSError: The file cannot be read.
        pydantic.ValidationError: The settings are invalid.
    """
    return ReportConfig.model_validate(yaml.safe_load(path.read_text()) or {})
