import json

import numpy as np
import pytest
import xgboost as xgb
import yaml

from ml import bundle, policy_file, reference
from ml.features import FEATURE_NAMES, TXN_TYPES
from ml.train import predict, train_model, training_sample


def tiny_booster():
    rng = np.random.default_rng(0)
    x = rng.random((50, len(FEATURE_NAMES)))
    return xgb.train(
        {"objective": "binary:logistic"}, xgb.DMatrix(x, label=x[:, 0] > 0.5, feature_names=FEATURE_NAMES), 2
    )


def metadata(version="v1"):
    return {
        "version": version,
        "created_at": "2026-12-12T00:00:00Z",
        "git_sha": "abcdef1",
        "xgboost_version": xgb.__version__,
        "feature_names": FEATURE_NAMES,
        "training_data": {"paysim_step_max": 500, "feedback_window": None},
        "seeds": [1],
        "metrics": {"val_pr_auc": 0.8, "val_recall_at_decline": 0.6, "val_review_rate": 0.01},
        "recommended_thresholds": {"review": 0.4, "decline": 0.9},
    }


def test_write_read_and_immutability(tmp_path):
    bundle.write("v1", tiny_booster(), metadata(), {"decision": "passed"}, models_dir=tmp_path)
    assert {p.name for p in (tmp_path / "v1").iterdir()} == {
        "model.json",
        "metadata.json",
        "gate_report.json",
    }
    booster, meta = bundle.read("v1", tmp_path)
    assert meta["feature_names"] == FEATURE_NAMES
    assert booster.num_features() == len(FEATURE_NAMES)
    with pytest.raises(FileExistsError):
        bundle.write("v1", tiny_booster(), metadata(), {}, models_dir=tmp_path)


def test_invalid_metadata_is_rejected_before_writing(tmp_path):
    bad = metadata()
    del bad["seeds"]
    with pytest.raises(ValueError, match="invalid"):
        bundle.write("v1", tiny_booster(), bad, {}, models_dir=tmp_path)
    assert not (tmp_path / "v1").exists()


def test_pointers_and_next_version(tmp_path):
    assert bundle.next_version(tmp_path) == "v1"
    assert bundle.read_pointer("current", tmp_path) is None
    bundle.write("v1", tiny_booster(), metadata(), {}, models_dir=tmp_path)
    bundle.write("v2", tiny_booster(), metadata("v2"), {}, models_dir=tmp_path)
    bundle.write_pointer("current", "v2", tmp_path)
    bundle.write_pointer("challenger", None, tmp_path)
    assert bundle.read_pointer("current", tmp_path) == "v2"
    assert bundle.read_pointer("challenger", tmp_path) is None
    assert (tmp_path / "challenger.txt").read_text() == ""
    assert bundle.next_version(tmp_path) == "v3"
    with pytest.raises(FileNotFoundError):
        bundle.write_pointer("current", "v9", tmp_path)
    with pytest.raises(ValueError):
        bundle.read_pointer("other", tmp_path)


def test_git_sha_from_env(monkeypatch):
    monkeypatch.setenv("GIT_SHA", "1234567")
    assert bundle.git_sha() == "1234567"


def test_train_model_and_extra_rows(data_dir):
    import pandas as pd

    train = pd.read_parquet(data_dir / "splits" / "train.parquet")
    val = pd.read_parquet(data_dir / "splits" / "val.parquet")
    sample = training_sample(train, seed=1)
    booster = train_model(sample, val, seed=1, num_boost_round=30)
    p = predict(booster, val)
    assert p.shape == (len(val),) and ((p >= 0) & (p <= 1)).all()
    assert booster.num_boosted_rounds() <= 30
    weighted = train_model(sample, val, seed=1, extra_df=val.head(200), extra_weight=10, num_boost_round=30)
    assert weighted.num_boosted_rounds() >= 1


def test_reference_structure(data_dir, tmp_path):
    import pandas as pd

    stream = pd.read_parquet(data_dir / "replay" / "stream.parquet")
    path = reference.write("v1", stream, reference_dir=tmp_path)
    ref = json.loads(path.read_text())
    assert set(ref["signals"]) == set(reference.NUMERIC_SIGNALS)
    for sig in ref["signals"].values():
        assert len(sig["edges"]) == 9 and len(sig["shares"]) == 10
        assert sum(sig["shares"]) == pytest.approx(1.0, abs=1e-4)
        assert len(sig["sample"]) == min(reference.SAMPLE_SIZE, len(stream))
    assert set(ref["categorical"]["type"]) == set(TXN_TYPES)
    assert sum(ref["categorical"]["type"].values()) == pytest.approx(1.0, abs=1e-4)


def test_policy_set_thresholds_keeps_comments(repo):
    path = repo / "policy" / "policy.yaml"
    before = path.read_text()
    expected = f"p{int(yaml.safe_load(before)['version'][1:]) + 1}"
    new_version = policy_file.set_thresholds("v1", 0.3, 0.8, path=path)
    after = path.read_text()
    policy = yaml.safe_load(after)
    assert new_version == expected and policy["version"] == expected
    assert policy["thresholds"] == {"model_version": "v1", "review": 0.3, "decline": 0.8}
    assert [line for line in before.splitlines() if line.lstrip().startswith("#")] == [
        line for line in after.splitlines() if line.lstrip().startswith("#")
    ]
    with pytest.raises(ValueError, match="review threshold is above decline"):
        policy_file.set_thresholds("v1", 0.9, 0.5, path=path)
    assert yaml.safe_load(path.read_text())["version"] == expected  # failed edit wrote nothing
