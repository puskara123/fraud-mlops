"""ml/data.py and C1 (ml/make_datasets.py) on small synthetic PaySim files."""

import json

import numpy as np
import pandas as pd
import pytest

from ml import data, make_datasets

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


def synthetic(frauds_per_step: dict[range, int], rows_per_step: int = 20, seed: int = 0) -> pd.DataFrame:
    """A raw PaySim-shaped frame: for each step in each range, `rows_per_step` rows of which
    the given number are frauds."""
    rng = np.random.default_rng(seed)
    out = []
    for steps, n_fraud in frauds_per_step.items():
        for s in steps:
            for i in range(rows_per_step):
                out.append(
                    [
                        s,
                        rng.choice(["PAYMENT", "TRANSFER", "CASH_OUT"]),
                        float(rng.uniform(1, 1e5)),
                        f"C{s}{i}",
                        1000.0,
                        0.0,
                        f"M{s}{i}",
                        0.0,
                        0.0,
                        int(i < n_fraud),
                        0,
                    ]
                )
    return pd.DataFrame(out, columns=RAW_COLUMNS)


def write_csv(df: pd.DataFrame, tmp_path):
    path = tmp_path / "paysim.csv"
    df.to_csv(path, index=False)
    return path


def test_load_raw_renames_drops_and_ids(tmp_path):
    raw = synthetic({range(1, 4): 1}, rows_per_step=3)
    df = data.load_raw(write_csv(raw, tmp_path))
    assert list(df.columns) == data.COLUMNS
    assert not set(data.DROPPED) & set(df.columns)
    assert df["txn_id"].tolist()[:3] == ["t-0", "t-1", "t-2"]
    assert df["txn_id"].is_unique
    assert df["is_fraud"].sum() == raw["isFraud"].sum()


def test_load_raw_rejects_wrong_header(tmp_path):
    bad = synthetic({range(1, 3): 1}).rename(columns={"oldbalanceOrg": "oldbalanceOrig"})
    with pytest.raises(ValueError, match="missing PaySim columns"):
        data.load_raw(write_csv(bad, tmp_path))


def test_default_split_boundaries():
    raw = synthetic({range(1, 744): 2}, rows_per_step=4)
    df = raw.rename(columns=data.RENAME)
    split, info = data.assign_split(df, min_frauds=10)
    assert info["rule"] == "default"
    assert (df.loc[split == "train", "step"] <= 500).all()
    assert df.loc[split == "val", "step"].between(501, 620).all()
    assert (df.loc[split == "test", "step"] > 620).all()
    assert sum(info["rows"].values()) == len(df)


def test_fallback_when_a_split_is_short_of_frauds():
    # Frauds only before step 600: the default test split (> 620) would have none.
    raw = synthetic({range(1, 600): 1, range(600, 744): 0}, rows_per_step=4)
    df = raw.rename(columns=data.RENAME)
    split, info = data.assign_split(df, min_frauds=5)
    assert info["rule"] == "fallback"
    assert info["default_frauds"]["test"] == 0
    b = info["bounds"]
    # cuts fall on step boundaries, in order
    assert (df.loc[split == "train", "step"] <= b["train_max_step"]).all()
    assert (df.loc[split == "test", "step"] > b["val_max_step"]).all()
    shares = {s: info["rows"][s] / len(df) for s in data.SPLITS}
    assert shares["train"] == pytest.approx(0.70, abs=0.02)
    assert shares["val"] == pytest.approx(0.15, abs=0.02)


def test_gate_set_r_has_every_test_fraud():
    test = pd.DataFrame({"is_fraud": [1] * 30 + [0] * 1000, "step": 700})
    r = data.gate_set_r(test)
    assert r["is_fraud"].sum() == 30
    assert (r["is_fraud"] == 0).sum() == 50
    pd.testing.assert_frame_equal(r, data.gate_set_r(test))  # fixed seed


def test_training_sample():
    train = pd.DataFrame({"is_fraud": [1] * 10 + [0] * 1000})
    s1 = data.training_sample(train, seed=1)
    assert s1["is_fraud"].sum() == 10
    assert (s1["is_fraud"] == 0).sum() == 100
    assert s1.index.is_monotonic_increasing
    assert s1.index.equals(data.training_sample(train, seed=1).index)
    assert not s1.index.equals(data.training_sample(train, seed=2).index)


def test_make_datasets_end_to_end_and_idempotent(tmp_path, capsys):
    write_csv(synthetic({range(1, 744): 2}, rows_per_step=4), tmp_path)
    info = make_datasets.run(tmp_path, min_frauds=10)
    for rel in [
        "paysim.parquet",
        "splits/train.parquet",
        "splits/val.parquet",
        "splits/test.parquet",
        "splits/split.json",
        "splits/train_sample_s1.parquet",
        "gate/R.parquet",
        "replay/stream.parquet",
    ]:
        assert (tmp_path / rel).is_file(), rel
    assert (tmp_path / "feedback").is_dir() and (tmp_path / "state").is_dir()

    stream = pd.read_parquet(tmp_path / "replay/stream.parquet")
    assert list(stream.columns) == data.COLUMNS
    assert (stream["step"] > 620).all()
    r = pd.read_parquet(tmp_path / "gate/R.parquet")
    assert r["is_fraud"].sum() == stream["is_fraud"].sum()
    assert json.loads((tmp_path / "splits/split.json").read_text()) == info
    assert "Split rule: default" in capsys.readouterr().out

    first = {p: p.read_bytes() for p in tmp_path.rglob("*.parquet")}
    make_datasets.run(tmp_path, min_frauds=10)
    assert first == {p: p.read_bytes() for p in tmp_path.rglob("*.parquet")}


def test_cli_missing_csv_exits_2(tmp_path):
    assert make_datasets.main(["--data-dir", str(tmp_path)]) == 2
