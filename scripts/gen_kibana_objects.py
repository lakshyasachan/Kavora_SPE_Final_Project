"""Generate the Kibana saved objects (data view, visualizations, searches, dashboard).

    python scripts/gen_kibana_objects.py  ->  ansible/roles/elk/files/kibana-objects.ndjson

The objects use Kibana's aggregation-based visualization format, which Kibana
migrates automatically on import.
"""
import json
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "ansible" / "roles" / "elk" / "files" / "kibana-objects.ndjson"
DATA_VIEW = "kavora-logs"
REF = [{"id": DATA_VIEW, "name": "kibanaSavedObjectMeta.searchSourceJSON.index", "type": "index-pattern"}]


def search_source(query: str) -> str:
    return json.dumps({
        "query": {"query": query, "language": "kuery"},
        "filter": [],
        "indexRefName": "kibanaSavedObjectMeta.searchSourceJSON.index",
    })


def count_agg():
    return {"id": "1", "enabled": True, "type": "count", "params": {}, "schema": "metric"}


def date_agg(schema="segment"):
    return {"id": "2", "enabled": True, "type": "date_histogram", "schema": schema,
            "params": {"field": "@timestamp", "interval": "auto", "min_doc_count": 1, "extended_bounds": {},
                       "useNormalizedEsInterval": True, "scaleMetricValues": False, "drop_partials": False}}


def terms_agg(field, schema, agg_id="3", size=10):
    return {"id": agg_id, "enabled": True, "type": "terms", "schema": schema,
            "params": {"field": field, "size": size, "order": "desc", "orderBy": "1", "otherBucket": False,
                       "missingBucket": False}}


def xy_params(kind: str, label: str, mode: str = "normal") -> dict:
    return {
        "type": kind,
        "grid": {"categoryLines": False},
        "categoryAxes": [{"id": "CategoryAxis-1", "type": "category", "position": "bottom", "show": True,
                          "style": {}, "scale": {"type": "linear"},
                          "labels": {"show": True, "filter": True, "truncate": 100}, "title": {}}],
        "valueAxes": [{"id": "ValueAxis-1", "name": "LeftAxis-1", "type": "value", "position": "left", "show": True,
                       "style": {}, "scale": {"type": "linear", "mode": "normal"},
                       "labels": {"show": True, "rotate": 0, "filter": False, "truncate": 100},
                       "title": {"text": label}}],
        "seriesParams": [{"show": True, "type": kind, "mode": mode, "data": {"label": label, "id": "1"},
                          "valueAxis": "ValueAxis-1", "drawLinesBetweenPoints": True, "lineWidth": 2,
                          "interpolate": "linear", "showCircles": True}],
        "addTooltip": True, "addLegend": True, "legendPosition": "right", "times": [], "addTimeMarker": False,
        "labels": {"show": False},
        "thresholdLine": {"show": False, "value": 10, "width": 1, "style": "full", "color": "#E7664C"},
    }


def pie_params():
    return {"type": "pie", "addTooltip": True, "addLegend": True, "legendPosition": "right", "isDonut": True,
            "labels": {"show": True, "values": True, "last_level": True, "truncate": 100}}


def visualization(vid, title, vtype, aggs, params, query, description=""):
    vis_state = {"title": title, "type": vtype, "aggs": aggs, "params": params}
    return {
        "id": vid, "type": "visualization", "references": REF,
        "migrationVersion": {"visualization": "7.10.0"},
        "attributes": {
            "title": title, "description": description, "version": 1, "uiStateJSON": "{}",
            "visState": json.dumps(vis_state),
            "kibanaSavedObjectMeta": {"searchSourceJSON": search_source(query)},
        },
    }


def saved_search(sid, title, query, columns):
    return {
        "id": sid, "type": "search", "references": REF,
        "migrationVersion": {"search": "7.9.3"},
        "attributes": {
            "title": title, "description": "", "columns": columns, "sort": [["@timestamp", "desc"]],
            "kibanaSavedObjectMeta": {"searchSourceJSON": search_source(query)},
        },
    }


def metric_vis(vid, title, aggs, query):
    params = {"addTooltip": True, "addLegend": False, "type": "metric",
              "metric": {"percentageMode": False, "useRanges": False, "colorSchema": "Green to Red",
                         "metricColorMode": "None", "colorsRange": [{"from": 0, "to": 10000}],
                         "labels": {"show": True}, "invertColors": False,
                         "style": {"bgFill": "#000", "bgColor": False, "labelColor": False, "subText": "",
                                   "fontSize": 48}}}
    return visualization(vid, title, "metric", aggs, params, query)


