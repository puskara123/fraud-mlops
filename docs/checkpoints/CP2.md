# CP2 · Decisioning API

| | |
| --- | --- |
| Status | Spec frozen on 13 Dec 2026 (tag `cp2-spec`) |
| Owner | Pushkar. Harjot reviews. |
| Depends on | `contracts/` (CP0), bundle `v1` and `policy/policy.yaml` `p2` (CP1) |
| Source | `docs/plan/PUSHKAR_WORKPLAN.md` sections 5.2–5.4, checked against Harjot's CP3/CP4 files |
| Pull request | One: `CP2: decisioning API` (this checkpoint plus `load_testing/locustfile.py`) |

## Goal

The service in `contracts/` running in Docker, tested against the contract, and behaving exactly as
`contracts/README.md` describes. It replaces the placeholder app without any change to the
Dockerfile, the manifests, the Jenkinsfile or the smoke test.

## Modules

```
app/settings.py      env vars from contracts/image.md (os.environ with defaults), read at startup
app/model_store.py   loads champion and challenger bundles; validates feature_names == FEATURE_NAMES
app/policy.py        Policy model (pydantic), load + validate, PolicyWatcher (asyncio task)
app/decision.py      score_request(req, model, policy) -> ScoreResult: features → rules → model → stricter outcome
app/reasons.py       top_reasons(booster, dmatrix, x, k=3) using pred_contribs; maps to codes and text
app/logs.py          emit(event_type, **fields): stdout + non-blocking Logstash TCP sender
app/ui.py            UI_BANNER constant + render_home(state) -> HTML (no JavaScript)
app/main.py          create_app(): FastAPI app, lifespan, routes, auth dependency; app = create_app()
load_testing/locustfile.py
scripts/api_latency.py   p95 latency over the 1,000 fixture rows → docs/metrics.md
tests/api/               API tests (below)
```

## Behaviour (this is the spec)

**Startup (lifespan).** The process always starts (so liveness passes); readiness tells the truth.
1. Read settings. `API_KEY` missing → not ready, reason `API_KEY is not set`.
2. Read `MODELS_DIR/current.txt` and load the champion (`xgb.Booster(model_file=…)`, `nthread=1`).
3. If `challenger.txt` names a bundle, load it too; it is only reported on `/ready` and `/`. A
   challenger that fails to load is dropped with an `error` event; the champion still serves.
4. Refuse a bundle whose `metadata.feature_names != FEATURE_NAMES`.
5. Load the policy from `POLICY_PATH`; emit `policy_reload` with `previous_version: null`.
6. Start the watcher; emit `model_loaded` (role `champion`, plus `challenger` if loaded).
7. `/ready` returns 503 (`status: not_ready`, `reason`) until steps 1–6 succeed. A policy that is
   missing or invalid at startup keeps the pod not ready; the watcher keeps retrying, so a fixed
   ConfigMap makes it ready without a restart.

**`POST /v1/score`** (sync handler, runs in the threadpool)
1. `X-API-Key` checked with `hmac.compare_digest`; on failure 401 `{"detail":"invalid or missing API key"}`.
2. Body validated by a pydantic model mirroring `ScoreRequest`: `extra="forbid"`, `txn_id`
   pattern, strict integer `step ≥ 1`, `type` enum, `amount`, balances `≥ 0`, names 1–64 chars. 422 on failure.
3. Features: `ml.features.build_features` on one-element arrays.
4. Rules: payee on the blocklist → decline, `rule_hit="BLOCKLIST"`; otherwise amount strictly above
   `hard_limits[type]` → review, `rule_hit="HARD_LIMIT_<TYPE>"`; otherwise none.
5. Model: `p = booster.predict(DMatrix(x))[0]`; decline if `p ≥ decline`, review if `p ≥ review`, else approve.
6. Final decision = the stricter of rule and model (approve < review < decline).
7. Reasons: `pred_contribs=True`, drop the bias column, keep contributions that are still `> 0`
   after rounding to 4 dp, largest first, top 3: `{code, feature, value, contribution, text}`;
   text from `ml/reasons.yaml`.
8. `latency_ms` = `time.perf_counter()` from step 3 to step 7, rounded to 3 dp.
9. Emit a `score` event: every field the schema requires, `reasons` as a list of codes,
   `features` as name → value, `txn_type`. Never `name_orig`, `name_dest` or the key.
10. Return a `ScoreResponse` (`fraud_probability` rounded to 6 dp).

**`POST /v1/feedback`:** auth, validate (`txn_id`, strict boolean `is_fraud`), emit a `label`
event, return 202 `{"status":"accepted","txn_id":…}`.

**`GET /v1/policy`:** auth; `PolicyView` (`policy_version`, thresholds, hard limits,
`blocklist_size`, `loaded_at` in UTC ISO 8601 with `Z`).

**Policy model and watcher**
- The pydantic `Policy` model mirrors `policy.schema.json` (the image has no `jsonschema`): version
  `^p[0-9]+$`, thresholds with `model_version` `^(v[0-9]+|fixture)$` and values in [0, 1],
  blocklist entries `{payee 1–64, reason ≥ 1}`, hard limits keyed by transaction type with values
  `> 0`, no extra keys; plus `review ≤ decline` and unique payees.
