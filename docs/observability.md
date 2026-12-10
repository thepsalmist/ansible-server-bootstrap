# Observability

## What the role does

1. Creates the `observability` Docker network (`observability_subnet`),
   outside Compose, so Dokku apps can join it and `docker compose down`
   can't remove it while they're attached.
2. Writes a Compose project to `/opt/observability` and starts it:

   | Service | Purpose |
   |---|---|
   | Prometheus | Metrics, kept for `observability_prometheus_retention` |
   | Loki | Logs, kept for `observability_loki_retention` |
   | Tempo | Traces, kept for `observability_tempo_retention` |
   | Alloy | Ships container logs, Dokku's nginx access logs, its Let's Encrypt renewal log, `/var/log/fail2ban.log` and the journal units in `observability_journal_units`. Receives apps' OTLP traces and metrics and forwards them to Tempo and Prometheus |
   | node-exporter | Host metrics |
   | cAdvisor | Per-container CPU, memory and network |
   | blackbox-exporter | Probes `https://<domain>/healthz` for every domain of a Dokku app with its proxy on |

   A service restarts when its config file changes.
3. Reads the Dokku apps and their domains on every run and writes them
   to the probe list. Run the role again after adding an app or a domain.
   Apps with their proxy off (`dokku proxy:disable`), such as a private
   API, get no probe: nothing serves their default domain, so a probe would
   only fail. Their Health check and Certificate panels read No data, as
   their Traffic row does.
4. Defines a `dokku_json` nginx log format and makes it Dokku's global
   access log format, so every app's access log is one JSON object per
   request: status, path (without the query string), `request_time` and
   upstream time.

Nothing is published on the host except node-exporter, which listens on
the network's gateway address (`observability_gateway:9100`). One ufw rule
lets the network reach it. Alloy's OTLP ports, 4317 (gRPC) and 4318 (HTTP),
are only reachable on the `observability` network.

## Grafana

Set `observability_grafana_domain` and `observability_grafana_admin_password`
in `group_vars/all.yml` and the role deploys Grafana as the Dokku app
`grafana`:

- `git:from-image grafana/grafana:<observability_grafana_version>`. Bumping
  the version redeploys it.
- Data in `/var/lib/dokku/data/storage/grafana`, so users and settings
  survive rebuilds and upgrades.
- Datasources (Prometheus as the default, Loki, Tempo) and dashboards come
  from `/opt/observability/grafana`, mounted read-only. They can't be edited in
  the UI; change them here and re-run. Dashboards are in two folders:

  | Folder | Dashboard | Shows |
  |---|---|---|
  | Overview | Server (the home page) | CPU, memory, disk and load at a glance, then host graphs and the busiest containers |
  | Overview | Apps | Per app: health check, certificate, requests and server errors, processes reporting; requests and p95 response time by page, and other requests, from the app's metrics; background jobs: failed jobs, queue depth, runs by task and a table of tasks; the app's own section, if it has one; requests by status and response time from nginx; containers; log lines by level and logs. nginx figures exclude health-check probes |
  | Details | Server details (Node Exporter Full) | Every host metric, from grafana.com |

  Each has a Dashboards link to the others. The overviews' JSON is in
  `roles/observability/files/dashboards/Overview/`, and each app's own
  section in `roles/observability/files/dashboards/apps/`.
- A JSON log line with a `trace_id` field gets a View trace link to Tempo,
  and a trace links to its logs: the `app` matching the trace's
  `service.name`, filtered on the trace ID.
- The domain, `http:80:3000`, and Let's Encrypt when
  `dokku_letsencrypt_email` is set. The DNS record has to point at the
  server before the first run, or the certificate request fails.
- Sign-up and anonymous access off. After five wrong passwords in a row,
  Grafana blocks that user for five minutes, and a fail2ban jail bans an
  address after five failed logins in ten minutes, for an hour.

Keep the password out of plain text with
`ansible-vault encrypt_string --name observability_grafana_admin_password`
and run with `--ask-vault-pass`.

The admin password only applies when Grafana first creates its database.
To change it afterwards:

```bash
dokku enter grafana web grafana cli admin reset-admin-password '<new password>'
```

then update the variable to match.

### Alerts

Set `observability_grafana_telegram_bot_token` and
`observability_grafana_telegram_chat_id` and the role provisions Grafana's
alerting from `roles/observability/templates/grafana-alerting.yaml`: a
Telegram contact point, a notification policy that groups alerts by
`alertname` and `app` and sends them there, and the rules in the Alerts
folder. Like the dashboards, they can't be edited in the UI. Without a token
the role writes no alerting at all.

