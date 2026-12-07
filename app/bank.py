"""
Business logic of the banking transfer system.

Every write is idempotent so that db.run_transaction() can safely retry it,
even after an ambiguous failure where the first attempt actually committed:

* customers  -> deduplicated by the UNIQUE email
* accounts   -> client may pass its own account id (ON CONFLICT (id) DO NOTHING)
* transfers  -> the CLIENT generates the transfer id (the idempotency key).
                The transfer row is claimed with INSERT ... ON CONFLICT DO
                NOTHING *before* any money moves, in the same transaction as
                the balance updates. A replay finds the row and returns the
                stored outcome instead of moving money again.
"""
import uuid
from decimal import Decimal, InvalidOperation

from . import db


class NotFound(Exception):
    pass


class BadRequest(Exception):
    pass


class IdempotencyConflict(Exception):
    """Same idempotency key re-used with a different payload."""


TWO_PLACES = Decimal("0.01")


def _money(value) -> Decimal:
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise BadRequest(f"invalid amount: {value!r}")
    if d != d.quantize(TWO_PLACES):
        raise BadRequest("amount must have at most 2 decimal places")
    return d.quantize(TWO_PLACES)


def _uuid(value, name="id") -> uuid.UUID:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except ValueError:
        raise BadRequest(f"{name} must be a UUID, got {value!r}")


def _meta(result: dict) -> dict:
    result["attempts"] = db.last_attempts()
    result["gateway_node"] = db.last_node()
    return result


# --------------------------------------------------------------------------
# Customers & accounts
# --------------------------------------------------------------------------
def create_customer(full_name: str, email: str) -> dict:
    if not full_name or not email or "@" not in email:
        raise BadRequest("full_name and a valid email are required")
    email = email.strip().lower()

    def txn(conn):
        row = conn.execute(
            """INSERT INTO customers (full_name, email) VALUES (%s, %s)
               ON CONFLICT (email) DO NOTHING
               RETURNING id, full_name, email, created_at""",
            (full_name, email),
        ).fetchone()
        created = row is not None
        if not created:  # replay / already exists
            row = conn.execute(
                "SELECT id, full_name, email, created_at FROM customers WHERE email = %s",
                (email,),
            ).fetchone()
        return {"id": str(row[0]), "full_name": row[1], "email": row[2],
                "created_at": row[3].isoformat(), "created": created}

    return _meta(db.run_transaction(txn))


def open_account(customer_id, currency="EGP", opening_balance="0", account_id=None) -> dict:
    customer_id = _uuid(customer_id, "customer_id")
    account_id = _uuid(account_id, "account_id") if account_id else uuid.uuid4()
    currency = (currency or "EGP").upper()
    opening = _money(opening_balance)
    if opening < 0:
        raise BadRequest("opening_balance must be >= 0")

    def txn(conn):
        if conn.execute("SELECT 1 FROM customers WHERE id = %s", (customer_id,)).fetchone() is None:
            raise NotFound(f"customer {customer_id} not found")
        row = conn.execute(
            """INSERT INTO accounts (id, customer_id, currency, opening_balance, balance)
               VALUES (%s, %s, %s, %s, %s)
               ON CONFLICT (id) DO NOTHING
               RETURNING id""",
            (account_id, customer_id, currency, opening, opening),
        ).fetchone()
        acct = _get_account(conn, account_id)
        if row is None and acct["customer_id"] != str(customer_id):
            raise IdempotencyConflict(f"account id {account_id} already belongs to another customer")
        acct["created"] = row is not None
        return acct

    return _meta(db.run_transaction(txn))


def _get_account(conn, account_id) -> dict:
    row = conn.execute(
        """SELECT id, customer_id, currency, opening_balance, balance, status, created_at, updated_at
           FROM accounts WHERE id = %s""",
        (account_id,),
    ).fetchone()
    if row is None:
        raise NotFound(f"account {account_id} not found")
    return {"id": str(row[0]), "customer_id": str(row[1]), "currency": row[2],
            "opening_balance": str(row[3]), "balance": str(row[4]), "status": row[5],
            "created_at": row[6].isoformat(), "updated_at": row[7].isoformat()}


def get_account(account_id) -> dict:
    account_id = _uuid(account_id, "account_id")
    return _meta(db.run_transaction(lambda conn: _get_account(conn, account_id)))


