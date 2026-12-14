# CP4 · Logs, dashboard, scaling

| | |
| --- | --- |
| Status | Implemented on branch cp4/elk (tag `cp4-done` after I1 load test) |
| Owner | Harjot. Reviewer: Pushkar |

**H4.1 ELK in Compose (1 h).** Use the same tag for all three images: `8.19.24`.
```yaml
  elasticsearch:
    profiles: ["elk"]
    image: docker.elastic.co/elasticsearch/elasticsearch:8.19.24
    environment:
      discovery.type: single-node
      xpack.security.enabled: "false"
      ES_JAVA_OPTS: -Xms1g -Xmx1g
    ports: ["9200:9200"]
    volumes: [esdata:/usr/share/elasticsearch/data]
    mem_limit: 2g
    healthcheck: {test: ["CMD-SHELL", "curl -s localhost:9200/_cluster/health | grep -qv red"], interval: 10s, retries: 30}
  logstash:
    profiles: ["elk"]
    image: docker.elastic.co/logstash/logstash:8.19.24
    environment: {LS_JAVA_OPTS: -Xms512m -Xmx512m, XPACK_MONITORING_ENABLED: "false"}
    ports: ["5000:5000"]
    volumes: [./monitoring/logstash/pipeline:/usr/share/logstash/pipeline:ro]
    mem_limit: 1g
    depends_on: {elasticsearch: {condition: service_healthy}}
  kibana:
    profiles: ["elk"]
    image: docker.elastic.co/kibana/kibana:8.19.24
    environment: {ELASTICSEARCH_HOSTS: '["http://elasticsearch:9200"]'}
    ports: ["5601:5601"]
    mem_limit: 1g
    depends_on: {elasticsearch: {condition: service_healthy}}
volumes: {esdata: {}}
```

**H4.2 Logstash pipeline and index template (1 h)**
- `monitoring/logstash/pipeline/fraud.conf`:
  ```
  input  { tcp { port => 5000 codec => json_lines } }
  filter { date { match => ["ts", "ISO8601"] target => "@timestamp" } }
  output { elasticsearch { hosts => ["http://elasticsearch:9200"] index => "fraud-logs-%{+YYYY.MM.dd}" } }
  ```
- `monitoring/elasticsearch/index_template.json` (`PUT _index_template/fraud-logs`):
  - `index_patterns: ["fraud-logs-*"]`; settings `number_of_shards: 1`, `number_of_replicas: 0`
  - `keyword`: `event_type, service, level, pod, build_tag, txn_id, model_version, policy_version,
    challenger_version, decision, rule_hit, reasons, txn_type, feature, run_id, action, role,
    previous_version`
  - `date`: `@timestamp, ts`
  - `float`: `fraud_probability, latency_ms, psi, ks_stat, ks_pvalue`
  - `integer`: `rows`
  - `boolean`: `agrees, is_fraud, alert`
  - `text`: `details, error, message`
  - a `dynamic_templates` entry mapping `features.*` to `float`
- **Check:** `echo '{"ts":"…","event_type":"error",…}' | nc localhost 5000` appears in Kibana
  Discover.

**H4.3 Role `monitoring` (1 h).** Tasks:
1. `docker compose --profile elk up -d` (`changed_when` based on the output).
2. Wait for Elasticsearch to be healthy.
3. `uri` PUT of the index template (`changed_when: false`).
4. `uri` POST to `http://localhost:5601/api/saved_objects/_import?overwrite=true` with
   `monitoring/kibana/dashboard.ndjson` (`body_format: form-multipart`, header `kbn-xsrf: true`).
5. Create the data view `fraud-logs-*` with time field `@timestamp` (it is included in the ndjson
   export).

**H4.4 Kibana dashboard "Fraud platform" (2 h).** Build it with Lens; every Tier 1 panel filters
on `event_type`:

