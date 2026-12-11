"""Train the champion: 5 seeds -> quality floors -> bundle v1 -> drift reference -> pointer ->
policy thresholds -> consistency fixture.

    python -m ml.train_champion --data-dir $FRAUD_DATA_DIR --version v1

Edits repo files only; never runs git.
Exit codes: 0 OK, 2 error (including the leakage alarm: a shuffled-label control).
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd
import xgboost as xgb

from ml import bundle, data, policy_file, reference
from ml.features import FEATURE_NAMES
from ml.metrics import pr_auc, recall_at, review_rate
from ml.thresholds import choose_thresholds
from ml.train import NUM_BOOST_ROUND, predict, train_model, training_sample

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SEEDS = (1, 2, 3, 4, 5)
# Leakage alarm (CHANGELOG 2026-12-12): a model trained on shuffled labels must not beat this
# validation PR-AUC. If feature code reads the label, the shuffled labels flow into the features
# and the control scores about 1.0; with no such leak it stays near the fraud rate. Leaks already
# in the raw data (post-transaction balances) are excluded by contract and by test_features.
LEAKAGE_CONTROL_MAX = 0.5
CONTROL_ROUNDS = 50
NEAR_PERFECT_VAL_PR_AUC = 0.995
MIN_FLOOR_MARGIN = 0.02


def floor_2dp(x: float) -> float:
    return math.floor(x * 100 + 1e-9) / 100


def derive_floor(values: list[float]) -> float:
    """floor_2dp(mean - max(3 * std, 0.02)), never below 0."""
    arr = np.asarray(values, dtype=float)
    return max(floor_2dp(arr.mean() - max(3 * arr.std(ddof=0), MIN_FLOOR_MARGIN)), 0.0)


def now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def leakage_control(train: pd.DataFrame, val: pd.DataFrame, seed: int = 1) -> float:
    """Validation PR-AUC of a model trained on shuffled labels, with a fixed number of trees
    (no early stopping, so validation labels play no part in training)."""
    sample = training_sample(train, seed).copy()
    sample["is_fraud"] = np.random.default_rng(seed).permutation(sample["is_fraud"].to_numpy())
    booster = train_model(sample, val, seed=seed, num_boost_round=CONTROL_ROUNDS, early_stopping_rounds=None)
    return pr_auc(val["is_fraud"], predict(booster, val))


def gate_report_for(version: str, pr_auc_r: float, recall_r: float, floors: dict, rows: int) -> dict:
    gates = [
        {
            "name": "pr_auc_floor",
            "dataset": "R",
            "value": round(pr_auc_r, 4),
            "threshold": floors["pr_auc_floor"],
            "passed": pr_auc_r >= floors["pr_auc_floor"],
        },
        {
            "name": "recall_floor",
            "dataset": "R",
            "value": round(recall_r, 4),
            "threshold": floors["recall_floor"],
            "passed": recall_r >= floors["recall_floor"],
        },
    ]
    return {
        "version": version,
        "evaluated_at": now_iso(),
        "gate_set": {"name": "R", "rows": rows},
        "gates": gates,
        "decision": "passed" if all(g["passed"] for g in gates) else "rejected",
    }


def run(
    data_dir: Path,
    version: str = "v1",
    seeds: tuple[int, ...] = DEFAULT_SEEDS,
    repo_root: Path = REPO_ROOT,
    control_max: float = LEAKAGE_CONTROL_MAX,
    num_boost_round: int = NUM_BOOST_ROUND,
) -> dict:
    repo_root = Path(repo_root)
    models_dir = repo_root / "ml" / "models"
    if (models_dir / version).exists():
        raise FileExistsError(f"bundle {version} already exists; bundles are immutable")

    splits = data_dir / "splits"
    train = pd.read_parquet(splits / "train.parquet")
    val = pd.read_parquet(splits / "val.parquet")
    r = pd.read_parquet(data_dir / "gate" / "R.parquet")
    stream = pd.read_parquet(data_dir / "replay" / "stream.parquet")
    split_info = json.loads((splits / "split.json").read_text())

    control = leakage_control(train, val, seed=seeds[0])
    print(
        f"leakage control: val PR-AUC with shuffled labels {control:.4f} "
        f"(fraud rate {val['is_fraud'].mean():.4f}, alarm above {control_max})"
    )
    if control > control_max:
        raise ValueError(
            f"leakage alarm: a model trained on shuffled labels reached val PR-AUC {control:.4f} "
            f"> {control_max}; the labels reach the features. Nothing written"
        )

    results, boosters = [], {}
    for seed in seeds:
        start = time.perf_counter()
        sample = training_sample(train, seed)
        booster = train_model(sample, val, seed=seed, num_boost_round=num_boost_round)
        seconds = time.perf_counter() - start

        p_val = predict(booster, val)
        val_auc = pr_auc(val["is_fraud"], p_val)
        if val_auc > NEAR_PERFECT_VAL_PR_AUC:
            print(
                f"note: seed {seed} validation PR-AUC {val_auc:.4f} is near-perfect; the leakage "
                "control passed, so this is the data (see docs/metrics.md)"
            )
        review, decline = choose_thresholds(val["is_fraud"].to_numpy(), p_val)
        p_r = predict(booster, r)
        results.append(
            {
                "seed": seed,
                "train_rows": len(sample),
                "trees": booster.num_boosted_rounds(),
                "train_seconds": round(seconds, 1),
                "val_pr_auc": round(val_auc, 4),
                "val_recall_at_decline": round(recall_at(val["is_fraud"], p_val, decline), 4),
                "val_review_rate": round(review_rate(p_val, review), 6),
                "review": review,
                "decline": decline,
                "r_pr_auc": round(pr_auc(r["is_fraud"], p_r), 4),
                "r_recall_at_decline": round(recall_at(r["is_fraud"], p_r, decline), 4),
            }
        )
        boosters[seed] = booster
        print(
            f"seed {seed}: val PR-AUC {val_auc:.4f}, R PR-AUC {results[-1]['r_pr_auc']:.4f}, "
            f"R recall@decline {results[-1]['r_recall_at_decline']:.4f}, "
            f"thresholds {review}/{decline}, {booster.num_boosted_rounds()} trees, {seconds:.0f}s"
        )

    floors = {
        "pr_auc_floor": derive_floor([x["r_pr_auc"] for x in results]),
        "recall_floor": derive_floor([x["r_recall_at_decline"] for x in results]),
    }
    champion = results[0]
    report = gate_report_for(version, champion["r_pr_auc"], champion["r_recall_at_decline"], floors, len(r))
    if report["decision"] != "passed":
        raise ValueError(f"champion seed {champion['seed']} fails its own floors: {report['gates']}")

    # 3. quality gates
    config = repo_root / "ml" / "config" / "quality_gates.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    gates_doc = {
        **floors,
        "rule": "floor_2dp(mean - max(3*std, 0.02)) over seeds, measured on gate set R",
        "seeds": list(seeds),
        "per_seed": results,
        "split_rule": split_info["rule"],
        "leakage_control": {
            "shuffled_label_val_pr_auc": round(control, 4),
            "alarm_above": control_max,
            "val_fraud_rate": round(float(val["is_fraud"].mean()), 6),
        },
        "derived_at": now_iso(),
    }
    config.write_text(json.dumps(gates_doc, indent=2) + "\n")

    # 4. bundle
    metadata = {
        "version": version,
        "created_at": now_iso(),
        "git_sha": bundle.git_sha(repo_root),
        "xgboost_version": xgb.__version__,
        "feature_names": FEATURE_NAMES,
        "training_data": {"paysim_step_max": split_info["bounds"]["train_max_step"], "feedback_window": None},
        "seeds": list(seeds),
        "metrics": {
            "val_pr_auc": champion["val_pr_auc"],
            "val_recall_at_decline": champion["val_recall_at_decline"],
            "val_review_rate": champion["val_review_rate"],
        },
        "recommended_thresholds": {"review": champion["review"], "decline": champion["decline"]},
    }
    bundle.write(version, boosters[champion["seed"]], metadata, report, models_dir=models_dir)

    # 5. drift reference (v1: the replay stream it serves), 6. pointer, 7. policy
    reference.write(version, stream, reference_dir=repo_root / "drift_detection" / "reference")
    bundle.write_pointer("current", version, models_dir=models_dir)
    if not (models_dir / "challenger.txt").exists():
        bundle.write_pointer("challenger", None, models_dir=models_dir)
    policy_version = policy_file.set_thresholds(
        version, champion["review"], champion["decline"], path=repo_root / "policy" / "policy.yaml"
    )

    # 8. consistency fixture for tests (validation rows only)
    fixture = repo_root / "tests" / "fixtures" / "consistency_rows.csv"
    fixture.parent.mkdir(parents=True, exist_ok=True)
    data.consistency_fixture(val).to_csv(fixture, index=False)

    print(f"floors: PR-AUC {floors['pr_auc_floor']}, recall {floors['recall_floor']}")
    print(f"bundle {version} written; current.txt = {version}; policy {policy_version}")
    return {"floors": floors, "results": results, "policy_version": policy_version}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data-dir", default=None, help="default: $FRAUD_DATA_DIR or /srv/fraud-data")
    parser.add_argument("--version", default="v1")
    parser.add_argument("--seeds", default="1,2,3,4,5", help="comma-separated; the first is the champion")
    args = parser.parse_args(argv)
    seeds = tuple(int(s) for s in args.seeds.split(","))
    try:
        run(data.data_dir(args.data_dir), version=args.version, seeds=seeds)
    except (FileNotFoundError, FileExistsError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
