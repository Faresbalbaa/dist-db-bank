#!/usr/bin/env bash
# Runs every test used in the report, from a clean database.
# Prereqs: cluster up (docker compose up -d) and API running on :8000
#   (uvicorn app.api:app --port 8000 --workers 2   OR   docker compose --profile api up -d)
# Takes ~12 minutes. Results -> loadtest/results/
set -euo pipefail
cd "$(dirname "$0")/.."
R=loadtest/results
mkdir -p "$R"

echo "== 0. reset database"
docker compose exec -T roach1 ./cockroach sql --insecure -e "DROP DATABASE IF EXISTS bank CASCADE" >/dev/null
bash scripts/setup_db.sh > "$R/setup.log" 2>&1
sleep 20   # let the scattered leases settle

echo "== 1. concurrent insertion tests"
python3 loadtest/concurrency_tests.py --out "$R/concurrency_tests.json" | tail -1

echo "== 2. baseline load (60s, 32 workers, 1000 accounts)"
python3 loadtest/loadtest.py --duration 60 --workers 32 --out "$R/baseline" | tail -3

echo "== 3. scaling (25s per level)"
for w in 1 4 8 16 32 64; do
  python3 loadtest/loadtest.py --duration 25 --workers "$w" --out "$R/scaling/w$w" > /dev/null
  echo "   workers=$w done"
done

echo "== 4. hot-account contention (30s, 32 workers, 10 accounts)"
python3 loadtest/loadtest.py --duration 30 --workers 32 --accounts 10 --out "$R/contention" | tail -3

echo "== 5. node failure: kill roach2 at 40s, restart at 150s"
read -r A B <<<"$(docker compose exec -T roach1 ./cockroach sql --insecure --format=csv \
  -e 'SELECT id FROM bank.accounts ORDER BY id LIMIT 2' | tail -2 | tr '\n' ' ')"
timeout 200 python3 -u -m app.cli watch "$A" "$B" --interval 0.5 > "$R/failover_cli_watch.log" 2>&1 &
python3 loadtest/loadtest.py --duration 200 --workers 24 \
  --events "40:kill:roach2,150:start:roach2" --out "$R/failover" | tail -3
wait || true

echo "== 6. charts"
python3 loadtest/make_charts.py
echo "All done -> $R"
