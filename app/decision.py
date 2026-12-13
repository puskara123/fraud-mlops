"""One decision: features → rules → model → stricter outcome → reasons (contracts/README.md)."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Annotated, Literal

import numpy as np
import xgboost as xgb
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from app.model_store import LoadedModel
from app.policy import Policy
from app.reasons import as_float, top_reasons
from ml.features import FEATURE_NAMES, build_features

TxnId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
Name = Annotated[str, Field(min_length=1, max_length=64)]
NonNegative = Annotated[float, Field(ge=0)]
RANK = {"approve": 0, "review": 1, "decline": 2}


class ScoreRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    txn_id: TxnId
    step: Annotated[StrictInt, Field(ge=1)]
    type: Literal["CASH_IN", "CASH_OUT", "DEBIT", "PAYMENT", "TRANSFER"]
    amount: NonNegative
    name_orig: Name
    old_balance_orig: NonNegative
    name_dest: Name
    old_balance_dest: NonNegative


class FeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    txn_id: TxnId
    is_fraud: StrictBool


@dataclass(frozen=True)
class ScoreResult:
    response: dict  # ScoreResponse body
    features: dict[str, float]  # for the score log event


def rule_outcome(req: ScoreRequest, policy: Policy) -> tuple[str, str | None]:
    if req.name_dest in policy.blocked_payees:
        return "decline", "BLOCKLIST"
    limit = policy.hard_limits.get(req.type)
    if limit is not None and req.amount > limit:
        return "review", f"HARD_LIMIT_{req.type}"
    return "approve", None


def model_outcome(p: float, policy: Policy) -> str:
    if p >= policy.thresholds.decline:
        return "decline"
    if p >= policy.thresholds.review:
        return "review"
    return "approve"


def score_request(req: ScoreRequest, model: LoadedModel, policy: Policy) -> ScoreResult:
    start = time.perf_counter()
    x = build_features(
        {
            "type": np.array([req.type]),
            "amount": np.array([req.amount]),
            "old_balance_orig": np.array([req.old_balance_orig]),
            "old_balance_dest": np.array([req.old_balance_dest]),
            "step": np.array([req.step]),
            "name_dest": np.array([req.name_dest]),
        }
    )
    rule, rule_hit = rule_outcome(req, policy)
    dm = xgb.DMatrix(x, feature_names=FEATURE_NAMES)
    p = float(model.booster.predict(dm)[0])
    decision = max(rule, model_outcome(p, policy), key=RANK.__getitem__)
    reasons = top_reasons(model.booster, dm, x)
    latency_ms = round((time.perf_counter() - start) * 1000, 3)

    response = {
        "txn_id": req.txn_id,
        "fraud_probability": round(p, 6),
        "decision": decision,
        "reasons": reasons,
        "rule_hit": rule_hit,
        "model_version": model.version,
        "policy_version": policy.version,
        "latency_ms": latency_ms,
    }
    features = {name: as_float(x[0, j]) for j, name in enumerate(FEATURE_NAMES)}
    return ScoreResult(response=response, features=features)
