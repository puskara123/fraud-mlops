# Model bundle contract (frozen at CP0)

## Layout

```
ml/models/
  current.txt          # one line: the champion's version, e.g. v1
  challenger.txt       # empty, or one line with the challenger's version
  v1/
    model.json         # xgboost Booster.save_model(...) in JSON format
    metadata.json      # validated by contracts/bundle_metadata.schema.json
    gate_report.json   # gate results that admitted this bundle
  v2/
    ...
```

## Rules

- Versions are `v<integer>`, increasing by one: `v1`, `v2`, ... `fixture` is reserved for the small
  test model used by CP2 before CP1 delivers.
- A bundle directory is immutable once committed. A new model is always a new version.
- `metadata.json.feature_names` must equal `contracts/features.json`, in order. The app refuses to
  load a bundle that does not match.
- `current.txt` must always name an existing bundle. `challenger.txt` is either empty or names an
  existing bundle different from the champion.
- Only these commits change the pointer files:
  - `fraud-retrain` sets `challenger.txt` (commit message starts with `[retrain]`).
  - `fraud-promote` sets `current.txt` to the challenger, empties `challenger.txt` and updates
    `policy/policy.yaml` thresholds in the same commit (message starts with `[promote]`).
  - A discard empties `challenger.txt` (message starts with `[discard]`).
- Rollback of a promotion is `git revert` of the `[promote]` commit.
- Both bundles named by the pointer files are baked into the image at build time.

## gate_report.json (content fixed in CP1 and CP5)

Records which gates ran, on which data, the measured values, the thresholds and pass or fail.
