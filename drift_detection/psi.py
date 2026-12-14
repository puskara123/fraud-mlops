"""Population Stability Index and KS against a model's drift reference."""

from __future__ import annotations

import numpy as np
from scipy.stats import ks_2samp

SHARE_FLOOR = 1e-4


def _psi(ref: np.ndarray, cur: np.ndarray) -> float:
    r = np.maximum(np.asarray(ref, dtype=float), SHARE_FLOOR)
    c = np.maximum(np.asarray(cur, dtype=float), SHARE_FLOOR)
    return float(np.sum((c - r) * np.log(c / r)))


def bin_shares(values: np.ndarray, edges: list[float]) -> np.ndarray:
    """Same binning as ml/reference.py: np.digitize with the reference's 9 inner edges."""
    values = np.asarray(values, dtype=float)
    counts = np.bincount(np.digitize(values, np.asarray(edges, dtype=float)), minlength=len(edges) + 1)
    return counts / max(len(values), 1)


def psi(ref_shares: list[float], cur_values: np.ndarray, edges: list[float]) -> float:
    return _psi(np.asarray(ref_shares), bin_shares(cur_values, edges))


def psi_categorical(ref: dict[str, float], cur: dict[str, float]) -> float:
    keys = sorted(set(ref) | set(cur))
    return _psi(np.array([ref.get(k, 0.0) for k in keys]), np.array([cur.get(k, 0.0) for k in keys]))


def ks(ref_sample: list[float], cur_values: np.ndarray) -> tuple[float, float]:
    result = ks_2samp(np.asarray(ref_sample, dtype=float), np.asarray(cur_values, dtype=float))
    return float(result.statistic), float(result.pvalue)