- Every `POLICY_POLL_SECONDS` (default 5; may be fractional), read `POLICY_PATH` as bytes and hash it
  with SHA-256. On a change: parse and validate; if valid, swap the active policy (one assignment)
  and emit `policy_reload` with `previous_version`; if not, keep the old policy and emit
  `policy_reload_failed` with `error` and `policy_version` = the version still serving, else the
  version the rejected file claims, else `p0` (unknown; the log schema requires a version).
- If `thresholds.model_version` differs from the champion, emit a WARNING `error` event once per
  change and keep serving.

**Logging (`app/logs.py`)**
- `emit(event_type, level="INFO", **fields)` adds `ts` (UTC, ms, `Z`), `service="fraud-api"`, `pod`
  (`POD_NAME` or hostname), `build_tag` and `level`, writes one JSON line to stdout, and appends it
  to a `deque(maxlen=10000)`.
- A daemon thread keeps one TCP connection to `LOGSTASH_HOST:LOGSTASH_PORT` and drains the deque,
  reconnecting with backoff from 1 s to 30 s. A full deque drops the oldest line. An empty
  `LOGSTASH_HOST` disables the sender (tests). Scoring never waits for Logstash.
- Events below `LOG_LEVEL` are not emitted.

**Home page `/`:** banner, build tag, champion, challenger, policy version, link to `/docs`. Plain HTML.

**`/ready`, `/health`:** as in `contracts/image.md`. `build_tag` equals `BUILD_TAG`, which the smoke
test checks.

## Tasks and time boxes

| Task | Hours |
| --- | --- |
| P2.1 settings, model store, startup and ready logic | 1.5 |
| P2.2 policy model, load, watcher | 1.5 |
| P2.3 decision and reasons, and the third consistency path (`decision.score_request` directly) | 2 |
| P2.4 logs (stdout, TCP sender, schema-valid events) | 1.5 |
| P2.5 routes, auth, UI | 1.5 |
| P2.6 tests | 1.5 |
| P2.7 Compose `api-dev` service; Dockerfile check; image size; latency; locustfile | 1 |

**Compose `api-dev` service** (the only change to Harjot's `docker-compose.yml`):
```yaml
  api-dev:
    profiles: ["dev"]
    build: .
    ports: ["8001:8000"]
    environment:
      API_KEY: dev-key
      BUILD_TAG: dev
      LOGSTASH_HOST: logstash
      LOGSTASH_PORT: "5000"
    volumes:
      - ./policy:/etc/fraud:ro
```

**Locust file:** `FastHttpUser`, `wait_time = between(0.05, 0.2)`, one task posting a random row of
`tests/fixtures/consistency_rows.csv` (without `is_fraud`, fresh `txn_id`) with `X-API-Key` from
`API_KEY`. `LOAD_PROFILE=steady` (10 users) or `festive` (ramp to 100 users at 10/s, hold 4 min, ramp down).

`locust` is pinned in `requirements-dev.txt` in this PR (planned under Harjot's H4.5, not yet added).

## Tests (`tests/api/`, FastAPI TestClient, temporary `POLICY_PATH`)

- Every response validates against the matching `api.schema.json` definition.
- Missing or wrong key → 401; negative amount, unknown type or extra field → 422.
- A blocklisted payee is declined with `rule_hit=BLOCKLIST`, even when the model says approve.
- An amount above the hard limit gives at least review with `HARD_LIMIT_<TYPE>`.
- A balance-draining TRANSFER fraud from the fixture has `DRAINS_ORIGIN` among its reasons (the row
  is chosen in the test by its properties, so a retrained fixture still works).
- Hot reload: a new policy `p99` with lower thresholds is live within 10 s and changes a decision; an
  invalid policy (`review > decline`) leaves `p99` active and emits `policy_reload_failed`.
- Privacy: events from 50 scored requests all validate against `log_event.schema.json`, and none
  contains a fixture `name_orig`/`name_dest` or the API key.
- `/ready` is 503 when `current.txt` points to a missing bundle, or `API_KEY` is unset.
- Logstash: events arrive as JSON lines on a local TCP listener; with Logstash down, scoring still
  answers.
- Consistency path 3: `decision.score_request` gives the same probabilities as the batch path.

## Acceptance

- [ ] `pytest` (all suites) is green locally and in Jenkins.
- [ ] `docker compose --profile dev up --build` serves on 8001; a scored request works; the container
      runs as uid 10001 (`docker exec … id -u`).
- [ ] Trivy clean in the pipeline. If not, the fix is Pushkar's (base digest, upgrade, or a
      justified `.trivyignore`).
- [ ] p95 `latency_ms` over the 1,000 fixture rows recorded in `docs/metrics.md`.
- [ ] Tagged `cp2-done` (at I1, after the real image passes Harjot's pipeline with `SMOKE_SCORE=1`).

**Simplifications if a task reaches 150% of its time box:** the watcher re-reads the file every 5 s
without hashing; the home page shows plain text.

**Out of scope here:** shadow scoring of the challenger (Tier 3).

Done: _(date and commit)_
