"""Rendered Helm charts: read-only RBAC, digests, dry run, no secret data, valid config (ADR-0007).

Renders `deploy/helm/gpu-ttv` and `deploy/gpu-cluster-rbac` with `helm template`; skipped when helm
is not on PATH (GitLab CI copies it in, GitHub runners have it).
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from grafana_sql import NETWORK_TOKENS, with_networks
from ttv.config import ClustersFile, Policy, Settings
from ttv.models import Stage
from ttv.report.config import ReportConfig

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "deploy/helm/gpu-ttv"
RBAC_CHART = ROOT / "deploy/gpu-cluster-rbac"
PODMONITORS = ROOT / "deploy/vllm-podmonitors"
FULL_VALUES = CHART / "ci/full-values.yaml"
GRAFANA = ROOT / "grafana"
HELM = shutil.which("helm")
READ_VERBS = {"get", "list", "watch"}
DIGEST_REF = re.compile(r"^[a-z0-9.-]+(?::[0-9]+)?/[a-z0-9._/-]+@sha256:[0-9a-f]{64}$")
# Set by the chart itself (or fixed by the image), so never accepted under `settings`.
CHART_MANAGED = {
    "TTV_DRY_RUN", "TTV_SERVERSCAN_URL", "TTV_SERVERSCAN_TOKEN_FILE", "TTV_CA_BUNDLE",
    "TTV_DATABASE_URL", "TTV_POLICY_FILE", "TTV_CLUSTERS_FILE", "TTV_PRICING_DIR",
    "TTV_API_HOST", "TTV_API_PORT",
}  # fmt: skip

pytestmark = [
    pytest.mark.unit,
    pytest.mark.skipif(HELM is None, reason="helm is not on PATH"),
]


def helm_template(chart: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run `helm template` without raising, so refusals can be asserted."""
    assert HELM
    cmd = [HELM, "template", "ttv", str(chart), "--namespace", "gpu-ttv", *args]
    return subprocess.run(cmd, capture_output=True, text=True, check=False)  # noqa: S603 (repo charts)


def render(chart: Path, *args: str) -> list[dict[str, Any]]:
    """Rendered manifests of a chart."""
    result = helm_template(chart, *args)
    assert result.returncode == 0, result.stderr
    return [d for d in yaml.safe_load_all(result.stdout) if d]


@pytest.fixture(scope="module")
def default_docs() -> list[dict[str, Any]]:
    return render(CHART)


@pytest.fixture(scope="module")
def full_docs() -> list[dict[str, Any]]:
    return render(CHART, "-f", str(FULL_VALUES))


@pytest.fixture(scope="module")
def rbac_docs(tmp_path_factory: pytest.TempPathFactory) -> list[dict[str, Any]]:
    values = tmp_path_factory.mktemp("rbac") / "discovered.yaml"
    values.write_text(
        yaml.safe_dump(
            {
                "discoveredKinds": [
                    {"apiGroup": "run.ai", "resources": ["trainingworkloads", "runaijobs"]},
                    {"apiGroup": "serving.kserve.io", "resources": ["llminferenceservices"]},
                ]
            }
        )
    )
    return render(RBAC_CHART, "-f", str(values))


def by_kind(docs: list[dict[str, Any]], kind: str) -> dict[str, dict[str, Any]]:
    """Documents of one kind, by name."""
    return {d["metadata"]["name"]: d for d in docs if d["kind"] == kind}


def containers(docs: list[dict[str, Any]]) -> Iterator[tuple[str, dict[str, Any]]]:
    """Every container and init container of every workload, with its workload name."""
    for d in docs:
        spec = d.get("spec", {}).get("template", {}).get("spec")
        if spec:
            for c in spec.get("initContainers", []) + spec["containers"]:
                yield d["metadata"]["name"], c


def env(container: dict[str, Any]) -> dict[str, Any]:
    """A container's env: plain values as strings, secret references as their dicts."""
    return {e["name"]: e.get("value", e.get("valueFrom")) for e in container.get("env", [])}


def engine(docs: list[dict[str, Any]]) -> dict[str, Any]:
    """The engine container."""
    return next(c for name, c in containers(docs) if name.endswith("-engine"))


