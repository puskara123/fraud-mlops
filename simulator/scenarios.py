"""Traffic scenarios for the lifecycle demo (C9).

    apply(name, rows, rng, poison=False) -> DataFrame

`rows` is a random sample of replay/stream.parquet (the harness samples). The output keeps the same
columns, dtypes and row count.

- normal: unchanged.
- drift: (1) non-fraud amounts x 2.5, without turning non-draining TRANSFER/CASH_OUT payments into
  drains; (2) TRANSFER share raised to 40% by relabelling PAYMENT rows; (3) INJECTION_RATE of rows
  replaced by a new fraud pattern the champion has not seen: CASH_OUT of 60-90% of the balance
  (a partial drain; PaySim's own frauds take exactly 100%).
- poison=True: afterwards, is_fraud flipped on a random 50% of rows (the bad-model demo).
"""

from __future__ import annotations

import numpy as np
import pandas as pd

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
SCENARIOS = ("normal", "drift")
AMOUNT_FACTOR = 2.5
NON_DRAIN_CAP = 0.99  # a shifted non-drain stays just below the balance (equal = fraud signature)
TRANSFER_SHARE = 0.40
INJECTION_RATE = 0.03  # raise to 0.05, then 0.08 if the must-improve gate fails at I2 (CHANGELOG)
INJECTED_MIN_BALANCE = 10_000.0
POISON_SHARE = 0.5


def _c_name(name: str) -> str:
    return "C" + name[1:] if name[:1] in ("M", "C") else "C" + name


def _drift(df: pd.DataFrame, rng: np.random.Generator) -> pd.DataFrame:
    n = len(df)
    fraud = df["is_fraud"].to_numpy() == 1

    # 1. covariate shift on legitimate amounts
    old_amount = df["amount"].to_numpy(dtype=float)
    balance = df["old_balance_orig"].to_numpy(dtype=float)
    new_amount = np.where(fraud, old_amount, old_amount * AMOUNT_FACTOR)
    guard = (
        ~fraud & df["type"].isin(["TRANSFER", "CASH_OUT"]).to_numpy() & (balance > 0) & (old_amount < balance)
    )
    new_amount = np.where(guard, np.minimum(new_amount, NON_DRAIN_CAP * balance), new_amount)
    df["amount"] = np.round(new_amount, 2)

    # 2. TRANSFER share up to 40% (relabel legitimate PAYMENT rows)
    need = int(round(TRANSFER_SHARE * n)) - int((df["type"] == "TRANSFER").sum())
    payments = np.flatnonzero((df["type"] == "PAYMENT").to_numpy() & ~fraud)
    if need > 0 and payments.size:
        pick = rng.choice(payments, size=min(need, payments.size), replace=False)
        cols = df.columns.get_indexer(["type", "name_dest"])
        df.iloc[pick, cols[0]] = "TRANSFER"
        df.iloc[pick, cols[1]] = [_c_name(x) for x in df["name_dest"].to_numpy()[pick]]

    # 3. inject partial-drain frauds over legitimate, non-TRANSFER rows
    k = int(round(INJECTION_RATE * n))
    pool = np.flatnonzero((df["type"] != "TRANSFER").to_numpy() & (df["is_fraud"].to_numpy() == 0))
    if k and pool.size:
        pick = rng.choice(pool, size=min(k, pool.size), replace=False)
        bal = df["old_balance_orig"].to_numpy(dtype=float)[pick]
        bal = np.where(
            bal >= INJECTED_MIN_BALANCE, bal, rng.uniform(INJECTED_MIN_BALANCE, 200_000, pick.size)
        )
        dest = df["old_balance_dest"].to_numpy(dtype=float)[pick]
        dest = np.where(dest > 0, dest, rng.uniform(1_000, 100_000, pick.size))
        set_ = {
            "type": "CASH_OUT",
            "old_balance_orig": np.round(bal, 2),
            "amount": np.round(rng.uniform(0.6, 0.9, pick.size) * bal, 2),
            "old_balance_dest": np.round(dest, 2),
            "name_dest": [_c_name(x) for x in df["name_dest"].to_numpy()[pick]],
            "is_fraud": 1,
            "txn_id": [f"t-inj-{rng.integers(0, 2**48):012x}" for _ in range(pick.size)],
        }
        for col, values in set_.items():
            df.iloc[pick, df.columns.get_loc(col)] = values
    return df


def apply(name: str, rows: pd.DataFrame, rng: np.random.Generator, poison: bool = False) -> pd.DataFrame:
    if name not in SCENARIOS:
        raise ValueError(f"unknown scenario {name!r}; expected one of {SCENARIOS}")
    missing = set(COLUMNS) - set(rows.columns)
    if missing:
        raise ValueError(f"rows are missing columns: {sorted(missing)}")
    dtypes = rows.dtypes
    df = rows.copy().reset_index(drop=True)
    if name == "drift":
        df = _drift(df, rng)
    if poison:
        flip = rng.choice(len(df), size=int(round(POISON_SHARE * len(df))), replace=False)
        col = df.columns.get_loc("is_fraud")
        df.iloc[flip, col] = 1 - df["is_fraud"].to_numpy()[flip]
    return df.astype(dtypes.to_dict())
