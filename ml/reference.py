"""Drift reference for a model version: drift_detection/reference/<version>.json.

For each numeric drift signal: 9 inner decile edges, the 10 bin shares, and a 2,000-value sample
(for KS in CP5). For transaction type: the share of each category. CP5's PSI bins current
values with these same edges (np.digitize), so reference and current shares are comparable.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd

from ml.features import FEATURE_NAMES, TXN_TYPES
from ml.train import features_of

REFERENCE_DIR = Path(__file__).resolve().parent.parent / "drift_detection" / "reference"
NUMERIC_SIGNALS = ("amount", "old_balance_orig", "old_balance_dest", "amount_to_balance_ratio", "hour")
SAMPLE_SIZE = 2000
SAMPLE_SEED = 7


def bin_shares(values: np.ndarray, edges: np.ndarray) -> np.ndarray:
    counts = np.bincount(np.digitize(values, edges), minlength=len(edges) + 1)
    return counts / max(len(values), 1)


def build(version: str, rows_df: pd.DataFrame) -> dict:
    x = features_of(rows_df)
    rng = np.random.default_rng(SAMPLE_SEED)
    signals = {}
    for name in NUMERIC_SIGNALS:
        values = x[:, FEATURE_NAMES.index(name)].astype(np.float64)
        edges = np.quantile(values, np.linspace(0.1, 0.9, 9))
        sample = rng.choice(values, size=min(SAMPLE_SIZE, len(values)), replace=False)
        signals[name] = {
            "edges": [round(float(e), 6) for e in edges],
            "shares": [round(float(s), 6) for s in bin_shares(values, edges)],
            "sample": [round(float(v), 6) for v in sample],
        }
    type_counts = rows_df["type"].value_counts()
    type_shares = {t: round(float(type_counts.get(t, 0)) / len(rows_df), 6) for t in TXN_TYPES}
    return {
        "model_version": version,
        "created_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "rows": len(rows_df),
        "signals": signals,
        "categorical": {"type": type_shares},
    }


def write(version: str, rows_df: pd.DataFrame, reference_dir: Path = REFERENCE_DIR) -> Path:
    reference_dir = Path(reference_dir)
    reference_dir.mkdir(parents=True, exist_ok=True)
    path = reference_dir / f"{version}.json"
    path.write_text(json.dumps(build(version, rows_df), indent=1) + "\n")
    return path
