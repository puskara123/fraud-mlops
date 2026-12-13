"""Loads the champion (current.txt) and the optional challenger (challenger.txt) bundles."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import xgboost as xgb

from ml.features import FEATURE_NAMES


class BundleError(Exception):
    pass


@dataclass(frozen=True)
class LoadedModel:
    version: str
    booster: xgb.Booster
    metadata: dict


def read_pointer(models_dir: Path, name: str) -> str | None:
    path = models_dir / f"{name}.txt"
    if not path.is_file():
        return None
    return path.read_text().strip() or None


def load_bundle(models_dir: Path, version: str) -> LoadedModel:
    folder = models_dir / version
    try:
        metadata = json.loads((folder / "metadata.json").read_text())
        booster = xgb.Booster(model_file=str(folder / "model.json"))
    except (OSError, ValueError, xgb.core.XGBoostError) as exc:
        raise BundleError(f"cannot load bundle {version}: {exc}") from exc
    if metadata.get("feature_names") != FEATURE_NAMES:
        raise BundleError(f"bundle {version}: feature_names do not match contracts/features.json")
    booster.set_param({"nthread": 1})  # one request per thread; the pod has 0.5 CPU
    return LoadedModel(version=version, booster=booster, metadata=metadata)


def load_champion(models_dir: Path) -> LoadedModel:
    version = read_pointer(models_dir, "current")
    if version is None:
        raise BundleError(f"{models_dir}/current.txt is missing or empty")
    return load_bundle(models_dir, version)
