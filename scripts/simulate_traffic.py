"""C8: replay PaySim traffic against the API, then send the true labels (CP5 harness).

    API_KEY=... python scripts/simulate_traffic.py --api http://localhost:8000 \\
        --scenario drift --count 6000 --rate 50 --label-delay 5 [--poison-labels] [--seed 42]

1. Draw a random sample of --count rows from $FRAUD_DATA_DIR/replay/stream.parquet (without
   replacement, so the hour-of-day mix stays like normal traffic and only the scenario drifts).
2. Apply the scenario (simulator.scenarios.apply, C9), optionally with poisoned labels.
3. POST /v1/score at --rate requests per second from 8 worker threads.
4. --label-delay seconds after each 200, POST /v1/feedback with the true label.
5. Write $FRAUD_DATA_DIR/feedback/batch_<UTC>.csv (read by C5, ml.retrain) for every row that
   scored with HTTP 200, and print a summary.
"""

from __future__ import annotations

import argparse
import csv
import heapq
import os
import queue
import sys
import threading
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from simulator import scenarios  # noqa: E402

WORKERS = 8
FEEDBACK_COLUMNS = [
    "ts", "txn_id", "step", "type", "amount", "name_orig", "old_balance_orig",
    "name_dest", "old_balance_dest", "is_fraud", "scenario",
]
REQUEST_FIELDS = [
    "txn_id", "step", "type", "amount", "name_orig", "old_balance_orig", "name_dest", "old_balance_dest",
]


