"""C5: retrain on the labelled feedback window, then two gate sets, run by Jenkins `fraud-retrain`.

    python -m ml.retrain --data-dir $FRAUD_DATA_DIR --since 2026-12-14T10:00:00Z \
        --es-url http://localhost:9200 --report reports/gate_report.json

Candidate = training sample (seed 1) + 70% of the feedback at weight 10. Gates, all required:
  floors        candidate PR-AUC and recall on R >= ml/config/quality_gates.json (same as C2)
  no forgetting candidate PR-AUC on R >= champion PR-AUC on R - 0.01
  must improve  candidate PR-AUC on N >= champion PR-AUC on N + 0.01   (N = the other 30%)
Exit codes: 0 passed (bundle vN written, challenger.txt = vN, last line NEW_VERSION=vN),
1 rejected (no repo files changed), 2 error. Never runs git.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import xgboost as xgb
from sklearn.model_selection import train_test_split

from ml import bundle, data, es, reference
from ml.features import FEATURE_NAMES
from ml.metrics import pr_auc, recall_at, review_rate
from ml.thresholds import choose_thresholds
from ml.train import predict, train_model

REPO_ROOT = Path(__file__).resolve().parent.parent
MIN_ROWS, MIN_FRAUDS = 1_000, 30
N_SHARE, SPLIT_SEED = 0.30, 7
FEEDBACK_WEIGHT = 10.0
FORGET_TOLERANCE = 0.01
IMPROVE_MARGIN = 0.01
SERVICE = "fraud-retrain"
FEEDBACK_COLUMNS = [
    "ts",
    "txn_id",
    "step",
    "type",
    "amount",
    "name_orig",
    "old_balance_orig",
    "name_dest",
    "old_balance_dest",
    "is_fraud",
    "scenario",
]


class RetrainError(Exception):
    """Exit 2."""


def now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_feedback(feedback_dir: Path, since: datetime) -> pd.DataFrame:
    files = sorted(feedback_dir.glob("batch_*.csv"))
    if not files:
        raise RetrainError(f"no feedback files in {feedback_dir}")
    frames = [
        pd.read_csv(f, dtype={"txn_id": str, "name_orig": str, "name_dest": str, "type": str}) for f in files
    ]
    fb = pd.concat(frames, ignore_index=True)
    missing = set(FEEDBACK_COLUMNS) - set(fb.columns)
    if missing:
        raise RetrainError(f"feedback is missing columns: {sorted(missing)}")
    fb["ts"] = pd.to_datetime(fb["ts"], utc=True)
    fb = fb[fb["ts"] >= since].reset_index(drop=True)
    fb["is_fraud"] = fb["is_fraud"].astype(int)
    if len(fb) < MIN_ROWS or fb["is_fraud"].sum() < MIN_FRAUDS:
        raise RetrainError(
            f"not enough feedback since {since:%Y-%m-%dT%H:%M:%SZ}: {len(fb)} rows, "
            f"{int(fb['is_fraud'].sum())} frauds (need {MIN_ROWS} and {MIN_FRAUDS})"
        )
    return fb


def gate(name: str, dataset: str, value: float, threshold: float) -> dict:
    return {
        "name": name,
        "dataset": dataset,
        "value": round(value, 4),
        "threshold": round(threshold, 4),
        "passed": bool(value >= threshold),
    }


def run(
    data_dir: Path, since: str, report_path: Path, es_url: str | None = None, repo_root: Path = REPO_ROOT
) -> int:
    repo_root = Path(repo_root)
    models_dir = repo_root / "ml" / "models"
    report_path = Path(report_path)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report: dict = {"evaluated_at": now_iso(), "since": since}

    def write_report(**fields) -> None:
        report.update(fields)
        report_path.write_text(json.dumps(report, indent=2) + "\n")

    try:
        since_dt = datetime.fromisoformat(since.replace("Z", "+00:00"))
        if since_dt.tzinfo is None:
            since_dt = since_dt.replace(tzinfo=UTC)
        champion_version = bundle.read_pointer("current", models_dir)
        if champion_version is None:
            raise RetrainError("ml/models/current.txt is missing or empty")
        champion, champion_meta = bundle.read(champion_version, models_dir)
        floors = json.loads((repo_root / "ml" / "config" / "quality_gates.json").read_text())
        fb = load_feedback(data_dir / "feedback", since_dt)
        sample = pd.read_parquet(data_dir / "splits" / "train_sample_s1.parquet")
        val = pd.read_parquet(data_dir / "splits" / "val.parquet")
        r = pd.read_parquet(data_dir / "gate" / "R.parquet")
    except (RetrainError, OSError, ValueError, xgb.core.XGBoostError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        write_report(decision="error", error=str(exc))
        return 2

    # train_test_split returns (70% part, 30% part): train-extra first, N second.
    extra, n_set = train_test_split(fb, test_size=N_SHARE, stratify=fb["is_fraud"], random_state=SPLIT_SEED)
    extra = extra[data.COLUMNS]
    candidate = train_model(sample, val, seed=1, extra_df=extra, extra_weight=FEEDBACK_WEIGHT)
    p_val = predict(candidate, val)
    review, decline = choose_thresholds(val["is_fraud"].to_numpy(), p_val)

    cand_r, champ_r = predict(candidate, r), predict(champion, r)
    cand_n, champ_n = predict(candidate, n_set), predict(champion, n_set)
    m = {
        "candidate_r_pr_auc": pr_auc(r["is_fraud"], cand_r),
        "candidate_r_recall": recall_at(r["is_fraud"], cand_r, decline),
        "champion_r_pr_auc": pr_auc(r["is_fraud"], champ_r),
        "candidate_n_pr_auc": pr_auc(n_set["is_fraud"], cand_n),
        "champion_n_pr_auc": pr_auc(n_set["is_fraud"], champ_n),
    }
    gates = [
        gate("pr_auc_floor", "R", m["candidate_r_pr_auc"], floors["pr_auc_floor"]),
        gate("recall_floor", "R", m["candidate_r_recall"], floors["recall_floor"]),
        gate("no_forgetting", "R", m["candidate_r_pr_auc"], m["champion_r_pr_auc"] - FORGET_TOLERANCE),
        gate("must_improve", "N", m["candidate_n_pr_auc"], m["champion_n_pr_auc"] + IMPROVE_MARGIN),
    ]
    passed = all(g["passed"] for g in gates)
    version = bundle.next_version(models_dir)
    window = {
        "from": fb["ts"].min().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "to": fb["ts"].max().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "rows": len(fb),
    }
    summary = "; ".join(
        f"{g['name']} {g['value']} vs {g['threshold']} {'ok' if g['passed'] else 'FAIL'}" for g in gates
    )
    write_report(
        champion=champion_version,
        candidate=version,
        decision="passed" if passed else "rejected",
        gates=gates,
        metrics={k: round(v, 4) for k, v in m.items()},
        rows={
            "feedback": len(fb),
            "feedback_frauds": int(fb["is_fraud"].sum()),
            "n": len(n_set),
            "n_frauds": int(n_set["is_fraud"].sum()),
            "train_extra": len(extra),
            "r": len(r),
        },
        recommended_thresholds={"review": review, "decline": decline},
        feedback_window=window,
        trees=candidate.num_boosted_rounds(),
    )
    for g in gates:
        print(
            f"{'PASS' if g['passed'] else 'FAIL'}  {g['name']:<14} {g['dataset']}  {g['value']:.4f} "
            f"(needs >= {g['threshold']:.4f})"
        )

    if passed:
        metadata = {
            "version": version,
            "created_at": now_iso(),
            "git_sha": bundle.git_sha(repo_root),
            "xgboost_version": xgb.__version__,
            "feature_names": FEATURE_NAMES,
            "training_data": {
                "paysim_step_max": champion_meta["training_data"]["paysim_step_max"],
                "feedback_window": window,
            },
            "seeds": [1],
            "metrics": {
                "val_pr_auc": round(pr_auc(val["is_fraud"], p_val), 4),
                "val_recall_at_decline": round(recall_at(val["is_fraud"], p_val, decline), 4),
                "val_review_rate": round(review_rate(p_val, review), 6),
            },
            "recommended_thresholds": {"review": review, "decline": decline},
        }
        bundle.write(version, candidate, metadata, report, models_dir=models_dir)
        reference.write(version, fb[data.COLUMNS], reference_dir=repo_root / "drift_detection" / "reference")
        bundle.write_pointer("challenger", version, models_dir=models_dir)

    es.emit_lifecycle(es_url, SERVICE, "retrain_passed" if passed else "retrain_rejected", version, summary)
    if passed:
        print(f"NEW_VERSION={version}")
        return 0
    print(f"rejected: {summary}")
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data-dir", default=None, help="default: $FRAUD_DATA_DIR or /srv/fraud-data")
    parser.add_argument("--since", required=True, help="ISO 8601 UTC, e.g. 2026-12-14T10:00:00Z")
    parser.add_argument("--es-url", default=None)
    parser.add_argument("--report", default="reports/gate_report.json")
    args = parser.parse_args(argv)
    return run(data.data_dir(args.data_dir), args.since, Path(args.report), es_url=args.es_url)


if __name__ == "__main__":
    sys.exit(main())
