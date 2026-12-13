#!/bin/sh
# Installs the Elasticsearch index template and imports the Kavora Kibana dashboard.
set -eu
ES="${ELASTICSEARCH_URL:-http://elasticsearch:9200}"
KB="${KIBANA_URL:-http://kibana:5601}"
DIR="${SETUP_DIR:-/setup}"

echo "waiting for Elasticsearch at $ES"
until curl -sf "$ES/_cluster/health?wait_for_status=yellow&timeout=5s" >/dev/null; do sleep 5; done
curl -sf -X PUT "$ES/_index_template/kavora-logs" -H 'Content-Type: application/json' \
  --data-binary "@$DIR/index-template.json"
echo
echo "index template installed"

echo "waiting for Kibana at $KB"
until curl -sf "$KB/api/status" | grep -q '"overall":{"level":"available"'; do sleep 5; done
RESULT=$(curl -sf -X POST "$KB/api/saved_objects/_import?overwrite=true" -H 'kbn-xsrf: true' \
  --form "file=@$DIR/kibana-objects.ndjson")
echo "$RESULT"
echo "$RESULT" | grep -q '"success":true' || { echo "Kibana import reported errors"; exit 1; }
# make the Kavora data view the default one
curl -sf -X POST "$KB/api/data_views/default" -H 'kbn-xsrf: true' -H 'Content-Type: application/json' \
  -d '{"data_view_id":"kavora-logs","force":true}' >/dev/null || true
echo "Kibana dashboard 'Kavora - Fraud Detection & MLOps' imported"
