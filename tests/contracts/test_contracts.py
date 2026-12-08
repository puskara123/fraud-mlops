"""CP0 contract tests.

Checks that every schema is itself valid, that every example under contracts/examples behaves as
its folder says (valid/ must pass, invalid/ must fail), that policy/policy.yaml is valid, and
that the contracts agree with each other (same transaction types, same feature list).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = ROOT / "contracts"
EXAMPLES = CONTRACTS / "examples"
TXN_TYPES = ["CASH_IN", "CASH_OUT", "DEBIT", "PAYMENT", "TRANSFER"]


def load_json(path: Path) -> dict:
    return json.loads(path.read_text())


API = load_json(CONTRACTS / "api.schema.json")
SCHEMAS = {
    "log_event": load_json(CONTRACTS / "log_event.schema.json"),
    "policy": load_json(CONTRACTS / "policy.schema.json"),
    "bundle_metadata": load_json(CONTRACTS / "bundle_metadata.schema.json"),
}
FEATURES = load_json(CONTRACTS / "features.json")["features"]


def validator_for(example_group: str) -> Draft202012Validator:
    """examples/api/<Def>/... uses api.schema.json#/$defs/<Def>; other groups use their schema."""
    parts = example_group.split("/")
    if parts[0] == "api":
        schema = {"$ref": f"#/$defs/{parts[1]}", "$defs": API["$defs"]}
    else:
        schema = SCHEMAS[parts[0]]
    return Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER)


def collect(kind: str) -> list[tuple[str, Path]]:
    cases = []
    for path in sorted(EXAMPLES.rglob(f"{kind}/*.json")):
        group = str(path.parent.parent.relative_to(EXAMPLES))
        cases.append((group, path))
    return cases


VALID = collect("valid")
INVALID = collect("invalid")


def case_id(case: tuple[str, Path]) -> str:
    return f"{case[0]}/{case[1].stem}"


@pytest.mark.parametrize("schema", [API, *SCHEMAS.values()], ids=["api", *SCHEMAS.keys()])
def test_schema_is_valid_json_schema(schema: dict) -> None:
    Draft202012Validator.check_schema(schema)


def test_every_api_definition_has_examples() -> None:
    covered = {group.split("/")[1] for group, _ in VALID if group.startswith("api/")}
    required = {
        "ScoreRequest",
        "ScoreResponse",
        "FeedbackRequest",
        "FeedbackResponse",
        "PolicyView",
        "ReadyResponse",
    }
    assert required <= covered, f"missing valid examples for {required - covered}"


@pytest.mark.parametrize("case", VALID, ids=case_id)
def test_valid_example_passes(case: tuple[str, Path]) -> None:
    group, path = case
    errors = list(validator_for(group).iter_errors(load_json(path)))
    assert not errors, [e.message for e in errors]


@pytest.mark.parametrize("case", INVALID, ids=case_id)
def test_invalid_example_fails(case: tuple[str, Path]) -> None:
    group, path = case
    assert not validator_for(group).is_valid(load_json(path)), f"{path.name} should be rejected"


def test_policy_file_is_valid() -> None:
    policy = yaml.safe_load((ROOT / "policy" / "policy.yaml").read_text())
    errors = list(validator_for("policy").iter_errors(policy))
    assert not errors, [e.message for e in errors]
    assert policy["thresholds"]["review"] <= policy["thresholds"]["decline"]
    payees = [entry["payee"] for entry in policy["blocklist"]]
    assert len(payees) == len(set(payees)), "duplicate payee in blocklist"


def test_feature_contract_is_consistent() -> None:
    names = [f["name"] for f in FEATURES]
    codes = [f["reason_code"] for f in FEATURES]
    assert len(names) == len(set(names)), "duplicate feature name"
    assert len(codes) == len(set(codes)), "duplicate reason code"
    assert names[:5] == [f"type_{t}" for t in TXN_TYPES], "type one-hots must come first, in enum order"
    for f in FEATURES:
        assert f["dtype"] in {"binary", "int", "float"}


def test_transaction_types_agree_across_contracts() -> None:
    assert API["$defs"]["TxnType"]["enum"] == TXN_TYPES
    log_types = SCHEMAS["log_event"]["allOf"][0]["then"]["properties"]["txn_type"]["enum"]
    assert log_types == TXN_TYPES
    assert SCHEMAS["policy"]["properties"]["hard_limits"]["propertyNames"]["enum"] == TXN_TYPES


def test_examples_use_known_reason_codes_and_features() -> None:
    codes = {f["reason_code"] for f in FEATURES}
    names = [f["name"] for f in FEATURES]
    for _, path in collect("valid"):
        data = load_json(path)
        for reason in data.get("reasons", []):
            code = reason["code"] if isinstance(reason, dict) else reason
            assert code in codes, f"{path.name}: unknown reason code {code}"
        if "features" in data:
            assert list(data["features"]) == names, f"{path.name}: feature keys differ from contract"
        if "feature_names" in data:
            assert data["feature_names"] == names, f"{path.name}: feature_names differ from contract"