def config_map_file(docs: list[dict[str, Any]], suffix: str, key: str) -> str:
    """One file of the ConfigMap whose name ends with `suffix`."""
    cm = next(
        d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"].endswith(suffix)
    )
    return cm["data"][key]


def test_charts_render_and_lint() -> None:
    assert HELM
    for args in ([str(CHART)], [str(CHART), "-f", str(FULL_VALUES)], [str(RBAC_CHART)]):
        cmd = [HELM, "lint", *args]
        result = subprocess.run(cmd, capture_output=True, text=True, check=False)  # noqa: S603
        assert result.returncode == 0, result.stdout + result.stderr


def test_dry_run_is_on_by_default(
    default_docs: list[dict[str, Any]], full_docs: list[dict[str, Any]]
) -> None:
    assert yaml.safe_load((CHART / "values.yaml").read_text())["dryRun"] is True
    assert env(engine(default_docs))["TTV_DRY_RUN"] == "true"
    assert env(engine(full_docs))["TTV_DRY_RUN"] == "true"
    assert env(engine(render(CHART, "--set", "dryRun=false")))["TTV_DRY_RUN"] == "false"


def test_dry_run_cannot_be_overridden_through_settings_or_a_string() -> None:
    assert helm_template(CHART, "--set", "settings.TTV_DRY_RUN=false").returncode != 0
    assert helm_template(CHART, "--set-string", "dryRun=false").returncode != 0


def test_every_image_is_pinned_by_digest(
    default_docs: list[dict[str, Any]], full_docs: list[dict[str, Any]]
) -> None:
    images = [c["image"] for docs in (default_docs, full_docs) for _, c in containers(docs)]
    assert len(images) == 2  # the engine, in each render
    assert all(DIGEST_REF.match(i) for i in images), images
    assert helm_template(CHART, "--set", "image.digest=latest").returncode != 0


@pytest.mark.parametrize("docs_name", ["default_docs", "full_docs", "rbac_docs"])
def test_no_rbac_rule_has_a_write_verb(docs_name: str, request: pytest.FixtureRequest) -> None:
    docs: list[dict[str, Any]] = request.getfixturevalue(docs_name)
    rules = [r for d in docs if d["kind"] in ("Role", "ClusterRole") for r in d["rules"]]
    for rule in rules:
        assert set(rule["verbs"]) <= READ_VERBS, rule
        assert "*" not in rule.get("resources", []) + rule.get("apiGroups", []), rule
        subresources = [r for r in rule.get("resources", []) if "/" in r]
        if subresources:  # only the pod proxy, GET only (ADR-0009)
            assert (rule["apiGroups"], subresources, rule["verbs"]) == (
                [""], ["pods/proxy"], ["get"]
            ), rule  # fmt: skip
    if docs_name != "rbac_docs":
        assert not rules  # the app chart binds no RBAC at all


def test_cluster_reader_has_read_access_monitoring_view_and_a_token(
    rbac_docs: list[dict[str, Any]],
) -> None:
    role = by_kind(rbac_docs, "ClusterRole")["gpu-ttv-reader"]
    granted = {(g, r) for rule in role["rules"] for g in rule.get("apiGroups", [])
               for r in rule.get("resources", [])}  # fmt: skip
    assert {("", "nodes"), ("", "pods"), ("", "pods/proxy"), ("run.ai", "trainingworkloads"),
            ("serving.kserve.io", "llminferenceservices")} <= granted  # fmt: skip
    assert not any(r in ("secrets", "configmaps") for _, r in granted)
    bindings = {b["roleRef"]["name"] for b in by_kind(rbac_docs, "ClusterRoleBinding").values()}
    assert bindings == {"gpu-ttv-reader", "cluster-monitoring-view"}
    token = by_kind(rbac_docs, "Secret")["gpu-ttv-reader-token"]
    assert token["type"] == "kubernetes.io/service-account-token"
    assert (
        token["metadata"]["annotations"]["kubernetes.io/service-account.name"] == "gpu-ttv-reader"
    )


@pytest.mark.parametrize("resource", ["secrets", "pods/exec", "*", "serviceaccounts"])
def test_cluster_reader_refuses_credentials_subresources_and_wildcards(resource: str) -> None:
    result = helm_template(
        RBAC_CHART,
        "--set", "discoveredKinds[0].apiGroup=run.ai",
        "--set", f"discoveredKinds[0].resources[0]={resource}",
    )  # fmt: skip
    assert result.returncode != 0
    assert "refusing resource" in result.stderr


