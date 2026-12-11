"""Shared synthetic PaySim data with a learnable fraud pattern, and a throwaway repo layout."""

import shutil
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from ml import make_datasets

REPO = Path(__file__).resolve().parents[2]
RAW_COLUMNS = [
    "step",
    "type",
    "amount",
    "nameOrig",
    "oldbalanceOrg",
    "newbalanceOrig",
    "nameDest",
    "oldbalanceDest",
    "newbalanceDest",
    "isFraud",
    "isFlaggedFraud",
]


def synthetic_paysim(n_per_step: int = 12, steps: int = 743, seed: int = 0) -> pd.DataFrame:
    """Frauds are mostly TRANSFER/CASH_OUT that drain the sender; some noise so it isn't perfect."""
    rng = np.random.default_rng(seed)
    n = n_per_step * steps
    step = np.repeat(np.arange(1, steps + 1), n_per_step)
    types = rng.choice(
        ["CASH_IN", "CASH_OUT", "DEBIT", "PAYMENT", "TRANSFER"], n, p=[0.2, 0.3, 0.05, 0.35, 0.1]
    )
    bal = rng.uniform(0, 2e5, n).round(2)
    amount = (rng.uniform(0.01, 0.5, n) * (bal + 100)).round(2)
    fraud = rng.random(n) < 0.04
    types[fraud] = rng.choice(["TRANSFER", "CASH_OUT"], fraud.sum())
    drain = fraud & (rng.random(n) < 0.8)
    amount[drain] = bal[drain]
    noisy = (~fraud) & (rng.random(n) < 0.01)  # some legitimate drains
    amount[noisy] = bal[noisy]
    dest_bal = np.where(fraud & (rng.random(n) < 0.7), 0.0, rng.uniform(0, 5e5, n).round(2))
    return pd.DataFrame(
        {
            "step": step,
            "type": types,
            "amount": amount,
            "nameOrig": [f"C{i}" for i in range(n)],
            "oldbalanceOrg": bal,
            "newbalanceOrig": 0.0,
            "nameDest": [("M" if t == "PAYMENT" else "C") + str(i) for i, t in enumerate(types)],
            "oldbalanceDest": dest_bal,
            "newbalanceDest": 0.0,
            "isFraud": fraud.astype(int),
            "isFlaggedFraud": 0,
        }
    )


@pytest.fixture(scope="session")
def data_dir(tmp_path_factory) -> Path:
    d = tmp_path_factory.mktemp("fraud-data")
    synthetic_paysim().to_csv(d / "paysim.csv", index=False)
    make_datasets.run(d, min_frauds=50)
    return d


@pytest.fixture
def repo(tmp_path) -> Path:
    """A minimal copy of the repo files that training edits."""
    root = tmp_path / "repo"
    shutil.copytree(REPO / "contracts", root / "contracts")
    shutil.copytree(REPO / "policy", root / "policy")
    (root / "ml" / "models").mkdir(parents=True)
    return root