def statement(account_id, limit=20) -> dict:
    account_id = _uuid(account_id, "account_id")
    limit = max(1, min(int(limit), 500))

    def txn(conn):
        acct = _get_account(conn, account_id)
        rows = conn.execute(
            """SELECT created_at, transfer_id, direction, amount, balance_after
               FROM ledger_entries WHERE account_id = %s
               ORDER BY created_at DESC LIMIT %s""",
            (account_id, limit),
        ).fetchall()
        acct["entries"] = [
            {"at": r[0].isoformat(), "transfer_id": str(r[1]), "direction": r[2],
             "amount": str(r[3]), "balance_after": str(r[4])} for r in rows]
        return acct

    return _meta(db.run_transaction(txn))


# --------------------------------------------------------------------------
# Transfers
# --------------------------------------------------------------------------
def _transfer_row_to_dict(row) -> dict:
    return {"transfer_id": str(row[0]), "from_account_id": str(row[1]),
            "to_account_id": str(row[2]), "amount": str(row[3]), "currency": row[4],
            "status": row[5], "failure_reason": row[6], "created_at": row[7].isoformat()}


_TRANSFER_COLS = ("id, from_account_id, to_account_id, amount, currency, "
                  "status, failure_reason, created_at")


def transfer(transfer_id, from_account_id, to_account_id, amount) -> dict:
    """
    Move `amount` from one account to another, exactly once per transfer_id.

    Returns the transfer (status COMPLETED or REJECTED). Calling it again with
    the same transfer_id and payload returns the same outcome with
    replayed=True and moves no money.
    """
    tid = _uuid(transfer_id, "transfer_id")
    src = _uuid(from_account_id, "from_account_id")
    dst = _uuid(to_account_id, "to_account_id")
    amt = _money(amount)
    if amt <= 0:
        raise BadRequest("amount must be > 0")
    if src == dst:
        raise BadRequest("from and to accounts must differ")

    def txn(conn):
        # 1) Lock both accounts up front, ONE AT A TIME in id order. Taking
        #    the write locks early makes concurrent transfers on the same
        #    account queue up instead of failing late with serialization
        #    errors; a fixed lock order means two transfers A->B and B->A can
        #    never deadlock. (A single "WHERE id IN (a,b) FOR UPDATE" locks
        #    both rows in parallel with no guaranteed order — under heavy
        #    contention that caused deadlocks and multi-second tail latency,
        #    see the report.)
        accts = {}
        for acc_id in sorted((src, dst)):
            r = conn.execute(
                "SELECT balance, currency, status FROM accounts WHERE id = %s FOR UPDATE",
                (acc_id,)).fetchone()
            if r is None:
                raise NotFound(f"account {acc_id} not found")
            accts[acc_id] = {"balance": r[0], "currency": r[1], "status": r[2]}

        # 2) Claim the idempotency key. If it already exists this is a replay
        #    (client retry, or our own retry after an ambiguous commit).
        currency = accts[src]["currency"]
        claimed = conn.execute(
            """INSERT INTO transfers (id, from_account_id, to_account_id, amount, currency, status)
               VALUES (%s, %s, %s, %s, %s, 'COMPLETED')
               ON CONFLICT (id) DO NOTHING RETURNING id""",
            (tid, src, dst, amt, currency),
        ).fetchone()
        if claimed is None:
            existing = conn.execute(
                f"SELECT {_TRANSFER_COLS} FROM transfers WHERE id = %s", (tid,)).fetchone()
            if (existing[1], existing[2], existing[3]) != (src, dst, amt):
                raise IdempotencyConflict(
                    f"transfer id {tid} was already used for a different transfer")
            out = _transfer_row_to_dict(existing)
            out["replayed"] = True
            return out

        # 3) Business rules. A rejection is recorded too, so a replay of the
        #    same request returns the same rejection.
        reason = None
        if accts[src]["status"] != "ACTIVE" or accts[dst]["status"] != "ACTIVE":
            reason = "ACCOUNT_NOT_ACTIVE"
        elif accts[dst]["currency"] != currency:
            reason = "CURRENCY_MISMATCH"
        elif accts[src]["balance"] < amt:
            reason = "INSUFFICIENT_FUNDS"
        if reason:
            conn.execute(
                "UPDATE transfers SET status = 'REJECTED', failure_reason = %s WHERE id = %s",
                (reason, tid))
        else:
            # 4) Move the money + double-entry ledger, all in this one txn.
            src_after = conn.execute(
                """UPDATE accounts SET balance = balance - %s, updated_at = now()
                   WHERE id = %s RETURNING balance""", (amt, src)).fetchone()[0]
            dst_after = conn.execute(
                """UPDATE accounts SET balance = balance + %s, updated_at = now()
                   WHERE id = %s RETURNING balance""", (amt, dst)).fetchone()[0]
            conn.execute(
                """INSERT INTO ledger_entries (account_id, transfer_id, direction, amount, balance_after)
                   VALUES (%s, %s, 'DEBIT', %s, %s), (%s, %s, 'CREDIT', %s, %s)""",
                (src, tid, -amt, src_after, dst, tid, amt, dst_after))

        row = conn.execute(
            f"SELECT {_TRANSFER_COLS} FROM transfers WHERE id = %s", (tid,)).fetchone()
        out = _transfer_row_to_dict(row)
        out["replayed"] = False
        return out

    return _meta(db.run_transaction(txn))


