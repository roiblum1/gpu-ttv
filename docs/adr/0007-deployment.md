# ADR-0007: Packaging and deployment (image, Helm charts, offline bundle, CI)

- **Status:** accepted 2026-10-31 (R1 slice 5).
  - **Updated 2026-11-25** ([ADR-0008](0008-drop-dc-stage-and-collector.md)): the collector workload, its values, secrets and egress were removed, so the image has two entry points and the chart one workload. All the `lab-tested` evidence below dates from October 2026 and predates this change; the sandbox and the workshop cluster it used no longer exist. The collector was never lab-tested.
  - **Updated 2026-12-19:** losing Postgres. The engine reconnects in the process, liveness fails only when the scan loop is stuck, and readiness says when Postgres is gone. See "Losing Postgres" below. Prompted by two incidents in which the engine lost its Postgres connection.
  - `fixture-tested`: `tests/test_helm_charts.py`, `tests/test_deploy_packaging.py`, `tests/test_api_decisions.py`, `tests/test_db_reconnect.py` (the reconnect and lock takeover against a throwaway Postgres 17).
  - `lab-tested`, on a laptop (podman 6.1, arm64; Helm 4.3.1):
    - the image built with the network off, from a wheelhouse;
    - all three entry points of the time (`ttv-engine`, `ttv-collector`, `ttv-pricing`) ran with a read-only root filesystem, an arbitrary UID and no network;
    - the engine ran a dry run in the image against the sandbox server-scan (3,008 demo servers);
    - `mirror-images.sh` archived one image with its digest intact;
    - `sbom.sh` produced both SBOMs.
  - `lab-tested` on an OpenShift 4.22 workshop cluster (amd64, no GPUs), 2026-10-31:
    - the image built in the cluster by a Docker-strategy BuildConfig from this repository at a fixed commit, with dependencies from PyPI by `uv.lock` hash (`RUN --mount=type=bind` works under OpenShift's buildah);
    - `helm install`, then `helm upgrade` to a new digest, of `gpu-ttv` with the defaults (dry run), a throwaway Postgres 15, the sandbox server-scan, the ServiceMonitor and all three Grafana sidecar parts;
    - the engine ran under the `restricted-v2` SCC with an assigned UID, applied the migrations on Postgres 15 and passed its probes (ready after the first scan), and the dry run wrote no assets, intervals or milestones;
    - user-workload monitoring scraped `/metrics/` through the chart's NetworkPolicy, and the series reached Thanos;
    - sizes: the Helm release Secret stores about 0.4 MB of the 1 MiB limit, because it holds the dashboards twice (chart files and rendered ConfigMaps); the largest dashboard ConfigMap, Delivery, is 218 KiB as JSON, under client-side apply's 256 KiB annotation limit;
    - `deploy/gpu-cluster-rbac` on the same cluster, approved by the user: with its token the engine read nodes, pods, owner chains up to KServe's LLMInferenceService, and Thanos, and gave the same GPU counts per category, reason and cluster as an engine reading the cluster as admin; the read-only proof (`docs/dry-run-review.md`, step 2) showed only get/list/watch plus `prometheuses/api` from `cluster-monitoring-view`; the token's `ca.crt` verified the external API name;
    - `networkPolicy.egress` limited to Postgres, server-scan, and the target's API and Thanos route: a full scan read every source; other hosts, and other ports on the allowed addresses, timed out;
    - the first egress attempt failed, because inside the cluster the target's API and route names resolved to an internal address, not the public one a laptop sees (split-horizon DNS). The engine reported `cluster.read_failed` and `cluster_sources_failed: 2`, as the source alert expects;
    - not covered: the collector (no managers in the lab), since removed (ADR-0008).
  - Nothing here has run against production.
- **Context:** AGENT.md §20.8 (air-gapped: internal registry and Python mirror, digest-pinned images, no runtime downloads, GitLab CI, Helm, Argo CD; per-cluster RBAC with no write verbs), §20.9 (layout), §15 (offline release process), §20.6 (dry run before writes), §20.12 (read-only verified, offline install test).
- **Files:** `Containerfile`, `.containerignore`, `deploy/helm/gpu-ttv/`, `deploy/gpu-cluster-rbac/`, `offline/`, `.gitlab-ci.yml`, `docs/dry-run-review.md`.

## Decision

### Image

**One image runs both entry points:** `ttv-engine`, the default command, and `ttv-pricing`. Until 2026-11-25 it also ran `ttv-collector` (ADR-0008).

**The base images are pinned by multi-arch index digest:** `python:3.12-slim` (3.12.16-slim-trixie) and `uv` 0.13.6 (the build stage only). References carry no tag next to the digest, because skopeo refuses `name:tag@digest` (seen 2026-10-31) and container runtimes differ on it. The tags live in `offline/images.lock`.

**Dependencies come from `uv.lock`'s hashes, not from `uv sync`.**
- The build exports the runtime requirements with their hashes (`uv export --frozen --no-dev`).
- It installs them with `uv pip install --require-hashes --only-binary :all:`, either from `PIP_INDEX_URL` (the internal mirror) or from `offline/wheelhouse/`.
- `uv sync --frozen` downloads the URLs recorded in `uv.lock` (files.pythonhosted.org) whatever index is configured. With `UV_DEFAULT_INDEX` pointing at an unreachable host it still succeeded from PyPI (checked 2026-10-31), so it cannot be redirected to a mirror.
- Wheels only: nothing is compiled, and no build backend is needed offline.

**The project runs from `/app/src`.**
- `store.MIGRATIONS` resolves `migrations/` relative to the source tree. A wheel installed into site-packages would not find it.
- A `.pth` file puts `/app/src` on the path. The console scripts are generated from `[project.scripts]`, so they cannot drift from `pyproject.toml`.
- `migrations/` and `config/` (examples, the GPU instance map and the pricing snapshots) are copied in.

**Runtime hardening:**
- `USER 1001`, numeric so `runAsNonRoot` can be verified.
- Files stay root-owned and world-readable: any UID can run them and none can change them. OpenShift's arbitrary UIDs work.
- `HOME=/tmp` and `PYTHONDONTWRITEBYTECODE=1`, with bytecode precompiled, so the root filesystem can be read-only.
- Nothing is fetched at runtime: prices are offline snapshots (ADR-0003).

**`.containerignore` is an allow-list** (`src`, `migrations`, `config`, `offline`, `pyproject.toml`, `uv.lock`), so `.env`, `CLAUDE.local.md`, `.claude/` and `.git` never reach a build.

### Helm chart `deploy/helm/gpu-ttv`

**The engine Deployment:**
- **1 replica by default.** Replicas share the Postgres advisory lock (ADR-0001), so more are safe.
- **`strategy: Recreate`.** A new pod waits for the old pod's lock, so a rolling update could never become ready.
- **Probes:**
  - `startupProbe` on `/healthz` with a long window (1 h by default). A replica waiting for the lock serves no HTTP yet (`main.py` takes the lock before starting the API), and the startup probe keeps liveness from killing it.
  - `livenessProbe` on `/healthz`: 503 when the scan loop made no progress for `TTV_LIVENESS_STALL_AFTER` (30 min by default, at least two scan intervals), so the kubelet restarts a stuck engine.
  - `readinessProbe` on `/readyz`: 503 until the first scan, when the last scan failed or is three intervals old, and while the loop waits for Postgres or for the leader lock.
- **Service and ServiceMonitor.** The Service serves the API and `/metrics`. The ServiceMonitor is optional and scrapes `/metrics/`, because `/metrics` answers 307 to `/metrics/` (the ASGI mount, seen 2026-10-31).

**No collector workload.** Until 2026-11-25 the chart also rendered a collector Deployment when `collector.managers` listed a manager. It was removed with the collector (ADR-0008).

**Configuration:**
- The policy and clusters files are ConfigMaps. A checksum annotation restarts the engine when one changes, because it reads them only at startup.
- The policy defaults to `config/policy.example.yaml`, and `NOTES.txt` warns when it is used.
- `clusters` entries get `token_file` and `ca_bundle` from the Secret each one names (`tokenSecret`, keys `token` and `ca.crt`), which matches the RBAC chart's token Secret.
- `thanos_insecure_skip_tls_verify: true` on a `clusters` entry skips TLS verification of that cluster's Thanos route only, for a route certificate that has expired (added 2026-11-25 at the user's request). It is off by default, as AGENT.md §15 asks: disabled verification is never a default convenience. The chart then adds no Thanos CA and refuses `thanosCaKey` or `thanos_ca_bundle` with it, and the engine logs `thanos.tls_verification_disabled` at start. The reader token is sent to an unverified endpoint while it is on, so renew the route certificate and turn it off again.
- The chart fails at render time when a cluster is not in the policy's `target_clusters`, when the digest is not `sha256:<64 hex>`, when the policy still names `PRE_PROVISIONING` (the engine refuses such a policy too), or when the values still have a `collector:` section (chart 0.2.0, ADR-0008).

