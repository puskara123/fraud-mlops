"""Train one XGBoost model (one seed), optionally with extra weighted rows (feedback, in CP5)."""

from __future__ import annotations

import numpy as np
import pandas as pd
import xgboost as xgb

from ml.data import training_sample  # noqa: F401  (re-exported: training code imports it from here)
from ml.features import FEATURE_NAMES, INPUT_KEYS, build_features

NUM_BOOST_ROUND = 400
EARLY_STOPPING_ROUNDS = 30
BASE_PARAMS = {
    "objective": "binary:logistic",
    "eval_metric": "aucpr",
    "tree_method": "hist",
    "max_depth": 6,
    "eta": 0.1,
    "subsample": 0.8,
    "colsample_bytree": 0.8,
}


def features_of(df: pd.DataFrame) -> np.ndarray:
    return build_features({k: df[k].to_numpy() for k in INPUT_KEYS})


def dmatrix(df: pd.DataFrame, weight: np.ndarray | None = None) -> xgb.DMatrix:
    return xgb.DMatrix(
        features_of(df), label=df["is_fraud"].to_numpy(), weight=weight, feature_names=FEATURE_NAMES
    )


def train_model(
    train_df: pd.DataFrame,
    val_df: pd.DataFrame,
    seed: int,
    extra_df: pd.DataFrame | None = None,
    extra_weight: float = 10.0,
    num_boost_round: int = NUM_BOOST_ROUND,
    early_stopping_rounds: int | None = EARLY_STOPPING_ROUNDS,
) -> xgb.Booster:
    """Train on `train_df` (already the training sample) plus `extra_df` rows at `extra_weight`.

    Early stopping watches validation aucpr. The returned booster is cut at the best iteration,
    so every later predict() (gate, API) uses exactly the trees that were selected.
    early_stopping_rounds=None trains exactly num_boost_round trees and never looks at val labels.
    """
    weight = None
    if extra_df is not None and len(extra_df):
        weight = np.concatenate([np.ones(len(train_df)), np.full(len(extra_df), float(extra_weight))])
        train_df = pd.concat([train_df, extra_df], ignore_index=True)

    pos = int(train_df["is_fraud"].sum())
    neg = len(train_df) - pos
    if pos == 0 or neg == 0:
        raise ValueError("training data needs both frauds and non-frauds")

    params = {**BASE_PARAMS, "scale_pos_weight": neg / pos, "seed": seed}
    dval = dmatrix(val_df)
    booster = xgb.train(
        params,
        dmatrix(train_df, weight),
        num_boost_round=num_boost_round,
        evals=[(dval, "val")],
        early_stopping_rounds=early_stopping_rounds,
        verbose_eval=False,
    )
    if early_stopping_rounds is None:
        return booster
    return booster[: booster.best_iteration + 1]


def predict(booster: xgb.Booster, df: pd.DataFrame) -> np.ndarray:
    return booster.predict(xgb.DMatrix(features_of(df), feature_names=FEATURE_NAMES))