def get_transfer(transfer_id) -> dict:
    tid = _uuid(transfer_id, "transfer_id")

    def txn(conn):
        row = conn.execute(f"SELECT {_TRANSFER_COLS} FROM transfers WHERE id = %s", (tid,)).fetchone()
        if row is None:
            raise NotFound(f"transfer {tid} not found")
        return _transfer_row_to_dict(row)

    return _meta(db.run_transaction(txn))


# --------------------------------------------------------------------------
# Audit & cluster info
# --------------------------------------------------------------------------
def audit() -> dict:
    """
    Consistency checks over the whole bank. Uses AS OF SYSTEM TIME so the
    big read runs on a consistent snapshot 1s in the past and never blocks
    or aborts the live transfer traffic.
    """
    def txn(conn):
        conn.execute("SET TRANSACTION AS OF SYSTEM TIME '-1s'")
        total_balance, total_opening, n_accounts, negative = conn.execute(
            """SELECT coalesce(sum(balance), 0), coalesce(sum(opening_balance), 0), count(*),
                      count(*) FILTER (WHERE balance < 0) FROM accounts""").fetchone()
        ledger_sum, ledger_rows = conn.execute(
            "SELECT coalesce(sum(amount), 0), count(*) FROM ledger_entries").fetchone()
        by_status = dict(conn.execute(
            "SELECT status, count(*) FROM transfers GROUP BY status").fetchall())
        mismatched = conn.execute(
            """SELECT count(*) FROM accounts a
               LEFT JOIN (SELECT account_id, sum(amount) s FROM ledger_entries GROUP BY account_id) l
                 ON l.account_id = a.id
               WHERE a.balance <> a.opening_balance + coalesce(l.s, 0)""").fetchone()[0]
        bad_legs = conn.execute(
            """SELECT count(*) FROM (
                 SELECT t.id FROM transfers t LEFT JOIN ledger_entries l ON l.transfer_id = t.id
                 WHERE t.status = 'COMPLETED' GROUP BY t.id HAVING count(l.id) <> 2) x""").fetchone()[0]
        ok = (total_balance == total_opening and ledger_sum == 0 and negative == 0
              and mismatched == 0 and bad_legs == 0
              and ledger_rows == 2 * by_status.get("COMPLETED", 0))
        return {"consistent": ok, "accounts": n_accounts,
                "total_balance": str(total_balance), "total_opening_balance": str(total_opening),
                "ledger_sum": str(ledger_sum), "ledger_rows": ledger_rows,
                "transfers": by_status, "negative_balances": negative,
                "accounts_not_matching_ledger": mismatched,
                "completed_transfers_without_2_legs": bad_legs}

    return _meta(db.run_transaction(txn))


def cluster_info() -> dict:
    def txn(conn):
        nodes = conn.execute(
            """SELECT node_id, address, is_live FROM crdb_internal.gossip_nodes ORDER BY node_id"""
        ).fetchall()
        leases = conn.execute(
            """SELECT lease_holder, count(*) FROM [SHOW RANGES FROM DATABASE bank WITH DETAILS]
               GROUP BY lease_holder ORDER BY lease_holder""").fetchall()
        return {"nodes": [{"node_id": n[0], "address": n[1], "is_live": n[2]} for n in nodes],
                "bank_leaseholders_per_node": {str(k): v for k, v in leases}}

    return _meta(db.run_transaction(txn))
