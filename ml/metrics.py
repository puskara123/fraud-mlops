"""Evaluation metrics. PR-AUC is average precision, the right summary for a rare positive class."""

from __future__ import annotations

import numpy as np
from sklearn.metrics import average_precision_score


def pr_auc(y: np.ndarray, p: np.ndarray) -> float:
    return float(average_precision_score(y, p))


def recall_at(y: np.ndarray, p: np.ndarray, threshold: float) -> float:
    """Share of true frauds with a score at or above `threshold`."""
    y, p = np.asarray(y), np.asarray(p)
    positives = y == 1
    return float((p[positives] >= threshold).mean()) if positives.any() else 0.0


def precision_at(y: np.ndarray, p: np.ndarray, threshold: float) -> float:
    """Share of flagged transactions (score >= threshold) that are frauds."""
    y, p = np.asarray(y), np.asarray(p)
    flagged = p >= threshold
    return float((y[flagged] == 1).mean()) if flagged.any() else 0.0


def review_rate(p: np.ndarray, review_threshold: float) -> float:
    """Share of all transactions sent to at least review by the model."""
    p = np.asarray(p)
    return float((p >= review_threshold).mean()) if p.size else 0.0