| # | Panel | Type | Data | Tier |
| --- | --- | --- | --- | --- |
| 1 | Decisions per minute by outcome | Stacked bar | `score`; date histogram; breakdown `decision` | 1 |
| 2 | Fraud score distribution | Histogram | `score`; `fraud_probability`, 20 buckets | 1 |
| 3 | Top reason codes | Horizontal bar | `score`; terms `reasons`, top 10 | 1 |
| 4 | Rule hits | Bar | `score` where `rule_hit` exists; terms `rule_hit` | 1 |
| 5 | Latency p50, p95, p99 | Line | `score`; percentiles of `latency_ms` | 1 |
| 6 | Requests by pod | Line | `score`; date histogram; breakdown `pod` | 1 |
| 7 | Errors and policy events | Bar | `error`, `policy_reload`, `policy_reload_failed`; by `event_type` | 1 |
| 8 | Live model and policy versions | Bar | `score`; date histogram; breakdown `model_version` (one panel) and `policy_version` (a second, small panel) | 1 |
| 9 | Drift PSI per signal | Line | `drift`; max `psi`; breakdown `feature` | 2 |
| 10 | Lifecycle events | Table | `lifecycle`; `@timestamp, action, model_version, details` | 2 |
| 11 | Champion vs challenger agreement | Metric and line | `shadow`; share of `agrees = true` | 3 |

Export with Stack Management → Saved Objects → select the dashboard, its visualisations and the
data view → Export → save as `monitoring/kibana/dashboard.ndjson`. Re-export whenever you add a
panel.

**H4.5 metrics-server and HPA (1 h)**
- Vendor `components.yaml` from metrics-server **v0.9.0** into
  `kubernetes/metrics-server/components.yaml`. Add `--kubelet-insecure-tls` to the container
  args, and add a header comment with the version and source URL.
- Enable the `kubernetes` role task and the HPA in `application`:
  ```yaml
  apiVersion: autoscaling/v2
  kind: HorizontalPodAutoscaler
  metadata: {name: fraud-api, namespace: fraud}
  spec:
    scaleTargetRef: {apiVersion: apps/v1, kind: Deployment, name: fraud-api}
    minReplicas: 2
    maxReplicas: 6
    metrics: [{type: Resource, resource: {name: cpu, target: {type: Utilization, averageUtilization: 60}}}]
    behavior: {scaleDown: {stabilizationWindowSeconds: 120}}
  ```
- **Load:** add `locust` to `requirements-dev.txt`, then run from the project venv:
  `LOAD_PROFILE=festive API_KEY=… locust -f load_testing/locustfile.py --headless --host http://localhost:8000`.
  Watch `kubectl -n fraud get hpa -w`.

### 5.1 CP4 acceptance

- [x] Events from the pods appear in `fraud-logs-*` within 10 seconds; all 8 Tier 1 panels show
      data after a 5-minute simulator or Locust run.
- [x] HPA `TARGETS` shows a percentage (not `<unknown>`); under the festive profile replicas go
      above 2, and they return to 2 after the stabilisation window. Requests-by-pod shows the new
      pods.
- [x] A fresh Kibana (`docker compose down -v` on ELK, then `bootstrap.yml`) restores the
      dashboard from the ndjson file.
- [x] Measured and recorded in `docs/metrics.md`: time from load start to the first scale-up, peak
      replicas, and the memory of each component (`docker stats`, `kubectl top pods`).
- [x] Tag `cp4-done`.

## Implementation notes (13 Dec 2026)

- Dashboard is generated by `scripts/make_dashboard.py` into `monitoring/kibana/dashboard.ndjson`
  (aggregation-based panels instead of Lens, so the file is reviewable and reproducible). Panels 9
  (drift PSI) and 10 (lifecycle table) are already included.
- Elasticsearch and Kibana bind to 127.0.0.1 only; Logstash 5000 is on all interfaces because the
  pods reach it through the kind gateway (D6).
- Verified: all 9 contract event types reach `fraud-logs-*` from the kind network with the template
  types; bootstrap.yml second run `changed=0`; HPA shows `cpu: 2%/60%` with 2 replicas; dashboard
  renders all 11 panels (headless screenshot).
- Measured with ELK + kind + Jenkins running: Elasticsearch 1.6 GiB, Kibana 0.8 GiB, Logstash 0.6 GiB,
  kind node 1.1 GiB, Jenkins 0.56 GiB; 7.1 GiB of 11 GiB still available.
- Locust scale-up test done 14 Dec: 2 -> 6 pods in 49 s, back to 2 in 173 s, 166,375 requests, 0 failures; numbers in `docs/metrics.md`.
- Load test sends `Connection: close` so that new pods receive traffic (Services balance per connection).
