#!/usr/bin/env bash
# Creates the schema, loads sample data and spreads ranges over the nodes.
# Usage: ./scripts/setup_db.sh   (cluster must be up: docker compose up -d)
set -euo pipefail
cd "$(dirname "$0")/.."

sql() { docker compose exec -T roach1 ./cockroach sql --insecure --host=roach1 "$@"; }

echo "Waiting for the cluster to accept SQL..."
for _ in $(seq 1 60); do
  if sql -e "SELECT 1" >/dev/null 2>&1; then break; fi
  sleep 2
done

echo "Nodes in the cluster:"
sql -e "SELECT node_id, address, is_live FROM crdb_internal.gossip_nodes ORDER BY node_id"

echo "Creating schema...";      sql < db/schema.sql
echo "Loading seed data...";    sql < db/seed.sql
echo "Splitting + scattering ranges..."; sql < db/distribute.sql
echo "Done. Accounts: $(sql --format=csv -e 'SELECT count(*) FROM bank.accounts' | tail -1)"
