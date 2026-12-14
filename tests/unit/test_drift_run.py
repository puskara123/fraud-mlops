"""C4: drift_detection.run with the Elasticsearch fetch and indexing mocked."""

import json
from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from drift_detection import run as drift
from ml import es, reference
from ml.features import FEATURE_NAMES
from ml.reference import NUMERIC_SIGNALS
from ml.train import features_of
from simulator import scenarios

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


@pytest.fixture
def setup(repo, data_dir, tmp_path):
    """A repo whose champion v1 has a reference built from the synthetic replay stream."""
    stream = pd.read_parquet(data_dir / "replay" / "stream.parquet")
    reference.write("v1", stream, reference_dir=repo / "drift_detection" / "reference")
    (repo / "ml" / "models" / "current.txt").write_text("v1\n")
    state_dir = tmp_path / "fraud-data"
    (state_dir / "state").mkdir(parents=True)
    return repo, state_dir, stream


def as_logged(rows: pd.DataFrame) -> pd.DataFrame:
    """What fetch_scores returns: the logged feature values plus txn_type."""
    x = features_of(rows)
    out = pd.DataFrame({k: x[:, FEATURE_NAMES.index(k)] for k in NUMERIC_SIGNALS})
    out["txn_type"] = rows["type"].to_numpy()
    return out


def call(setup, current, tmp_path, min_rows=500, now=NOW):
    repo, data_dir, _ = setup
    indexed = []
    code = drift.run(
        "http://es:9200",
        30,
        min_rows,
        tmp_path / "drift.json",
        data_dir,
        repo_root=repo,
        now=now,
        fetch=lambda a, b: current,
        index=indexed.extend,
    )
    return code, json.loads((tmp_path / "drift.json").read_text()), indexed


def sample(stream, name, n=3000, seed=3):
    rows = stream.sample(n=n, replace=True, random_state=seed).reset_index(drop=True)
    return scenarios.apply(name, rows, np.random.default_rng(seed))


def test_normal_traffic_is_ok(setup, tmp_path):
    code, report, events = call(setup, as_logged(sample(setup[2], "normal")), tmp_path)
    assert code == 0 and report["status"] == "ok" and report["alerting_signals"] == []
    assert report["champion"] == "v1" and report["since"] == "2026-12-14T11:30:00Z"
    assert len(events) == 6 and not any(e["alert"] for e in events)
    es.validate(events)  # every event matches log_event.schema.json


def test_drift_traffic_alerts_and_starts_cooldown(setup, tmp_path):
    code, report, events = call(setup, as_logged(sample(setup[2], "drift")), tmp_path)
    assert code == 10 and report["status"] == "alert"
    assert len(report["alerting_signals"]) >= 2 and "amount" in report["alerting_signals"]
    assert all(e["alert"] and e["level"] == "WARNING" and e["service"] == "fraud-monitor" for e in events)
    assert {e["feature"] for e in events} == {*NUMERIC_SIGNALS, "type"}
    assert len({e["run_id"] for e in events}) == 1
    es.validate(events)
    state = json.loads((setup[1] / "state" / "monitor.json").read_text())
    assert state["cooldown_until"] == "2026-12-14T12:30:00Z"

    # within the cooldown: no query, exit 0
    code, report, events = call(setup, None, tmp_path, now=NOW + timedelta(minutes=10))
    assert code == 0 and report["status"] == "cooldown" and events == []
    # after it: checks again
    code, report, _ = call(
        setup, as_logged(sample(setup[2], "drift")), tmp_path, now=NOW + timedelta(minutes=31)
    )
    assert code == 10


def test_insufficient_rows(setup, tmp_path):
    code, report, events = call(setup, as_logged(sample(setup[2], "drift", n=100)), tmp_path, min_rows=500)
    assert code == 0 and report["status"] == "insufficient_rows" and report["rows"] == 100 and events == []


def test_errors_exit_2(setup, tmp_path):
    repo, data_dir, _ = setup

    def broken(a, b):
        raise ConnectionError("refused")

    code = drift.run(
        "http://es:9200",
        30,
        10,
        tmp_path / "d.json",
        data_dir,
        repo_root=repo,
        now=NOW,
        fetch=broken,
        index=list,
    )
    assert code == 2 and json.loads((tmp_path / "d.json").read_text())["status"] == "error"
    (repo / "ml" / "models" / "current.txt").write_text("v7\n")  # no reference for v7
    code = drift.run(
        "http://es:9200",
        30,
        10,
        tmp_path / "d.json",
        data_dir,
        repo_root=repo,
        now=NOW,
        fetch=lambda a, b: None,
        index=list,
    )
    assert code == 2


def test_index_name_matches_logstash():
    assert es.index_name("2026-12-14T23:59:59.000Z") == "fraud-logs-2026.12.14"