def test_cluster_reader_pod_metrics_can_be_turned_off() -> None:
    off = by_kind(render(RBAC_CHART, "--set", "podMetrics.enabled=false"), "ClusterRole")
    resources = {r for rule in off["gpu-ttv-reader"]["rules"] for r in rule.get("resources", [])}
    assert "pods/proxy" not in resources
    assert "pods" in resources
    result = helm_template(RBAC_CHART, "--set-string", "podMetrics.enabled=false")
    assert result.returncode != 0
    assert "must be true or false" in result.stderr


@pytest.mark.parametrize("docs_name", ["default_docs", "full_docs", "rbac_docs"])
def test_no_secret_carries_data(docs_name: str, request: pytest.FixtureRequest) -> None:
    docs: list[dict[str, Any]] = request.getfixturevalue(docs_name)
    for secret in by_kind(docs, "Secret").values():
        assert not secret.get("data") and not secret.get("stringData"), secret["metadata"]["name"]


def test_secrets_are_referenced_by_name_only(full_docs: list[dict[str, Any]]) -> None:
    assert not by_kind(full_docs, "Secret")
    refs = {e["valueFrom"]["secretKeyRef"]["name"]
            for _, c in containers(full_docs) for e in c["env"] if "valueFrom" in e}  # fmt: skip
    assert refs == {"ttv-database"}


def dashboards(docs: list[dict[str, Any]]) -> dict[str, str]:
    """The rendered dashboard files, by file name."""
    maps = by_kind(docs, "ConfigMap")
    return {k: v for cm in maps.values()
            if cm["metadata"]["labels"].get("grafana_dashboard") == "1"
            for k, v in cm["data"].items()}  # fmt: skip


def test_grafana_config_maps_are_the_repo_files(full_docs: list[dict[str, Any]]) -> None:
    rendered = dashboards(full_docs)
    files = sorted((GRAFANA / "dashboards").glob("*.json"))
    assert sorted(rendered) == [f.name for f in files]
    for f in files:  # the default network names replace the placeholders, nothing else changes
        assert rendered[f.name] == with_networks(f.read_text()), f.name
    provisioning = GRAFANA / "provisioning"
    assert (
        config_map_file(full_docs, "-grafana-datasource", "ttv.yaml")
        == (provisioning / "datasources/ttv.yaml").read_text()
    )
    for name in ("ttv-rules.yaml", "ttv-notifications.yaml"):
        assert (
            config_map_file(full_docs, "-grafana-alerting", name)
            == (provisioning / "alerting" / name).read_text()
        )


def test_network_names_go_into_the_dashboards() -> None:
    """grafana.networks names the two dropdowns and their All values on every page (ADR-0010)."""
    names = ("blue-net", "Red.Net_2")
    args = ("-f", str(FULL_VALUES), "--set", f"grafana.networks={{{names[0]},{names[1]}}}")
    rendered = dashboards(render(CHART, *args))
    assert len(rendered) == len(list((GRAFANA / "dashboards").glob("*.json")))
    for name, text in rendered.items():
        assert not [t for t in NETWORK_TOKENS if t in text], name
        variables = json.loads(text)["templating"]["list"]
        assert [(v["label"], v["allValue"]) for v in variables] == [
            (f"{names[0]} clusters", f"'__all__:{names[0]}'"),
            (f"{names[1]} clusters", f"'__all__:{names[1]}'"),
        ], name
        assert f"m.network = '{names[1]}' OR m.other" in variables[1]["query"], name


@pytest.mark.parametrize(
    ("networks", "message"),
    [
        ("{net,net}", 'the two networks need different names, both are "net"'),
        ("{net}", "minItems"),
        ("{a,b,c}", "maxItems"),
        ("{a,b'c}", "does not match pattern"),  # names go into SQL literals
        ("{a,-b}", "does not match pattern"),
    ],
)
def test_network_names_are_checked(networks: str, message: str) -> None:
    """Exactly two distinct names that are safe in SQL and JSON."""
    result = helm_template(CHART, "--set", f"grafana.networks={networks}")
    assert result.returncode != 0
    assert message in result.stderr


