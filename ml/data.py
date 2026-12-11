"""Loading, renaming and splitting PaySim, plus the derived sets (gate set R, replay stream,
seed-1 training sample). Used by ml/make_datasets.py (C1) and later by training.
"""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pandas as pd

DEFAULT_DATA_DIR = "/srv/fraud-data"

# Raw PaySim column -> contract name. Note PaySim's own spelling "oldbalanceOrg".
RENAME = {
    "step": "step",
    "type": "type",
    "amount": "amount",
    "nameOrig": "name_orig",
    "oldbalanceOrg": "old_balance_orig",
    "nameDest": "name_dest",
    "oldbalanceDest": "old_balance_dest",
    "isFraud": "is_fraud",
}
DROPPED = ("newbalanceOrig", "newbalanceDest", "isFlaggedFraud")
RAW_DTYPES = {
    "step": "int32",
    "type": "str",
    "amount": "float64",
    "nameOrig": "str",
    "oldbalanceOrg": "float64",
    "nameDest": "str",
    "oldbalanceDest": "float64",
    "isFraud": "int8",
}
# Row columns used everywhere downstream (C9 contract), in this order.
COLUMNS = [
    "txn_id",
    "step",
    "type",
    "amount",
    "name_orig",
    "old_balance_orig",
    "name_dest",
    "old_balance_dest",
    "is_fraud",
]

DEFAULT_TRAIN_MAX = 500  # train: step <= 500
DEFAULT_VAL_MAX = 620  # validation: 501..620, test: > 620
MIN_FRAUDS = 300  # fewer in any split -> fallback split
FALLBACK_SHARES = (0.70, 0.85)  # cumulative row shares at the two cuts

R_NONFRAUD_FRAC = 0.05
R_SEED = 7
SAMPLE_NONFRAUD_FRAC = 0.10
SPLITS = ("train", "val", "test")


def data_dir(path: str | os.PathLike | None = None) -> Path:
    return Path(path or os.environ.get("FRAUD_DATA_DIR", DEFAULT_DATA_DIR))


def load_raw(csv: str | os.PathLike) -> pd.DataFrame:
    """Read the PaySim CSV, keep only pre-authorisation fields, rename to contract names."""
    header = pd.read_csv(csv, nrows=0).columns
    missing = set(RENAME) - set(header)
    if missing:
        raise ValueError(f"{csv} is missing PaySim columns: {sorted(missing)}")
    df = pd.read_csv(csv, usecols=list(RENAME), dtype=RAW_DTYPES).rename(columns=RENAME)
    df["txn_id"] = "t-" + pd.RangeIndex(len(df)).astype(str)
    return df[COLUMNS]


def _split_label(step: pd.Series, train_max: int, val_max: int) -> pd.Series:
    labels = np.where(step <= train_max, "train", np.where(step <= val_max, "val", "test"))
    return pd.Series(labels, index=step.index)


def _counts(df: pd.DataFrame, split: pd.Series) -> tuple[dict, dict]:
    rows = {s: int((split == s).sum()) for s in SPLITS}
    frauds = {s: int(df.loc[split == s, "is_fraud"].sum()) for s in SPLITS}
    return rows, frauds


def _fallback_bounds(step: pd.Series) -> tuple[int, int]:
    """Cut at step boundaries so train holds ~70% of rows and validation the next ~15%."""
    per_step = step.value_counts().sort_index()
    cum = per_step.cumsum() / per_step.sum()
    steps = per_step.index.to_numpy()
    cut1 = int(np.searchsorted(cum.to_numpy(), FALLBACK_SHARES[0]))
    cut2 = int(np.searchsorted(cum.to_numpy(), FALLBACK_SHARES[1]))
    cut2 = max(cut2, cut1 + 1)
    if cut2 >= len(steps) - 1:
        raise ValueError("too few distinct steps for a three-way split")
    return int(steps[cut1]), int(steps[cut2])


def assign_split(df: pd.DataFrame, min_frauds: int = MIN_FRAUDS) -> tuple[pd.Series, dict]:
    """Return (split label per row, info). Default split, or the fallback if any split is short."""
    rule, train_max, val_max = "default", DEFAULT_TRAIN_MAX, DEFAULT_VAL_MAX
    split = _split_label(df["step"], train_max, val_max)
    rows, frauds = _counts(df, split)
    if min(frauds.values()) < min_frauds:
        default_frauds = frauds
        rule = "fallback"
        train_max, val_max = _fallback_bounds(df["step"])
        split = _split_label(df["step"], train_max, val_max)
        rows, frauds = _counts(df, split)
    info = {
        "rule": rule,
        "bounds": {"train_max_step": train_max, "val_max_step": val_max},
        "rows": rows,
        "frauds": frauds,
        "min_frauds": min_frauds,
    }
    if rule == "fallback":
        info["default_frauds"] = default_frauds
    return split, info


def training_sample(train_df: pd.DataFrame, seed: int) -> pd.DataFrame:
    """All frauds plus a seeded 10% of non-frauds, in original row order."""
    frauds = train_df[train_df["is_fraud"] == 1]
    others = train_df[train_df["is_fraud"] == 0].sample(frac=SAMPLE_NONFRAUD_FRAC, random_state=seed)
    return pd.concat([frauds, others]).sort_index()


def gate_set_r(test_df: pd.DataFrame) -> pd.DataFrame:
    """Gate set R: every test fraud plus a fixed 5% sample of test non-frauds (seed 7)."""
    frauds = test_df[test_df["is_fraud"] == 1]
    others = test_df[test_df["is_fraud"] == 0].sample(frac=R_NONFRAUD_FRAC, random_state=R_SEED)
    return pd.concat([frauds, others]).sort_index()


# Columns of a ScoreRequest (contracts/api.schema.json), used by the consistency fixture.
SCORE_REQUEST_FIELDS = [c for c in COLUMNS if c != "is_fraud"]
FIXTURE_ROWS = 1000
FIXTURE_SEED = 11
FIXTURE_FRAUDS = 50
FIXTURE_PER_TYPE = 20


def consistency_fixture(val_df: pd.DataFrame) -> pd.DataFrame:
    """1,000 validation rows (seed 11) for tests: up to 50 frauds, at least 20 non-frauds of each
    transaction type where available, the rest random. ScoreRequest fields plus is_fraud."""
    rng = np.random.default_rng(FIXTURE_SEED)

    def take(frame: pd.DataFrame, n: int) -> pd.Index:
        return frame.index if len(frame) <= n else pd.Index(rng.choice(frame.index, n, replace=False))

    chosen = take(val_df[val_df["is_fraud"] == 1], FIXTURE_FRAUDS)
    others = val_df[val_df["is_fraud"] == 0]
    for t in sorted(others["type"].unique()):
        chosen = chosen.union(take(others[others["type"] == t], FIXTURE_PER_TYPE))
    rest = val_df.index.difference(chosen)
    need = max(FIXTURE_ROWS - len(chosen), 0)
    chosen = chosen.union(pd.Index(rng.choice(rest, min(need, len(rest)), replace=False)))
    return val_df.loc[chosen.sort_values(), SCORE_REQUEST_FIELDS + ["is_fraud"]].reset_index(drop=True)
