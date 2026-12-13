"""Reason codes from TreeSHAP contributions (contracts/README.md, rule 4)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import xgboost as xgb
import yaml

from ml.features import FEATURE_NAMES, REASON_CODES

REASONS_PATH = Path(__file__).resolve().parent.parent / "ml" / "reasons.yaml"
REASON_TEXT: dict[str, str] = yaml.safe_load(REASONS_PATH.read_text())

missing = set(REASON_CODES.values()) - set(REASON_TEXT)
if missing:
    raise RuntimeError(f"ml/reasons.yaml has no text for {sorted(missing)}")


def as_float(v: np.floating) -> float:
    """The shortest decimal that round-trips the float32 feature value (11555.44, not 11555.4404...)."""
    return float(str(np.float32(v)))


def top_reasons(booster: xgb.Booster, dmatrix: xgb.DMatrix, x: np.ndarray, k: int = 3) -> list[dict]:
    """The up to k features with the largest positive contribution, largest first.

    Contributions are on the log-odds scale; the last column is the bias and is dropped. A
    contribution that rounds to 0 at 4 dp is not a reason (the contract requires > 0).
    """
    contribs = booster.predict(dmatrix, pred_contribs=True)[0][:-1]
    order = np.argsort(-contribs, kind="stable")
    reasons = []
    for j in order:
        value = round(float(contribs[j]), 4)
        if value <= 0 or len(reasons) == k:
            break
        name = FEATURE_NAMES[j]
        code = REASON_CODES[name]
        reasons.append(
            {
                "code": code,
                "feature": name,
                "value": as_float(x[0, j]),
                "contribution": value,
                "text": REASON_TEXT[code],
            }
        )
    return reasons