**Secrets are referenced by name only:** `database.existingSecret` (the DSN), `serverscan.tokenSecret` and `clusters[].tokenSecret`. They are mounted read-only with mode 0440. The chart contains no Secret object, and no manager credentials exist any more.

**Settings:**
- `TTV_DRY_RUN` comes only from `dryRun`, which defaults to `true` (§20.6) and must be a boolean.
- Other scalars go under `settings`. `values.schema.json` lists the 10 settings the chart leaves open and refuses any other key, including `TTV_DRY_RUN`, so a typo or a bypass fails the render.
- `tests/test_helm_charts.py` checks that the open settings plus the 10 the chart sets itself are exactly `ttv.config.Settings`.

**Pods:**
- `runAsNonRoot`, `RuntimeDefault` seccomp, no privilege escalation, all capabilities dropped, a read-only root filesystem with an emptyDir `/tmp`.
- `automountServiceAccountToken: false`. The pods never call their own cluster's API, so the chart has no RBAC.
- Resources: requests and limits are set. They are provisional: the engine held 72 MB resident after classifying 3,008 sandbox servers.

**Shutdown.** `shareProcessNamespace: true` makes the pause container PID 1.
- As PID 1, Python ignores SIGTERM unless it installs a handler. uvicorn stops serving but re-raises SIGTERM, and that re-raise is ignored, so the scan loop kept running until SIGKILL: 20 s in the lab.
- With an init as PID 1, the engine stopped in 0.3 s.
- A standby engine installs no handler, so the same applies to it.

