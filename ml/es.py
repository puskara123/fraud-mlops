"""Writing lifecycle and drift events straight to Elasticsearch (they do not pass through Logstash).

Events go to the same daily index Logstash uses (fraud-logs-<UTC yyyy.MM.dd>) with both `ts` and
`@timestamp`, and are validated against contracts/log_event.schema.json first.
"""

from __future__ import annotations

import json
import os
import socket
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
LOG_SCHEMA = REPO_ROOT / "contracts" / "log_event.schema.json"


def now_ts() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def job_pod(service: str) -> str:
    """`fraud-monitor#12` inside Jenkins, `fraud-monitor#local` elsewhere."""
    return f"{service}#{os.environ.get('BUILD_NUMBER') or 'local'}"


def event(event_type: str, service: str, level: str = "INFO", **fields) -> dict:
    ts = now_ts()
    return {
        "ts": ts,
        "@timestamp": ts,
        "event_type": event_type,
        "service": service,
        "level": level,
        "pod": job_pod(service),
        "build_tag": os.environ.get("BUILD_TAG") or socket.gethostname(),
        **fields,
    }


def validate(events: list[dict]) -> None:
    from jsonschema import Draft202012Validator

    validator = Draft202012Validator(
        json.loads(LOG_SCHEMA.read_text()), format_checker=Draft202012Validator.FORMAT_CHECKER
    )
    for e in events:
        copy = {k: v for k, v in e.items() if k != "@timestamp"}
        errors = [x.message for x in validator.iter_errors(copy)]
        if errors:
            raise ValueError(f"{e['event_type']} event is invalid: {errors}")


def index_name(ts: str) -> str:
    return "fraud-logs-" + ts[:10].replace("-", ".")


def client(es_url: str):
    from elasticsearch import Elasticsearch

    return Elasticsearch(es_url, request_timeout=10)


def index_events(es, events: list[dict]) -> int:
    """Validate, then bulk-index. Returns the number indexed. Raises on connection errors."""
    from elasticsearch import helpers

    validate(events)
    actions = [{"_index": index_name(e["ts"]), "_source": e} for e in events]
    ok, _ = helpers.bulk(es, actions, refresh="wait_for")
    return ok


def emit_lifecycle(es_url: str | None, service: str, action: str, model_version: str, details: str) -> bool:
    """Index one lifecycle event. Never raises: lifecycle logging must not change a job's outcome."""
    if not es_url:
        return False
    e = event("lifecycle", service, action=action, model_version=model_version, details=details)
    try:
        index_events(client(es_url), [e])
        return True
    except Exception as exc:  # noqa: BLE001 - report and carry on
        print(f"warning: could not index the lifecycle event: {exc}")
        return False
