# `rm-sre-toolkit` — Layer 4 (SRE CLI, Dashboards, Load & Chaos)

Инструменты эксплуатации, проверки надёжности и Observability-as-Code для RM Cloud Platform:

- `labctl/` — Go CLI для повседневной SRE-диагностики:
  - `labctl health` — проверка доступности VIP-адресов (`.232`, `.235`), CoreDNS, OpenBao, NORA, Gitea, VictoriaMetrics, VictoriaLogs и Grafana.
  - `labctl logs -q '<LogsQL>' -limit 20` — быстрый поиск логов через VictoriaLogs HTTP API (`https://vlogs.lab.rm.se` / `:9428`).
  - `labctl backup <name>` — запуск ручного бэкапа Velero в Rook-Ceph S3 (`--wait`).
- `dashboards/rm-cloud-overview.json` — Grafana-дашборд в формате 24-колоночной сетки (RPS, ошибки, задержка p95, `telemetry_events_ingested_total`, логи VictoriaLogs, статусы узлов), провижинится на `obs-01`.
- `load-chaos/`:
  - `k6-telemetry-load.js` — нагрузочный сценарий `k6` (ramp до 30 VUs, `POST https://api.lab.rm.se/api/v1/events`).
  - `chaos-pod-kill.yaml` — манифест инъекции отказа пода `telemetry-api` (и проверочный сценарий `kubectl delete pod` под нагрузкой).

## Сборка и запуск `labctl`

```bash
cd labctl && go build -o /usr/local/bin/labctl .
labctl health
```