**NetworkPolicy:**
- Ingress to the engine's port is allowed only from the listed peers (default: user-workload monitoring and the same namespace).
- Egress is not restricted by default, because the destinations (server-scan, kube APIs, Thanos routes, Postgres) are site-specific CIDRs. Since ADR-0008 there is no egress to UCS Central, OpenManage or iDRAC. Setting `networkPolicy.egress` restricts it, and DNS is then added. Resolve each destination from a pod in the gpu-ttv namespace: with split-horizon DNS, pods can get an internal address that a laptop never sees (lab, 2026-10-31).

**Grafana provisioning, for a sidecar-based Grafana:**
- **Opt-in ConfigMaps** with the k8s-sidecar labels `grafana_dashboard`, `grafana_datasource` and `grafana_alert`, rendered from the repo's `grafana/` files. `files/grafana` and `files/policy.example.yaml` are symbolic links into the repo, which Helm follows when it renders and packages the chart, so there is no copy to drift. A test compares every rendered file byte for byte.
- **One ConfigMap per dashboard,** to stay under the 1 MiB object limit. The largest dashboard is 205 KB.
- **Argo CD:** an annotation asks for server-side apply, because client-side apply's last-applied annotation is capped at 256 KiB.
- **The notification policy is optional** (`grafana.alerting.notifications`), because `ttv-notifications.yaml` replaces an organisation's whole policy tree (ADR-0006).

### Cluster RBAC `deploy/gpu-cluster-rbac`

A small chart, installed once per target cluster by its owners (`helm install`, or `helm template | oc apply`).

