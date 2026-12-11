import numpy as np
import pytest

from ml.metrics import pr_auc, precision_at, recall_at, review_rate
from ml.thresholds import choose_thresholds


def test_known_answer():
    # 10 frauds scored 0.95..0.50, 90 non-frauds: one at 0.80, the rest below 0.45.
    y = np.array([1] * 10 + [0] * 90)
    p = np.concatenate([np.linspace(0.95, 0.50, 10), [0.80], np.linspace(0.44, 0.01, 89)])
    review, decline = choose_thresholds(y, p)
    # Lowest threshold with precision >= 0.9 is 0.50 (10 frauds, 1 false positive -> 0.909).
    assert decline == 0.5
    # Highest threshold with recall >= 0.9 is the 9th fraud's score, 0.55.
    assert review == 0.5  # 0.55 capped at decline
    assert recall_at(y, p, decline) == 1.0
    assert precision_at(y, p, decline) == pytest.approx(10 / 11)


def test_review_below_decline_when_uncapped():
    # 8 frauds score 0.99, 2 score 0.2; 1,000 non-frauds score at most 0.5.
    y = np.array([1] * 10 + [0] * 1000)
    p = np.concatenate([[0.99] * 8 + [0.2] * 2, np.linspace(0.5, 0.0, 1000)])
    review, decline = choose_thresholds(y, p)
    assert decline == 0.99  # the only threshold with precision >= 0.9
    assert review == 0.2  # recall 0.9 needs the frauds at 0.2
    assert review < decline


def test_max_f1_fallback_when_precision_never_reaches_target():
    y = np.array([1, 0, 1, 0, 1, 0, 0, 0])
    p = np.array([0.9, 0.9, 0.8, 0.8, 0.7, 0.7, 0.2, 0.1])  # precision tops out at 0.5
    review, decline = choose_thresholds(y, p)
    assert decline == 0.7  # max F1: all 3 frauds, 3 false positives
    assert review <= decline


def test_metrics():
    y = np.array([1, 1, 0, 0])
    p = np.array([0.9, 0.4, 0.6, 0.1])
    assert recall_at(y, p, 0.5) == 0.5
    assert precision_at(y, p, 0.5) == 0.5
    assert review_rate(p, 0.5) == 0.5
    assert 0 < pr_auc(y, p) <= 1