def test_grafana_provisioning_is_opt_in(default_docs: list[dict[str, Any]]) -> None:
    labels = [cm["metadata"]["labels"] for cm in by_kind(default_docs, "ConfigMap").values()]
    assert not any({"grafana_dashboard", "grafana_datasource", "grafana_alert"} & set(lab)
                   for lab in labels)  # fmt: skip


def test_every_ttv_variable_the_chart_sets_is_a_setting(full_docs: list[dict[str, Any]]) -> None:
    fields = {f"TTV_{name.upper()}" for name in Settings.model_fields}
    names = {n for _, c in containers(full_docs) for n in env(c) if n.startswith("TTV_")}
    assert names <= fields, names - fields
    assert {"TTV_DRY_RUN", "TTV_DATABASE_URL", "TTV_POLICY_FILE", "TTV_CLUSTERS_FILE"} <= names


def test_settings_schema_covers_exactly_the_settings_the_chart_leaves_open() -> None:
    schema = yaml.safe_load((CHART / "values.schema.json").read_text())
    open_names = set(schema["properties"]["settings"]["properties"])
    fields = {f"TTV_{name.upper()}" for name in Settings.model_fields}
    assert not open_names & CHART_MANAGED
    assert open_names | CHART_MANAGED == fields, fields ^ (open_names | CHART_MANAGED)
    assert helm_template(CHART, "--set", "settings.TTV_SCAN_INTERVL_SECONDS=60").returncode != 0


def test_generated_config_files_load_in_the_engine(
    default_docs: list[dict[str, Any]], full_docs: list[dict[str, Any]]
) -> None:
    example = (ROOT / "config/policy.example.yaml").read_text()
    assert config_map_file(default_docs, "-policy", "policy.yaml") == example
    policies = [
        Policy.model_validate(yaml.safe_load(config_map_file(docs, "-policy", "policy.yaml")))
        for docs in (default_docs, full_docs)
    ]
    stages = set(Stage)
    assert len(stages) == 5
    for policy in policies:
        assert set(policy.teams) == set(policy.stage_objectives) == stages
    assert policies[1].power.idle_floor("NVIDIA B300 SXM6 AC") == (190, False)  # from the values
    assert policies[1].power.idle_floor("NVIDIA H100 80GB HBM3") == (80, False)  # built-in
    hours = policies[1].work_hours
    assert (hours.start, hours.end, hours.iso_days) == (9, 18, [1, 2, 3, 4, 7])
    clusters_file = ClustersFile.model_validate(
        yaml.safe_load(config_map_file(full_docs, "-clusters", "clusters.yaml"))
    )
    assert {c.name for c in clusters_file.clusters} <= policies[1].target_clusters
    assert [i.network for i in clusters_file.imports] == ["network2"]


def test_every_configured_file_is_mounted(full_docs: list[dict[str, Any]]) -> None:
    file = yaml.safe_load(config_map_file(full_docs, "-clusters", "clusters.yaml"))
    clusters = file["clusters"] + file["imports"]
    eng = engine(full_docs)
    mounts = {m["mountPath"] for m in eng["volumeMounts"]}
    keys = ("token_file", "ca_bundle", "thanos_ca_bundle")
    paths = [Path(c[k]) for c in clusters for k in keys if c.get(k)]
    paths += [Path(v) for k, v in env(eng).items() if k.endswith(("_FILE", "_BUNDLE"))]
    for path in paths:
        assert str(path.parent) in mounts, path
    site1 = next(c for c in clusters if c["name"] == "ocp4-prod-gpu-site1")
    assert site1["token_file"] == "/var/run/secrets/ttv/clusters/ocp4-prod-gpu-site1/token"
    assert site1["ca_bundle"] == "/var/run/secrets/ttv/clusters/ocp4-prod-gpu-site1/ca.crt"