**The ServiceAccount's ClusterRole:**
- **Verbs** are `get`, `list` and `watch`, fixed in the template; values cannot add others.
- **Built-in kinds:** the approved list (`docs/discovery.md`, 2026-10-28): nodes, pods, namespaces, replicasets, deployments, statefulsets, jobs, and clusterversions for the `cluster_id` check.
- **CRD kinds** (Run:ai, KServe, LeaderWorkerSet, Kubeflow, Knative) come only from `discover-kinds.sh`, which runs `oc api-resources` on that cluster. CRD names are never written by hand (CLAUDE.md), and Run:ai is on some clusters only.
- **Refused resources:** the template refuses secrets, service accounts, OAuth token kinds, subresources (`pods/exec`) and wildcards, the same plurals `sources/kube.py` refuses in code.
- **One fixed subresource (chart 0.2.0, ADR-0009):** `get` on `pods/proxy`, so the engine can read each vLLM pod's `/metrics`. It is written in the template, not built from values, and `podMetrics.enabled: false` removes it (served models then show "No data"). The proxy allows a GET to any port of any pod, which is why it is a separate, documented rule; `sources/pod_metrics.py` only ever sends `GET …/pods/<scheme>:<pod>:<port>/proxy/metrics`.
- **Discovery URLs:** `get` on the API discovery URLs, which most clusters grant to every user anyway.

**The rest:**
- A binding to `cluster-monitoring-view` for the Thanos querier (D11).
- A `kubernetes.io/service-account-token` Secret with no data: the token controller fills it, and the token does not expire.

### Offline delivery `offline/`

- **`images.lock`** holds every third-party image with its index digest and role: the build bases, the CI tools, skopeo, syft, Grafana 12.4.14 (validated, not deployed by the chart) and Postgres 17.11 (CI and the clean-room test, not deployed). Tests check that every pinned reference in the Containerfile and `.gitlab-ci.yml` is in the lock.
- **`mirror-images.sh`** copies each image with `skopeo copy --all --preserve-digests` into skopeo's `dir:` layout and tars it. An OCI archive would be simpler, but it cannot hold a Docker manifest list, which is what Grafana publishes, without changing the digest. It hashes the archive's top-level manifest and stops unless the hash equals the pinned digest. All architectures are copied, because the repo pins index digests; the bundle is therefore larger than a single-architecture one.
- **`import-images.sh --registry <host>`** first verifies `SHA256SUMS`, which needs nothing online and no transparency log. It then unpacks each archive in turn under `$TMPDIR` (so the bundle may stay on read-only media), pushes it to `<host>/<path>:<tag>` and checks that `<host>/<path>@<digest>` resolves. Credentials come from a prior login or `REGISTRY_AUTH_FILE`, never from arguments.
- Both scripts use a skopeo binary when there is one. Otherwise they run the pinned skopeo image under podman; the bundle carries that image as `tools/skopeo.tar`.
- **`build-wheelhouse.sh`** runs `pip download --require-hashes --only-binary=:all:` inside the pinned Python image, so markers evaluate as Linux, for a chosen architecture. The wheels seed the internal Python mirror, or `offline/wheelhouse/` for a mirror-less build.
- **`sbom.sh`** writes a CycloneDX SBOM of the Python dependencies (`uv export --format cyclonedx1.5`, always) and an SPDX SBOM of each given image archive with syft (binary, else the pinned image).
- **`make-bundle.sh`** assembles the images, wheelhouse, both packaged charts, a `git archive` of the source, the SBOMs, the scripts, `tools/skopeo.tar` and `SHA256SUMS`. With `--image`, it also adds a gpu-ttv image built on the connected side, records its digest and writes `charts/values-image.yaml`.

### CI

`.gitlab-ci.yml` is for the internal GitLab:
- **`gate`:** ruff, ruff format, ty and pytest with a Postgres service. It uses `helm` copied from the helm image, so the chart tests run there too.
- **`charts`:** lint and template of both charts.
- **`build-image`:** buildah, with the Containerfile's base digests rehomed to `INTERNAL_REGISTRY` so the digests are written once, and dependencies from `PIP_INDEX_URL`. It pushes on the default branch and on tags, and exports `IMAGE_DIGEST`.
- **`sbom`:** syft on the pushed digest.
- **`chart-package`** (tags): the packaged charts and `values-image.yaml`.

Every job image is an internal-registry reference by locked digest.

