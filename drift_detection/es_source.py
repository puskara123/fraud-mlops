"""Reads the features the API logged with each `score` event from Elasticsearch."""

from __future__ import annotations

import pandas as pd

from ml.reference import NUMERIC_SIGNALS

INDEX = "fraud-logs-*"
MAX_DOCS = 50_000


def fetch_scores(es, since: str, until: str, cap: int = MAX_DOCS) -> pd.DataFrame:
    """Columns: the five numeric drift signals plus txn_type. At most `cap` rows."""
    from elasticsearch import helpers

    query = {
        "query": {
            "bool": {
                "filter": [
                    {"term": {"event_type": "score"}},
                    {"range": {"@timestamp": {"gte": since, "lt": until}}},
                ]
            }
        },
        "_source": ["features.*", "txn_type"],
    }
    rows = []
    for hit in helpers.scan(es, index=INDEX, query=query, size=5_000, preserve_order=False):
        src = hit["_source"]
        feats = src.get("features") or {}
        if "txn_type" not in src or any(k not in feats for k in NUMERIC_SIGNALS):
            continue
        rows.append({**{k: feats[k] for k in NUMERIC_SIGNALS}, "txn_type": src["txn_type"]})
        if len(rows) >= cap:
            break
    return pd.DataFrame(rows, columns=[*NUMERIC_SIGNALS, "txn_type"])