def test_skipping_thanos_tls_verification_drops_the_default_thanos_ca() -> None:
    docs = render(
        CHART, "-f", str(FULL_VALUES), "--set", "clusters[0].thanos_insecure_skip_tls_verify=true"
    )
    clusters = yaml.safe_load(config_map_file(docs, "-clusters", "clusters.yaml"))["clusters"]
    site1, site2 = clusters
    assert site1["thanos_insecure_skip_tls_verify"] is True
    assert "thanos_ca_bundle" not in site1
    assert site1["ca_bundle"] == "/var/run/secrets/ttv/clusters/ocp4-prod-gpu-site1/ca.crt"
    assert site2["thanos_ca_bundle"].endswith("/thanos-ca.crt")
    ClustersFile.model_validate({"clusters": clusters})


def test_skipping_thanos_tls_verification_with_a_thanos_ca_is_refused() -> None:
    result = helm_template(
        CHART, "-f", str(FULL_VALUES), "--set", "clusters[1].thanos_insecure_skip_tls_verify=true"
    )
    assert result.returncode != 0
    assert "sets thanos_insecure_skip_tls_verify with a Thanos CA" in result.stderr


IMPORT = {
    "network": "network2",
    "thanos_url": "https://thanos-querier.monitoring.example.internal",
    "tokenSecret": "ttv-import-network2",
}
IMPORT_DIR = "/var/run/secrets/ttv/imports/network2"
NO_SECRET = {k: v for k, v in IMPORT.items() if k != "tokenSecret"}


def with_imports(*imports: dict[str, Any]) -> tuple[str, ...]:
    """
    `helm template` arguments that set `imports` to the given entries.

    Args:
        *imports (dict[str, Any]): The `imports` entries, as in values.yaml.

    Returns:
        tuple[str, ...]: The `--set-json` arguments.
    """
    return ("--set-json", f"imports={json.dumps(list(imports))}")


def pod_spec(docs: list[dict[str, Any]]) -> dict[str, Any]:
    """
    The engine Deployment's pod spec.

    Args:
        docs (list[dict[str, Any]]): Rendered manifests.

    Returns:
        dict[str, Any]: The pod spec.
    """
    return next(iter(by_kind(docs, "Deployment").values()))["spec"]["template"]["spec"]


def test_an_import_alone_gets_a_clusters_file_and_its_secret() -> None:
    """One import and no clusters: clusters.yaml lists it and its Secret is mounted (ADR-0012)."""
    docs = render(CHART, *with_imports(IMPORT))
    text = config_map_file(docs, "-clusters", "clusters.yaml")
    assert yaml.safe_load(text) == {
        "clusters": [],
        "imports": [
            {
                "network": "network2",
                "thanos_url": IMPORT["thanos_url"],
                "token_file": f"{IMPORT_DIR}/token",
            }
        ],
    }
    imported = ClustersFile.model_validate(yaml.safe_load(text)).imports
    assert [(i.network, i.token_file) for i in imported] == [
        ("network2", Path(f"{IMPORT_DIR}/token"))
    ]
    eng = engine(docs)
    assert env(eng)["TTV_CLUSTERS_FILE"] == "/etc/ttv/clusters/clusters.yaml"
    mounts = {m["name"]: m for m in eng["volumeMounts"]}
    assert mounts["clusters"]["mountPath"] == "/etc/ttv/clusters"
    assert mounts["import-0"] == {"name": "import-0", "mountPath": IMPORT_DIR, "readOnly": True}
    volumes = {v["name"]: v for v in pod_spec(docs)["volumes"]}
    assert volumes["clusters"]["configMap"]["name"].endswith("-clusters")
    assert volumes["import-0"]["secret"] == {
        "secretName": "ttv-import-network2",
        "defaultMode": 0o440,
    }


@pytest.mark.parametrize(
    ("extra", "ca_bundle", "token", "thanos_ca"),
    [
        ({}, False, "token", None),
        ({}, True, "token", "/etc/pki/ttv/ca-bundle.pem"),
        ({"thanosCaKey": "ca.crt", "tokenKey": "reader"}, True, "reader", f"{IMPORT_DIR}/ca.crt"),
        ({"thanos_insecure_skip_tls_verify": True}, True, "token", None),
    ],
)
def test_an_import_trusts_its_own_ca_else_the_ca_bundle(
    extra: dict[str, Any], ca_bundle: bool, token: str, thanos_ca: str | None
) -> None:
    """The Thanos CA: none when skipping TLS, else `thanosCaKey`, else the chart's caBundle."""
    args = with_imports({**IMPORT, **extra, "network_label": "net", "max_age": "20m"})
    if ca_bundle:
        args += ("--set", "caBundle.configMap=ttv-ca-bundle")
    file = yaml.safe_load(config_map_file(render(CHART, *args), "-clusters", "clusters.yaml"))
    entry = file["imports"][0]
    assert entry["token_file"] == f"{IMPORT_DIR}/{token}"
    assert entry.get("thanos_ca_bundle") == thanos_ca
    assert not {"tokenSecret", "tokenKey", "thanosCaKey"} & set(entry)
    imported = ClustersFile.model_validate({"imports": [entry]}).imports[0]
    assert (imported.network_label, imported.max_age.total_seconds()) == ("net", 1200)


