# CP1 · Model and features

| | |
| --- | --- |
| Status | Spec frozen on 8 Dec 2026 (tag `cp1-spec`) |
| Owner | Pushkar. Harjot reviews and runs C1 on the demo laptop. |
| Depends on | `cp0-done` (contracts merged); PaySim at `$FRAUD_DATA_DIR/paysim.csv` |
| Source | Copied from `docs/plan/PUSHKAR_WORKPLAN.md`, section 4 |
| Pull requests | Two. **PR A** `CP1: requirements, data and features` covers P1.1–P1.3. **PR B** `CP1: training, gates and bundle v1` covers P1.4–P1.9. |

## Goal

A versioned champion bundle `v1` that passes its own gates, built by feature code that
the API will reuse, plus the two command-line entry points the pipeline calls (C2, C3).

## Files created

```
ml/__init__.py
ml/data.py              load, rename, split, gate set R, replay stream
ml/make_datasets.py     C1 entry point
ml/features.py          the only feature code (training and serving)
ml/train.py             train one model (one seed, optional feedback rows)
ml/metrics.py           pr_auc (average precision), recall_at, review_rate
ml/thresholds.py        choose_thresholds(y, p) -> (review, decline)
ml/bundle.py            write and read bundles, metadata, pointer files
ml/reference.py         drift reference (bin edges and shares) writer
ml/train_champion.py    5 seeds → floors → bundle v1 → reference → policy thresholds
ml/gate.py              C2 entry point
ml/final_test.py        one-off test-set report
ml/reasons.yaml         reason code → human text
ml/config/quality_gates.json   (generated)
requirements.txt, requirements-ml.txt   (pinned)
tests/unit/test_features.py, test_thresholds.py, test_bundle.py, test_data.py
tests/consistency/test_consistency.py
tests/fixtures/consistency_rows.csv     (1,000 rows, committed)
docs/metrics.md         measured numbers (generated, committed)
```

## Tasks

**P1.1 Requirements (0.5 h)**
- `requirements.txt` (runtime in the image): `fastapi`, `uvicorn[standard]`, `pydantic`,
  `xgboost-cpu==3.4.1`, `numpy`, `PyYAML`.
- `requirements-ml.txt` (training and lifecycle, never in the image): `-r requirements.txt`,
  `pandas`, `pyarrow`, `scikit-learn`, `scipy`, `elasticsearch>=8,<9`.