PRED = "event_type : prediction"
objects = [
    {
        "id": DATA_VIEW, "type": "index-pattern", "references": [],
        "migrationVersion": {"index-pattern": "7.6.0"},
        "attributes": {"title": "kavora-logs-*", "timeFieldName": "@timestamp"},
    },
    visualization("kv-traffic", "Transactions scored (approved vs blocked)", "histogram",
                  [count_agg(), date_agg(), terms_agg("is_fraud", "group", size=2)],
                  xy_params("histogram", "Transactions", "stacked"), PRED),
    visualization("kv-alerts", "Fraud alerts over time", "line",
                  [count_agg(), date_agg()], xy_params("line", "Fraud alerts"), f"{PRED} and is_fraud : true"),
    visualization("kv-decisions", "Decision split", "pie",
                  [count_agg(), terms_agg("risk_level", "segment", size=3)], pie_params(), PRED),
    visualization("kv-merchant", "Fraud alerts by merchant category", "histogram",
                  [count_agg(), terms_agg("merchant_category", "segment", agg_id="2")],
                  xy_params("histogram", "Alerts"), f"{PRED} and is_fraud : true"),
    visualization("kv-pods", "Requests per pod (HPA load balancing)", "pie",
                  [count_agg(), terms_agg("pod", "segment", size=10)], pie_params(), PRED),
    visualization("kv-model-version", "Traffic by model version (hot-swaps)", "histogram",
                  [count_agg(), date_agg(), terms_agg("model_version", "group", size=10)],
                  xy_params("histogram", "Transactions", "stacked"), PRED),
    visualization("kv-psi", "Data drift - max PSI", "line",
                  [{"id": "1", "enabled": True, "type": "max", "schema": "metric", "params": {"field": "max_psi"}},
                   date_agg()], xy_params("line", "max PSI"), "event_type : drift_check"),
    visualization("kv-recall", "Live recall (labelled traffic)", "line",
                  [{"id": "1", "enabled": True, "type": "avg", "schema": "metric", "params": {"field": "live_recall"}},
                   date_agg()], xy_params("line", "recall"), "event_type : drift_check"),
    visualization("kv-levels", "Log levels", "pie",
                  [count_agg(), terms_agg("level", "segment", size=5)], pie_params(), ""),
    metric_vis("kv-latency", "Scoring latency (ms)",
               [{"id": "1", "enabled": True, "type": "avg", "schema": "metric", "params": {"field": "latency_ms"}},
                {"id": "2", "enabled": True, "type": "max", "schema": "metric", "params": {"field": "latency_ms"}}],
               PRED),
    metric_vis("kv-volume", "Transactions scored", [count_agg()], PRED),
    metric_vis("kv-fraud-count", "Fraud alerts raised", [count_agg()], f"{PRED} and is_fraud : true"),
    saved_search("ks-mlops", "MLOps events (drift, retraining, promotions)", "tags : mlops or event_type : drift_check",
                 ["service", "event_type", "message", "pod"]),
    saved_search("ks-alerts", "Fraud alerts", f"{PRED} and is_fraud : true",
                 ["amount", "merchant_category", "fraud_probability", "risk_signals", "pod", "model_version"]),
]

layout = [  # (id, type, x, y, w, h)
    ("kv-volume", "visualization", 0, 0, 10, 8),
    ("kv-fraud-count", "visualization", 10, 0, 10, 8),
    ("kv-latency", "visualization", 20, 0, 10, 8),
    ("kv-decisions", "visualization", 30, 0, 9, 8),
    ("kv-levels", "visualization", 39, 0, 9, 8),
    ("kv-traffic", "visualization", 0, 8, 24, 13),
    ("kv-alerts", "visualization", 24, 8, 24, 13),
    ("kv-pods", "visualization", 0, 21, 16, 13),
    ("kv-model-version", "visualization", 16, 21, 32, 13),
    ("kv-psi", "visualization", 0, 34, 24, 13),
    ("kv-recall", "visualization", 24, 34, 24, 13),
    ("kv-merchant", "visualization", 0, 47, 20, 14),
    ("ks-mlops", "search", 20, 47, 28, 14),
    ("ks-alerts", "search", 0, 61, 48, 15),
]
panels, refs = [], []
for i, (oid, otype, x, y, w, h) in enumerate(layout, start=1):
    panels.append({"version": "7.10.0", "type": otype, "gridData": {"x": x, "y": y, "w": w, "h": h, "i": str(i)},
                   "panelIndex": str(i), "embeddableConfig": {}, "panelRefName": f"panel_{i}"})
    refs.append({"name": f"panel_{i}", "type": otype, "id": oid})

objects.append({
    "id": "kavora-overview", "type": "dashboard", "references": refs,
    "migrationVersion": {"dashboard": "7.9.3"},
    "attributes": {
        "title": "Kavora - Fraud Detection & MLOps",
        "description": "Real-time scoring, fraud alerts, pod load-balancing, drift and model lifecycle",
        "panelsJSON": json.dumps(panels),
        "optionsJSON": json.dumps({"useMargins": True, "hidePanelTitles": False}),
        "version": 1, "timeRestore": True, "timeFrom": "now-30m", "timeTo": "now",
        "refreshInterval": {"pause": False, "value": 10000},
        "kibanaSavedObjectMeta": {"searchSourceJSON": json.dumps({"query": {"query": "", "language": "kuery"},
                                                                  "filter": []})},
    },
})

OUT.write_text("\n".join(json.dumps(o) for o in objects) + "\n", encoding="utf-8")
print(f"wrote {len(objects)} objects to {OUT}")
