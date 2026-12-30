{{/*
Helpers for the lakeside-mutual chart.

Resource names are the plain service names from docs/ARCHITECTURE.md §1 (no release prefix),
because the services address each other by those names (http://customer-core:8110, ...).
Install one release per namespace.

Most helpers take a context dict: (dict "root" $ "name" "<service-name>" ...).
*/}}

{{- define "lakeside.imageTag" -}}
{{- .Values.global.image.tag | default "latest" | toString -}}
{{- end -}}

{{/* APP_VERSION / DT_RELEASE_VERSION / app.kubernetes.io/version */}}
{{- define "lakeside.appVersion" -}}
{{- $tag := include "lakeside.imageTag" . -}}
{{- if .Values.global.appVersion -}}
{{- .Values.global.appVersion -}}
{{- else if eq $tag "latest" -}}
{{- .Chart.AppVersion -}}
{{- else -}}
{{- $tag -}}
{{- end -}}
{{- end -}}

{{/* (dict "root" $ "name" "x" "svc" .Values.x) */}}
{{- define "lakeside.image" -}}
{{- $g := .root.Values.global.image -}}
{{- $img := .svc.image | default dict -}}
{{- $repo := $img.repository | default (printf "%s/%s" (trimSuffix "/" $g.registry) .name) -}}
{{- $tag := $img.tag | default (include "lakeside.imageTag" .root) | toString -}}
{{- printf "%s:%s" $repo $tag -}}
{{- end -}}

{{- define "lakeside.imagePullPolicy" -}}
{{- $img := .svc.image | default dict -}}
{{- $img.pullPolicy | default .root.Values.global.image.pullPolicy | default "IfNotPresent" -}}
{{- end -}}

