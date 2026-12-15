# CP5 · Model lifecycle (drift → gated retrain → promotion through Git)

| | |
| --- | --- |
| Status | Done on 15 Dec 2026 (tag `cp5-done`); spec frozen on 14 Dec (tag `cp5-spec`) |
| Owners | Pushkar: C4, C5, C6, C7, C9 (this PR). Harjot: C8 harness, `fraud-monitor` and `fraud-retrain` jobs, Kibana panels 9–10 (his PR, built against this spec). |
| Depends on | `cp1-done` (bundle v1, reference v1, quality floors), `cp4-done` (Elasticsearch, `fraud-logs-*`) |
| Source | `docs/plan/PUSHKAR_WORKPLAN.md` 7.1–7.6, master sections 7.2–7.3 and 9 |
| Pull requests | Pushkar: `CP5: scenarios, drift detection, retrain and promote`. Harjot: `CP5: simulator harness and lifecycle jobs`. |

## Goal

The scripts behind C4–C7 and C9, each unit-tested alone, then proven end to end at I2: drift in the
logged features raises an alert, a retrain must pass two gate sets (no forgetting on R, must improve
on new data N), and a passing model is promoted through Git and deployed by the main pipeline.

## Interfaces (frozen; master 7.2–7.3)

| # | Command | Exit codes and outputs |
| --- | --- | --- |
| C4 | `python -m drift_detection.run --es-url URL --window-minutes 30 --min-rows N --out reports/drift.json` | 0 no alert (`status` `ok`, `insufficient_rows` or `cooldown`); 10 alert; 2 error. Cooldown via `$FRAUD_DATA_DIR/state/monitor.json`. One `drift` event per signal straight to Elasticsearch. |
| C5 | `python -m ml.retrain --data-dir DIR --since ISO --es-url URL --report reports/gate_report.json` | 0 passed: `ml/models/vN/`, `drift_detection/reference/vN.json`, `challenger.txt = vN`, last stdout line `NEW_VERSION=vN`. 1 rejected: repo files unchanged. 2 error. A `lifecycle` event either way. |
| C6 | `python -m ml.promote --mode challenger --es-url URL` | 0: `current.txt` = challenger, `challenger.txt` emptied, `policy/policy.yaml` thresholds, `model_version` and `version` (+1). 2: no challenger or other error. |
| C7 | `python -m ml.promote --mode discard --es-url URL` | 0: `challenger.txt` emptied |
| C8 | `python scripts/simulate_traffic.py --api URL --scenario {normal,drift} --count N --rate R --label-delay S --feedback-dir DIR [--poison-labels] [--seed 42]` (Harjot) | 0 OK; `API_KEY` from the environment |
| C9 | `simulator.scenarios.apply(name, rows, rng, poison=False) -> DataFrame` | Columns in and out: `txn_id, step, type, amount, name_orig, old_balance_orig, name_dest, old_balance_dest, is_fraud` |

**Feedback CSV (written by C8, read by C5):** `$FRAUD_DATA_DIR/feedback/batch_<UTC yyyymmddTHHMMSSZ>.csv`,
header row, columns `ts,txn_id,step,type,amount,name_orig,old_balance_orig,name_dest,old_balance_dest,is_fraud,scenario`;
`ts` UTC ISO 8601 with `Z`, `is_fraud` 0/1, `scenario` `normal`, `drift` or `drift_poisoned`.

Scripts edit files only; Jenkins does every Git operation. Optional extra arguments (paths) default
to the repo layout and `$FRAUD_DATA_DIR`, so the commands above work unchanged.

## P5.1 `simulator/scenarios.py` (C9)

Input: a random sample of `replay/stream.parquet` (the harness samples). Output: same columns and
dtypes, same row count, deterministic for a given `rng`.

- **`normal`:** the rows unchanged (a copy).
- **`drift`**, in this order:
  1. **Covariate shift:** non-fraud amounts × 2.5. For a non-fraud TRANSFER or CASH_OUT that did not
     drain the sender before (`amount < old_balance_orig`), cap the new amount at
     `0.99 × old_balance_orig`, so non-frauds don't become drains. *(Clarification: the work plan
     said "cap at old_balance_orig", but an amount equal to the balance is exactly PaySim's fraud
     signature (docs/metrics.md), so the cap stays just below it.)* Fraud rows keep their amounts:
     they still drain whatever balance there is.
  2. **TRANSFER share to 40%:** relabel randomly chosen non-fraud PAYMENT rows as TRANSFER and give
     them a `C`-prefixed `name_dest` (same digits).
  3. **New fraud pattern:** replace `round(INJECTION_RATE × n)` randomly chosen non-fraud,
     non-TRANSFER rows (`INJECTION_RATE = 0.03`, a module constant) with **partial-drain frauds**:
     `type = CASH_OUT`; `old_balance_orig ≥ 10,000` (drawn from U(10,000, 200,000) if the row's is
     lower); `amount = U(0.6, 0.9) × old_balance_orig`; `old_balance_dest > 0` (U(1,000, 100,000)
     if it was 0); `name_dest` `C`-prefixed; `is_fraud = 1`; `txn_id = t-inj-<12 hex digits from the rng>`
     (unique across calls, since the harness calls `apply` once per batch).
