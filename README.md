# Distributed Banking Transfer System — CockroachDB v23.1

Distributed Database Systems — Final Project (Fall 2026), Faculty of Computers and Data Sciences, Alexandria University.

A simple bank (customers, accounts, money transfers, double-entry ledger) running on a
**4-node CockroachDB v23.1 cluster behind HAProxy**, with a **REST API** (FastAPI) and a **CLI**.
The app survives node failures, retries serialization conflicts, and makes every write
idempotent so a retried transfer is never applied twice.

```
 clients ──► REST API / CLI ──► psycopg3 pool ──► HAProxy :26257 ──► roach1 ┐
             (retry + idempotency)  (health-checked)   (leastconn,    roach2 │ Raft, 3 replicas
                                                        /health?ready) roach3 │ per range
                                                                       roach4 ┘
```

## Repository layout

| Path | What |
|---|---|
| `docker-compose.yml` | 4 CockroachDB v23.1.28 nodes, one-shot `init`, HAProxy, optional `api` service |
| `haproxy/haproxy.cfg` | TCP load balancer with CockroachDB readiness health checks |
| `db/schema.sql` | Schema (customers, accounts, transfers, ledger_entries) |
| `db/seed.sql` | 1,000 customers with one 10,000.00 EGP account each |
| `db/distribute.sql` | Replication factor 3, pre-splits + scatter so ranges/leases spread over all nodes |
| `app/db.py` | Connection pool + `run_transaction()` with retry/backoff and failover |
| `app/bank.py` | Business logic: idempotent customer/account creation and transfers, audit |
| `app/api.py` | REST API |
| `app/cli.py` | Command-line client |
| `loadtest/loadtest.py` | Load generator, per-node utilisation scraping, node kill/start events |
| `loadtest/concurrency_tests.py` | Simultaneous-insertion / idempotency / overdraft-race tests |
| `loadtest/make_charts.py` | Charts for the report |
| `loadtest/results/` | Raw results of the runs reported in the PDF |
| `scripts/setup_db.sh` | Create schema, seed, distribute |
| `scripts/run_all_tests.sh` | Re-run every test in the report (~12 min) |
| `docs/` | ERD (`erd.dot`, `img/erd.png`), charts, report PDF |

## Quick start

Requirements: Docker (with compose), Python 3.10+.

```bash
docker compose up -d                       # 4 nodes + HAProxy
bash scripts/setup_db.sh                    # schema + seed data + range distribution
pip install -r app/requirements.txt
uvicorn app.api:app --port 8000 --workers 2    # REST API  (or: docker compose --profile api up -d --build)
```

- REST docs (Swagger): http://localhost:8000/docs
- CockroachDB DB Console: http://localhost:8080 (nodes 2–4 on 8081–8083)
- HAProxy stats: http://localhost:8404
- SQL shell: `docker compose exec roach1 ./cockroach sql --insecure -d bank`

## Using it

### REST API

```bash
# create a customer and two accounts
curl -X POST localhost:8000/customers -H 'content-type: application/json' \
     -d '{"full_name":"Mona Ali","email":"mona@example.com"}'
curl -X POST localhost:8000/accounts -H 'content-type: application/json' \
     -d '{"customer_id":"<customer id>","opening_balance":"500.00"}'

# transfer — the CLIENT generates the transfer id (idempotency key)
curl -X POST localhost:8000/transfers -H 'content-type: application/json' \
     -d '{"transfer_id":"3f0c...","from_account_id":"<A>","to_account_id":"<B>","amount":"120.50"}'
# sending exactly the same request again returns the same transfer with "replayed": true
```

| Method | Path | Purpose |
|---|---|---|
| POST | `/customers` | create customer (idempotent on email) |
| POST | `/accounts` | open account (optional client `account_id` makes it idempotent) |
| GET | `/accounts/{id}` | balance |
| GET | `/accounts/{id}/statement` | latest ledger entries |
| POST | `/transfers` | transfer money (`transfer_id` in body or `Idempotency-Key` header is required) |
| GET | `/transfers/{id}` | transfer status |
| GET | `/audit` | bank-wide consistency checks (money conserved, ledger balanced, no negatives) |
| GET | `/cluster` | node liveness + leaseholders per node |
| GET | `/metrics` | transaction/retry counters, pool stats |

HTTP status codes: `400` bad input, `404` unknown account, `409` idempotency key reused with a
different payload, `503` retries exhausted (safe to resend with the same key).

### CLI

```bash
python -m app.cli customer "Mona Ali" mona@example.com
python -m app.cli open <customer_id> --balance 500
python -m app.cli transfer <from> <to> 25.50 --id 11111111-1111-1111-1111-111111111111
python -m app.cli transfer <from> <to> 25.50 --id 11111111-1111-1111-1111-111111111111   # replay: no money moves
python -m app.cli statement <account_id>
python -m app.cli audit
python -m app.cli cluster
python -m app.cli watch <from> <to>        # one transfer every second, prints the serving node
```

## How failed transactions are handled

| Requirement | Implementation |
|---|---|
| **Retry on failed serialization** | `db.run_transaction()` re-runs the whole transaction on SQLSTATE `40001` with exponential backoff + full jitter (max 12 retries). Rows are locked up front with `SELECT … FOR UPDATE`, one row at a time in id order, so conflicting transfers queue instead of aborting, and cannot deadlock. |
| **Idempotent sends** | The client generates the transfer UUID. The transaction claims it with `INSERT … ON CONFLICT (id) DO NOTHING` *before* moving money, in the same transaction. A replay finds the row and returns the stored result (`replayed: true`). Rejections (e.g. insufficient funds) are stored too, so a replay gets the same answer. `UNIQUE (transfer_id, account_id)` on the ledger is a second safety net. Customers are deduplicated by email, accounts by client-chosen id. |
| **Ambiguous commits** | SQLSTATE `40003` (StatementCompletionUnknown) or a connection drop during `COMMIT` are retried — safe only because of the idempotency above. |
| **Connection failover** | HAProxy routes only to nodes whose `/health?ready=1` passes, marks a dead node down in ~4 s and kills its sessions. The psycopg pool pings connections before use, recycles them every 60 s (so a recovered node gets traffic back), and the DSN lists the nodes directly as fallback hosts in case HAProxy itself is down. |

## Tests

```bash
bash scripts/run_all_tests.sh   # needs the cluster + API running; ~12 minutes
```

Or individually:

```bash
python loadtest/concurrency_tests.py                       # simultaneous insertions
python loadtest/loadtest.py --duration 60 --workers 32     # load test, per-node utilisation
python loadtest/loadtest.py --duration 200 --workers 24 \
       --events "40:kill:roach2,150:start:roach2"          # take a node down mid-run
python loadtest/make_charts.py
```

Node IDs are assigned in the order nodes join, so `node 2` is not always `roach2`; check with
`python -m app.cli cluster` before deciding which container to kill.

Manual node-failure demo: run `python -m app.cli watch <A> <B>` in one terminal, then
`docker compose kill roach2` in another, and later `docker compose start roach2`.

## Reset

```bash
docker compose down -v
```