On GitHub, `.github/workflows/ci.yml` runs the same gate. `.github/workflows/release.yml` runs on a `vX.Y.Z` tag:
- it first runs that gate as a reusable workflow, and refuses a tag that differs from the app, chart and `appVersion` versions (a test keeps them and the Containerfile's `VERSION` equal);
- it builds with podman for linux/amd64 and pushes `ghcr.io/<owner>/gpu-ttv:<version>`, recording the digest from `podman push --digestfile`;
- `offline/set-chart-image.sh` points the chart's `values.yaml` at `ghcr.io` and that digest;
- both charts, `values-image.yaml` and `SHA256SUMS` are attached to a GitHub Release.

Until v0.3.0 the release also built the offline bundle (`make-bundle.sh --image ghcr.io/…@<digest>`, split into parts under 2 GiB). The user removed it on 2026-11-26 ("I only retrieve the gpu-ttv image"): it took most of the release's 30 minutes. `make-bundle.sh` still builds one by hand, with the same digest check.

Every action is pinned by commit (tested). The package is public, so pulling needs no token. Inside an air gap nothing comes from GHCR directly: the image is copied in by digest, or a hand-built bundle carries everything.

### Losing Postgres

Before 2026-12-19 the engine opened one connection at startup and never replaced it. When Postgres dropped it, every scan failed on the dead connection. `/readyz` turned 503, but readiness never restarts a pod, and `/healthz` always answered 200. So the engine ran on without scanning until someone restarted it.

**The connection:**
- Unless `TTV_DATABASE_URL` sets them, the engine adds `connect_timeout=10`, TCP keepalives (30 s idle, then 3 probes 10 s apart) and `tcp_user_timeout=60000`. A dead connection then fails within about a minute instead of hanging. The keepalives also keep an idle connection open through firewalls between scans.

**Reconnecting, in the scan loop (`main.py`):**
- Before each scan, and right after a scan that crashed, the loop checks the connection with `SELECT 1`. It waits 10 s for the answer, plus a few seconds while psycopg cancels the query: 15 s against a frozen Postgres 17 container on 2026-12-19.
- If the check fails, it opens a new connection and takes the leader lock again. It retries after 1, 2, 4… s, up to 60 s, until both work, and logs `db.disconnected`, `db.reconnect_failed` and `db.reconnected`.
- The leader lock is a session lock, so it does not move to the new connection. Postgres can keep the lost session, and its lock, until it notices the peer is gone, which takes hours with default server keepalives. The engine ends that session itself (`pg_terminate_backend`), but only the session it recorded when it took the lock, matched by pid and start time. Ending a session of the same role needs no superuser. Another engine's session is never ended. If another engine holds the lock, this one waits as a standby.

**The probes:**
- `/readyz` is 503 while the loop waits, with the reason (`database unavailable`, or `another engine holds the leader lock`) and since when.
- Every reconnect attempt counts as progress, so liveness does not restart the engine during a Postgres outage. A restart could not bring Postgres back, and the restarted engine would only wait for it again. Liveness fails only when the loop itself is stuck.

### `GET /decisions`

A read-only endpoint that lists the last scan's buckets per asset, filterable by category and reason. The dry run writes no ledger, so without it the §20.12 spot check of 10 assets across all categories would have no list to sample from (`docs/dry-run-review.md`).

## Consequences

**Install decisions left to the user:**
- the internal registry host;
- the namespace;
- the Postgres the ledger lives in (I4: the chart deploys none);
- how Grafana is run: a sidecar-based Grafana, a direct mount of `grafana/`, or the Grafana Operator, which would need `GrafanaDashboard` objects the chart does not render;
- egress CIDRs;
- whether to expose `/explain` beyond `port-forward`. The API has no authentication, so it needs an authenticating proxy first.

**Things the build and CI depend on:**
- The GitLab runner must be able to run buildah. `vfs` plus `chroot` isolation usually needs a privileged or `anyuid` runner on OpenShift.
- The internal Python mirror's CA must be trusted by the build image.

**Open limits:**
- **Untested installs.** The chart was rendered and linted, never installed. The §15 clean-room install test and the §20.6 dry run remain to be run on site. The import script was tested only against a stub skopeo, never against a registry.
- **SIGTERM handling.** A follow-up could add a handler in `main.py`; `shareProcessNamespace` would then be unnecessary.
- **The standby engine serves no HTTP while it waits for the lock.** That is why the startup probe exists. Serving `/healthz` while waiting would let the startup window shrink.
