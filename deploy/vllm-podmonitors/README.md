# gpu-ttv-podmonitors

Optional PodMonitors for the vLLM pods on one target cluster (ADR-0009, amendment 0.12.0).

gpu-ttv does not need them: it reads each vLLM pod's `/metrics` through the API server, whatever the model owners deploy. With them, OpenShift user-workload monitoring also keeps the vLLM metrics every 30 seconds, so the owners can graph their own traffic, and Prometheus copes with counters that reset when a pod restarts.

```bash
helm upgrade --install gpu-ttv-podmonitors gpu-ttv-podmonitors-<version>.tgz \
  --set 'namespaces={team-a,team-b}'
```

- One PodMonitor per namespace: user-workload monitoring scrapes only a monitor's own namespace. A namespace labelled `openshift.io/user-monitoring=false` is not scraped.
- The default selector matches KServe LLMInferenceService workload pods (`app.kubernetes.io/part-of: llminferenceservice`) on port 8000. For other kinds, add an entry under `selectors`. A LeaderWorkerSet or StatefulSet needs its own labels, and only the leader pods serve the API.
- An integer `port` renders `portNumber`, which needs a Prometheus Operator that knows that field; on an older one, name the container port and give the name instead.
- NetworkPolicies in the model namespaces must let `openshift-user-workload-monitoring` reach the vLLM port.
- Evidence: `fixture-tested` (`helm template`); not yet tried on a cluster.
