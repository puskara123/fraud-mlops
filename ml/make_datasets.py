"""C1: build every dataset the project uses from $FRAUD_DATA_DIR/paysim.csv.

    python -m ml.make_datasets --data-dir $FRAUD_DATA_DIR

Deterministic and idempotent: every run overwrites its outputs with identical content.
Exit codes: 0 OK, 2 error (missing or malformed input).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pandas as pd

from ml import data


def _write(df: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    df.reset_index(drop=True).to_parquet(path, index=False)


def _row(name: str, df: pd.DataFrame) -> str:
    frauds = int(df["is_fraud"].sum())
    rate = frauds / len(df) if len(df) else 0.0
    return f"{name:<22}{len(df):>12,}{frauds:>10,}{rate:>10.4%}"


def run(data_dir: Path, min_frauds: int = data.MIN_FRAUDS) -> dict:
    csv = data_dir / "paysim.csv"
    if not csv.is_file():
        raise FileNotFoundError(f"{csv} not found; download PaySim first")

    df = data.load_raw(csv)
    split, info = data.assign_split(df, min_frauds=min_frauds)
    parts = {s: df[split == s] for s in data.SPLITS}

    _write(df, data_dir / "paysim.parquet")
    for s, part in parts.items():
        _write(part, data_dir / "splits" / f"{s}.parquet")
    r = data.gate_set_r(parts["test"])
    _write(r, data_dir / "gate" / "R.parquet")
    _write(parts["test"], data_dir / "replay" / "stream.parquet")
    sample = data.training_sample(parts["train"], seed=1)
    _write(sample, data_dir / "splits" / "train_sample_s1.parquet")
    for sub in ("feedback", "state"):
        (data_dir / sub).mkdir(parents=True, exist_ok=True)

    info["gate_r"] = {"rows": len(r), "frauds": int(r["is_fraud"].sum())}
    info["train_sample_s1"] = {"rows": len(sample), "frauds": int(sample["is_fraud"].sum())}
    (data_dir / "splits" / "split.json").write_text(json.dumps(info, indent=2) + "\n")

    b = info["bounds"]
    print(
        f"Split rule: {info['rule']} (train step <= {b['train_max_step']}, "
        f"val step <= {b['val_max_step']}, test after)"
    )
    print(f"{'set':<22}{'rows':>12}{'frauds':>10}{'rate':>10}")
    for s in data.SPLITS:
        print(_row(s, parts[s]))
    print(_row("gate R", r))
    print(_row("replay stream", parts["test"]))
    print(_row("train sample (seed 1)", sample))
    return info


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data-dir", default=None, help="default: $FRAUD_DATA_DIR or /srv/fraud-data")
    args = parser.parse_args(argv)
    try:
        run(data.data_dir(args.data_dir))
    except (FileNotFoundError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
