"""Load test for fraud-api (HPA demo).

    LOAD_PROFILE=festive API_KEY=... locust -f load_testing/locustfile.py --headless --host http://localhost:8000

LOAD_PROFILE=steady  10 users, until stopped or for -t (default)
LOAD_PROFILE=festive ramp to 100 users at 10/s, hold 4 minutes, ramp down, stop
Each request is a random fixture row with a fresh txn_id, so every score is a new transaction.
"""

import csv
import os
import uuid
from pathlib import Path

from locust import FastHttpUser, LoadTestShape, between, task

FIXTURE = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "consistency_rows.csv"
PROFILE = os.environ.get("LOAD_PROFILE", "steady")
API_KEY = os.environ.get("API_KEY", "")


def _load_rows() -> list[dict]:
    rows = []
    with FIXTURE.open(newline="") as f:
        for r in csv.DictReader(f):
            r.pop("is_fraud", None)
            r["step"] = int(r["step"])
            for k in ("amount", "old_balance_orig", "old_balance_dest"):
                r[k] = float(r[k])
            rows.append(r)
    return rows


ROWS = _load_rows()
# A new TCP connection per request, like independent clients. Kubernetes balances per
# connection, so with keep-alive every user would stay pinned to the pods that existed
# when it connected, and pods added by the HPA would get no traffic.
HEADERS = {"X-API-Key": API_KEY, "Connection": "close"}


class FraudApiUser(FastHttpUser):
    wait_time = between(0.05, 0.2)

    @task
    def score(self) -> None:
        row = dict(ROWS[_index()])
        row["txn_id"] = f"load-{uuid.uuid4().hex[:20]}"
        self.client.post("/v1/score", json=row, headers=HEADERS, name="/v1/score")


def _index() -> int:
    return int.from_bytes(os.urandom(4), "big") % len(ROWS)


if PROFILE == "festive":

    class FestiveShape(LoadTestShape):
        """Ramp to 100 users at 10/s (10 s), hold 4 minutes, ramp down over 10 s, then stop."""

        def tick(self):
            t = self.get_run_time()
            if t < 10:
                return (max(int(t * 10), 1), 10)
            if t < 250:
                return (100, 10)
            if t < 260:
                return (max(100 - int((t - 250) * 10), 1), 10)
            return None

elif PROFILE == "steady":

    class SteadyShape(LoadTestShape):
        """10 users until stopped, or for --run-time / -t if given."""

        def tick(self):
            limit = getattr(self.runner.environment.parsed_options, "run_time", None)
            if limit and self.get_run_time() >= limit:
                return None
            return (10, 10)

else:
    raise SystemExit(f"LOAD_PROFILE must be 'steady' or 'festive', not {PROFILE!r}")
