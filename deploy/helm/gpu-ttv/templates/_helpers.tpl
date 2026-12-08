{{/* Names, labels, the policy and clusters files, and render-time checks. */}}

{{- define "gpu-ttv.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "gpu-ttv.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else if contains (include "gpu-ttv.name" .) .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name (include "gpu-ttv.name" .) | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}

{{- define "gpu-ttv.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
app.kubernetes.io/name: {{ include "gpu-ttv.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: gpu-ttv
{{- end -}}

{{/* Selector labels of one component: pass (dict "ctx" $ "component" "engine"). */}}
{{- define "gpu-ttv.selectorLabels" -}}
app.kubernetes.io/name: {{ include "gpu-ttv.name" .ctx }}
app.kubernetes.io/instance: {{ .ctx.Release.Name }}
app.kubernetes.io/component: {{ .component }}
{{- end -}}

{{- define "gpu-ttv.serviceAccountName" -}}
{{- if .Values.serviceAccount.create -}}
{{- default (include "gpu-ttv.fullname" .) .Values.serviceAccount.name -}}
{{- else -}}
{{- default "default" .Values.serviceAccount.name -}}
{{- end -}}
{{- end -}}

{{/* The image, by digest alone (values.schema.json checks its form). */}}
{{- define "gpu-ttv.image" -}}
{{- printf "%s/%s@%s" .Values.image.registry .Values.image.repository .Values.image.digest -}}
{{- end -}}

{{/* The policy file: inline values, else the repo's example (files/policy.example.yaml). */}}
{{- define "gpu-ttv.policy" -}}
{{- if .Values.policy -}}
{{- toYaml .Values.policy -}}
{{- else -}}
{{- .Files.Get "files/policy.example.yaml" -}}
{{- end -}}
{{- end -}}

{{- define "gpu-ttv.clusterDir" -}}
/var/run/secrets/ttv/clusters/{{ . }}
{{- end -}}

{{- define "gpu-ttv.importDir" -}}
/var/run/secrets/ttv/imports/{{ . }}
{{- end -}}

{{/* The Thanos CA of a cluster or import: none when skipping TLS, else its Secret key, else caBundle. */}}
{{- define "gpu-ttv.thanosCa" -}}
{{- if .entry.thanos_insecure_skip_tls_verify -}}
{{- else if .entry.thanosCaKey -}}
{{- printf "%s/%s" .dir .entry.thanosCaKey -}}
{{- else if .ctx.Values.caBundle.configMap -}}
{{- printf "/etc/pki/ttv/%s" .ctx.Values.caBundle.key -}}
{{- end -}}
{{- end -}}

{{/* clusters.yaml: each cluster and import with its files pointing at its mounted Secret (ADR-0012). */}}
{{- define "gpu-ttv.clustersFile" -}}
{{- $out := list -}}
{{- range .Values.clusters -}}
{{- $dir := include "gpu-ttv.clusterDir" .name -}}
{{- $gen := dict "token_file" (printf "%s/%s" $dir (.tokenKey | default "token")) -}}
{{- $caKey := ternary .caKey "ca.crt" (hasKey . "caKey") -}}
{{- if $caKey -}}
{{- $_ := set $gen "ca_bundle" (printf "%s/%s" $dir $caKey) -}}
{{- end -}}
{{- $thanosCa := include "gpu-ttv.thanosCa" (dict "ctx" $ "entry" . "dir" $dir) -}}
{{- if $thanosCa -}}
{{- $_ := set $gen "thanos_ca_bundle" $thanosCa -}}
{{- end -}}
{{- $out = append $out (merge (omit . "tokenSecret" "tokenKey" "caKey" "thanosCaKey") $gen) -}}
{{- end -}}
{{- $file := dict "clusters" $out -}}
{{- $imports := list -}}
{{- range .Values.imports -}}
{{- $dir := include "gpu-ttv.importDir" .network -}}
{{- $gen := dict "token_file" (printf "%s/%s" $dir (.tokenKey | default "token")) -}}
{{- $thanosCa := include "gpu-ttv.thanosCa" (dict "ctx" $ "entry" . "dir" $dir) -}}
{{- if $thanosCa -}}
{{- $_ := set $gen "thanos_ca_bundle" $thanosCa -}}
{{- end -}}
{{- $imports = append $imports (merge (omit . "tokenSecret" "tokenKey" "thanosCaKey") $gen) -}}
{{- end -}}
{{- if $imports -}}
{{- $_ := set $file "imports" $imports -}}
{{- end -}}
{{- toYaml $file -}}
{{- end -}}

{{/* Fail early on what the engine would refuse at startup. */}}
{{- define "gpu-ttv.validate" -}}
{{- $policy := include "gpu-ttv.policy" . | fromYaml -}}
{{- $targets := $policy.target_clusters | default list -}}
{{- range .Values.clusters -}}
{{- if not (has .name $targets) -}}
{{- fail (printf "clusters: %q is not in the policy's target_clusters %v" .name $targets) -}}
{{- end -}}
{{- if and .thanos_insecure_skip_tls_verify (or .thanosCaKey .thanos_ca_bundle) -}}
{{- fail (printf "clusters: %q sets thanos_insecure_skip_tls_verify with a Thanos CA; keep one" .name) -}}
{{- end -}}
{{- end -}}
{{- $own := toString (.Values.settings.TTV_NETWORK | default "") -}}
{{- $seen := dict -}}
{{- range .Values.imports -}}
{{- if not .network -}}
{{- fail "imports: every entry needs network, the sending network's name (ADR-0012)" -}}
{{- end -}}
{{- if not .tokenSecret -}}
{{- fail (printf "imports: %q needs tokenSecret, the Secret with a reader token for its thanos_url" .network) -}}
{{- end -}}
{{- if hasKey $seen .network -}}
{{- fail (printf "imports: network %q is listed twice; keep one entry per network" .network) -}}
{{- end -}}
{{- $_ := set $seen .network true -}}
{{- if and .thanos_insecure_skip_tls_verify .thanosCaKey -}}
{{- fail (printf "imports: %q sets thanos_insecure_skip_tls_verify with thanosCaKey; keep one" .network) -}}
{{- end -}}
{{- if and $own (eq .network $own) -}}
{{- fail (printf "imports: %q is this install's own network (settings.TTV_NETWORK); import only other networks" .network) -}}
{{- end -}}
{{- end -}}
{{- range $k := list "teams" "stage_objectives" -}}
{{- if hasKey (get $policy $k | default dict) "PRE_PROVISIONING" -}}
{{- fail (printf "policy.%s: the DC stage (PRE_PROVISIONING) was removed (ADR-0008); delete it" $k) -}}
{{- end -}}
{{- end -}}
{{- range $s := list "EMPTY" "MACHINE_LEARNING" -}}
{{- if not (get ($policy.teams | default dict) $s) -}}
{{- fail (printf "policy.teams: chart 0.3.0 has five stages (ADR-0009); add %s to teams and stage_objectives" $s) -}}
{{- end -}}
{{- end -}}
{{- range ($policy.serving | default dict).kinds | default list -}}
{{- if hasKey . "counters" -}}
{{- fail "policy.serving.kinds: counters were removed in chart 0.3.0 (ADR-0009); requests are read from each vLLM pod. Delete them" -}}
{{- end -}}
{{- end -}}
{{- range $k := list "productive_kinds" "interactive_priority_classes" "priority_label" -}}
{{- if hasKey ($policy.runai | default dict) $k -}}
{{- fail (printf "policy.runai.%s was removed in chart 0.3.0 (ADR-0009): every Run:ai workload is Machine Learning" $k) -}}
{{- end -}}
{{- end -}}
{{- if hasKey .Values "collector" -}}
{{- fail "collector: the collector was removed in chart 0.2.0 (ADR-0008); delete this section from your values" -}}
{{- end -}}
{{- $nets := .Values.grafana.networks -}}
{{- if eq (index $nets 0) (index $nets 1) -}}
{{- fail (printf "grafana.networks: the two networks need different names, both are %q (ADR-0010)" (index $nets 0)) -}}
{{- end -}}
{{- $r := .Values.report -}}
{{- if $r.enabled -}}
{{- if not .Values.database.existingSecret -}}
{{- fail "report.enabled needs database.existingSecret: the report reads the ledger (ADR-0014)" -}}
{{- end -}}
{{- if not (hasPrefix "https://" ($r.mail.url | default "")) -}}
{{- fail "report.mail.url: the mail API's https URL, e.g. https://<mail-api-host>/mail/send" -}}
{{- end -}}
{{- if not $r.mail.from -}}
{{- fail "report.mail.from: the sender address the API key is registered with" -}}
{{- end -}}
{{- if not $r.mail.recipients -}}
{{- fail "report.mail.recipients: list at least one address" -}}
{{- end -}}
{{- if or (not $r.mail.apiKeySecret) (not $r.mail.caConfigMap) -}}
{{- fail "report.mail: apiKeySecret (the API key) and caConfigMap (the API's CA chain) name existing objects" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/* The report's settings file (ADR-0014); file paths match the CronJob's mounts. */}}
{{- define "gpu-ttv.reportFile" -}}
{{- $r := .Values.report -}}
{{- $scope := dict "cluster_pattern" $r.scope.clusterPattern "test_cluster_pattern" $r.scope.testClusterPattern "test_workload_pattern" $r.scope.testWorkloadPattern "underutilized_reasons" $r.scope.underutilizedReasons -}}
{{- if $r.scope.label -}}
{{- $_ := set $scope "label" $r.scope.label -}}
{{- end -}}
{{- $mail := dict "url" $r.mail.url "from" $r.mail.from "recipients" $r.mail.recipients "api_key_file" "/var/run/secrets/ttv/report-mail/api-key" "ca_file" "/etc/pki/ttv-report-mail/ca.pem" "timeout_seconds" $r.mail.timeoutSeconds -}}
{{- $file := dict "timezone" $r.timeZone "layout" ($r.layout | default "brief") "theme" ($r.theme | default "dark") "networks" .Values.grafana.networks "scope" $scope "mail" $mail -}}
{{- if $r.grafanaUrl -}}
{{- $_ := set $file "grafana_url" $r.grafanaUrl -}}
{{- end -}}
{{- toYaml $file -}}
{{- end -}}

{{/* Restart the engine when a file it reads only at startup changes. */}}
{{- define "gpu-ttv.engineChecksum" -}}
{{- list (include "gpu-ttv.policy" .) (include "gpu-ttv.clustersFile" .) | join "\n---\n" | sha256sum -}}
{{- end -}}

{{/* Grafana provisioning namespace: the sidecar's, else the release's. */}}
{{- define "gpu-ttv.grafanaNamespace" -}}
{{- .Values.grafana.namespace | default .Release.Namespace -}}
{{- end -}}