def test_without_imports_the_clusters_file_is_unchanged(
    default_docs: list[dict[str, Any]], full_docs: list[dict[str, Any]]
) -> None:
    """Without imports, clusters.yaml and the default render are what chart 0.4 rendered."""
    with_import = config_map_file(full_docs, "-clusters", "clusters.yaml")
    docs = render(CHART, "-f", str(FULL_VALUES), "--set-json", "imports=[]")
    without = config_map_file(docs, "-clusters", "clusters.yaml")
    assert set(yaml.safe_load(without)) == {"clusters"}
    assert with_import.startswith(without + "\nimports:\n")
    assert not [n for n in by_kind(default_docs, "ConfigMap") if n.endswith("-clusters")]
    assert "TTV_CLUSTERS_FILE" not in env(engine(default_docs))
    assert not [v for v in pod_spec(default_docs)["volumes"] if v["name"] == "clusters"]


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (with_imports(NO_SECRET), "tokenSecret"),  # the schema
        (("--skip-schema-validation", *with_imports(NO_SECRET)), '"network2" needs tokenSecret'),
        (
            with_imports(IMPORT, {**IMPORT, "tokenSecret": "another"}),
            'network "network2" is listed twice',
        ),
        (
            with_imports(
                {**IMPORT, "thanosCaKey": "ca.crt", "thanos_insecure_skip_tls_verify": True}
            ),
            '"network2" sets thanos_insecure_skip_tls_verify with thanosCaKey',
        ),
        (
            ("--set", "settings.TTV_NETWORK=network2", *with_imports(IMPORT)),
            "this install's own network",
        ),
        (with_imports({**IMPORT, "token_file": "/var/run/token"}), "token_file"),
        (with_imports({**IMPORT, "max_age": "15 minutes"}), "does not match pattern"),
    ],
)
def test_bad_imports_are_refused(args: tuple[str, ...], message: str) -> None:
    """Imports the engine would refuse at startup fail the render instead."""
    result = helm_template(CHART, *args)
    assert result.returncode != 0
    assert message in result.stderr


def test_only_the_engine_runs(
    default_docs: list[dict[str, Any]], full_docs: list[dict[str, Any]]
) -> None:
    for docs in (default_docs, full_docs):
        assert list(by_kind(docs, "Deployment")) == ["ttv-gpu-ttv-engine"]
    assert list(by_kind(default_docs, "NetworkPolicy")) == ["ttv-gpu-ttv-engine"]
    # The daily report (ADR-0014) is a CronJob with its own policy, not a second engine.
    assert sorted(by_kind(full_docs, "NetworkPolicy")) == [
        "ttv-gpu-ttv-engine",
        "ttv-gpu-ttv-report",
    ]


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--set", "collector.managers.openmanage[0].name=ome-1"], "collector was removed"),
        (["--set", "settings.TTV_COLLECTOR_STALE_AFTER=1h"], "TTV_COLLECTOR_STALE_AFTER"),
        (["--set", "policy.teams.PRE_PROVISIONING=DC"], "PRE_PROVISIONING) was removed"),
        (["--set", "policy.stage_objectives.PRE_PROVISIONING=3d"], "PRE_PROVISIONING) was removed"),
        (["--set", "policy.teams.EMPTY=null"], "add EMPTY to teams"),
        (
            [
                "--set-json",
                'policy.serving={"kinds":[{"group":"apps","kind":"Deployment","counters":[]}]}',
            ],
            "counters were removed",
        ),
        (["--set", "policy.runai.priority_label=x"], "policy.runai.priority_label was removed"),
    ],
)
def test_values_for_the_removed_collector_and_dc_stage_are_refused(
    args: list[str], message: str
) -> None:
    result = helm_template(CHART, "-f", str(FULL_VALUES), *args)
    assert result.returncode != 0
    assert message in result.stderr


