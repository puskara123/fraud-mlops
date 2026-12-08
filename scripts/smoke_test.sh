#!/usr/bin/env bash
# C11 smoke test, run by the Jenkins "Smoke test" stage after Deploy.
# Usage: scripts/smoke_test.sh <expected_build_tag>
#   SMOKE_SCORE=1  also POST a fixture transaction to /v1/score (needs API_KEY; on from I1)
#   BASE_URL       default http://localhost:8000 (NodePort 30080 mapped by kind)
#   KUBE_CONTEXT   default kind-fraud
# Exit 0 when every check passes, 1 otherwise (Jenkins then rolls back).
set -uo pipefail

expected="${1:?usage: smoke_test.sh <expected_build_tag>}"
base="${BASE_URL:-http://localhost:8000}"
ctx="${KUBE_CONTEXT:-kind-fraud}"
cd "$(dirname "${BASH_SOURCE[0]}")/.."

fail() { echo "SMOKE FAIL: $1"; exit 1; }

echo "1/3 rollout status"
kubectl --context "$ctx" -n fraud rollout status deployment/fraud-api --timeout=180s \
  || fail "deployment did not finish rolling out"

echo "2/3 /ready reports status=ready and build_tag=$expected"
ok=0; last=""
for _ in $(seq 1 30); do
  last=$(curl -s --max-time 2 "$base/ready" || true)
  if python3 -c '
import json, sys
d = json.loads(sys.argv[1])
sys.exit(0 if d.get("status") == "ready" and d.get("build_tag") == sys.argv[2] else 1)
' "$last" "$expected" 2>/dev/null; then ok=1; break; fi
  sleep 2
done
[ "$ok" = 1 ] || fail "/ready never matched within 60 s; last response: ${last:-<none>}"
echo "    ok: $last"

if [ "${SMOKE_SCORE:-0}" = "1" ]; then
  echo "3/3 POST /v1/score with a fixture row"
  [ -n "${API_KEY:-}" ] || fail "SMOKE_SCORE=1 needs API_KEY"
  fixture=tests/fixtures/consistency_rows.csv
  [ -f "$fixture" ] || fail "$fixture missing"
  body=$(python3 - "$fixture" <<'PY'
import csv, json, sys
row = next(csv.DictReader(open(sys.argv[1], newline="")))
row.pop("is_fraud", None)
def conv(v):
    for t in (int, float):
        try:
            return t(v)
        except ValueError:
            pass
    return v
print(json.dumps({k: conv(v) for k, v in row.items()}))
PY
) || fail "could not build the request from $fixture"
  resp=$(curl -s --max-time 5 -w '\n%{http_code}' -H "X-API-Key: $API_KEY" \
    -H 'Content-Type: application/json' -d "$body" "$base/v1/score")
  code=$(tail -1 <<<"$resp"); json=$(sed '$d' <<<"$resp")
  [ "$code" = 200 ] || fail "/v1/score returned HTTP $code: $json"
  python3 -c 'import json,sys; d=json.loads(sys.argv[1]); sys.exit(0 if "decision" in d else 1)' "$json" \
    || fail "/v1/score response has no decision: $json"
  echo "    ok: $json"
else
  echo "3/3 /v1/score check skipped (SMOKE_SCORE=0, placeholder app)"
fi

echo "SMOKE OK: build $expected is live"
