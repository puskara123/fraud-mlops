# fraud-mlops

Real-time payment fraud **decisioning** with an automated software and model lifecycle. Every
transaction gets **approve**, **review** or **decline**, with up to three reason codes, under a
hot-reloadable policy. A `git push` is tested, scanned, built, pushed to Docker Hub and deployed
to Kubernetes by Jenkins with zero downtime. Logs flow to ELK, and the API scales under load.

CSE 816 Software Production Engineering, IIIT Bangalore. Team: Pushkar (ML, decisioning API,
model lifecycle) and Harjot (platform, CI/CD, observability).


## Architecture

```
 Developer ──push──► GitHub ──webhook (ngrok)──► Jenkins (:8080) ◄── secrets via AppRole ── Vault (:8200)
                                                   │
       lint · gitleaks · tests · consistency · model gate · docker build · Trivy · push · Ansible · smoke test
                                                   │                                   │
                                     Docker Hub <user>/fraud-api:<build>-<sha7>        ▼
                                                                   kind cluster "fraud", namespace fraud
                                                                   Deployment fraud-api (HPA 2–6 pods)
                                                                   ConfigMap policy → /etc/fraud/policy.yaml
                                                                   NodePort 30080 → localhost:8000
                                                                          │ JSON log lines (TCP)
                                    Kibana (:5601) ◄── Elasticsearch (:9200) ◄── Logstash (:5000)
                                                              │ logged features
                 fraud-monitor (drift) ──alert──► fraud-retrain (gates) ──[retrain] + [promote] commits──► GitHub
```

The lifecycle loop on the last line runs through Git, so the same pipeline deploys a retrained
model and `git revert` rolls it back.

## The API

All `/v1` endpoints need the `X-API-Key` header. The contract is in
[`contracts/api.schema.json`](contracts/api.schema.json); interactive docs are at `/docs`.

| Endpoint | Purpose |
| --- | --- |
| `POST /v1/score` | Decide on one transaction (fields known before authorisation only) |
| `POST /v1/feedback` | Report the true label later (logged for retraining) |
| `GET /v1/policy` | Active policy version, thresholds, hard limits, blocklist size |
| `GET /ready`, `GET /health` | Readiness (model and policy loaded, build tag) and liveness |
| `GET /` | Status page: build tag, champion, challenger, policy version |

```bash
curl -s localhost:8000/v1/score -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" -d '{
  "txn_id": "t-6061938", "step": 502, "type": "PAYMENT", "amount": 11555.44,
  "name_orig": "C1303862281", "old_balance_orig": 0.0, "name_dest": "M2036671847", "old_balance_dest": 0.0}'
```
```json
{"txn_id": "t-6061938", "fraud_probability": 0.268392, "decision": "approve",
 "reasons": [{"code": "PAYEE_BALANCE", "feature": "old_balance_dest", "value": 0.0, "contribution": 0.0289,
              "text": "Payee's balance before the payment is unusual"}, "…"],
 "rule_hit": null, "model_version": "v1", "policy_version": "p2", "latency_ms": 2.164}
```

**How a decision is made** ([`contracts/README.md`](contracts/README.md)):
1. Rules from [`policy/policy.yaml`](policy/policy.yaml): a blocklisted payee is declined; an amount
   above the hard limit for its type goes to at least review.
2. The model's fraud probability is compared with the policy's review and decline thresholds.
3. The stricter of the rule and model outcomes wins.
4. Reasons are the top 3 features that raised the risk, from XGBoost TreeSHAP contributions. They
   explain the model, not causation.

The policy is a ConfigMap mounted without `subPath`. The app polls it every 5 s and swaps in a
valid new version with no restart. An invalid file is rejected and logged, and the old policy keeps
serving. Log events never contain account names or the API key: the log schema itself rejects them.

## Model

- **Data:** PaySim, 6,362,620 rows, split by time (train: step ≤ 500; validation: 501–620; test:
  later steps), using only pre-authorisation fields. The post-transaction balances are excluded
  because they leak the label.
