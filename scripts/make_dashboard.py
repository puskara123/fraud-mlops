"""Generates monitoring/kibana/dashboard.ndjson: data view, panels and the "Fraud platform" dashboard.

    python3 scripts/make_dashboard.py

The ndjson is imported by the Ansible `monitoring` role (saved objects _import, overwrite=true),
so a fresh Kibana always gets the same dashboard. Panels use aggregation-based visualisations,
each filtered on `event_type` (contracts/log_event.schema.json). Standard library only.
"""

from __future__ import annotations

import json
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "monitoring" / "kibana" / "dashboard.ndjson"
DATA_VIEW = "fraud-logs"
DASHBOARD = "fraud-platform"


def _axis_params(chart: str, mode: str = "stacked", horizontal: bool = False, ytitle: str = "Count",
                 series: list[tuple[str, str]] | None = None) -> dict:
    series = series or [("1", ytitle)]
    return {
        "type": chart,
        "grid": {"categoryLines": False},
        "categoryAxes": [{
            "id": "CategoryAxis-1", "type": "category", "position": "left" if horizontal else "bottom",
            "show": True, "style": {}, "scale": {"type": "linear"},
            "labels": {"show": True, "filter": not horizontal, "truncate": 100,
                       **({"rotate": 0} if horizontal else {})}, "title": {},
        }],
        "valueAxes": [{
            "id": "ValueAxis-1", "name": "LeftAxis-1", "type": "value",
            "position": "bottom" if horizontal else "left", "show": True, "style": {},
            "scale": {"type": "linear", "mode": "normal"},
            "labels": {"show": True, "rotate": 0, "filter": False, "truncate": 100},
            "title": {"text": ytitle},
        }],
        "seriesParams": [{
            "show": True, "type": "line" if chart == "line" else "histogram", "mode": mode,
            "data": {"label": label, "id": sid}, "valueAxis": "ValueAxis-1",
            "drawLinesBetweenPoints": True, "lineWidth": 2, "showCircles": True, "interpolate": "linear",
        } for sid, label in series],
        "addTooltip": True, "addLegend": True, "legendPosition": "right", "times": [],
        "addTimeMarker": False, "labels": {"show": False},
        "thresholdLine": {"show": False, "value": 10, "width": 1, "style": "full", "color": "#E7664C"},
    }


def _date_hist(agg_id: str = "2") -> dict:
    return {"id": agg_id, "enabled": True, "type": "date_histogram", "schema": "segment",
            "params": {"field": "@timestamp", "interval": "auto", "min_doc_count": 1,
                       "extended_bounds": {}, "useNormalizedEsInterval": True, "scaleMetricValues": False}}


def _terms(agg_id: str, field: str, schema: str, size: int = 10) -> dict:
    return {"id": agg_id, "enabled": True, "type": "terms", "schema": schema,
            "params": {"field": field, "size": size, "order": "desc", "orderBy": "1",
                       "otherBucket": False, "missingBucket": False}}


COUNT = {"id": "1", "enabled": True, "type": "count", "schema": "metric", "params": {}}


def _vis(vid: str, title: str, vis_type: str, aggs: list, params: dict, query: str) -> dict:
    search = {"query": {"query": query, "language": "kuery"}, "filter": [],
              "indexRefName": "kibanaSavedObjectMeta.searchSourceJSON.index"}
    return {
        "type": "visualization", "id": vid,
        "attributes": {
            "title": title, "description": "", "version": 1, "uiStateJSON": "{}",
            "visState": json.dumps({"title": title, "type": vis_type, "params": params, "aggs": aggs}),
            "kibanaSavedObjectMeta": {"searchSourceJSON": json.dumps(search)},
        },
        "references": [{"name": "kibanaSavedObjectMeta.searchSourceJSON.index",
                        "type": "index-pattern", "id": DATA_VIEW}],
    }


