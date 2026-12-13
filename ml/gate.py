"""C2: model quality gate, run by the main pipeline.

    python -m ml.gate --models-dir ml/models --data-dir $FRAUD_DATA_DIR \
        --junit reports/model-gate.xml --json reports/model-gate.json

Checks the champion (current.txt) and the challenger (challenger.txt, if set) against the floors
in ml/config/quality_gates.json, on gate set R. Exit codes: 0 pass, 1 a bundle is below a floor,
2 error (missing data, floors or bundle).
"""

from __future__ import annotations

import argparse
import json
import sys
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from ml import bundle, data
from ml.features import FEATURE_NAMES
from ml.metrics import pr_auc, recall_at
from ml.train import predict


class GateError(Exception):
    """Missing or unusable input: exit 2."""


def evaluate(models_dir: Path, data_dir: Path) -> dict:
    floors_path = models_dir.parent / "config" / "quality_gates.json"
    r_path = data_dir / "gate" / "R.parquet"
    for path in (floors_path, r_path):
        if not path.is_file():
            raise GateError(f"{path} not found")
    floors = json.loads(floors_path.read_text())
    r = pd.read_parquet(r_path)

    versions = [(role, bundle.read_pointer(role, models_dir)) for role in bundle.POINTERS]
    if versions[0][1] is None:
        raise GateError(f"{models_dir}/current.txt is missing or empty")

    checks = []
    for role, version in versions:
        if version is None:
            continue
        try:
            booster, metadata = bundle.read(version, models_dir)
        except Exception as exc:  # missing or unreadable bundle files
            raise GateError(f"cannot load bundle {version}: {exc}") from exc
        if metadata.get("feature_names") != FEATURE_NAMES:
            raise GateError(f"bundle {version} feature_names do not match contracts/features.json")
        p = predict(booster, r)
        decline = metadata["recommended_thresholds"]["decline"]
        measured = {"pr_auc": pr_auc(r["is_fraud"], p), "recall": recall_at(r["is_fraud"], p, decline)}
        for metric, value in measured.items():
            floor = floors[f"{metric}_floor"]
            checks.append(
                {
                    "bundle": version,
                    "role": role,
                    "metric": metric,
                    "value": round(value, 4),
                    "floor": floor,
                    "passed": value >= floor,
                }
            )
    return {
        "evaluated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "gate_set": {"name": "R", "rows": len(r), "frauds": int(r["is_fraud"].sum())},
        "checks": checks,
        "passed": all(c["passed"] for c in checks),
    }


def junit_xml(result: dict) -> ET.ElementTree:
    checks = result["checks"]
    suite = ET.Element(
        "testsuite",
        name="model-gate",
        tests=str(len(checks)),
        failures=str(sum(not c["passed"] for c in checks)),
    )
    for c in checks:
        case = ET.SubElement(
            suite,
            "testcase",
            classname=f"model-gate.{c['bundle']}",
            name=f"{c['bundle']} ({c['role']}) {c['metric']} >= floor",
        )
        if not c["passed"]:
            ET.SubElement(case, "failure", message=f"{c['metric']} {c['value']} < floor {c['floor']}")
    return ET.ElementTree(suite)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--models-dir", default="ml/models")
    parser.add_argument("--data-dir", default=None, help="default: $FRAUD_DATA_DIR or /srv/fraud-data")
    parser.add_argument("--junit", default="reports/model-gate.xml")
    parser.add_argument("--json", default="reports/model-gate.json")
    args = parser.parse_args(argv)
    try:
        result = evaluate(Path(args.models_dir), data.data_dir(args.data_dir))
    except GateError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    for path in (args.junit, args.json):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(args.json).write_text(json.dumps(result, indent=2) + "\n")
    junit_xml(result).write(args.junit, encoding="unicode", xml_declaration=True)
    for c in result["checks"]:
        print(
            f"{'PASS' if c['passed'] else 'FAIL'}  {c['bundle']} ({c['role']}) "
            f"{c['metric']} {c['value']} (floor {c['floor']})"
        )
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