- **Features:** 14, defined once in [`contracts/features.json`](contracts/features.json) and
  computed by [`ml/features.py`](ml/features.py) for both training and serving. A consistency test
  proves the two paths agree to within 1e-6.
- **Model:** XGBoost (`hist`, depth 6, early stopping on validation PR-AUC), trained on all frauds
  plus a 10% sample of non-frauds. Thresholds come from the unsampled validation curve.
- **Quality gate:** floors derived from 5 seeds on a fixed gate set R. Jenkins fails the build if
  the deployed model falls below them.
- **Leakage alarm:** before training, a model trained on *shuffled* labels must stay near the fraud
  rate. It scored 0.0115 against a fraud rate of 0.0061, so the labels do not reach the features.

| Champion `v1` on the untouched test split | Value |
| --- | ---: |
| PR-AUC | 0.9993 |
| Recall at the decline threshold | 0.9993 |
| Precision at the decline threshold | 0.9613 |
| Share sent to review or decline | 1.56% |
| `latency_ms` p95 (features, rules, model, reasons) | 1.40 ms |

**Why so high:** among TRANSFER and CASH_OUT payments from a non-zero balance, 96.7% of frauds move
exactly the balance and 0% of legitimate payments do. 82% of legitimate ones ask for *more* than
the balance. The model learns that simulator artefact. Because the classes are so separable, the
review and decline thresholds coincide (0.4942), so "review" outcomes come from the policy's hard
limits. Details are in [`docs/metrics.md`](docs/metrics.md).

## Delivery pipeline

[`Jenkinsfile`](Jenkinsfile), triggered by the GitHub webhook, with SCM polling every 5 minutes as
a fallback:

| Stage | What it does |
| --- | --- |
| Lint, secret scan | `ruff`; `gitleaks` fails the build on a committed secret |
| Tests | Contract, unit and API tests; batch vs serving consistency; model quality gate |
| Build, scan, push | `docker build`; Trivy fails on fixable HIGH/CRITICAL CVEs; push to Docker Hub with credentials from Vault |
| Deploy | `ansible-playbook ansible/playbooks/deploy.yml` (roles `docker`, `kubernetes`, `application`, `monitoring`): rolling update, `maxSurge 1`, `maxUnavailable 0`, readiness probes |
| Smoke test | `scripts/smoke_test.sh`: `/ready` must report the new build tag and a scored transaction must succeed. Otherwise `kubectl rollout undo` and the build fails |

Measured (first build of the real API): **push to live in 99.9 s**. During the rollout, 6,285 of
6,285 probe requests returned 200.

Secrets live in Vault (KV v2 at `secret/`, read by Jenkins through AppRole), reach the pods as a
Kubernetes Secret, and are never in Git or the image.

## Observability and scaling

- **Logs:** every event is one JSON line ([`contracts/log_event.schema.json`](contracts/log_event.schema.json))
  sent to Logstash over TCP in the background, so scoring never waits. Events land in
  `fraud-logs-*` and are searchable about 1 s after the request.
- **Kibana:** one dashboard ([`monitoring/kibana/dashboard.ndjson`](monitoring/kibana/dashboard.ndjson)),
  "Fraud platform", restored by `ansible-playbook ansible/playbooks/bootstrap.yml`: decisions per
  minute by outcome, fraud score distribution, top reason codes, rule hits, latency p50/p95/p99,
  requests by pod, errors and policy events, live model and policy version, and for the lifecycle,
  drift PSI per signal and lifecycle events.
- **HPA:** CPU target 60% of a 200m request, 2–6 pods. Under the Locust festive profile (100 users):
  6 pods Ready 49 s after the load started; 166,375 requests with 0 failures at 624 req/s; back to
  2 pods 173 s after the load stopped.

## Model lifecycle

1. **Drift detection** (`drift_detection/`): PSI against the champion's reference distribution on
   six signals from the features the API logged. It alerts when at least 2 signals exceed 0.25,
   then cools down for 30 minutes.
