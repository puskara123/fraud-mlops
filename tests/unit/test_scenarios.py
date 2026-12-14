"""C9: simulator.scenarios.apply."""

import numpy as np
import pandas as pd
import pytest

from simulator import scenarios


@pytest.fixture
def stream(data_dir) -> pd.DataFrame:
    s = pd.read_parquet(data_dir / "replay" / "stream.parquet")
    rows = s.sample(n=2000, replace=len(s) < 2000, random_state=1).reset_index(drop=True)
    rows["txn_id"] = [f"t-{i}" for i in range(len(rows))]  # the harness sends unique ids
    return rows


def run(name, rows, seed=42, poison=False):
    return scenarios.apply(name, rows, np.random.default_rng(seed), poison=poison)


def test_normal_is_identity(stream):
    out = run("normal", stream)
    pd.testing.assert_frame_equal(out, stream)
    assert out is not stream


def test_drift_shape_and_dtypes(stream):
    out = run("drift", stream)
    assert list(out.columns) == list(stream.columns)
    assert (out.dtypes == stream.dtypes).all()
    assert len(out) == len(stream) and out["txn_id"].is_unique


def test_drift_transfer_share_and_injected_frauds(stream):
    out = run("drift", stream)
    assert (out["type"] == "TRANSFER").mean() == pytest.approx(scenarios.TRANSFER_SHARE, abs=0.02)
    injected = out[out["txn_id"].str.startswith("t-inj-")]
    assert abs(len(injected) - round(scenarios.INJECTION_RATE * len(stream))) <= 1
    assert (injected["type"] == "CASH_OUT").all() and (injected["is_fraud"] == 1).all()
    assert (injected["old_balance_orig"] >= scenarios.INJECTED_MIN_BALANCE).all()
    ratio = injected["amount"] / injected["old_balance_orig"]
    assert ratio.between(0.6 - 1e-6, 0.9 + 1e-6).all()  # a partial drain, never the full balance
    assert (injected["old_balance_dest"] > 0).all()
    assert injected["name_dest"].str.startswith("C").all()


def test_drift_does_not_turn_legitimate_payments_into_drains(stream):
    out = run("drift", stream)
    kept = out[~out["txn_id"].str.startswith("t-inj-")].set_index("txn_id")
    before = stream.set_index("txn_id").loc[kept.index]
    legit = (
        (before["is_fraud"] == 0)
        & before["type"].isin(["TRANSFER", "CASH_OUT"])
        & (before["amount"] < before["old_balance_orig"])
    )
    assert (kept.loc[legit, "amount"] < kept.loc[legit, "old_balance_orig"]).all()
    # amounts of legitimate rows did shift
    others = (before["is_fraud"] == 0) & (before["type"].isin(["CASH_IN", "DEBIT"]))
    assert (kept.loc[others, "amount"] >= before.loc[others, "amount"]).all()
    assert kept.loc[others, "amount"].sum() > 2 * before.loc[others, "amount"].sum()


def test_relabelled_payments_get_customer_payees(stream):
    out = run("drift", stream)
    relabelled = (stream["type"] == "PAYMENT") & (out["type"] == "TRANSFER")
    assert relabelled.any()
    assert out.loc[relabelled, "name_dest"].str.startswith("C").all()


def test_same_seed_same_output(stream):
    pd.testing.assert_frame_equal(run("drift", stream, seed=7), run("drift", stream, seed=7))
    assert not run("drift", stream, seed=7).equals(run("drift", stream, seed=8))


def test_poison_flips_half_the_labels(stream):
    clean, poisoned = run("drift", stream), run("drift", stream, poison=True)
    flipped = (clean["is_fraud"] != poisoned["is_fraud"]).sum()
    assert abs(flipped - len(stream) / 2) <= 1


def test_unknown_scenario_and_bad_columns(stream):
    with pytest.raises(ValueError, match="unknown scenario"):
        run("festive", stream)
    with pytest.raises(ValueError, match="missing columns"):
        run("normal", stream.drop(columns="name_dest"))