def utc_iso(t: float | None = None) -> str:
    dt = datetime.fromtimestamp(time.time() if t is None else t, UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    data_dir = Path(os.environ.get("FRAUD_DATA_DIR", "/srv/fraud-data"))
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--api", required=True, help="base URL, e.g. http://localhost:8000")
    p.add_argument("--scenario", required=True, choices=scenarios.SCENARIOS)
    p.add_argument("--count", type=int, required=True)
    p.add_argument("--rate", type=float, required=True, help="score requests per second")
    p.add_argument("--label-delay", type=float, default=5.0, help="seconds between score and feedback")
    p.add_argument("--feedback-dir", type=Path, default=data_dir / "feedback")
    p.add_argument("--stream", type=Path, default=data_dir / "replay" / "stream.parquet")
    p.add_argument("--poison-labels", action="store_true", help="flip 50%% of the labels (bad-model demo)")
    p.add_argument("--seed", type=int, default=42)
    args = p.parse_args(argv)
    if args.count < 1 or args.rate <= 0:
        p.error("--count must be >= 1 and --rate > 0")
    if args.poison_labels and args.scenario != "drift":
        p.error("--poison-labels is only defined for --scenario drift (scenario 'drift_poisoned')")
    return args


def load_rows(
    stream: Path, count: int, scenario: str, rng: np.random.Generator, poison: bool
) -> pd.DataFrame:
    df = pd.read_parquet(stream)
    if count > len(df):
        raise SystemExit(f"--count {count} is larger than the replay stream ({len(df)} rows)")
    sample = df.iloc[rng.choice(len(df), size=count, replace=False)].reset_index(drop=True)
    out = scenarios.apply(scenario, sample, rng, poison=poison)
    run_tag = datetime.now(UTC).strftime("%H%M%S")
    out["txn_id"] = out["txn_id"].astype(str) + f"-{run_tag}"  # unique per run (C8)
    return out


def request_body(row: dict) -> dict:
    body = {k: row[k] for k in REQUEST_FIELDS}
    body["step"] = int(body["step"])
    for k in ("amount", "old_balance_orig", "old_balance_dest"):
        body[k] = float(body[k])
    return body


class Run:
    def __init__(self, args: argparse.Namespace, api_key: str, rows: pd.DataFrame) -> None:
        self.args = args
        self.headers = {"X-API-Key": api_key}
        self.rows = rows.to_dict("records")
        self.scenario_label = "drift_poisoned" if args.poison_labels else args.scenario
        self.lock = threading.Lock()
        self.status = Counter()
        self.decisions = Counter()
        self.feedback_status = Counter()
        self.scored: list[dict] = []  # rows that got HTTP 200, with their score time
        self.labels: list[tuple[float, int, str, bool]] = []  # heap of (due, seq, txn_id, is_fraud)
        self.labels_cv = threading.Condition()
        self.scoring_done = False

    # ---- scoring: paced submission to 8 workers ----
    def worker(self, jobs: queue.Queue) -> None:
        session = requests.Session()
        while True:
            item = jobs.get()
            if item is None:
                return
            seq, row = item
            try:
                r = session.post(f"{self.args.api}/v1/score", json=request_body(row),
                                 headers=self.headers, timeout=10)
                code = str(r.status_code)
                decision = r.json().get("decision") if r.status_code == 200 else None
            except requests.RequestException as e:
                code, decision = type(e).__name__, None
            now = time.time()
            with self.lock:
                self.status[code] += 1
                if decision:
                    self.decisions[decision] += 1
                if code == "200":
                    self.scored.append({**row, "ts": utc_iso(now), "scenario": self.scenario_label})
            if code == "200":
                with self.labels_cv:
                    heapq.heappush(self.labels, (now + self.args.label_delay, seq, row["txn_id"],
                                                 bool(int(row["is_fraud"]))))
                    self.labels_cv.notify()

    # ---- feedback: one thread drains the heap when each label is due ----
    def labeller(self) -> None:
        session = requests.Session()
        while True:
            with self.labels_cv:
                while not self.labels and not self.scoring_done:
                    self.labels_cv.wait(0.5)
                if not self.labels and self.scoring_done:
                    return
                due, _, txn_id, is_fraud = self.labels[0]
                wait = due - time.time()
                if wait > 0:
                    self.labels_cv.wait(min(wait, 0.5))
                    continue
                heapq.heappop(self.labels)
            try:
                label = {"txn_id": txn_id, "is_fraud": is_fraud}
                r = session.post(f"{self.args.api}/v1/feedback", json=label, headers=self.headers, timeout=10)
                code = str(r.status_code)
            except requests.RequestException as e:
                code = type(e).__name__
            with self.lock:
                self.feedback_status[code] += 1

    def run(self) -> float:
        jobs: queue.Queue = queue.Queue(maxsize=WORKERS * 4)
        workers = [threading.Thread(target=self.worker, args=(jobs,), daemon=True) for _ in range(WORKERS)]
        labeller = threading.Thread(target=self.labeller, daemon=True)
        for t in [*workers, labeller]:
            t.start()
        start = time.time()
        interval = 1.0 / self.args.rate
        for seq, row in enumerate(self.rows):
            delay = start + seq * interval - time.time()
            if delay > 0:
                time.sleep(delay)
            jobs.put((seq, row))
            if (seq + 1) % 1000 == 0:
                print(f"  submitted {seq + 1}/{len(self.rows)}", flush=True)
        for _ in workers:
            jobs.put(None)
        for t in workers:
            t.join()
        with self.labels_cv:
            self.scoring_done = True
            self.labels_cv.notify_all()
        labeller.join()
        return time.time() - start


def write_feedback(feedback_dir: Path, scored: list[dict]) -> Path:
    feedback_dir.mkdir(parents=True, exist_ok=True)
    path = feedback_dir / f"batch_{datetime.now(UTC):%Y%m%dT%H%M%SZ}.csv"
    tmp = path.with_suffix(".csv.tmp")
    scored = sorted(scored, key=lambda r: r["ts"])
    with tmp.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FEEDBACK_COLUMNS, extrasaction="ignore")
        w.writeheader()
        for r in scored:
            w.writerow({**r, "is_fraud": int(r["is_fraud"])})
    tmp.rename(path)  # C5 only sees complete files
    return path


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    api_key = os.environ.get("API_KEY", "")
    if not api_key:
        print("API_KEY is not set", file=sys.stderr)
        return 2
    args.api = args.api.rstrip("/")
    rng = np.random.default_rng(args.seed)
    rows = load_rows(args.stream, args.count, args.scenario, rng, args.poison_labels)
    run = Run(args, api_key, rows)
    print(f"scenario={run.scenario_label} count={len(rows)} rate={args.rate}/s "
          f"label_delay={args.label_delay}s frauds={int(rows['is_fraud'].sum())}", flush=True)
    duration = run.run()
    path = write_feedback(args.feedback_dir, run.scored) if run.scored else None
    print(f"sent:      {len(rows)}")
    print(f"score:     {dict(run.status)}")
    print(f"decisions: {dict(run.decisions)}")
    print(f"feedback:  {dict(run.feedback_status)}")
    print(f"duration:  {duration:.1f}s (scoring at {args.rate:g}/s, plus the last label delay)")
    print(f"csv:       {path} ({len(run.scored)} rows)" if path else "csv:       none (no row scored 200)")
    return 0 if run.status.get("200", 0) == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
