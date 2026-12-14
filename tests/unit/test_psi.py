import numpy as np
import pytest

from drift_detection.psi import ks, psi, psi_categorical


def reference(values):
    edges = np.quantile(values, np.linspace(0.1, 0.9, 9))
    shares = np.bincount(np.digitize(values, edges), minlength=10) / len(values)
    return edges.tolist(), shares.tolist()


def test_psi_of_a_sample_against_itself_is_tiny():
    x = np.random.default_rng(0).lognormal(8, 1.5, 20_000)
    edges, shares = reference(x)
    assert psi(shares, x, edges) < 0.01
    y = np.random.default_rng(1).lognormal(8, 1.5, 20_000)  # same distribution, new draw
    assert psi(shares, y, edges) < 0.01


def test_psi_of_scaled_amounts_is_large():
    x = np.random.default_rng(0).lognormal(8, 1.5, 20_000)
    edges, shares = reference(x)
    assert psi(shares, x * 2.5, edges) > 0.25


def test_psi_survives_empty_bins():
    edges, shares = reference(np.arange(1000.0))
    value = psi(shares, np.full(500, 5_000.0), edges)  # everything in the top bin
    assert np.isfinite(value) and value > 1


def test_categorical_psi():
    ref = {"CASH_IN": 0.22, "CASH_OUT": 0.35, "DEBIT": 0.01, "PAYMENT": 0.34, "TRANSFER": 0.08}
    assert psi_categorical(ref, dict(ref)) == pytest.approx(0.0)
    shifted = {"CASH_IN": 0.22, "CASH_OUT": 0.35, "DEBIT": 0.01, "PAYMENT": 0.02, "TRANSFER": 0.40}
    assert psi_categorical(ref, shifted) > 0.25
    assert psi_categorical(ref, {**ref, "NEW": 0.0}) == pytest.approx(0.0)


def test_ks():
    rng = np.random.default_rng(0)
    same = ks(rng.normal(size=2000).tolist(), rng.normal(size=5000))
    moved = ks(rng.normal(size=2000).tolist(), rng.normal(3, 1, 5000))
    assert same[1] > 0.01 and moved[0] > 0.5 and moved[1] < 1e-6
