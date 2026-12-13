"""Measure /v1/score latency over the 1,000 fixture rows and record it in docs/metrics.md.

    python scripts/api_latency.py

Runs the real app in-process (FastAPI TestClient, Logstash disabled), posts every fixture row once,
and reports two numbers: `latency_ms` as the API measures it (features → reasons) and the full
request time. Replaces the "## API latency" section of docs/metrics.md, keeping the rest.
"""

import csv
import os
import platform
import sys
import time
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
FIXTURE = REPO / "tests" / "fixtures" / "consistency_rows.csv"
METRICS = REPO / "docs" / "metrics.md"
HEADING = "## API latency"


def main() -> int:
    os.environ.setdefault("API_KEY", "latency-key")
    os.environ.setdefault("BUILD_TAG", "latency")
    os.environ.setdefault("MODELS_DIR", str(REPO / "ml" / "models"))
    os.environ.setdefault("POLICY_PATH", str(REPO / "policy" / "policy.yaml"))
    os.environ["LOGSTASH_HOST"] = ""
    os.environ["LOG_LEVEL"] = "WARNING"  # keep stdout quiet; score events are INFO

    from fastapi.testclient import TestClient

    from app.main import create_app

    rows = []
    with FIXTURE.open(newline="") as f:
        for r in csv.DictReader(f):
            r.pop("is_fraud")
            r["step"] = int(r["step"])
            for k in ("amount", "old_balance_orig", "old_balance_dest"):
                r[k] = float(r[k])
            rows.append(r)

    headers = {"X-API-Key": os.environ["API_KEY"]}
    app_ms, request_ms = [], []
    with TestClient(create_app()) as client:
        for r in rows[:20]:  # warm-up
            client.post("/v1/score", json=r, headers=headers)
        for r in rows:
            start = time.perf_counter()
            resp = client.post("/v1/score", json=r, headers=headers)
            request_ms.append((time.perf_counter() - start) * 1000)
            resp.raise_for_status()
            app_ms.append(resp.json()["latency_ms"])

    def stats(values):
        a = np.asarray(values)
        return f"{np.percentile(a, 50):.2f} | {np.percentile(a, 95):.2f} | {np.percentile(a, 99):.2f}"

    section = "\n".join(
        [
            HEADING,
            "",
            f"Measured by `python scripts/api_latency.py` over the {len(rows):,} fixture rows, one request "
            f"at a time, in-process (FastAPI TestClient) on {platform.machine()} "
            f"with Python {platform.python_version()}.",
            "",
            "| Milliseconds | p50 | p95 | p99 |",
            "| --- | ---: | ---: | ---: |",
            f"| `latency_ms` (features, rules, model, reasons) | {stats(app_ms)} |",
            f"| Full request through the app | {stats(request_ms)} |",
            "",
        ]
    )
    text = METRICS.read_text() if METRICS.exists() else "# Measured results\n"
    if HEADING in text:
        before, _, rest = text.partition(HEADING)
        after = rest[rest.find("\n## ") + 1 :] if "\n## " in rest else ""
        text = before + section + ("\n" + after if after else "")
    else:
        text = text.rstrip("\n") + "\n\n" + section
    METRICS.write_text(text)
    print(section)
    return 0


if __name__ == "__main__":
    sys.exit(main())
