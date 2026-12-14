"""C4: drift check on the features the API logged, run by Jenkins `fraud-monitor`.

    python -m drift_detection.run --es-url http://localhost:9200 --window-minutes 30 \
        --min-rows 5000 --out reports/drift.json

Exit codes: 0 no alert (status ok, insufficient_rows or cooldown), 10 drift alert, 2 error.
Alert: PSI > 0.25 on at least 2 of the 6 signals, with at least --min-rows rows. After an alert,
no check runs for 30 minutes (state in $FRAUD_DATA_DIR/state/monitor.json).
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pandas as pd

from drift_detection import es_source
from drift_detection.psi import ks, psi, psi_categorical
from ml import bundle, data, es
from ml.features import TXN_TYPES
from ml.reference import NUMERIC_SIGNALS

REPO_ROOT = Path(__file__).resolve().parent.parent
PSI_ALERT = 0.25
MIN_ALERTING_SIGNALS = 2
COOLDOWN = timedelta(minutes=30)
SERVICE = "fraud-monitor"
EXIT_OK, EXIT_ALERT, EXIT_ERROR = 0, 10, 2


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_iso(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def evaluate(current: pd.DataFrame, reference: dict) -> dict[str, dict]:
    """PSI (and KS for numeric signals) of the current window against the reference."""
    signals = {}
    for name in NUMERIC_SIGNALS:
        ref = reference["signals"][name]
        values = current[name].to_numpy(dtype=float)
        stat, pvalue = ks(ref["sample"], values)
        signals[name] = {
            "psi": round(psi(ref["shares"], values, ref["edges"]), 6),
            "ks_stat": round(stat, 6),
            "ks_pvalue": round(pvalue, 6),
        }
    counts = current["txn_type"].value_counts()
    cur_types = {t: float(counts.get(t, 0)) / max(len(current), 1) for t in TXN_TYPES}
    # KS is not defined for a categorical signal: logged as 0 / 1.
    signals["type"] = {
        "psi": round(psi_categorical(reference["categorical"]["type"], cur_types), 6),
        "ks_stat": 0.0,
        "ks_pvalue": 1.0,
    }
    return signals


def read_state(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def run(
    es_url: str,
    window_minutes: int,
    min_rows: int,
    out: Path,
    data_dir: Path,
    repo_root: Path = REPO_ROOT,
    now: datetime | None = None,
    fetch=None,
    index=None,
) -> int:
    """`fetch(since, until) -> DataFrame` and `index(events)` default to Elasticsearch (tests mock them)."""
    now = now or datetime.now(UTC)
    since = now - timedelta(minutes=window_minutes)
    report: dict = {
        "run_id": str(uuid.uuid4()),
        "window": {"from": iso(since), "to": iso(now), "minutes": window_minutes},
        "since": iso(since),
    }
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)

    def finish(code: int, **fields) -> int:
        report.update(fields)
        out.write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps({k: report[k] for k in ("status", "rows", "alerting_signals") if k in report}))
        return code

    state_path = data_dir / "state" / "monitor.json"
    state = read_state(state_path)
    if state.get("cooldown_until") and now < parse_iso(state["cooldown_until"]):
        return finish(EXIT_OK, status="cooldown", cooldown_until=state["cooldown_until"])

    champion = bundle.read_pointer("current", repo_root / "ml" / "models")
    ref_path = repo_root / "drift_detection" / "reference" / f"{champion}.json"
    if champion is None or not ref_path.is_file():
        print(f"error: no drift reference for champion {champion} ({ref_path})", file=sys.stderr)
        return finish(EXIT_ERROR, status="error", error="missing reference")
    reference = json.loads(ref_path.read_text())
    report["champion"] = champion

    if fetch is None or index is None:
        client = es.client(es_url)
        fetch = fetch or (lambda a, b: es_source.fetch_scores(client, a, b))
        index = index or (lambda events: es.index_events(client, events))
    try:
        current = fetch(iso(since), iso(now))
    except Exception as exc:  # noqa: BLE001 - Elasticsearch down or misconfigured
        print(f"error: cannot read score events from {es_url}: {exc}", file=sys.stderr)
        return finish(EXIT_ERROR, status="error", error=f"elasticsearch: {exc}")

    rows = len(current)
    if rows < min_rows:
        return finish(EXIT_OK, status="insufficient_rows", rows=rows, min_rows=min_rows)

    signals = evaluate(current, reference)
    alerting = sorted(k for k, v in signals.items() if v["psi"] > PSI_ALERT)
    alert = len(alerting) >= MIN_ALERTING_SIGNALS
    if alert:
        state.update(last_alert_ts=iso(now), cooldown_until=iso(now + COOLDOWN))
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps(state, indent=2) + "\n")
        report["cooldown_until"] = state["cooldown_until"]

    events = [
        es.event(
            "drift",
            SERVICE,
            level="WARNING" if alert else "INFO",
            run_id=report["run_id"],
            feature=name,
            psi=v["psi"],
            ks_stat=v["ks_stat"],
            ks_pvalue=v["ks_pvalue"],
            rows=rows,
            alert=alert,
            model_version=champion,
        )
        for name, v in signals.items()
    ]
    try:
        index(events)
    except Exception as exc:  # noqa: BLE001
        print(f"error: cannot index drift events: {exc}", file=sys.stderr)
        return finish(EXIT_ERROR, status="error", rows=rows, signals=signals, error=f"indexing: {exc}")

    return finish(
        EXIT_ALERT if alert else EXIT_OK,
        status="alert" if alert else "ok",
        rows=rows,
        signals=signals,
        alerting_signals=alerting,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--es-url", default="http://localhost:9200")
    parser.add_argument("--window-minutes", type=int, default=30)
    parser.add_argument("--min-rows", type=int, default=5000)
    parser.add_argument("--out", default="reports/drift.json")
    parser.add_argument("--data-dir", default=None, help="default: $FRAUD_DATA_DIR or /srv/fraud-data")
    args = parser.parse_args(argv)
    return run(args.es_url, args.window_minutes, args.min_rows, Path(args.out), data.data_dir(args.data_dir))


if __name__ == "__main__":
    sys.exit(main())
