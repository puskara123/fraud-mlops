"""C5 (ml.retrain) and C6/C7 (ml.promote) on synthetic data in a temporary repo."""

import json
from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest
import yaml

from ml import bundle, promote, retrain, train_champion
from simulator import scenarios

SINCE = "2026-12-14T10:00:00Z"


@pytest.fixture
def champion(repo, data_dir):
    train_champion.run(data_dir, seeds=(1, 2), repo_root=repo, num_boost_round=40)
    return repo


def write_feedback(data_dir, name, n=3000, poison=False, seed=5, start=SINCE, rate=None, monkeypatch=None):
    if rate is not None:
        monkeypatch.setattr(scenarios, "INJECTION_RATE", rate)
    stream = pd.read_parquet(data_dir / "replay" / "stream.parquet")
    rows = stream.sample(n=n, replace=True, random_state=seed).reset_index(drop=True)
    rows["txn_id"] = [f"t-fb-{seed}-{i}" for i in range(n)]
    out = scenarios.apply(name, rows, np.random.default_rng(seed), poison=poison)
    t0 = datetime.fromisoformat(start.replace("Z", "+00:00"))
    out.insert(0, "ts", [(t0 + timedelta(seconds=i)).strftime("%Y-%m-%dT%H:%M:%S.000Z") for i in range(n)])
    out["scenario"] = "drift_poisoned" if poison else name
    folder = data_dir / "feedback"
    for old in folder.glob("batch_*.csv"):
        old.unlink()
    out.to_csv(folder / f"batch_{t0:%Y%m%dT%H%M%SZ}.csv", index=False)
    return out


def repo_files(repo):
    return {p.relative_to(repo): p.read_bytes() for p in repo.rglob("*") if p.is_file()}


def test_learnable_new_pattern_passes(champion, data_dir, tmp_path, monkeypatch):
    write_feedback(data_dir, "drift", rate=0.08, monkeypatch=monkeypatch)
    report_path = tmp_path / "gate_report.json"
    code = retrain.run(data_dir, SINCE, report_path, repo_root=champion)
    report = json.loads(report_path.read_text())
    assert code == 0, report["gates"]
    assert report["decision"] == "passed" and report["candidate"] == "v2"
    assert report["rows"]["n"] == 900 and report["rows"]["train_extra"] == 2100  # N is the 30%
    assert {g["name"] for g in report["gates"]} == {
        "pr_auc_floor",
        "recall_floor",
        "no_forgetting",
        "must_improve",
    }
    models = champion / "ml" / "models"
    assert bundle.read_pointer("challenger", models) == "v2"
    assert bundle.read_pointer("current", models) == "v1"
    meta = json.loads((models / "v2" / "metadata.json").read_text())
    assert meta["training_data"]["feedback_window"]["rows"] == 3000
    assert (champion / "drift_detection" / "reference" / "v2.json").is_file()

    # C6: promote
    policy_before = yaml.safe_load((champion / "policy" / "policy.yaml").read_text())
    assert promote.run("challenger", repo_root=champion) == 0
    policy = yaml.safe_load((champion / "policy" / "policy.yaml").read_text())
    assert (
        bundle.read_pointer("current", models) == "v2" and bundle.read_pointer("challenger", models) is None
    )
    assert policy["thresholds"]["model_version"] == "v2"
    assert policy["thresholds"]["decline"] == meta["recommended_thresholds"]["decline"]
    assert int(policy["version"][1:]) == int(policy_before["version"][1:]) + 1
    assert promote.run("challenger", repo_root=champion) == 2  # nothing left to promote


def test_poisoned_labels_are_rejected_and_nothing_changes(champion, data_dir, tmp_path):
    write_feedback(data_dir, "drift", poison=True)
    before = repo_files(champion)
    code = retrain.run(data_dir, SINCE, tmp_path / "gate_report.json", repo_root=champion)
    report = json.loads((tmp_path / "gate_report.json").read_text())
    assert code == 1 and report["decision"] == "rejected"
    assert not next(g for g in report["gates"] if g["name"] == "no_forgetting")["passed"]
    assert repo_files(champion) == before


def test_too_little_feedback_exits_2(champion, data_dir, tmp_path):
    write_feedback(data_dir, "drift", n=500)
    assert retrain.run(data_dir, SINCE, tmp_path / "r.json", repo_root=champion) == 2
    assert "not enough feedback" in json.loads((tmp_path / "r.json").read_text())["error"]
    write_feedback(data_dir, "drift", n=3000)
    assert (
        retrain.run(data_dir, "2026-12-15T00:00:00Z", tmp_path / "r.json", repo_root=champion) == 2
    )  # all older


def test_discard(champion, data_dir, tmp_path):
    models = champion / "ml" / "models"
    assert promote.run("discard", repo_root=champion) == 0  # nothing to discard is fine
    import shutil

    shutil.copytree(models / "v1", models / "v2")
    bundle.write_pointer("challenger", "v2", models)
    assert promote.run("discard", repo_root=champion) == 0
    assert (
        bundle.read_pointer("challenger", models) is None and bundle.read_pointer("current", models) == "v1"
    )


def test_lifecycle_event_is_schema_valid():
    from ml import es

    e = es.event("lifecycle", "fraud-retrain", action="retrain_passed", model_version="v2", details="ok")
    es.validate([e])
    assert e["@timestamp"] == e["ts"] and e["pod"].startswith("fraud-retrain#")
    assert datetime.fromisoformat(e["ts"].replace("Z", "+00:00")).tzinfo == UTC