def panels() -> list[dict]:
    score = 'event_type : "score"'
    return [
        _vis("fp-1-decisions", "1. Decisions per minute by outcome", "histogram",
             [COUNT, _date_hist(), _terms("3", "decision", "group", 5)], _axis_params("histogram"), score),
        _vis("fp-2-score-dist", "2. Fraud score distribution", "histogram",
             [COUNT, {"id": "2", "enabled": True, "type": "histogram", "schema": "segment",
                      "params": {"field": "fraud_probability", "interval": 0.05, "min_doc_count": False,
                                 "has_extended_bounds": True, "extended_bounds": {"min": 0, "max": 1}}}],
             _axis_params("histogram"), score),
        _vis("fp-3-reasons", "3. Top reason codes", "horizontal_bar",
             [COUNT, _terms("2", "reasons", "segment", 10)],
             _axis_params("histogram", horizontal=True), score),
        _vis("fp-4-rules", "4. Rule hits", "histogram",
             [COUNT, _terms("2", "rule_hit", "segment", 10)], _axis_params("histogram"),
             score + " and rule_hit : *"),
        _vis("fp-5-latency", "5. Latency p50 / p95 / p99 (ms)", "line",
             [{"id": "1", "enabled": True, "type": "percentiles", "schema": "metric",
               "params": {"field": "latency_ms", "percents": [50, 95, 99]}}, _date_hist()],
             _axis_params("line", mode="normal", ytitle="latency_ms"), score),
        _vis("fp-6-pods", "6. Requests by pod", "line",
             [COUNT, _date_hist(), _terms("3", "pod", "group", 10)],
             _axis_params("line", mode="normal"), score),
        _vis("fp-7-errors", "7. Errors and policy events", "histogram",
             [COUNT, _date_hist(), _terms("3", "event_type", "group", 5)], _axis_params("histogram"),
             'event_type : ("error" or "policy_reload" or "policy_reload_failed")'),
        _vis("fp-8a-model", "8a. Live model version", "histogram",
             [COUNT, _date_hist(), _terms("3", "model_version", "group", 5)],
             _axis_params("histogram"), score),
        _vis("fp-8b-policy", "8b. Live policy version", "histogram",
             [COUNT, _date_hist(), _terms("3", "policy_version", "group", 5)],
             _axis_params("histogram"), score),
        _vis("fp-9-drift", "9. Drift PSI per signal", "line",
             [{"id": "1", "enabled": True, "type": "max", "schema": "metric", "params": {"field": "psi"}},
              _date_hist(), _terms("3", "feature", "group", 10)],
             _axis_params("line", mode="normal", ytitle="PSI"), 'event_type : "drift"'),
    ]


def lifecycle_search() -> dict:
    search = {"query": {"query": 'event_type : "lifecycle"', "language": "kuery"}, "filter": [],
              "indexRefName": "kibanaSavedObjectMeta.searchSourceJSON.index"}
    return {
        "type": "search", "id": "fp-10-lifecycle",
        "attributes": {
            "title": "10. Lifecycle events", "description": "",
            "columns": ["action", "model_version", "previous_version", "details"],
            "sort": [["@timestamp", "desc"]],
            "kibanaSavedObjectMeta": {"searchSourceJSON": json.dumps(search)},
        },
        "references": [{"name": "kibanaSavedObjectMeta.searchSourceJSON.index",
                        "type": "index-pattern", "id": DATA_VIEW}],
    }


def dashboard(objs: list[dict]) -> dict:
    # 48-column grid: two panels per row, 15 rows high; 8a/8b share a row with 7.
    layout = {
        "fp-1-decisions": (0, 0, 24, 15), "fp-2-score-dist": (24, 0, 24, 15),
        "fp-3-reasons": (0, 15, 24, 15), "fp-4-rules": (24, 15, 24, 15),
        "fp-5-latency": (0, 30, 24, 15), "fp-6-pods": (24, 30, 24, 15),
        "fp-7-errors": (0, 45, 24, 15), "fp-8a-model": (24, 45, 12, 15), "fp-8b-policy": (36, 45, 12, 15),
        "fp-9-drift": (0, 60, 24, 15), "fp-10-lifecycle": (24, 60, 24, 15),
    }
    panels_json, refs = [], []
    for i, o in enumerate(objs):
        x, y, w, h = layout[o["id"]]
        ref = f"panel_{i}"
        panels_json.append({"version": "8.19.24", "type": o["type"], "panelIndex": str(i),
                            "gridData": {"x": x, "y": y, "w": w, "h": h, "i": str(i)},
                            "embeddableConfig": {"enhancements": {}}, "panelRefName": ref})
        refs.append({"name": ref, "type": o["type"], "id": o["id"]})
    return {
        "type": "dashboard", "id": DASHBOARD,
        "attributes": {
            "title": "Fraud platform",
            "description": "fraud-api decisions, latency, pods, versions, drift, lifecycle",
            "panelsJSON": json.dumps(panels_json),
            "optionsJSON": json.dumps({"useMargins": True, "hidePanelTitles": False}),
            "timeRestore": True, "timeFrom": "now-30m", "timeTo": "now",
            "refreshInterval": {"pause": False, "value": 10000},
            "kibanaSavedObjectMeta": {
                "searchSourceJSON": json.dumps({"query": {"query": "", "language": "kuery"}, "filter": []}),
            },
        },
        "references": refs,
    }


def main() -> None:
    data_view = {"type": "index-pattern", "id": DATA_VIEW,
                 "attributes": {"title": "fraud-logs-*", "timeFieldName": "@timestamp", "name": "fraud-logs"},
                 "references": []}
    objs = panels() + [lifecycle_search()]
    lines = [data_view, *objs, dashboard(objs)]
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("".join(json.dumps(o) + "\n" for o in lines))
    print(f"wrote {OUT} ({len(lines)} objects)")


if __name__ == "__main__":
    main()