- Add `httpx` (FastAPI's TestClient needs it) and `requests` to `requirements-dev.txt`.
  Harjot adds `locust`.
- Install into `.venv` (Python 3.12), then pin every top-level package to the version that
  installed (`==`). If `xgboost-cpu` fails to install, use `xgboost==3.4.1` (decision D10) and
  note it in `CHANGELOG.md`.

**P1.2 `ml/data.py` and C1 `ml/make_datasets.py` (1.5 h)**
- `load_raw(csv) -> DataFrame`:
  - Read with explicit dtypes and rename to the contract names (master section 8.1).
  - Drop `newbalanceOrig`, `newbalanceDest` and `isFlaggedFraud`.
  - Add `txn_id = "t-" + str(row_index)` (0-based index in the raw file).
- `assign_split(df) -> (df, info)`: apply the default split; if any split has fewer than
  300 frauds, apply the fallback split (master section 8.3). Return
  `info = {"rule": "default"|"fallback", "bounds": …, "rows": …, "frauds": …}`.
- `make_datasets` writes the layout in master section 8.2:
  - `paysim.parquet` and `splits/*.parquet`
  - `splits/split.json`
  - `gate/R.parquet`: all test frauds plus a 5% sample of test non-frauds, seed 7
  - `replay/stream.parquet`: test rows; columns as in C9 plus `is_fraud`
  - `splits/train_sample_s1.parquet`: the seed-1 training sample (all train frauds + 10% of
    non-frauds), so retraining never has to load the full train split
- It prints a table of rows and frauds per split and is idempotent: it overwrites its outputs and
  gives the same result on every run.
- **Tests:** on a tiny synthetic frame, the split boundaries are respected, the fallback triggers
  when a split is short of frauds, and R contains every test fraud.

**P1.3 `ml/features.py` (1 h)**
- `FEATURE_NAMES` is read from `contracts/features.json` (works from repo root and inside the
  image at `/app/contracts/features.json`; resolve the path relative to the package).
- `build_features(cols: Mapping[str, np.ndarray]) -> np.ndarray` returns a float32 array of shape
  (n, 14), in contract order. The input keys are `type, amount, old_balance_orig,
  old_balance_dest, step, name_dest`.
- Pure NumPy, so the API needs no pandas. Training passes DataFrame columns (`df[c].to_numpy()`);
  the API passes one-element arrays. **Same function, same code path.**
- The definitions are exactly those in `features.json`, for example
  `amount_to_balance_ratio = amount / (old_balance_orig + 1)` and
  `dest_is_merchant = name_dest starts with "M"`.
- **Tests:** each feature on hand-built rows (including a zero balance and an exact drain); the
  output column order equals `FEATURE_NAMES`; no excluded column is read.

**P1.4 `ml/train.py` and `ml/metrics.py` (1.5 h)**
- `training_sample(train_df, seed) -> DataFrame`: all frauds plus 10% of non-frauds (seeded).
  It lives in `ml/data.py` (PR A), because C1 already needs it for `train_sample_s1.parquet`;
  `ml/train.py` imports it from there.
- `train_model(train_df, val_df, seed, extra_df=None, extra_weight=10) -> xgb.Booster`:
  - Parameters as in master section 9: `objective=binary:logistic`, `eval_metric=aucpr`,
    `tree_method=hist`, `max_depth=6`, `eta=0.1`, `subsample=0.8`, `colsample_bytree=0.8`,
    `scale_pos_weight=neg/pos` of the sample, `num_boost_round=400`,
    `early_stopping_rounds=30` on the validation DMatrix, `seed=seed`.
  - `extra_df` rows (the feedback, in CP5) get weight `extra_weight`; all other rows weight 1.
- `metrics.pr_auc(y, p)` = `sklearn.metrics.average_precision_score`. Also `recall_at(y, p, t)`
  and `review_rate(p, review_t)`.
- **Time box:** if one training run takes more than 3 minutes, lower `num_boost_round` to 250
  and note it.

**P1.5 `ml/thresholds.py` (0.5 h)**
- `choose_thresholds(y_val, p_val) -> (review, decline)`, using `precision_recall_curve`:
  - `decline` = the lowest threshold with precision ≥ 0.90; if none reaches it, the max-F1
    threshold.
  - `review` = the highest threshold with recall ≥ 0.90.
  - Then `review = min(review, decline)`. Both are rounded to 4 decimal places.
- **Tests:** a hand-made `y` and `p` with a known answer, plus the fallback case.

**P1.6 `ml/bundle.py`, `ml/reference.py`, `ml/train_champion.py` (1.5 h)**
- `bundle.write(version, booster, metadata, gate_report)` writes `ml/models/<version>/` per
  `contracts/bundle.md`. It validates `metadata` against `contracts/bundle_metadata.schema.json`
  before writing and refuses to overwrite an existing version.
- `bundle.read_pointer(name)` / `bundle.write_pointer(name, version_or_empty)` handle
  `current.txt` and `challenger.txt`. `bundle.next_version()` returns the highest `vN` + 1.
- `reference.write(version, rows_df)` writes `drift_detection/reference/<version>.json`:
  - for each of `amount, old_balance_orig, old_balance_dest, amount_to_balance_ratio, hour`:
    9 inner decile edges and 10 shares, computed from features built on `rows_df`, plus a
    2,000-value reference sample per signal (used for KS in CP5);
  - for `type`: the share of each of the 5 categories.
- **Which rows are the reference:**
  - **v1:** `replay/stream.parquet`, the traffic v1 serves in normal operation.
  - **vN from retraining:** the feedback window it was trained on.
- `python -m ml.train_champion --data-dir $FRAUD_DATA_DIR --version v1` does, in order:
  1. Train seeds 1–5.
  2. For each seed, compute PR-AUC and recall at its own decline threshold on R.
  3. Write `ml/config/quality_gates.json` with `pr_auc_floor`, `recall_floor` (each
     `floor_2dp(mean − max(3·std, 0.02))`), the per-seed values, `split_rule` and `derived_at`.
  4. Save the seed-1 model as bundle v1. Its `metadata.json` holds `recommended_thresholds`, the
     validation metrics, `training_data.paysim_step_max` and `seeds: [1,2,3,4,5]`. Its
     `gate_report.json` holds v1's values on R against the floors.
  5. Write `drift_detection/reference/v1.json`.
  6. Write `current.txt = v1`.
  7. Update `policy/policy.yaml`: `thresholds.model_version: v1`, the review and decline values,
     `version: p2`. Re-run `tests/contracts`.
- **Leakage alarm** (changed 12 Dec 2026, see `docs/plan/CHANGELOG.md`): before training the seeds,
  train one model on shuffled labels (seed 1, 50 trees, no early stopping) and score it on
  validation. Above 0.5 PR-AUC, raise an error and write nothing. A validation PR-AUC above 0.995
  is only printed as a note. (Was: raise if validation PR-AUC > 0.995, which fired on PaySim's
  exact-drain pattern although the code does not leak.)

**P1.7 C2 `ml/gate.py` (1 h)**
- Arguments exactly as in master section 7.2 C2:
  `python -m ml.gate --models-dir ml/models --data-dir $FRAUD_DATA_DIR --junit reports/model-gate.xml --json reports/model-gate.json`
- Load the floors, R, and the bundles named in `current.txt` and `challenger.txt` (if any).
- For each bundle, compute PR-AUC on R and recall at that bundle's `recommended_thresholds.decline`.
- Write `reports/model-gate.json` and a JUnit XML with one test case per bundle per metric, built
  with `xml.etree.ElementTree`, so Jenkins shows "v1 pr_auc ≥ floor" as a test.
- Exit 0 if all pass, 1 if any metric is below its floor, 2 if data or a bundle is missing.
- **Tests:** a temporary models directory with a stub bundle passes; a doctored floor fails with
  exit 1; missing R gives exit 2.

**P1.8 Consistency fixture and C3 (0.5 h)**
- `tests/fixtures/consistency_rows.csv`: 1,000 validation rows (seed 11), all types, with labels.
  The columns are the `ScoreRequest` fields plus `is_fraud`.
- `tests/consistency/test_consistency.py`: compute probabilities through `build_features` on the
  full frame (one batch) and through `build_features` one row at a time, using the champion
  bundle, and assert `max |difference| < 1e-6`. (CP2 adds a third path through the API.)

**P1.9 `ml/final_test.py`, `docs/metrics.md`, `ml/reasons.yaml` (0.5 h)**
- `final_test` evaluates v1 once on the full test split and writes `docs/metrics.md`: the split
  used and counts, validation and test PR-AUC, recall at decline, review rate, precision at
  decline, training time, and model size.
- `reasons.yaml` has one line of text per reason code in `features.json`, at most 80 characters,
  plain and non-accusatory.

## Environment notes

- `pytest.ini` sets `pythonpath = .` so tests can import `ml` and `app` from the repo root.
- Install all three requirements files into `.venv`: `requirements-dev.txt` has only tools;
  the unit tests also need `requirements-ml.txt`.
- On a machine whose Ubuntu has no Python 3.12 (Pushkar's laptop), create `.venv` with
  `uv venv --python 3.12 --seed .venv` instead of `make venv`.

## Notes from implementation (PR B)

- `ml/policy_file.py` (added): edits the threshold lines of `policy/policy.yaml` in place, keeping
  comments, bumps `version`, and validates against `policy.schema.json`. `ml/promote.py` (CP5)
  reuses it.
- `ml/train.py` cuts the booster at its best early-stopping iteration before returning it, so the
  gate and the API use exactly the selected trees with a plain `predict()`.
- `ml.train_champion` also writes `tests/fixtures/consistency_rows.csv` (P1.8) from the validation
  split: up to 50 frauds, at least 20 non-frauds per type, the rest random, seed 11. It takes
  `--seeds` (default `1,2,3,4,5`; the first is the champion), which is how the 3-seed
  simplification would be applied.
- `git_sha` in `metadata.json` comes from `$GIT_SHA` or is read from `.git` files; the scripts
  never run `git`.
- `ml/config/quality_gates.json` also records, per seed, the trees, training time and thresholds;
  `ml.final_test` reads them for `docs/metrics.md`.

## Interfaces touched

- Reads (frozen, not changed): `contracts/features.json`, `contracts/bundle.md`,
  `contracts/bundle_metadata.schema.json`, `contracts/policy.schema.json`.
- Provides to Harjot: C1 (`ml.make_datasets`), C2 (`ml.gate`), C3 (`tests/consistency`), the
  pinned requirements files, and `ml/models/current.txt`.
- No contract change is needed for this checkpoint.

## Acceptance

- [ ] `pytest tests/unit tests/consistency tests/contracts` is green.
- [ ] On the demo laptop, `python -m ml.make_datasets` prints the same split counts as on
      Pushkar's laptop (Harjot runs it; Pushkar compares).
- [ ] `python -m ml.gate …` exits 0 on `main`, and the Jenkins model-gate stage is green.
- [ ] Leakage alarm (shuffled-label control) not triggered; `docs/metrics.md` committed with real numbers,
      including the data note on the exact-drain pattern.
- [ ] `policy/policy.yaml` is `p2` with v1 thresholds and passes the contract tests.
- [ ] Tagged `cp1-done`.

**Simplifications if a task reaches 150% of its time box (in this order):** 3 seeds instead of 5
(noted in `quality_gates.json`); drop the max-F1 threshold fallback (use 0.5 and 0.9); skip
`final_test` until later.

Done: _(date and commit)_