To get the two values, create a bot with @BotFather, send it a message, and
read the chat's `id` from `https://api.telegram.org/bot<token>/getUpdates`.
Vault the token like the admin password.

Rules that read a value per app, such as `app` or `instance`, cover new apps
without new rules. A rule with no data, such as no failed jobs, stays quiet.

| Rule | Fires when |
|---|---|
| Disk over 80% | A filesystem has been more than 80% full for 5 minutes |
| Memory over 90% | Memory has been more than 90% used for 10 minutes |
| Scrape target down | Prometheus has failed to scrape a target for 5 minutes |
| Container OOM kill | The kernel killed a process in an app's container for running out of memory |
| Container restart loop | One of an app's containers started more than twice in 15 minutes |
| Health check failing | An app's `/healthz` probe has failed for 3 minutes |
| Server errors over 5% | More than 5% of an app's requests through nginx got a 5xx, for 5 minutes. Apps with fewer than 20 requests in 5 minutes are skipped, and health-check probes are excluded |
| Slow responses | An app's p95 `request_time` through nginx has been over 2 seconds for 5 minutes, with the same skips |
| Certificate renewal failed | Dokku's daily `letsencrypt:auto-renew` cron job logged that one or more apps failed to renew, in `/var/log/dokku/letsencrypt.log`. Stays firing until a later run succeeds |
| Task failing | A background task failed 3 or more times in the last hour without succeeding once, from `*_jobs_total`. Apps retry failed jobs and count each failed attempt, so one failure that a retry fixes stays quiet |
| Kandili fetch_notices failing | `fetch_notices` failed twice within 75 minutes: two hourly runs in a row |
| Kandili notice failed | `kandili_notices_total{status="failed"}` went up |
| Kandili fetch_notices silent | No successful `fetch_notices` in 3 hours, checked 06:00–20:00 UTC (09:00–23:00 EAT). A worker that exports nothing reads as none |
| Milemind AI cost | `milemind-api`'s AI calls cost more than `observability_milemind_ai_cost_alert_usd` (USD) over the last 24 hours, summed across processes. Checked every 5 minutes |

Kandili's rules match its job counter by name ending like the Jobs
row does, so they keep working once the job metrics are renamed to
`procrastinate_jobs_total`.

#### Dead-man's switch

Grafana can't report the server being down. Set
`observability_healthchecks_ping_url` to a healthchecks.io check's ping URL
and the role adds a Watchdog rule that is always firing, sent only to that
URL every 5 minutes. Give the check a period of 5 minutes and a grace time
of 10, and connect it to the same Telegram chat: when the pings stop,
healthchecks.io alerts there. Vault the URL; anyone with it can ping the
check.

## Labels

Logs:

| Label | Value |
|---|---|
| `job` | `docker`, `nginx`, `journal`, `fail2ban` or `letsencrypt` |
| `app`, `process_type` | From Dokku's container labels, and `app` from the nginx log's file name |
| `container`, `stream` | Container name, `stdout` or `stderr` |
| `unit` | systemd unit, for journal entries |

Metrics pushed over OTLP:

| Label | Value |
|---|---|
| `app` | The resource's `service.name` |
| `process_type`, `deployment_environment` | The `process_type` and `deployment.environment` resource attributes |
| `job`, `instance` | `service.name` (prefixed with `service.namespace/` when set) and `service.instance.id`, Prometheus's defaults |

Paths, IDs and users stay in the log line. Parse the JSON at query time:

```logql
{job="nginx", app="myapp"} | json | status >= 500
```

## Sending an app's traces and metrics

Apps push traces and metrics over OTLP to Alloy, with the OpenTelemetry SDK.
Logs stay on stdout. Set `OTEL_SERVICE_NAME` to the Dokku app name: it
becomes the `app` label on metrics and links traces to the app's logs.

```bash
dokku network:set myapp attach-post-create observability
dokku config:set myapp \
  OTEL_EXPORTER_OTLP_ENDPOINT=http://alloy:4318 \
  OTEL_SERVICE_NAME=myapp \
  OTEL_RESOURCE_ATTRIBUTES=deployment.environment=production
```

Set these resource attributes in the app, since one config applies to all
its processes:

- `process_type`: `web` or `worker`.
- `service.instance.id`: unique per process, for example the hostname and
  PID. Without it, every worker of an app pushes the same series and their
  counters overwrite each other.

Use `attach-post-create`, not `attach-post-deploy`: post-deploy only attaches
the deployed web and worker containers, so `dokku run` commands can't reach
`alloy`, and a container starts before it's attached, so it loses what it
sends until then.

