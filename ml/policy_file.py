"""Edit policy/policy.yaml thresholds in place, keeping its comments, and validate the result.

Used by train_champion (v1) and, in CP5, by ml/promote.py.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
POLICY_PATH = REPO_ROOT / "policy" / "policy.yaml"
POLICY_SCHEMA = REPO_ROOT / "contracts" / "policy.schema.json"


def validate(policy: dict) -> None:
    from jsonschema import Draft202012Validator

    schema = json.loads(POLICY_SCHEMA.read_text())
    errors = list(Draft202012Validator(schema).iter_errors(policy))
    if errors:
        raise ValueError("policy is invalid: " + "; ".join(e.message for e in errors))
    t = policy["thresholds"]
    if t["review"] > t["decline"]:
        raise ValueError("policy is invalid: review threshold is above decline")
    payees = [b["payee"] for b in policy["blocklist"]]
    if len(payees) != len(set(payees)):
        raise ValueError("policy is invalid: duplicate blocklist payees")


def _replace_once(pattern: str, replacement: str, text: str) -> str:
    new, n = re.subn(pattern, replacement, text, count=1, flags=re.MULTILINE)
    if n != 1:
        raise ValueError(f"policy.yaml: could not find a line matching {pattern!r}")
    return new


def set_thresholds(model_version: str, review: float, decline: float, path: Path = POLICY_PATH) -> str:
    """Set thresholds.{model_version, review, decline}, bump `version` by one, validate, write.

    Returns the new policy version (for example "p2").
    """
    path = Path(path)
    text = path.read_text()
    current = yaml.safe_load(text)
    new_version = f"p{int(current['version'][1:]) + 1}"

    text = _replace_once(r"^version:.*$", f"version: {new_version}", text)
    text = _replace_once(r"^(\s+)model_version:.*$", rf"\g<1>model_version: {model_version}", text)
    text = _replace_once(r"^(\s+)review:.*$", rf"\g<1>review: {review}", text)
    text = _replace_once(r"^(\s+)decline:.*$", rf"\g<1>decline: {decline}", text)

    updated = yaml.safe_load(text)
    expected = {"model_version": model_version, "review": review, "decline": decline}
    if updated["thresholds"] != expected or updated["version"] != new_version:
        raise ValueError("policy.yaml edit did not land where expected")
    validate(updated)
    path.write_text(text)
    return new_version
