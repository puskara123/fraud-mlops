#!/usr/bin/env bash
# Zero-downtime probe for demos: hits /health every 0.2 s and prints a running count of HTTP
# status codes (000 = connection failed). Run it during a rollout; stop with Ctrl-C.
# Usage: scripts/probe.sh [url]        default http://localhost:8000/health
url="${1:-http://localhost:8000/health}"
declare -A counts
total=0
summary() {
  local out=""
  for c in $(printf '%s\n' "${!counts[@]}" | sort); do out+="$c:${counts[$c]}  "; done
  printf '\r%s total:%d   ' "$out" "$total"
}
trap 'summary; echo; exit 0' INT TERM
while true; do
  code=$(curl -s -o /dev/null --max-time 1 -w '%{http_code}' "$url")
  counts[$code]=$(( ${counts[$code]:-0} + 1 ))
  total=$((total + 1))
  summary
  sleep 0.2
done
