"""C3: the champion gives identical probabilities whether features are built for the whole
fixture at once (training path) or one row at a time (serving path).
CP2 adds a third path through the API's scoring function.
"""

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import xgboost as xgb

from ml import bundle
from ml.features import FEATURE_NAMES, INPUT_KEYS, build_features

REPO = Path(__file__).resolve().parents[2]
FIXTURE = REPO / "tests" / "fixtures" / "consistency_rows.csv"
MODELS = REPO / "ml" / "models"

pytestmark = pytest.mark.skipif(
    bundle.read_pointer("current", MODELS) is None or not FIXTURE.is_file(),
    reason="no champion bundle or fixture yet (created by ml.train_champion)",
)


def test_batch_and_row_by_row_scores_match():
    booster, metadata = bundle.read(bundle.read_pointer("current", MODELS), MODELS)
    assert metadata["feature_names"] == FEATURE_NAMES
    rows = pd.read_csv(FIXTURE, dtype={"txn_id": str, "name_orig": str, "name_dest": str, "type": str})
    assert len(rows) == 1000

    cols = {k: rows[k].to_numpy() for k in INPUT_KEYS}
    batch = booster.predict(xgb.DMatrix(build_features(cols), feature_names=FEATURE_NAMES))
    single = np.array(
        [
            booster.predict(
                xgb.DMatrix(
                    build_features({k: v[i : i + 1] for k, v in cols.items()}), feature_names=FEATURE_NAMES
                )
            )[0]
            for i in range(len(rows))
        ]
    )
    assert np.max(np.abs(batch - single)) < 1e-6
