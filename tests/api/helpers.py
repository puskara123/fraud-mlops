"""Shared helpers for the API tests: schema validators, fixture rows, policy files."""

import json
import time
from pathlib import Path

import pandas as pd
import yaml
from jsonschema import Draft202012Validator

REPO = Path(__file__).resolve().parents[2]
API_KEY = "test-key-0123456789"  # gitleaks:allow (test-only key)
HEADERS = {"X-API-Key": API_KEY}
API_SCHEMA = json.loads((REPO / "contracts" / "api.schema.json").read_text())
LOG_SCHEMA = json.loads((REPO / "contracts" / "log_event.schema.json").read_text())
FIXTURE = REPO / "tests" / "fixtures" / "consistency_rows.csv"
BASE_POLICY = yaml.safe_load((REPO / "policy" / "policy.yaml").read_text())
# The live champion and policy version, so the tests keep passing after fraud-retrain promotes
# a new model (CP5) instead of hard-coding v1 / p2.
CHAMPION = (REPO / "ml" / "models" / "current.txt").read_text().strip()
POLICY_VERSION = BASE_POLICY["version"]


def api_validator(definition: str) -> Draft202012Validator:
    schema = {"$ref": f"#/$defs/{definition}", "$defs": API_SCHEMA["$defs"]}
    return Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER)


def assert_valid(definition: str, body: dict) -> None:
    errors = [e.message for e in api_validator(definition).iter_errors(body)]
    assert not errors, f"{definition}: {errors}\n{body}"


LOG_VALIDATOR = Draft202012Validator(LOG_SCHEMA, format_checker=Draft202012Validator.FORMAT_CHECKER)


def fixture_rows() -> list[dict]:
    """Fixture rows as ScoreRequest bodies plus is_fraud."""
    df = pd.read_csv(FIXTURE, dtype={"txn_id": str, "name_orig": str, "name_dest": str, "type": str})
    rows = df.to_dict("records")
    for r in rows:
        r["step"] = int(r["step"])
        for k in ("amount", "old_balance_orig", "old_balance_dest"):
            r[k] = float(r[k])
        r["is_fraud"] = int(r["is_fraud"])
    return rows


def request_body(row: dict) -> dict:
    return {k: v for k, v in row.items() if k != "is_fraud"}


def write_policy(path: Path, **changes) -> None:
    policy = json.loads(json.dumps(BASE_POLICY))
    for key, value in changes.items():
        if key in ("review", "decline", "model_version"):
            policy["thresholds"][key] = value
        else:
            policy[key] = value
    path.write_text(yaml.safe_dump(policy, sort_keys=False))


def wait_until(predicate, timeout: float = 10.0, interval: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()
