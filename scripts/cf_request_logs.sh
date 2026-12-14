#!/usr/bin/env bash
# Summarise Cloudflare requests to a zone by user agent and HTTP protocol (GraphQL Analytics, any plan).
# Usage (vars from env or scripts/.env): scripts/cf_request_logs.sh [hours_back=24] [user_agent_substring] [path_substring]
# Token needs Zone > Analytics > Read.

set -euo pipefail

# Load CF_API_TOKEN / CF_ZONE_ID from scripts/.env if present
ENV_FILE="$(dirname "$0")/.env"
if [[ -f "$ENV_FILE" ]]; then
    set -a
    # shellcheck source=/dev/null
    source "$ENV_FILE"
    set +a
fi

: "${CF_API_TOKEN:?set CF_API_TOKEN}"
: "${CF_ZONE_ID:?set CF_ZONE_ID}"
HOURS="${1:-24}"
UA_LIKE="${2:-}"
PATH_LIKE="${3:-}"

SINCE="$(date -u -d "-${HOURS} hours" +%Y-%m-%dT%H:%M:%SZ)"

FILTER=$(jq -nc --arg since "$SINCE" --arg ua "$UA_LIKE" --arg path "$PATH_LIKE" \
    '{datetime_gt: $since} + (if $ua == "" then {} else {userAgent_like: "%\($ua)%"} end)
    + (if $path == "" then {} else {clientRequestPath_like: "%\($path)%"} end)')

QUERY='query($zone: String!, $filter: ZoneHttpRequestsAdaptiveGroupsFilter_InputObject!) {
  viewer { zones(filter: {zoneTag: $zone}) {
    httpRequestsAdaptiveGroups(limit: 100, filter: $filter, orderBy: [count_DESC]) {
      count
      dimensions { clientRequestPath userAgent clientRequestHTTPProtocol }  # ponytail: clientAsn needs a higher plan
    }
  } }
}'

jq -nc --arg q "$QUERY" --arg zone "$CF_ZONE_ID" --argjson filter "$FILTER" \
    '{query: $q, variables: {zone: $zone, filter: $filter}}' |
    curl -sS https://api.cloudflare.com/client/v4/graphql \
        -H "Authorization: Bearer $CF_API_TOKEN" \
        -H "Content-Type: application/json" \
        --data @- |
    jq 'if .errors then .errors else .data.viewer.zones[0].httpRequestsAdaptiveGroups end'