def test_a_cluster_outside_the_policy_targets_is_refused() -> None:
    result = helm_template(
        CHART,
        "--set", "clusters[0].name=not-a-target",
        "--set", "clusters[0].api_url=https://api.example.internal:6443",
        "--set", "clusters[0].thanos_url=https://thanos.example.internal",
        "--set", "clusters[0].tokenSecret=ttv-reader",
    )  # fmt: skip
    assert result.returncode != 0
    assert "not in the policy's target_clusters" in result.stderr


def test_pods_are_restricted(full_docs: list[dict[str, Any]]) -> None:
    for d in by_kind(full_docs, "Deployment").values():
        spec = d["spec"]["template"]["spec"]
        assert spec["securityContext"]["runAsNonRoot"] is True
        assert spec["automountServiceAccountToken"] is False
        assert spec["shareProcessNamespace"] is True
        assert d["spec"]["strategy"]["type"] == "Recreate"
        for c in spec["containers"]:
            sc = c["securityContext"]
            assert sc["readOnlyRootFilesystem"] is True
            assert sc["allowPrivilegeEscalation"] is False
            assert sc["capabilities"]["drop"] == ["ALL"]
            assert c["resources"]["requests"] and c["resources"]["limits"]


def test_engine_probes_and_metrics(full_docs: list[dict[str, Any]]) -> None:
    eng = engine(full_docs)
    assert eng["startupProbe"]["httpGet"]["path"] == "/healthz"
    assert eng["livenessProbe"]["httpGet"]["path"] == "/healthz"
    assert eng["readinessProbe"]["httpGet"]["path"] == "/readyz"
    monitor = next(iter(by_kind(full_docs, "ServiceMonitor").values()))
    assert monitor["spec"]["endpoints"][0]["path"] == "/metrics/"


# --- Daily report (ADR-0014) -------------------------------------------------------------------


def report_job(docs: list[dict[str, Any]]) -> dict[str, Any]:
    """The report CronJob."""
    return next(
        d for d in docs if d["kind"] == "CronJob" and d["metadata"]["name"].endswith("-report")
    )


def test_the_report_is_off_by_default(default_docs: list[dict[str, Any]]) -> None:
    assert not [d for d in default_docs if d["metadata"]["name"].endswith("-report")]


def test_the_report_cronjob_has_the_spec_shape(full_docs: list[dict[str, Any]]) -> None:
    job = report_job(full_docs)["spec"]
    assert (job["schedule"], job["timeZone"], job["concurrencyPolicy"]) == (
        "0 20 * * *", "Asia/Jerusalem", "Forbid",
    )  # fmt: skip
    assert (job["successfulJobsHistoryLimit"], job["failedJobsHistoryLimit"]) == (3, 3)
    run = job["jobTemplate"]["spec"]
    assert (run["backoffLimit"], run["activeDeadlineSeconds"]) == (0, 600)
    pod = run["template"]["spec"]
    assert pod["restartPolicy"] == "Never" and pod["automountServiceAccountToken"] is False
    [container] = pod["containers"]
    assert container["command"] == ["ttv-report"]
    assert DIGEST_REF.match(container["image"])
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    variables = {e["name"]: e for e in container["env"]}
    assert variables["TTV_DATABASE_URL"]["valueFrom"]["secretKeyRef"] == {
        "name": "ttv-database", "key": "url",
    }  # fmt: skip
    volumes = {v["name"]: v for v in pod["volumes"]}
    assert volumes["mail-key"]["secret"]["secretName"] == "ttv-report-mail"
    assert volumes["mail-key"]["secret"]["items"] == [{"key": "POST_OFFICE_KEY", "path": "api-key"}]
    assert volumes["mail-ca"]["configMap"]["items"] == [
        {"key": "post-office-ca.pem", "path": "ca.pem"}
    ]


