"""ml/features.py against contracts/features.json, on hand-built rows."""

import json
from collections.abc import Mapping
from pathlib import Path

import numpy as np
import pytest

from ml.features import FEATURE_NAMES, INPUT_KEYS, TXN_TYPES, build_features

CONTRACT = json.loads((Path(__file__).resolve().parents[2] / "contracts" / "features.json").read_text())


def rows(**overrides):
    base = {
        "type": ["PAYMENT"],
        "amount": [100.0],
        "old_balance_orig": [1000.0],
        "old_balance_dest": [50.0],
        "step": [1],
        "name_dest": ["C123"],
    }
    base.update(overrides)
    return {k: np.asarray(v) for k, v in base.items()}


def feat(x: np.ndarray, name: str, i: int = 0) -> float:
    return float(x[i, FEATURE_NAMES.index(name)])


def test_names_and_order_match_contract():
    assert FEATURE_NAMES == [f["name"] for f in CONTRACT["features"]]
    assert len(FEATURE_NAMES) == 14


def test_shape_and_dtype():
    x = build_features(
        rows(
            type=["PAYMENT", "TRANSFER"],
            amount=[1, 2],
            old_balance_orig=[3, 4],
            old_balance_dest=[5, 6],
            step=[1, 2],
            name_dest=["M1", "C2"],
        )
    )
    assert x.shape == (2, 14)
    assert x.dtype == np.float32


@pytest.mark.parametrize("txn_type", TXN_TYPES)
def test_type_one_hot(txn_type):
    x = build_features(rows(type=[txn_type]))
    for t in TXN_TYPES:
        assert feat(x, f"type_{t}") == (1.0 if t == txn_type else 0.0)


def test_raw_numeric_passthrough():
    x = build_features(rows(amount=[123.5], old_balance_orig=[456.0], old_balance_dest=[789.0]))
    assert feat(x, "amount") == 123.5
    assert feat(x, "old_balance_orig") == 456.0
    assert feat(x, "old_balance_dest") == 789.0


@pytest.mark.parametrize(("step", "hour"), [(1, 1), (23, 23), (24, 0), (25, 1), (743, 743 % 24)])
def test_hour(step, hour):
    assert feat(build_features(rows(step=[step])), "hour") == hour


def test_amount_to_balance_ratio():
    x = build_features(rows(amount=[500.0], old_balance_orig=[999.0]))
    assert feat(x, "amount_to_balance_ratio") == pytest.approx(0.5)


def test_zero_sender_balance():
    x = build_features(rows(amount=[200.0], old_balance_orig=[0.0]))
    assert feat(x, "orig_zero_balance") == 1.0
    assert feat(x, "drains_origin") == 0.0  # nothing to drain
    assert feat(x, "amount_to_balance_ratio") == pytest.approx(200.0)


def test_exact_drain():
    x = build_features(rows(amount=[1000.0], old_balance_orig=[1000.0]))
    assert feat(x, "drains_origin") == 1.0
    assert feat(x, "orig_zero_balance") == 0.0


def test_partial_spend_is_not_a_drain():
    assert feat(build_features(rows(amount=[999.99], old_balance_orig=[1000.0])), "drains_origin") == 0.0


def test_payee_flags():
    x = build_features(
        rows(
            type=["PAYMENT", "TRANSFER"],
            amount=[1, 1],
            old_balance_orig=[5, 5],
            old_balance_dest=[0.0, 10.0],
            step=[1, 1],
            name_dest=["M999", "C999"],
        )
    )
    assert feat(x, "dest_zero_balance", 0) == 1.0
    assert feat(x, "dest_zero_balance", 1) == 0.0
    assert feat(x, "dest_is_merchant", 0) == 1.0
    assert feat(x, "dest_is_merchant", 1) == 0.0


def test_batch_equals_row_by_row():
    rng = np.random.default_rng(0)
    n = 200
    cols = {
        "type": rng.choice(TXN_TYPES, n),
        "amount": rng.uniform(0, 1e6, n),
        "old_balance_orig": rng.choice([0.0, 1e3, 5e5], n),
        "old_balance_dest": rng.choice([0.0, 2e4], n),
        "step": rng.integers(1, 744, n),
        "name_dest": rng.choice(["M1", "C1"], n),
    }
    batch = build_features(cols)
    single = np.vstack([build_features({k: v[i : i + 1] for k, v in cols.items()}) for i in range(n)])
    np.testing.assert_array_equal(batch, single)


class RecordingMapping(Mapping):
    """Fails on any key outside the allowed inputs and records what was read."""

    def __init__(self, data):
        self._data, self.read = data, set()

    def __getitem__(self, key):
        self.read.add(key)
        return self._data[key]

    def __iter__(self):
        return iter(self._data)

    def __len__(self):
        return len(self._data)


def test_reads_only_allowed_inputs():
    data = rows()
    data.update(
        {
            "new_balance_orig": np.asarray([0.0]),
            "new_balance_dest": np.asarray([0.0]),
            "name_orig": np.asarray(["C1"]),
            "is_flagged_fraud": np.asarray([0]),
            "is_fraud": np.asarray([1]),
        }
    )
    m = RecordingMapping(data)
    build_features(m)
    assert m.read <= set(INPUT_KEYS)


def test_unknown_type_rejected():
    with pytest.raises(ValueError, match="unknown transaction type"):
        build_features(rows(type=["BITCOIN"]))


def test_mismatched_lengths_rejected():
    with pytest.raises(ValueError):
        build_features(rows(amount=[1.0, 2.0]))
