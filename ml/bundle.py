"""Model bundles (contracts/bundle.md): ml/models/<version>/{model.json, metadata.json,
gate_report.json}, plus the pointer files current.txt and challenger.txt.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import xgboost as xgb

REPO_ROOT = Path(__file__).resolve().parent.parent
MODELS_DIR = REPO_ROOT / "ml" / "models"
METADATA_SCHEMA = REPO_ROOT / "contracts" / "bundle_metadata.schema.json"
POINTERS = ("current", "challenger")
VERSION_RE = re.compile(r"^v(\d+)$")


def _check_pointer(name: str) -> None:
    if name not in POINTERS:
        raise ValueError(f"pointer must be one of {POINTERS}, not {name!r}")


def validate_metadata(metadata: dict) -> None:
    # jsonschema is a dev/CI dependency, so it is imported only where bundles are written.
    from jsonschema import Draft202012Validator

    schema = json.loads(METADATA_SCHEMA.read_text())
    errors = sorted(Draft202012Validator(schema).iter_errors(metadata), key=lambda e: e.path)
    if errors:
        raise ValueError("metadata.json is invalid: " + "; ".join(e.message for e in errors))


def write(
    version: str,
    booster: xgb.Booster,
    metadata: dict,
    gate_report: dict,
    models_dir: Path = MODELS_DIR,
) -> Path:
    """Write a new, immutable bundle. Refuses to overwrite an existing version."""
    if metadata.get("version") != version:
        raise ValueError("metadata.version must equal the bundle version")
    validate_metadata(metadata)
    target = Path(models_dir) / version
    if target.exists():
        raise FileExistsError(f"bundle {version} already exists; bundles are immutable")
    target.mkdir(parents=True)
    booster.save_model(str(target / "model.json"))
    (target / "metadata.json").write_text(json.dumps(metadata, indent=2) + "\n")
    (target / "gate_report.json").write_text(json.dumps(gate_report, indent=2) + "\n")
    return target


def read(version: str, models_dir: Path = MODELS_DIR) -> tuple[xgb.Booster, dict]:
    target = Path(models_dir) / version
    booster = xgb.Booster(model_file=str(target / "model.json"))
    metadata = json.loads((target / "metadata.json").read_text())
    return booster, metadata


def read_pointer(name: str, models_dir: Path = MODELS_DIR) -> str | None:
    """The version a pointer names, or None if the file is missing or empty."""
    _check_pointer(name)
    path = Path(models_dir) / f"{name}.txt"
    if not path.is_file():
        return None
    value = path.read_text().strip()
    return value or None


def write_pointer(name: str, version: str | None, models_dir: Path = MODELS_DIR) -> None:
    _check_pointer(name)
    if version is not None and not (Path(models_dir) / version).is_dir():
        raise FileNotFoundError(f"cannot point {name} at missing bundle {version}")
    (Path(models_dir) / f"{name}.txt").write_text(f"{version}\n" if version else "")


def next_version(models_dir: Path = MODELS_DIR) -> str:
    numbers = (
        [
            int(m.group(1))
            for p in Path(models_dir).iterdir()
            if p.is_dir() and (m := VERSION_RE.match(p.name))
        ]
        if Path(models_dir).is_dir()
        else []
    )
    return f"v{max(numbers, default=0) + 1}"


def git_sha(repo_root: Path = REPO_ROOT) -> str:
    """The checked-out commit, read from .git files (scripts never run git themselves).

    GIT_SHA in the environment wins (Jenkins sets it); "0000000" if nothing is found.
    """
    if os.environ.get("GIT_SHA"):
        return os.environ["GIT_SHA"]
    git = Path(repo_root) / ".git"
    try:
        head = (git / "HEAD").read_text().strip()
        if not head.startswith("ref: "):
            return head
        ref = head[5:]
        if (git / ref).is_file():
            return (git / ref).read_text().strip()
        for line in (git / "packed-refs").read_text().splitlines():
            if line.endswith(" " + ref):
                return line.split()[0]
    except OSError:
        pass
    return "0000000"