- **`poison=True`:** after the scenario, flip `is_fraud` on a random 50% of rows.
- **Tests:** `normal` is the identity; `drift` TRANSFER share within ±2% of 40% and the injected count
  within ±1; no originally non-draining non-fraud row becomes a drain; columns and dtypes unchanged;
  same seed gives the same output; poison flips 50% (±1 row).

## P5.2 Drift detection (C4)

```
drift_detection/__init__.py
drift_detection/psi.py        psi(ref_shares, cur_values, edges); psi_categorical(ref, cur); ks(ref_sample, cur)
drift_detection/es_source.py  fetch_scores(es, since, until, cap=50_000) -> DataFrame of features + txn_type
drift_detection/run.py        C4 entry point; evaluate(current_df, reference) -> signals (pure, testable)
ml/es.py                      shared: client(es_url), index_events(es, events) (schema-validated bulk), fraud-logs-<UTC date>
```

- **PSI:** bin current values with the reference edges (`np.digitize`, as `ml/reference.py`), shares
  floored at 1e-4 on both sides, `sum((c − r) · ln(c / r))`. Categorical PSI over the 5 types the same
  way. **KS:** `scipy.stats.ks_2samp(reference sample, current)`; for `type` (categorical) KS is not
  defined and is logged as `ks_stat 0`, `ks_pvalue 1`.
- **Six signals:** PSI on `amount`, `old_balance_orig`, `old_balance_dest`, `amount_to_balance_ratio`,
  `hour` (reference edges and shares from `drift_detection/reference/<champion>.json`) and the type
  share.
- **Query:** index `fraud-logs-*`, `event_type: score`, `@timestamp` in `[now − window, now)`,
  `_source` limited to `features.*` and `txn_type`, `helpers.scan`, capped at 50,000 documents.
- **Order:** cooldown check first (no query while cooling down) → reference (missing → exit 2) →
  query (Elasticsearch unreachable → exit 2) → rows `< --min-rows` → `insufficient_rows`, exit 0 →
  signals → alert = PSI > 0.25 on at least 2 of the 6 → on alert set `last_alert_ts` and
  `cooldown_until = now + 30 min` in `state/monitor.json` (other keys kept) → events → report.
- **Report** `--out`: `status`, `rows`, `window {from, to, minutes}`, `champion`,
  `signals {name: {psi, ks_stat, ks_pvalue}}`, `alerting_signals`, `since` (= window start; Jenkins
  passes it to `fraud-retrain`), `run_id`, `cooldown_until` when relevant.
