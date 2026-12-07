"""
Database access layer: connection pool + retrying transaction runner.

Failure handling implemented here
---------------------------------
1. Retry on failed serialization: SQLSTATE 40001 (SerializationFailure) is
   CockroachDB asking the client to retry. We retry the WHOLE transaction
   with exponential backoff + full jitter.
2. Connection failover: the pool connects through HAProxy, which only
   routes to nodes passing /health?ready=1. If a node dies mid-transaction
   the connection breaks (OperationalError / InterfaceError); the broken
   connection is thrown away by the pool and the retry gets a new connection
   to a healthy node. The DSN also lists the nodes directly as fallback
   hosts, so the app survives even if HAProxy itself is unreachable.
3. Ambiguous commits: if the connection dies during COMMIT we cannot know if
   it committed (SQLSTATE 40003 StatementCompletionUnknown, or a plain
   connection error). Retrying is only safe because every write in bank.py
   is idempotent (client-generated keys + ON CONFLICT DO NOTHING).
"""
import os
import random
import threading
import time
import weakref
from collections import Counter

import psycopg
from psycopg import errors
from psycopg_pool import ConnectionPool

# HAProxy first; the direct node ports are fallbacks (libpq tries hosts in order).
DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://root@localhost:26257,localhost:26258,localhost:26259,"
    "localhost:26260,localhost:26261/bank"
    "?sslmode=disable&connect_timeout=3&application_name=bank-app",
)

# --- metrics (shared by API /metrics, CLI and load tests) -------------------
_metrics_lock = threading.Lock()
metrics = Counter()            # txn_ok, txn_failed, retries, retry:<ErrorName>
_node_of_conn = weakref.WeakKeyDictionary()   # connection -> CockroachDB node id


def _bump(key, n=1):
    with _metrics_lock:
        metrics[key] += n


def _configure(conn):
    """Runs once per new physical connection."""
    conn.autocommit = True     # we open transactions explicitly with conn.transaction()
    try:
        _node_of_conn[conn] = conn.execute("SELECT crdb_internal.node_id()").fetchone()[0]
    except psycopg.Error:
        _node_of_conn[conn] = None


def node_of(conn):
    """CockroachDB node id this connection is attached to (the 'gateway')."""
    return _node_of_conn.get(conn)


pool = ConnectionPool(
    DSN,
    min_size=int(os.getenv("POOL_MIN", "4")),
    max_size=int(os.getenv("POOL_MAX", "32")),
    # Recycle connections every minute so that when a failed node comes back
    # the pool spreads onto it again (otherwise connections stick to survivors).
    max_lifetime=60,
    max_idle=30,
    reconnect_timeout=60,
    timeout=30,
    configure=_configure,
    # Ping a connection before handing it out: dead connections are discarded.
    check=ConnectionPool.check_connection,
    open=False,
)


def open_pool():
    pool.open(wait=True, timeout=60)


def close_pool():
    pool.close()


# Errors after which re-running the whole transaction is the right thing.
RETRYABLE = (
    errors.SerializationFailure,         # 40001  restart transaction
    errors.StatementCompletionUnknown,   # 40003  ambiguous result (node died during commit)
    psycopg.OperationalError,            # connection refused/reset, admin shutdown (57P01) ...
    psycopg.InterfaceError,              # connection already closed
)


class TransactionRetryExhausted(Exception):
    pass


_local = threading.local()


def last_attempts():
    """Attempts used by the most recent run_transaction() on this thread."""
    return getattr(_local, "attempts", 0)


def last_node():
    return getattr(_local, "node", None)


def run_transaction(fn, max_retries=12, base_delay=0.02, max_delay=2.0):
    """
    Run fn(conn) inside a transaction, retrying on retryable errors.

    fn MUST be idempotent: on an ambiguous failure the previous attempt may
    actually have committed. Every attempt gets a fresh transaction (and,
    after a connection error, a fresh connection).
    """
    attempt = 0
    while True:
        attempt += 1
        _local.attempts = attempt
        try:
            with pool.connection() as conn:
                _local.node = node_of(conn)
                with conn.transaction():
                    result = fn(conn)
            _bump("txn_ok")
            return result
        except RETRYABLE as e:
            name = type(e).__name__
            _bump("retries")
            _bump(f"retry:{name}")
            if attempt > max_retries:
                _bump("txn_failed")
                raise TransactionRetryExhausted(f"gave up after {attempt} attempts: {name}: {e}") from e
            delay = min(max_delay, base_delay * (2 ** attempt))
            time.sleep(random.uniform(0, delay))
        except Exception:
            # Constraint violations, bad input, bugs: not retryable.
            _bump("txn_failed")
            raise


if __name__ == "__main__":
    open_pool()
    print(run_transaction(lambda c: c.execute("SELECT version()").fetchone()))
    print("served by node", last_node())
    close_pool()
