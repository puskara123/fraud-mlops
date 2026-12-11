"""Decision thresholds, chosen on the (unsampled) validation split."""

from __future__ import annotations

import numpy as np
from sklearn.metrics import precision_recall_curve

DECLINE_MIN_PRECISION = 0.90
REVIEW_MIN_RECALL = 0.90


def choose_thresholds(y_val: np.ndarray, p_val: np.ndarray) -> tuple[float, float]:
    """Return (review, decline).

    decline: the lowest threshold whose precision is >= 0.90 (catches the most fraud while 9 in
             10 declines are right); if no threshold reaches 0.90, the max-F1 threshold.
    review:  the highest threshold whose recall is >= 0.90, capped at decline.
    """
    precision, recall, thresholds = precision_recall_curve(y_val, p_val)
    # precision[i] and recall[i] describe "flag if p >= thresholds[i]"; the last point has none.
    precision, recall = precision[:-1], recall[:-1]

    ok = precision >= DECLINE_MIN_PRECISION
    if ok.any():
        decline = float(thresholds[ok].min())
    else:
        f1 = np.where(precision + recall > 0, 2 * precision * recall / (precision + recall), 0.0)
        decline = float(thresholds[int(np.argmax(f1))])

    reach = recall >= REVIEW_MIN_RECALL
    review = float(thresholds[reach].max()) if reach.any() else float(thresholds.min())
    review = min(review, decline)
    return round(review, 4), round(decline, 4)