{{- define "lakeside.selectorLabels" -}}
app.kubernetes.io/name: {{ .name }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
{{- end -}}

{{- define "lakeside.labels" -}}
{{ include "lakeside.selectorLabels" . }}
app.kubernetes.io/version: {{ include "lakeside.appVersion" .root | trunc 63 | quote }}
app.kubernetes.io/part-of: lakeside-mutual
app.kubernetes.io/managed-by: {{ .root.Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .root.Chart.Name .root.Chart.Version | replace "+" "_" | trunc 63 }}
{{- with .component }}
app.kubernetes.io/component: {{ . }}
{{- end }}
{{- end -}}

{{/* Secret holding DT_ENV_URL / DT_API_TOKEN (/ OTEL_COLLECTOR_HEADERS). */}}
{{- define "lakeside.dynatraceSecretName" -}}
{{- .Values.dynatrace.existingSecret | default "lakeside-mutual-dynatrace" -}}
{{- end -}}

{{/* Secret holding the database password. */}}
{{- define "lakeside.dbSecretName" -}}
{{- .Values.database.existingSecret | default "lakeside-mutual-db" -}}
{{- end -}}

{{- define "lakeside.dbSecretKey" -}}
{{- .Values.database.passwordKey | default "DB_PASSWORD" -}}
{{- end -}}

{{- define "lakeside.dbHost" -}}
{{- if .Values.postgres.enabled -}}
postgres
{{- else -}}
{{- required "externalDatabase.host is required when postgres.enabled=false" .Values.externalDatabase.host -}}
{{- end -}}
{{- end -}}

{{- define "lakeside.dbPort" -}}
{{- if .Values.postgres.enabled -}}
5432
{{- else -}}
{{- .Values.externalDatabase.port | default 5432 -}}
{{- end -}}
{{- end -}}

{{/*
Environment as YAML (always quoted strings), parsed with fromYaml by the service templates.
*/}}

{{/* Release/version metadata: every pod. (dict "root" $ "name" "x") */}}
{{- define "lakeside.env.meta" -}}
{{- $g := .root.Values.global -}}
{{- $ver := include "lakeside.appVersion" .root -}}
APP_VERSION: {{ $ver | quote }}
DEPLOYMENT_ENV: {{ $g.deploymentEnv | default "demo" | quote }}
LOG_FORMAT: {{ $g.logFormat | default "json" | quote }}
DT_TAGS: {{ printf "dt-insurance-demo-service=%s" .name | quote }}
DT_RELEASE_VERSION: {{ $ver | quote }}
DT_RELEASE_PRODUCT: "lakeside-mutual"
DT_RELEASE_STAGE: {{ $g.releaseStage | default $g.deploymentEnv | default "demo" | quote }}
{{- end -}}

{{/* Dynatrace/OTel/flag variables (§6.1, §5.2): every backend. */}}
{{- define "lakeside.env.backend" -}}
{{- $v := .root.Values -}}
{{ include "lakeside.env.meta" . }}
OTEL_SERVICE_NAME: {{ .name | quote }}
OTEL_EXPORT_TARGET: {{ $v.otel.exportTarget | default "auto" | quote }}
OTEL_COLLECTOR_ENDPOINT: {{ $v.otel.collectorEndpoint | default "" | quote }}
OTEL_COLLECTOR_PROTOCOL: {{ $v.otel.collectorProtocol | default "http/protobuf" | quote }}
OTEL_COLLECTOR_METRICS_TEMPORALITY: {{ $v.otel.collectorMetricsTemporality | default "" | quote }}
OTEL_AUTO_INSTRUMENTATION: {{ $v.otel.autoInstrumentation | toString | quote }}
FLAG_SERVICE_URL: "http://feature-flag-service:8200"
FLAG_POLL_INTERVAL_SECONDS: {{ $v.featureFlagService.pollIntervalSeconds | default 5 | toString | quote }}
{{- end -}}

{{/* Database connection (minus the password). (dict "root" $ "dbName" "claims") */}}
{{- define "lakeside.env.db" -}}
DB_HOST: {{ include "lakeside.dbHost" .root | quote }}
DB_PORT: {{ include "lakeside.dbPort" .root | quote }}
DB_USER: {{ .root.Values.database.username | default "lakeside" | quote }}
DB_NAME: {{ .dbName | quote }}
{{- end -}}

{{/* Upstream Spring Boot backends. (dict "root" $ "name" "x" "dbName" "y") */}}
{{- define "lakeside.env.java" -}}
{{- $v := .root.Values -}}
{{ include "lakeside.env.backend" . }}
{{ include "lakeside.env.db" . }}
SPRING_PROFILES_ACTIVE: {{ $v.java.springProfilesActive | default "postgres" | quote }}
CUSTOMERCORE_BASEURL: "http://customer-core:8110"
SPRING_BOOT_ADMIN_CLIENT_URL: "http://spring-boot-admin:9000"
SPRING_BOOT_ADMIN_CLIENT_ENABLED: {{ $v.springBootAdmin.enabled | toString | quote }}
{{- range $k, $val := $v.java.extraEnv }}
{{ $k }}: {{ $val | toString | quote }}
{{- end }}
{{- end -}}

{{/*
lakeside.workload renders ConfigMap <name>-env, Deployment <name> and (unless noService) Service <name>.

Context dict:
  root       $
  name       service name (§1)
  svc        values block of the service (enabled, replicas, image, resources, extraEnv, probes, ...)
  env        dict of non-secret env vars (ConfigMap)
  ports      list of (dict "name" "http" "port" 8110)
  probeType  java | http | tcp | nginx | none
  healthPath path for http/java/nginx probes
  dtSecret   true: inject DT_ENV_URL / DT_API_TOKEN / OTEL_COLLECTOR_HEADERS from the Dynatrace Secret
  db         true: inject DB_PASSWORD from the database Secret
  component  app.kubernetes.io/component
  noService  true: caller renders its own Service
  volumes / volumeMounts   optional lists
  extraPodSpec             optional dict merged into the pod spec (e.g. shm)
*/}}
{{- define "lakeside.workload" -}}
{{- $root := .root -}}
{{- $g := $root.Values.global -}}
{{- $svc := .svc -}}
{{- $name := .name -}}
{{- $env := mergeOverwrite (dict) .env ($svc.extraEnv | default dict) -}}
{{- $probeType := .probeType | default "http" -}}
{{- $health := .healthPath | default "/health" -}}
{{- $mainPort := 0 -}}
{{- if .ports -}}
{{- $mainPort = (first .ports).port -}}
{{- end -}}
{{- $podAnnotations := mergeOverwrite (dict) ($g.podAnnotations | default dict) ($svc.podAnnotations | default dict) -}}
apiVersion: v1
kind: ConfigMap
metadata:
  name: {{ $name }}-env
  labels:
    {{- include "lakeside.labels" . | nindent 4 }}
data:
{{- range $k, $v := $env }}
{{- if and (not (kindIs "invalid" $v)) (ne (toString $v) "") }}
  {{ $k }}: {{ $v | toString | quote }}
{{- end }}
{{- end }}
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: {{ $name }}
  labels:
    {{- include "lakeside.labels" . | nindent 4 }}
spec:
  replicas: {{ $svc.replicas | default 1 }}
  revisionHistoryLimit: 3
  selector:
    matchLabels:
      {{- include "lakeside.selectorLabels" . | nindent 6 }}
  {{- with $svc.strategy }}
  strategy:
    {{- toYaml . | nindent 4 }}
  {{- end }}
  template:
    metadata:
      labels:
        {{- include "lakeside.labels" . | nindent 8 }}
        {{- with $g.podLabels }}
        {{- toYaml . | nindent 8 }}
        {{- end }}
      annotations:
        checksum/env: {{ toJson $env | sha256sum }}
        {{- if $g.dynatraceMetadataAnnotations }}
        metadata.dynatrace.com/service.name: {{ $name | quote }}
        metadata.dynatrace.com/service.namespace: "lakeside-mutual"
        metadata.dynatrace.com/service.version: {{ include "lakeside.appVersion" $root | quote }}
        metadata.dynatrace.com/deployment.environment: {{ $g.deploymentEnv | default "demo" | quote }}
        {{- end }}
        {{- with $podAnnotations }}
        {{- toYaml . | nindent 8 }}
        {{- end }}
    spec:
      {{- with $g.image.pullSecrets }}
      imagePullSecrets:
        {{- toYaml . | nindent 8 }}
      {{- end }}
      {{- with ($svc.podSecurityContext | default $g.podSecurityContext) }}
      securityContext:
        {{- toYaml . | nindent 8 }}
      {{- end }}
      {{- with ($svc.nodeSelector | default $g.nodeSelector) }}
      nodeSelector:
        {{- toYaml . | nindent 8 }}
      {{- end }}
      {{- with ($svc.tolerations | default $g.tolerations) }}
      tolerations:
        {{- toYaml . | nindent 8 }}
      {{- end }}
      {{- with ($svc.affinity | default $g.affinity) }}
      affinity:
        {{- toYaml . | nindent 8 }}
      {{- end }}
      {{- with .extraPodSpec }}
      {{- toYaml . | nindent 6 }}
      {{- end }}
      terminationGracePeriodSeconds: {{ $svc.terminationGracePeriodSeconds | default 30 }}
      containers:
        - name: {{ $name }}
          image: {{ include "lakeside.image" . | quote }}
          imagePullPolicy: {{ include "lakeside.imagePullPolicy" . }}
          {{- with .ports }}
          ports:
            {{- range . }}
            - name: {{ .name }}
              containerPort: {{ .port }}
              protocol: TCP
            {{- end }}
          {{- end }}
          envFrom:
            - configMapRef:
                name: {{ $name }}-env
          env:
            - name: POD_NAME
              valueFrom:
                fieldRef:
                  fieldPath: metadata.name
            - name: POD_NAMESPACE
              valueFrom:
                fieldRef:
                  fieldPath: metadata.namespace
            - name: NODE_NAME
              valueFrom:
                fieldRef:
                  fieldPath: spec.nodeName
            {{- if .dtSecret }}
            - name: DT_ENV_URL
              valueFrom:
                secretKeyRef:
                  name: {{ include "lakeside.dynatraceSecretName" $root }}
                  key: DT_ENV_URL
                  optional: true
            - name: DT_API_TOKEN
              valueFrom:
                secretKeyRef:
                  name: {{ include "lakeside.dynatraceSecretName" $root }}
                  key: DT_API_TOKEN
                  optional: true
            - name: DT_API_TOKEN_TYPE
              valueFrom:
                secretKeyRef:
                  name: {{ include "lakeside.dynatraceSecretName" $root }}
                  key: DT_API_TOKEN_TYPE
                  optional: true
            - name: OTEL_COLLECTOR_HEADERS
              valueFrom:
                secretKeyRef:
                  name: {{ include "lakeside.dynatraceSecretName" $root }}
                  key: OTEL_COLLECTOR_HEADERS
                  optional: true
            {{- if $root.Values.otel.k8sResourceAttributes }}
            - name: OTEL_RESOURCE_ATTRIBUTES
              value: "k8s.pod.name=$(POD_NAME),k8s.namespace.name=$(POD_NAMESPACE),k8s.node.name=$(NODE_NAME),k8s.deployment.name={{ $name }}"
            {{- end }}
            {{- end }}
            {{- if .db }}
            - name: DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: {{ include "lakeside.dbSecretName" $root }}
                  key: {{ include "lakeside.dbSecretKey" $root }}
            {{- end }}
          {{- if $svc.startupProbe }}
          startupProbe:
            {{- toYaml $svc.startupProbe | nindent 12 }}
          {{- else if eq $probeType "java" }}
          startupProbe:
            httpGet:
              path: {{ $health }}
              port: {{ $mainPort }}
            periodSeconds: 10
            timeoutSeconds: 5
            failureThreshold: 36
          {{- end }}
          {{- if $svc.readinessProbe }}
          readinessProbe:
            {{- toYaml $svc.readinessProbe | nindent 12 }}
          {{- else if has $probeType (list "java" "http" "nginx") }}
          readinessProbe:
            httpGet:
              path: {{ $health }}
              port: {{ $mainPort }}
            periodSeconds: 10
            timeoutSeconds: 5
            failureThreshold: 3
          {{- else if eq $probeType "tcp" }}
          readinessProbe:
            tcpSocket:
              port: {{ $mainPort }}
            periodSeconds: 10
            failureThreshold: 3
          {{- end }}
          {{- if $svc.livenessProbe }}
          livenessProbe:
            {{- toYaml $svc.livenessProbe | nindent 12 }}
          {{- else if has $probeType (list "java" "tcp") }}
          {{- /* Java: TCP only, so DB/pool problem patterns degrade readiness instead of restarting the pod. */}}
          livenessProbe:
            tcpSocket:
              port: {{ $mainPort }}
            initialDelaySeconds: 30
            periodSeconds: 20
            failureThreshold: 5
          {{- else if has $probeType (list "http" "nginx") }}
          livenessProbe:
            httpGet:
              path: {{ $health }}
              port: {{ $mainPort }}
            initialDelaySeconds: 20
            periodSeconds: 20
            timeoutSeconds: 5
            failureThreshold: 5
          {{- end }}
          {{- with $svc.resources }}
          resources:
            {{- toYaml . | nindent 12 }}
          {{- end }}
          {{- with ($svc.securityContext | default $g.securityContext) }}
          securityContext:
            {{- toYaml . | nindent 12 }}
          {{- end }}
          {{- with .volumeMounts }}
          volumeMounts:
            {{- toYaml . | nindent 12 }}
          {{- end }}
      {{- with .volumes }}
      volumes:
        {{- toYaml . | nindent 8 }}
      {{- end }}
{{- if and .ports (not .noService) }}
---
apiVersion: v1
kind: Service
metadata:
  name: {{ $name }}
  labels:
    {{- include "lakeside.labels" . | nindent 4 }}
spec:
  type: ClusterIP
  selector:
    {{- include "lakeside.selectorLabels" . | nindent 4 }}
  ports:
    {{- range .ports }}
    - name: {{ .name }}
      port: {{ .port }}
      targetPort: {{ .port }}
      protocol: TCP
    {{- end }}
{{- end }}
{{- end -}}

{{/*
Cross-console links (customer-management-frontend <-> policy-management-frontend).
":<port>" means "same host, this port", or the sibling host-routed name (agents. / underwriting.) when the
page is on one without a port (resolved in the browser, src/urls.js); otherwise an absolute or
protocol-relative URL. Override with gateway.links.agents / gateway.links.underwriters.
*/}}
{{- define "lakeside.link" -}}
{{- $gw := .root.Values.gateway -}}
{{- $override := index ($gw.links | default dict) .key -}}
{{- $host := index ($gw.ingress.hosts | default dict) .key -}}
{{- if $override -}}
{{- $override -}}
{{- else if and $gw.ingress.enabled $host -}}
{{- printf "//%s" $host -}}
{{- else if and (eq $gw.service.type "NodePort") (index ($gw.service.nodePorts | default dict) .key) -}}
{{- printf ":%v" (index $gw.service.nodePorts .key) -}}
{{- else -}}
{{- printf ":%v" (index $gw.service.ports .key) -}}
{{- end -}}
{{- end -}}

{{- define "lakeside.link.agents" -}}
{{- include "lakeside.link" (dict "root" . "key" "agents") -}}
{{- end -}}

{{- define "lakeside.link.underwriters" -}}
{{- include "lakeside.link" (dict "root" . "key" "underwriters") -}}
{{- end -}}

{{/* Same SQL as deploy/postgres/init.sql (Helm cannot read files outside the chart). */}}
{{- define "lakeside.initSql" -}}
-- One database per DB-backed service (docs/ARCHITECTURE.md §3). Idempotent.
SELECT format('CREATE DATABASE %I OWNER %I', db, current_user)
FROM unnest(ARRAY[
  'customercore',
  'customermanagement',
  'customerselfservice',
  'policymanagement',
  'claims',
  'billing'
]) AS db
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = db)
\gexec
{{- end -}}

{{/*
In-cluster gateway URLs for the traffic generators. They go through the web-gateway Service, whose
ports (gateway.service.ports, default 80 / 8081) differ from the container ports 8000-8003.
*/}}
{{- define "lakeside.gatewayPortalUrl" -}}
{{- $p := .Values.gateway.service.ports.portal | int -}}
{{- if eq $p 80 }}http://web-gateway{{ else }}http://web-gateway:{{ $p }}{{ end -}}
{{- end -}}

{{- define "lakeside.gatewayAgentsUrl" -}}
http://web-gateway:{{ .Values.gateway.service.ports.agents | int }}
{{- end -}}

{{- define "lakeside.gatewayUnderwritersUrl" -}}
http://web-gateway:{{ .Values.gateway.service.ports.underwriters | int }}
{{- end -}}