- **Events:** one `drift` event per signal (`run_id`, `feature`, `psi`, `ks_stat`, `ks_pvalue`, `rows`,
  `alert`, `model_version` = champion), `service="fraud-monitor"`,
  `pod="fraud-monitor#<BUILD_NUMBER or local>"`, level WARNING on alert else INFO, both `ts` and
  `@timestamp`, bulk-indexed into `fraud-logs-<UTC yyyy.MM.dd>` (Logstash's naming). Every event is
  validated against `log_event.schema.json` (without `@timestamp`) before indexing.
- **Tests:** PSI of a sample against itself < 0.01; against the sample × 2.5 > 0.25; categorical
  PSI; the cooldown logic; `run` with the Elasticsearch fetch and indexing mocked, covering all four
  statuses and exits 0/10/2, and the events validating against the schema.

## P5.3 Retrain with two gate sets (C5)

1. **Feedback:** every `feedback/batch_*.csv` with `ts ≥ since`. Fewer than 1,000 rows or fewer than
   30 frauds → exit 2 with that reason (report written with `decision: "error"`).
2. **Split:** stratified by `is_fraud`, seed 7: 30% is set **N**, 70% is train-extra.
3. **Candidate:** `train_model(train_sample_s1, val, seed=1, extra_df=train_extra, extra_weight=10)`.
4. **Thresholds:** `choose_thresholds` on the original validation split.
5. **Gates** (all must pass):
   - **Floors:** candidate PR-AUC and recall at its decline on R ≥ `ml/config/quality_gates.json`
     (the same check as C2, so the main pipeline cannot fail on it later).
   - **No forgetting:** candidate PR-AUC on R ≥ champion PR-AUC on R − 0.01.
   - **Must improve:** candidate PR-AUC on N ≥ champion PR-AUC on N + 0.01.
6. **Report** `--report`: each gate with `value`, `threshold`, `passed`; row and fraud counts;
   `champion`, `candidate`; `decision` `passed` or `rejected`.
7. **Pass:** bundle `vN` (`next_version()`) with the report as its `gate_report.json`, `seeds: [1]`,
   `training_data = {paysim_step_max: <champion's>, feedback_window: {from, to, rows}}`;
   `drift_detection/reference/vN.json` from all feedback rows in the window; `challenger.txt = vN`;
   last stdout line `NEW_VERSION=vN`; exit 0.
8. **Reject:** no repo file changes; exit 1.
9. **Either way**, with `--es-url`: one `lifecycle` event (`retrain_passed` / `retrain_rejected`,
   `model_version` = the intended `vN`, `details` = one-line gate summary), `service="fraud-retrain"`.
   If Elasticsearch is unreachable, print a warning and keep the exit code of the gates.
- **Tests:** learnable new pattern → exit 0 and the right files; poisoned labels → exit 1 and no
  files; fewer than 1,000 rows → exit 2.
- **Time box:** under 5 minutes on the demo laptop (else 5% non-fraud sample for retrains, recorded).

## P5.4 Promote and discard (C6, C7)

- **`challenger`:** non-empty `challenger.txt` required (else exit 2). Update `policy/policy.yaml` first
  (`ml/policy_file.set_thresholds`: thresholds and `model_version` from the challenger's
  `recommended_thresholds`, `version` + 1, schema-validated); then `current.txt = vN`, empty
  `challenger.txt`; emit `promoted` (`service="fraud-promote"` when run by `fraud-promote`, else
  `fraud-retrain`, from `--service`, default `fraud-retrain`).
- **`discard`:** empty `challenger.txt`; emit `discarded` with the discarded version. Already empty →
  exit 0, no event.
- **Tests:** temporary repo layout; pointers and policy updated, version bumped; no challenger → exit 2;
  discard empties.

## Dry run before I2 (14 Dec, full-size synthetic PaySim, 6.3M rows, same exact-drain artefact)

- Normal traffic (2,000 rows): every PSI ≤ 0.005 → `ok`. Drift traffic (6,000 rows): PSI `amount`
  0.64, `amount_to_balance_ratio` 1.54, `type` 1.47 → alert.
- Retrain on the clean drift feedback (6,000 rows, 221 frauds, `INJECTION_RATE` 0.03): all four gates
  pass; must-improve N PR-AUC 0.14 (champion) → 0.58 (candidate); about 5 s.
- Poisoned feedback: rejected, "no forgetting" and "must improve" fail.
- Promote: `current.txt = v2`, policy version + 1 with v2's thresholds.
- `since` must be the start of the drift window: feedback from an earlier poisoned run inside the
  window would be trained on too.

## Acceptance

- [x] Unit tests `tests/unit/test_scenarios.py`, `test_psi.py`, `test_drift_run.py`,
      `test_retrain.py`, `test_promote.py` pass, locally and in Jenkins. *(The promote and discard
      tests live in `test_retrain.py`; 153 tests pass in `fraud-api` #13.)*
- [x] I2 on the demo laptop: normal traffic → `ok`; drift traffic → alert → `fraud-retrain` passes →
      `[retrain]` + `[promote]` pushed → v2 deployed and on the home page; Kibana shows drift and
      lifecycle events. *(`fraud-monitor` #1 ok, #8 alert → `fraud-retrain` #5 → `fraud-api` #13,
      build `13-5513fcb`, model v2, policy p3.)*
- [x] Poisoned run rejected (UNSTABLE, "no forgetting" failed, nothing pushed); `git revert` of
      `[promote]` brings back v1. *(`fraud-retrain` #3: rejected by `recall_floor` and `must_improve`;
      `no_forgetting` passed, see docs/metrics.md. Revert checked on a clone: v1, policy p2, tests pass.)*
- [x] `docs/metrics.md`: drift-to-deploy time, PSI values and gate values.
- [x] If the must-improve gate fails at I2: `INJECTION_RATE` 0.05, then 0.08 (CHANGELOG entry).
      *(Not needed: it passed at 0.03, 0.9798 vs 0.4525.)*
- [x] Tagged `cp5-done`.

Done: 15 Dec 2026, tag `cp5-done`.
