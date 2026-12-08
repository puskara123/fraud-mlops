"""The only feature code in the project, shared by training and serving.

Training passes whole DataFrame columns (``df[c].to_numpy()``); the API passes one-element
arrays. Both go through ``build_features``, so the model always sees identical inputs.
Pure NumPy: the image needs no pandas.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

import numpy as np

# Resolves to <repo>/contracts/features.json, and to /app/contracts/features.json in the image.
FEATURES_PATH = Path(__file__).resolve().parent.parent / "contracts" / "features.json"

_CONTRACT = json.loads(FEATURES_PATH.read_text())
FEATURE_NAMES: list[str] = [f["name"] for f in _CONTRACT["features"]]
REASON_CODES: dict[str, str] = {f["name"]: f["reason_code"] for f in _CONTRACT["features"]}

TXN_TYPES = ("CASH_IN", "CASH_OUT", "DEBIT", "PAYMENT", "TRANSFER")

# The only input fields feature code may read. Everything else (post-transaction balances,
# isFlaggedFraud, the sender's name) is excluded by contract.
INPUT_KEYS = ("type", "amount", "old_balance_orig", "old_balance_dest", "step", "name_dest")


def build_features(cols: Mapping[str, np.ndarray]) -> np.ndarray:
    """Return a float32 array of shape (n, 14), columns in FEATURE_NAMES order."""
    txn_type = np.asarray(cols["type"], dtype=str)
    amount = np.asarray(cols["amount"], dtype=np.float64)
    bal_orig = np.asarray(cols["old_balance_orig"], dtype=np.float64)
    bal_dest = np.asarray(cols["old_balance_dest"], dtype=np.float64)
    step = np.asarray(cols["step"], dtype=np.int64)
    name_dest = np.asarray(cols["name_dest"], dtype=str)

    n = txn_type.shape[0]
    if not all(a.shape == (n,) for a in (amount, bal_orig, bal_dest, step, name_dest)):
        raise ValueError("all input columns must be 1-D and the same length")
    unknown = set(np.unique(txn_type)) - set(TXN_TYPES)
    if unknown:
        raise ValueError(f"unknown transaction type(s): {sorted(unknown)}")

    values: dict[str, np.ndarray] = {f"type_{t}": txn_type == t for t in TXN_TYPES}
    values.update(
        {
            "amount": amount,
            "old_balance_orig": bal_orig,
            "old_balance_dest": bal_dest,
            "hour": step % 24,
            "amount_to_balance_ratio": amount / (bal_orig + 1.0),
            "drains_origin": (bal_orig > 0) & (amount >= bal_orig),
            "orig_zero_balance": bal_orig == 0,
            "dest_zero_balance": bal_dest == 0,
            "dest_is_merchant": np.char.startswith(name_dest, "M"),
        }
    )
    if set(values) != set(FEATURE_NAMES):
        raise RuntimeError("ml/features.py is out of step with contracts/features.json")

    out = np.empty((n, len(FEATURE_NAMES)), dtype=np.float32)
    for j, name in enumerate(FEATURE_NAMES):
        out[:, j] = values[name]
    return out
