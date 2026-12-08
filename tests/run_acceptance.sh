#!/usr/bin/env bash
# One-shot acceptance run for the rework dispatch workbench.
#
#   ./tests/run_acceptance.sh
#
# Starts a seeded server on a free port, runs the Python acceptance suite
# and the two Node browser-stub harnesses, then shuts the server down.
set -euo pipefail
cd "$(dirname "$0")/.."

PORT="${PORT:-8123}"
LOG="$(mktemp -t workbench.XXXXXX.log)"

python3 -m app.server --host 127.0.0.1 --port "$PORT" --seed >"$LOG" 2>&1 &
SERVER_PID=$!
cleanup() { kill "$SERVER_PID" 2>/dev/null || true; wait "$SERVER_PID" 2>/dev/null || true; }
trap cleanup EXIT

for _ in $(seq 1 40); do
  if curl -sf "http://127.0.0.1:$PORT/api/stats" >/dev/null; then break; fi
  sleep 0.25
done

echo "== Python acceptance suite =="
python3 -m unittest discover -s tests -p 'test_*.py' -v

echo
echo "== Browser click-to-audible harness =="
node tests/browser_harness.js "http://127.0.0.1:$PORT"

echo
echo "== UI sign / return / isolation harness =="
node tests/ui_flow_harness.js "http://127.0.0.1:$PORT"

echo
echo "== Server signing drill (4 actors) =="
curl -sf -X POST "http://127.0.0.1:$PORT/api/drill/sign" \
  -H 'Content-Type: application/json' \
  -d '{"actors":["a1","a2","a3","a4"],"orders_per_actor":24,"rounds":3}'
echo
