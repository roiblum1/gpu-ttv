# GPU Time-to-Value

[![CI](https://github.com/roiblum1/gpu-ttv/actions/workflows/ci.yml/badge.svg)](https://github.com/roiblum1/gpu-ttv/actions/workflows/ci.yml)

Follows every GPU server from the moment it appears in [server-scan](https://github.com/team-redbull/server-scan) to the moment it does useful work, and answers the question *whose queue is this GPU waiting in, and for how long?*

Each GPU is in one of four categories at any time:
- **productive:** Run:ai training or inference, or a model server with real traffic;
- **idle:** waiting in a team's stage;
- **unknown:** the evidence is missing, and it is never counted as zero;
- **not charged:** excluded on purpose.

Idle GPU-hours are charged to the team that owns the current stage, one of five ([ADR-0009](docs/adr/0009-five-teams-and-manager-dashboards.md)):

| Stage | Owner (configurable) | Holds idle GPUs while… |
| --- | --- | --- |
| Provisioning | Redbull | the server is in server-scan but not yet a Ready, schedulable node, including while its hardware is critical or its BMC unreachable |
| GPU platform | POPAI | the node is Ready but its GPUs are not advertised or not reporting to DCGM |
| Empty | Samurai | healthy, ready GPUs have nothing running on them |
| Serving | Apply | a served vLLM model gets fewer than 1 request per GPU per hour over 24 h, or its GPUs average under 25% of rated power while it does, or it doesn't start; requests are read from each vLLM pod's own `/metrics` |
| Machine Learning | Machine Learning | a Run:ai or other workload's GPUs were never above 5% busy and never drew 25% of rated power for 6 h, or it doesn't start |

A server in maintenance is **in repair**: shown, but charged to nobody. An empty GPU that draws real power is used by something Kubernetes doesn't show: "No data", not waste.

server-scan is the only inventory source. A server's pipeline starts when server-scan first lists it; time before that is shown as unknown or a lower bound (`≥`), never as zero. GPU servers server-scan does not list (no qualifying `ocp*` profile) are out of scope. Until 2026-11-25 a fourth team, DC, owned those servers through a profile-less collector; both were removed ([ADR-0008](docs/adr/0008-drop-dc-stage-and-collector.md)).

**Two networks** ([ADR-0010](docs/adr/0010-two-networks.md), [ADR-0012](docs/adr/0012-network-handoff-over-metrics.md)): each network runs its own install, and only metrics cross between them, so network2 publishes its results as `ttv_export_*` metrics and network1 imports them into its own ledger. Every page filters by a cluster dropdown per network, and a power page compares the networks' GPU power, in total and per GPU card.

Idle time past a stage objective is reported as **overdue**. Value is shown as the **AWS On-Demand equivalent in USD** (Linux, shared tenancy, us-east-1): a comparison, not a bill or a loss ([ADR-0003](docs/adr/0003-aws-pricing.md)).

The binding brief is [`AGENT.md`](AGENT.md). The design is in [ADR-0001](docs/adr/0001-architecture.md) (architecture), [ADR-0002](docs/adr/0002-classification-rules.md) (every classification rule), [ADR-0003](docs/adr/0003-aws-pricing.md) (AWS pricing), [ADR-0007](docs/adr/0007-deployment.md) (packaging and deployment), [ADR-0010](docs/adr/0010-two-networks.md) (two networks), [ADR-0011](docs/adr/0011-scan-log-lines.md) (log lines per scan), [ADR-0012](docs/adr/0012-network-handoff-over-metrics.md) (one install per network, results sent as metrics) and [ADR-0008](docs/adr/0008-drop-dc-stage-and-collector.md) (DC stage and profile-less collector removed; supersedes [ADR-0004](docs/adr/0004-profile-less-collector.md)).

## How it works

```
server-scan API (inventory) ─────────────┐
target clusters, read-only:              │
  kube API  (nodes, GPU pods, owners)  ──┼──▶ ttv-engine (every 5 min, one active replica)
  Thanos    (DCGM, serving counters)   ──┘       snapshot → classify (pure) → interval ledger
                                                  /healthz /readyz /decisions /explain/{asset} /metrics
                                                         │
                                                  Postgres ──▶ Grafana (dashboards as code)
```

- **Read-only everywhere.** Each client allows only the GET paths it needs and refuses everything else before a request is sent.
- **Classification is one pure function.** Each rule is first-match-wins, and `/explain/{asset}` shows which rules were evaluated and the evidence behind the result.
- **The ledger stores intervals of physical GPU counts.** Money is computed when queried, from a dated price snapshot, so refreshing prices never rewrites history.
- **A failing source keeps its last good data** for a grace period, then turns UNKNOWN. A partial listing never deletes anything.

## Status: Release 1 built; the production dry run is pending

On 2026-11-25 the DC stage and the profile-less collector (slice 3) were removed ([ADR-0008](docs/adr/0008-drop-dc-stage-and-collector.md)). The `lab-tested` evidence below dates from October 2026 and predates that change; the sandbox and workshop cluster it used no longer exist.

| Area | State | Evidence |
| --- | --- | --- |
| server-scan client (`src/ttv/sources/serverscan.py`) | GET-only guard, ETag, detail cache with budget | `fixture-tested`; `lab-tested` against a sandbox (3,008 servers) |
| Classifier (`classify.py`, `gpu_rows.py`, `cluster_view.py`, `demand.py`) | ADR-0002 rows 1–22 (rows 3–5 removed): five stages (ADR-0009); maintenance in repair; served models by their pods' request counters over 1 h and 24 h; Machine Learning by GPU activity | `fixture-tested`, incl. AGENT.md §17's 12 GPU-hour check and the ADR-0008 rules |
| Ledger (`ledger.py`, `store.py`, `migrations/`, `repair.py`) | Intervals, stage episodes (a workload or repair ends one; `ttv-repair-episodes` re-dates older history, ADR-0002 amendment 2026-12-11), tombstones, conflicts, milestones | `fixture-tested` on Postgres 17, incl. §17's 24 → 16 overdue check |
| Engine + API (`engine.py`, `api.py`, `main.py`) | Scan loop, leader lock, reconnect to a lost Postgres with the lock taken back (ADR-0007, `fixture-tested`), dry-run default, per-cluster deadlines and grace; `/decisions` lists every asset's buckets for the dry-run spot check; JSON log lines each scan with every model's requests, power per network and card, and waste per network (ADR-0011, `fixture-tested`); publishes its results as `ttv_export_*` metrics and imports another network's (ADR-0012, `fixture-tested`) | `lab-tested`: sandbox + one cluster in 3.6 s, idempotent re-scan; `/decisions` `fixture-tested` (`tests/test_api_decisions.py`) and `lab-tested` in the image |
| Target clusters (`sources/kube.py`, `sources/thanos.py`, `sources/pod_metrics.py`) | Nodes, GPU pods, owner chains; DCGM and activity from Thanos; each vLLM pod's request counter through the pod proxy (ADR-0009, `fixture-tested`) | `lab-tested` on OpenShift 4.22 with KServe/llm-d; GPU rows on **simulated** GPUs (`deploy/lab/`) |
| Grafana (`grafana/`) | Six manager pages (ADR-0009): Home, and the waste of Redbull, POPAI, Samurai, Apply and Machine Learning, in GPUs, GPU-hours and their cost at AWS prices (a comparison, not our bill), plain words; a cluster dropdown per network on each, and a seventh page comparing the networks' GPU power (ADR-0010); a panel contract per panel (`config/panel-contracts/`); every query run against Postgres by the dashboard tests | `fixture-tested` on Grafana 12.4 queries; the ten earlier pages, `lab-tested` in October, were replaced; the network label on real metrics not yet seen |
| AWS pricing in USD (`src/ttv/pricing/`, `ttv-pricing`) | Offline snapshots (capture, verify, import, rollback), GPU catalogue and instance map, present-day and historical value, `ttv_unpriced_gpus`; the manager pages show waste at present-day AWS prices (ADR-0009) | Snapshot of the real us-east-1 price list published 2026-10-29 (`documented`); `fixture-tested` incl. §17 linear pricing; `lab-tested` on the lab ledger and Grafana 12.4. Proxies and size rule approved 2026-10-31 |
| Alerts (`grafana/provisioning/alerting/`, `docs/runbooks.md`) | 6 Grafana-managed rules on the ledger: engine scans stale, source failing past grace, UNKNOWN share high or growing, node not found, stage objective breached per owner. Notification destinations unconfigured and muted until supplied (§14) | `fixture-tested` (`tests/test_alert_rules_pg.py`, `tests/test_alert_rules.py`); `lab-tested` (with the 8 rules of the time): provisioned in Grafana 12.4 and evaluated on the lab ledger, nothing sent (ADR-0006) |
| Container image (`Containerfile`) | One image for `ttv-engine` and `ttv-pricing`; digest-pinned bases; dependencies by `uv.lock` hash from a mirror or wheelhouse; non-root, read-only root filesystem | `lab-tested` (with the collector entry point of the time): built with the network off from a wheelhouse; every entry point ran with no network and an arbitrary UID; a dry run against the sandbox (3,008 servers) served `/readyz`, `/metrics/`, `/decisions`, `/explain`; built in an OpenShift 4.22 cluster (amd64) from a fixed commit |
| Helm chart (`deploy/helm/gpu-ttv/`), cluster RBAC (`deploy/gpu-cluster-rbac/`) | Engine Deployment, ConfigMaps, Secrets by name only, `dryRun: true` default, probes, NetworkPolicy, ServiceMonitor, Grafana sidecar ConfigMaps rendered from `grafana/`; per-cluster read-only RBAC with discovered CRD kinds | `fixture-tested` (`helm lint`/`template`, `tests/test_helm_charts.py`); `gpu-ttv` `lab-tested`: installed and upgraded on OpenShift 4.22 in dry run, under the `restricted-v2` SCC, probes passing, ServiceMonitor scraped through the NetworkPolicy (ADR-0007); the cluster RBAC chart `lab-tested` there too (the engine read the cluster with its token; read-only proof as in `docs/dry-run-review.md`); restricted egress checked |
| Offline delivery (`offline/`), GitLab CI (`.gitlab-ci.yml`) | Image lock, mirror/import (skopeo, digests preserved), wheelhouse, SBOMs, bundle with `SHA256SUMS`; internal build pipeline | `lab-tested` in parts (wheelhouse, one image mirrored with its digest checked, SBOMs); import `fixture-tested` against a stub; no full bundle or registry import yet. GitHub releases (`.github/workflows/release.yml`): image on GHCR, bundle and charts on the release |
| Dry-run review (`docs/dry-run-review.md`) | Procedure, go/no-go criteria, the one change that enables writes, record template | Not yet run against production |

Nothing here is `production-verified` yet. Evidence labels are defined in [`docs/discovery.md`](docs/discovery.md).

## Quick start

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
cp .env.example .env                                  # set TTV_SERVERSCAN_URL; TTV_DATABASE_URL to keep results
cp config/policy.example.yaml config/policy.yaml      # owners, stage objectives, target clusters
cp config/clusters.example.yaml config/clusters.yaml  # optional: target clusters to read
uv run ttv-engine --print-config   # effective settings (secrets masked), policy and clusters
uv run ttv-engine --once           # one scan, summary on stdout
uv run ttv-engine                  # scan loop + API on :8080
```

Prices are never fetched by the engine. On a connected machine, `uv run ttv-pricing capture --region us-east-1` writes a new snapshot under `config/pricing/snapshots/`; carry it in and restart (or `ttv-pricing import`). Roll back by setting `TTV_PRICING_SNAPSHOT` to an older id ([ADR-0003](docs/adr/0003-aws-pricing.md)).

An old `config/policy.yaml` that still names the DC stage (`PRE_PROVISIONING`) or has a `collector:` section is refused at startup: delete those entries ([ADR-0008](docs/adr/0008-drop-dc-stage-and-collector.md)).

`TTV_DRY_RUN=true` (the default) classifies and plans without writing the ledger. Turn it off only after a reviewed dry run of at least a day: [`docs/dry-run-review.md`](docs/dry-run-review.md) (AGENT.md §20.6). To view the dashboards, see [`grafana/README.md`](grafana/README.md).

## Deployment

```bash
podman build -t gpu-ttv:dev .                                   # one image, two entry points
podman run --rm gpu-ttv:dev ttv-engine --print-config
helm template gpu-ttv deploy/helm/gpu-ttv -f values.yaml          # review what would be installed
```

- [`deploy/helm/gpu-ttv/`](deploy/helm/gpu-ttv/README.md): the engine chart. It starts in dry run, and its values never hold a secret.
- [`deploy/gpu-cluster-rbac/`](deploy/gpu-cluster-rbac/README.md): read-only access on each target cluster, with CRD kinds discovered per cluster.
- [`deploy/vllm-podmonitors/`](deploy/vllm-podmonitors/README.md): optional PodMonitors so user-workload monitoring also scrapes the vLLM pods.
- [`offline/`](offline/README.md): installing from a GitHub release (image and charts), or an air-gapped bundle you build, through import, install, upgrade and rollback, with the network flows.
- [`docs/dry-run-review.md`](docs/dry-run-review.md): the at-least-one-day dry run, the go/no-go criteria and the change that enables ledger writes.

Installing into a cluster is always the user's step.

## Configuration

| File | What it holds |
| --- | --- |
| `.env` ([example](.env.example)) | Runtime settings: endpoints, token files, CA bundles, database, cadences, grace periods |
| `config/policy.yaml` ([example](config/policy.example.yaml)) | Versioned business policy: stage owners, objectives, target clusters, exclusions, serving counters, Run:ai kinds, pools, teams |
| `config/clusters.yaml` ([example](config/clusters.example.yaml)) | One read-only connection per target cluster: kube API, Thanos route, token file, CA bundles, expected cluster ID |
| [`config/pricing/gpu-instance-map.yaml`](config/pricing/gpu-instance-map.yaml) | Versioned GPU model → AWS instance map (`exact`, `proxy`, `unpriced`, with reasons) |
| `config/pricing/snapshots/*.json` | Immutable, checksummed AWS price snapshots, imported at startup (`TTV_PRICING_DIR`); `TTV_PRICING_SNAPSHOT` pins the present-day one |

## Development

```bash
podman run -d --rm --name ttv-test-pg -e POSTGRES_USER=ttv -e POSTGRES_PASSWORD=ttvtest -e POSTGRES_DB=ttv \
  -p 55433:5432 docker.io/library/postgres:17
TTV_TEST_DSN=postgresql://ttv:ttvtest@localhost:55433/ttv bash .claude/skills/gate/gate.sh
```

The gate runs `ruff check`, `ruff format --check`, `ty check` and `pytest`. CI runs the same on Python 3.12 and 3.13 with Postgres 17. Without `TTV_TEST_DSN` the Postgres tests are skipped, not passed. See [CONTRIBUTING.md](CONTRIBUTING.md) for conventions.

## Repository layout

```
src/ttv/            engine package
  sources/          read-only clients: server-scan, kube API, Thanos (+ shared HTTP plumbing)
  classify.py       server-level rules (pure)
  gpu_rows.py       GPU-level rules 15–22 (pure)
  ledger.py         scan decisions → interval opens/closes (pure)
  store.py          Postgres ledger
  engine.py         one scan: fetch → classify → plan → apply
  pricing/          GPU catalogue, instance map, price snapshots, capture/import CLI (ttv-pricing)
migrations/         plain SQL schema
config/             policy and cluster examples; pricing map and snapshots
grafana/            data sources and dashboards as code
deploy/helm/        the gpu-ttv Helm chart (engine, Grafana provisioning)
deploy/gpu-cluster-rbac/  read-only access chart for each target cluster
deploy/lab/         lab-only manifests (fake GPUs on a cluster without GPUs)
offline/            image lock, mirror/import, wheelhouse, SBOM and bundle scripts
Containerfile       the runtime image; .gitlab-ci.yml builds it inside the air-gapped network
docs/               discovery findings, probe runbooks, ADRs
tests/              unit, fixture and Postgres tests
```

## Documentation

- [`AGENT.md`](AGENT.md): the binding brief. Section 0 overrides Section 20, which overrides Sections 1–19.
- [`docs/discovery.md`](docs/discovery.md): verified source facts, user decisions, contradictions and open questions.
- [`docs/discovery-probes.md`](docs/discovery-probes.md): read-only probe runbooks for the air-gapped production environment.
- [`docs/adr/`](docs/adr/): architecture, classification, pricing, delivery-clock, alerting and deployment decisions, and the removal of the DC stage and the profile-less collector (ADR-0008, which supersedes ADR-0004).
- [`docs/glossary.md`](docs/glossary.md): one word per GPU state (unused, test, barely used, low GPU activity), the same in the mail and on the dashboards.
- [`docs/research/`](docs/research/): outside evidence behind the rules, with sources and dates, such as the 2026 review of the "barely used" rule.
- [`docs/dry-run-review.md`](docs/dry-run-review.md): the §20.6 dry-run review that gates ledger writes (§20.12).
- [`offline/README.md`](offline/README.md): air-gapped delivery and install.
- [`deploy/lab/README.md`](deploy/lab/README.md): exercising the GPU rules on a cluster without GPUs.

## License

All rights reserved (see `pyproject.toml`). No open-source licence has been chosen.