def test_the_report_settings_load_and_name_the_mounted_files(
    full_docs: list[dict[str, Any]],
) -> None:
    raw = yaml.safe_load(config_map_file(full_docs, "-report", "report.yaml"))
    settings = ReportConfig.model_validate(raw)
    assert settings.networks == ["network1", "network2"]
    assert settings.layout == "brief" and "theme" not in raw and "layout" not in raw
    assert settings.scope.cluster_pattern == "llm|bpod" and settings.scope.clusters == "llm / bpod"
    assert settings.scope.test_workload_names == ["lab", "test", "lipper"]
    assert settings.mail is not None
    pod = report_job(full_docs)["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    mounts = {m["mountPath"] for m in pod["containers"][0]["volumeMounts"]}
    for path in (settings.mail.api_key_file, settings.mail.ca_file):
        assert str(path.parent) in mounts, path
    assert "POST_OFFICE_KEY" not in config_map_file(full_docs, "-report", "report.yaml")


def test_changing_the_scope_or_recipients_needs_no_new_image() -> None:
    docs = render(CHART, "-f", str(FULL_VALUES), "--set", "report.scope.clusterPattern=gpu-prod",
                  "--set", "report.mail.recipients={x@example.internal}",
                  "--set", "report.theme=light")  # fmt: skip
    raw = yaml.safe_load(config_map_file(docs, "-report", "report.yaml"))
    assert "theme" not in raw  # a 0.10 values file with a theme still installs; it is ignored
    assert raw["scope"]["cluster_pattern"] == "gpu-prod"
    assert raw["mail"]["recipients"] == ["x@example.internal"]


def test_the_report_pod_takes_no_connections_and_egress_adds_dns(
    full_docs: list[dict[str, Any]],
) -> None:
    policy = next(
        d for d in full_docs
        if d["kind"] == "NetworkPolicy" and d["metadata"]["name"].endswith("-report")
    )  # fmt: skip
    spec = policy["spec"]
    assert spec["podSelector"]["matchLabels"]["app.kubernetes.io/component"] == "report"
    assert spec["policyTypes"] == ["Ingress", "Egress"] and spec["ingress"] == []
    assert {"port": 53, "protocol": "UDP"} in spec["egress"][0]["ports"]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (["--set", "database.existingSecret="], "needs database.existingSecret"),
        (["--set", "report.mail.url=http://mail.example.internal/send"], "/report/mail/url"),
        (["--set", "report.mail.from="], "report.mail.from"),
        (["--set", "report.mail.recipients=null"], "report.mail.recipients"),
        (["--set", "report.mail.apiKeySecret="], "apiKeySecret"),
        (["--set", "report.scope.testWorkloadPattern=lab"], "testWorkloadPattern"),
        (["--set-json", 'report.scope.testWorkloadNames=["lab|test"]'], "testWorkloadNames"),
        (["--set", "report.layout=wall"], "report/layout"),
    ],
    ids=[
        "no-database",
        "plain-http",
        "no-sender",
        "no-recipients",
        "no-key-secret",
        "old-pattern-key",
        "a-pattern-not-a-word",
        "the-removed-wall",
    ],
)
def test_an_incomplete_report_is_refused(change: list[str], message: str) -> None:
    result = helm_template(CHART, "-f", str(FULL_VALUES), *change)
    assert result.returncode != 0 and message in result.stderr, result.stderr


def test_podmonitors_render_one_per_namespace_and_selector() -> None:
    """0.12.0: optional; nothing without namespaces, then one per namespace and selector."""
    assert render(PODMONITORS) == []
    docs = render(PODMONITORS, "--set", "namespaces={team-a,team-b}")
    assert [(d["kind"], d["metadata"]["namespace"]) for d in docs] == [
        ("PodMonitor", "team-a"), ("PodMonitor", "team-b"),
    ]  # fmt: skip
    spec = docs[0]["spec"]
    assert spec["selector"] == {"matchLabels": {"app.kubernetes.io/part-of": "llminferenceservice"}}
    assert spec["podMetricsEndpoints"] == [
        {"path": "/metrics", "interval": "30s", "portNumber": 8000}
    ]
    named = render(PODMONITORS, "--set", "namespaces={a}", "--set", "selectors[0].name=x",
                   "--set", "selectors[0].port=http")  # fmt: skip
    assert named[0]["spec"]["podMetricsEndpoints"][0]["port"] == "http"