2. **Gated retraining** (`ml/retrain.py`): retrain on the labelled feedback, then pass two gate
   sets: **no forgetting** (PR-AUC on the fixed set R may drop by at most 0.01) and **must improve**
   (at least 0.01 better on the new data).
3. **Promotion through Git** (`ml/promote.py`): Jenkins commits `[retrain]` (the new bundle) and
   `[promote]` (pointer and policy thresholds); the normal pipeline deploys it. A poisoned-label run
   is rejected and nothing is committed.

## Running it

**Demo laptop** (Windows + WSL2 Ubuntu 24.04, Docker Engine, Jenkins, kind; see [Minimum machine](#minimum-machine)):

```bash
make up        # Vault and ELK in Docker Compose, Vault bootstrap, kind cluster, Jenkins
tmux new -s ngrok 'ngrok http 8080 --url https://<dev-domain>'   # webhook tunnel for GitHub
make doctor    # is everything there?
```

After `wsl --shutdown`, the whole platform is serving again 49 s after `make up`. Secrets come from
`.secrets.local`, which is git-ignored; `scripts/vault_bootstrap.sh` loads them into Vault.

| Port | Service |
| --- | --- |
| 8000 | API (kind NodePort 30080) |
| 8001 | API dev container (`docker compose --profile dev up --build`) |
| 8080 | Jenkins |
| 8200 | Vault (dev) |
| 9200 / 5000 / 5601 | Elasticsearch / Logstash TCP / Kibana |

**Development** (Python 3.12; on an Ubuntu without 3.12, `uv venv --python 3.12 --seed .venv`):

```bash
make venv && .venv/bin/pip install -r requirements-ml.txt -r requirements-dev.txt
export FRAUD_DATA_DIR=/srv/fraud-data              # PaySim saved here as paysim.csv
python -m ml.make_datasets --data-dir $FRAUD_DATA_DIR    # splits, gate set R, replay stream
python -m ml.train_champion --data-dir $FRAUD_DATA_DIR   # 5 seeds, floors, bundle v1, policy thresholds
python -m ml.gate --models-dir ml/models --data-dir $FRAUD_DATA_DIR \
  --junit reports/model-gate.xml --json reports/model-gate.json
pytest                                             # contracts, unit, API and consistency tests
docker compose --profile dev up --build            # the API on localhost:8001 (key: dev-key)
LOAD_PROFILE=festive API_KEY=… locust -f load_testing/locustfile.py --headless --host http://localhost:8000
```

## Repository layout

| Path | Contents |
| --- | --- |
| `contracts/` | Frozen interfaces: API, log events, policy, features, model bundle, image |
| `app/` | FastAPI decisioning service: model store, policy watcher, decision and reasons, logging |
| `ml/` | Data preparation, features, training, thresholds, quality gate, bundles (`ml/models/`) |
| `policy/` | The decision policy, mounted into the pods as a ConfigMap |
| `drift_detection/`, `simulator/` | Drift references, drift detection and traffic scenarios (lifecycle) |
| `Jenkinsfile`, `jenkins/` | Pipeline and Jenkins configuration as code |
| `ansible/`, `kubernetes/` | Playbooks, 4 roles, kind config, metrics-server |
| `monitoring/` | Logstash pipeline, Elasticsearch index template, Kibana dashboard |
| `load_testing/` | Locust profiles (`steady`, `festive`) |
| `scripts/` | Machine check, CI venv, Vault bootstrap, smoke test, rollout probe, latency measurement |
| `docs/checkpoints/` | The frozen spec of each checkpoint, with its acceptance results |
| `docs/metrics.md` | Every measured number |

## Minimum machine

16 GB RAM (12 GB given to WSL), 4 cores, Ubuntu 24.04 on WSL2 with systemd, Docker Engine (not
Docker Desktop). With everything running, including 6 API pods, WSL still had 6.9 of 11.7 GiB free

#test