The Apps dashboard's Pages row (requests and p95 response time by page)
comes from the standard `http.server.request.duration` histogram, with
`http.route`, which the OpenTelemetry HTTP instrumentations record. Requests
answered before URL routing have no `http.route`; Other requests groups them
by status into static files, redirects, not found and other. The row is
hidden for apps that don't push metrics.

The Jobs row comes from three metrics, each with a `status` label, and
`task` on the first two:

| Metric | Kind | `status` |
|---|---|---|
| `<prefix>.jobs` | counter, one per finished job | `succeeded`, `failed` or `aborted` |
| `<prefix>.job.duration` | histogram, unit `s` | as above |
| `<prefix>.queue.depth` | gauge | `todo` or `doing` |

`<prefix>` can be anything: the row matches the names by their ending, such
as `{__name__=~".+_jobs_total", app="$app"}`, and picks the app by the `app`
label, which is `OTEL_SERVICE_NAME`. So Milemind's `milemind.jobs` shows
under `app=milemind-api`. It's hidden for apps without a `*_jobs_total`.
Every worker counts the same queue, so the queue panels take the highest
worker's count rather than the sum.

### An app's own section

Metrics only one app has go in
`roles/observability/files/dashboards/apps/<app>.json`, which the role adds
to the Apps dashboard below the Jobs row. The dashboard is in Grafana's v2
schema (`dashboard.grafana.app/v2`), and the file holds its pieces in that
schema:

- `variables`: one hidden variable on a metric only that app pushes, such
  as `label_values(kandili_notices_total{app="$app"}, app)`. It's empty for
  every other app.
- `elements`: the section's panels, keyed `panel-<id>`. Panel ids must be
  unique across the dashboard: the main dashboard stays below 100, so give
  each section its own hundred (Kandili uses 101 and up, `milemind-api` 201).
- `row`: a `RowsLayoutRow` whose grid places those elements, and whose
  `conditionalRendering` shows the row only while the variable matches `.+`.

`kandili.json` is an example. The Pages and Jobs rows are hidden the same
way, on `otlp` and `jobs`.

The rows are hidden by that rule, not by repeating them over the variable:
Grafana 13 draws a row repeated over an empty variable once, so every app
showed every section, and `or vector(0)` made the empty ones read as 0. The
rule's `matches .+` rather than `notEquals ""` because an empty variable's
value can be held as a list as well as a string, and `matches .+` is false
for both when empty.

To start a new section, build it in a scratch dashboard, then copy its
pieces from `GET /apis/dashboard.grafana.app/v2/namespaces/default/dashboards/<uid>`.

Prometheus writes a zero at each counter's start time, so a process's first
increment, or a `dokku run` command's only one, counts in `increase()`.

Plain `increase()` estimates: it stretches the rise out to the edges of the
range, so a counter that went up once can read 1.5. To count rare events
exactly, such as payments, write `increase(<counter>[<range>] anchored)`, as
the Pages row does.

Log `trace_id` as a field of each JSON log line so Grafana can link the line
to its trace. Alloy doesn't accept OTLP logs; set `OTEL_LOGS_EXPORTER=none`
if the SDK exports logs by default.

### Scraping a metrics port instead

Prometheus scrapes any container on the `observability` network that has an
`observability.metrics.port` label, at `http://<container>:<port>/metrics`,
and labels its series with `app` and `process_type`. Don't map that port
with `ports:add`: Dokku's nginx would make it public.

```bash
dokku docker-options:add myapp deploy "--label observability.metrics.port=9000"
dokku network:set myapp attach-post-create observability
dokku ps:rebuild myapp
```

## Looking at it before Grafana

On the server:

```bash
docker run --rm --network observability curlimages/curl -s http://prometheus:9090/api/v1/targets
docker run --rm --network observability curlimages/curl -s http://loki:3100/loki/api/v1/labels
```

To send a test trace and metric through Alloy:

```bash
tg=ghcr.io/open-telemetry/opentelemetry-collector-contrib/telemetrygen
docker run --rm --network observability $tg traces --traces 1 --otlp-http --otlp-endpoint alloy:4318 --otlp-insecure --service otlptest
docker run --rm --network observability $tg metrics --metrics 1 --otlp-http --otlp-endpoint alloy:4318 --otlp-insecure --service otlptest
docker run --rm --network observability curlimages/curl -s -G http://tempo:3200/api/search --data-urlencode 'q={}'
docker run --rm --network observability curlimages/curl -s -G http://prometheus:9090/api/v1/series --data-urlencode 'match[]={app="otlptest"}'
```
