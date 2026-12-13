"""Decision policy: pydantic model mirroring contracts/policy.schema.json, loading, and the
hot-reload watcher that swaps the active policy when the mounted file changes."""

from __future__ import annotations

import asyncio
import hashlib
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

TxnType = Literal["CASH_IN", "CASH_OUT", "DEBIT", "PAYMENT", "TRANSFER"]
Probability = Annotated[float, Field(ge=0, le=1)]


class Thresholds(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model_version: str = Field(pattern=r"^(v[0-9]+|fixture)$")
    review: Probability
    decline: Probability


class BlockEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    payee: str = Field(min_length=1, max_length=64)
    reason: str = Field(min_length=1)


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = Field(pattern=r"^p[0-9]+$")
    thresholds: Thresholds
    blocklist: list[BlockEntry]
    hard_limits: dict[TxnType, Annotated[float, Field(gt=0)]]

    @model_validator(mode="after")
    def _rules(self) -> Policy:
        if self.thresholds.review > self.thresholds.decline:
            raise ValueError("review threshold is above decline")
        payees = [b.payee for b in self.blocklist]
        if len(payees) != len(set(payees)):
            raise ValueError("duplicate blocklist payees")
        return self

    @property
    def blocked_payees(self) -> frozenset[str]:
        return frozenset(b.payee for b in self.blocklist)


class PolicyError(Exception):
    pass


def parse(raw: bytes) -> Policy:
    try:
        data = yaml.safe_load(raw)
        return Policy.model_validate(data)
    except yaml.YAMLError as exc:
        raise PolicyError(f"invalid YAML: {exc}") from exc
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(map(str, e['loc'])) or 'policy'}: {e['msg']}" for e in exc.errors())
        raise PolicyError(problems) from exc


UNKNOWN_VERSION = "p0"
VERSION_RE = re.compile(r"^p[0-9]+$")


def claimed_version(raw: bytes) -> str:
    try:
        version = (yaml.safe_load(raw) or {}).get("version")
    except (yaml.YAMLError, AttributeError):
        return UNKNOWN_VERSION
    return version if isinstance(version, str) and VERSION_RE.match(version) else UNKNOWN_VERSION


class ActivePolicy:
    """Holds the current policy. Swapped by a single assignment, so readers never see a mix."""

    def __init__(self) -> None:
        self.policy: Policy | None = None
        self.loaded_at: datetime | None = None
        self.digest: str | None = None

    def set(self, policy: Policy, digest: str) -> None:
        self.policy, self.digest, self.loaded_at = policy, digest, datetime.now(UTC)


class PolicyWatcher:
    """Polls POLICY_PATH every `interval` seconds; on a content change, validates and swaps.

    Callbacks report outcomes so main.py can emit log events:
      on_loaded(policy, previous_version), on_failed(error, policy_version)
    For a failure, policy_version is the version still serving, else the version the rejected
    file claims, else "p0" (unknown); the log schema requires one.
    """

    def __init__(self, path: Path, interval: float, active: ActivePolicy, on_loaded, on_failed) -> None:
        self.path, self.interval, self.active = Path(path), interval, active
        self.on_loaded, self.on_failed = on_loaded, on_failed
        self._failed_digest: str | None = None
        self._task: asyncio.Task | None = None

    def check(self) -> None:
        try:
            raw = self.path.read_bytes()
        except OSError as exc:
            if self.active.policy is None and self._failed_digest != "missing":
                self._failed_digest = "missing"
                self.on_failed(f"cannot read {self.path}: {exc.strerror or exc}", UNKNOWN_VERSION)
            return
        digest = hashlib.sha256(raw).hexdigest()
        if digest in (self.active.digest, self._failed_digest):
            return
        previous = self.active.policy.version if self.active.policy else None
        try:
            policy = parse(raw)
        except PolicyError as exc:
            self._failed_digest = digest
            self.on_failed(str(exc), previous or claimed_version(raw))
            return
        self._failed_digest = None
        self.active.set(policy, digest)
        self.on_loaded(policy, previous)

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(self.interval)
            self.check()

    def start(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
