"""End to end: train_champion, then the gate (C2) and final_test, on synthetic data."""

import json
import shutil

import pandas as pd
import pytest
import yaml

from ml import bundle, final_test, gate, train_champion
from ml.data import SCORE_REQUEST_FIELDS


@pytest.fixture
def trained(repo, data_dir):
    repo.joinpath("policy_version_before").write_text(
        yaml.safe_load((repo / "policy" / "policy.yaml").read_text())["version"]
    )
    train_champion.run(data_dir, seeds=(1, 2, 3), repo_root=repo, num_boost_round=40)
    return repo


def test_floor_rule():
    assert train_champion.floor_2dp(0.8299) == 0.82
    # small spread -> the 0.02 minimum margin applies
    assert train_champion.derive_floor([0.90, 0.90, 0.90]) == 0.88
    # large spread -> 3 * std applies
    assert train_champion.derive_floor([0.7, 0.9]) == pytest.approx(0.5)


def test_champion_outputs(trained, data_dir):
    models = trained / "ml" / "models"
    assert bundle.read_pointer("current", models) == "v1"
    assert (models / "challenger.txt").read_text() == ""
    meta = json.loads((models / "v1" / "metadata.json").read_text())
    report = json.loads((models / "v1" / "gate_report.json").read_text())
    gates = json.loads((trained / "ml" / "config" / "quality_gates.json").read_text())
    policy = yaml.safe_load((trained / "policy" / "policy.yaml").read_text())

    assert meta["seeds"] == [1, 2, 3] and meta["training_data"]["feedback_window"] is None
    assert report["decision"] == "passed"
    assert len(gates["per_seed"]) == 3 and gates["split_rule"] == "default"
    assert gates["leakage_control"]["shuffled_label_val_pr_auc"] < 0.5
    before = (trained / "policy_version_before").read_text()
    assert policy["version"] == f"p{int(before[1:]) + 1}"
    assert policy["thresholds"]["model_version"] == "v1"
    assert policy["thresholds"]["review"] == meta["recommended_thresholds"]["review"]
    assert policy["thresholds"]["decline"] == meta["recommended_thresholds"]["decline"]
    assert (trained / "drift_detection" / "reference" / "v1.json").is_file()

    fixture = pd.read_csv(trained / "tests" / "fixtures" / "consistency_rows.csv")
    assert list(fixture.columns) == SCORE_REQUEST_FIELDS + ["is_fraud"]
    assert len(fixture) == 1000 and fixture["txn_id"].is_unique
    assert fixture["type"].nunique() == 5 and fixture["is_fraud"].sum() >= 1
    val_ids = set(pd.read_parquet(data_dir / "splits" / "val.parquet")["txn_id"])
    assert set(fixture["txn_id"]) <= val_ids

    with pytest.raises(FileExistsError):
        train_champion.run(data_dir, seeds=(1,), repo_root=trained)


def test_leakage_alarm_writes_nothing(repo, data_dir):
    with pytest.raises(ValueError, match="leakage alarm"):
        train_champion.run(data_dir, seeds=(1,), repo_root=repo, control_max=0.0, num_boost_round=10)
    assert not (repo / "ml" / "models" / "v1").exists()
    assert not (repo / "ml" / "config").exists()


def gate_args(repo, data_dir, tmp_path):
    return [
        "--models-dir",
        str(repo / "ml" / "models"),
        "--data-dir",
        str(data_dir),
        "--junit",
        str(tmp_path / "gate.xml"),
        "--json",
        str(tmp_path / "gate.json"),
    ]


def test_gate_passes(trained, data_dir, tmp_path):
    assert gate.main(gate_args(trained, data_dir, tmp_path)) == 0
    result = json.loads((tmp_path / "gate.json").read_text())
    assert {c["metric"] for c in result["checks"]} == {"pr_auc", "recall"}
    assert "v1 (current) pr_auc &gt;= floor" in (tmp_path / "gate.xml").read_text()


def test_gate_fails_on_doctored_floor(trained, data_dir, tmp_path):
    path = trained / "ml" / "config" / "quality_gates.json"
    floors = json.loads(path.read_text())
    floors["pr_auc_floor"] = 1.01
    path.write_text(json.dumps(floors))
    assert gate.main(gate_args(trained, data_dir, tmp_path)) == 1
    assert "<failure" in (tmp_path / "gate.xml").read_text()


def test_gate_checks_challenger_too(trained, data_dir, tmp_path):
    models = trained / "ml" / "models"
    shutil.copytree(models / "v1", models / "v2")
    bundle.write_pointer("challenger", "v2", models)
    assert gate.main(gate_args(trained, data_dir, tmp_path)) == 0
    roles = {c["role"] for c in json.loads((tmp_path / "gate.json").read_text())["checks"]}
    assert roles == {"current", "challenger"}


def test_gate_errors(trained, data_dir, tmp_path):
    empty = tmp_path / "no-data"
    empty.mkdir()
    assert gate.main(gate_args(trained, empty, tmp_path)) == 2  # missing R
    (trained / "ml" / "models" / "current.txt").write_text("v7\n")
    assert gate.main(gate_args(trained, data_dir, tmp_path)) == 2  # missing bundle


def test_leakage_control_separates_clean_from_leaky(data_dir, monkeypatch):
    import pandas as pd

    from ml import train

    train_df = pd.read_parquet(data_dir / "splits" / "train.parquet")
    val = pd.read_parquet(data_dir / "splits" / "val.parquet")
    assert train_champion.leakage_control(train_df, val) < train_champion.LEAKAGE_CONTROL_MAX

    # Plant a code leak: feature building reads the label.
    clean = train.features_of

    def leaky(df):
        x = clean(df)
        x[:, 5] += df["is_fraud"].to_numpy() * 1e9
        return x

    monkeypatch.setattr(train, "features_of", leaky)
    assert train_champion.leakage_control(train_df, val) > train_champion.LEAKAGE_CONTROL_MAX


def test_final_test_writes_metrics(trained, data_dir):
    text = final_test.run(data_dir, repo_root=trained)
    assert (trained / "docs" / "metrics.md").read_text() == text
    assert "Champion `v1`" in text and "| test |" in text
    assert "amount equals the balance exactly" in text
