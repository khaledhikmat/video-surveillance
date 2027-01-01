#!/usr/bin/env bash
# Idempotently creates or updates the Cloud Monitoring custom latency dashboard
# for Video Surveillance (Appliance -> Infer upload latency + ADK pipeline node latency).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=env.sh
source "${SCRIPT_DIR}/env.sh"

DASHBOARD_FILE="${SCRIPT_DIR}/dashboard-observability.json"
DISPLAY_NAME="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["displayName"])' "${DASHBOARD_FILE}")"

echo "==> Provisioning Cloud Monitoring dashboard '${DISPLAY_NAME}' in ${PROJECT_ID}..."

EXISTING_JSON="$(gcloud monitoring dashboards list \
  --project="${PROJECT_ID}" \
  --filter="displayName=\"${DISPLAY_NAME}\"" \
  --format="json" 2>/dev/null || echo "[]")"

EXISTING_NAME="$(printf '%s' "${EXISTING_JSON}" | python3 -c '
import json, sys
items = json.load(sys.stdin)
print(items[0]["name"] if items else "")
')"

EXISTING_ETAG="$(printf '%s' "${EXISTING_JSON}" | python3 -c '
import json, sys
items = json.load(sys.stdin)
print(items[0].get("etag", "") if items else "")
')"

if [ -n "${EXISTING_NAME}" ]; then
  echo "    Dashboard already exists (${EXISTING_NAME}); updating in place..."
  TMP_FILE="$(mktemp)"
  trap 'rm -f "${TMP_FILE}"' EXIT
  python3 -c '
import json, sys
doc = json.load(open(sys.argv[1]))
if sys.argv[2]:
    doc["etag"] = sys.argv[2]
json.dump(doc, open(sys.argv[3], "w"), indent=2)
' "${DASHBOARD_FILE}" "${EXISTING_ETAG}" "${TMP_FILE}"
  RESULT_NAME="$(gcloud monitoring dashboards update "${EXISTING_NAME}" \
    --project="${PROJECT_ID}" \
    --config-from-file="${TMP_FILE}" \
    --format="value(name)")"
else
  RESULT_NAME="$(gcloud monitoring dashboards create \
    --project="${PROJECT_ID}" \
    --config-from-file="${DASHBOARD_FILE}" \
    --format="value(name)")"
fi

DASHBOARD_ID="${RESULT_NAME##*/}"
echo ""
echo "=================================================================="
echo " Cloud Monitoring Dashboard Ready!"
echo "=================================================================="
echo " Name : ${RESULT_NAME}"
echo " URL  : https://console.cloud.google.com/monitoring/dashboards/builder/${DASHBOARD_ID}?project=${PROJECT_ID}"
echo "=================================================================="
