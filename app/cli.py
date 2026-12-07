"""
Command-line client (talks to the database directly through HAProxy).

  python -m app.cli customer  "Mona Ali" mona@example.com
  python -m app.cli open      <customer_id> --balance 500
  python -m app.cli balance   <account_id>
  python -m app.cli transfer  <from_id> <to_id> 25.50 [--id <uuid>]
  python -m app.cli statement <account_id> --limit 10
  python -m app.cli audit
  python -m app.cli cluster
  python -m app.cli watch <from_id> <to_id>    # 1 transfer/sec forever: kill a node and watch it keep going
"""
import argparse
import json
import sys
import time
import uuid

from . import bank, db


def _print(obj):
    print(json.dumps(obj, indent=2, default=str))


def main(argv=None):
    p = argparse.ArgumentParser(prog="bank")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("customer"); c.add_argument("name"); c.add_argument("email")
    o = sub.add_parser("open"); o.add_argument("customer_id"); o.add_argument("--balance", default="0")
    o.add_argument("--currency", default="EGP"); o.add_argument("--id")
    b = sub.add_parser("balance"); b.add_argument("account_id")
    t = sub.add_parser("transfer"); t.add_argument("src"); t.add_argument("dst"); t.add_argument("amount")
    t.add_argument("--id", help="idempotency key (default: new UUID). Re-run with the same --id to see a replay.")
    s = sub.add_parser("statement"); s.add_argument("account_id"); s.add_argument("--limit", default=20, type=int)
    sub.add_parser("audit"); sub.add_parser("cluster")
    w = sub.add_parser("watch"); w.add_argument("src"); w.add_argument("dst")
    w.add_argument("--amount", default="1.00"); w.add_argument("--interval", default=1.0, type=float)

    a = p.parse_args(argv)
    db.open_pool()
    try:
        if a.cmd == "customer":
            _print(bank.create_customer(a.name, a.email))
        elif a.cmd == "open":
            _print(bank.open_account(a.customer_id, a.currency, a.balance, a.id))
        elif a.cmd == "balance":
            _print(bank.get_account(a.account_id))
        elif a.cmd == "transfer":
            tid = a.id or str(uuid.uuid4())
            _print(bank.transfer(tid, a.src, a.dst, a.amount))
        elif a.cmd == "statement":
            _print(bank.statement(a.account_id, a.limit))
        elif a.cmd == "audit":
            _print(bank.audit())
        elif a.cmd == "cluster":
            _print(bank.cluster_info())
        elif a.cmd == "watch":
            n = 0
            while True:
                n += 1
                t0 = time.time()
                try:
                    r = bank.transfer(uuid.uuid4(), a.src, a.dst, a.amount)
                    print(f"{time.strftime('%H:%M:%S')} #{n} {r['status']:<9} node={r['gateway_node']} "
                          f"attempts={r['attempts']} {1000*(time.time()-t0):.0f}ms")
                except Exception as e:  # keep watching through failures
                    print(f"{time.strftime('%H:%M:%S')} #{n} ERROR {type(e).__name__}: {e}")
                time.sleep(a.interval)
    except (bank.BadRequest, bank.NotFound, bank.IdempotencyConflict) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        pass
    finally:
        db.close_pool()
    return 0


if __name__ == "__main__":
    sys.exit(main())
