"""
"Multiple insertions at the same time" stress tests (through the REST API).

  T1  Idempotency storm   - the SAME transfer id sent 50x concurrently -> applied exactly once
  T2  Overdraft race      - 40 concurrent 10.00 transfers out of an account holding 100.00
                            -> exactly 10 complete, 30 rejected, balance ends at 0, never negative
  T3  Concurrent inserts  - 200 customers + 200 accounts created in parallel (unique ids),
                            plus 30 concurrent creates of ONE account id -> exactly one row
  T4  Hot-spot contention - 48 threads x 25 transfers among only 4 accounts -> serialization
                            conflicts are retried, money is conserved
Finally runs the bank-wide audit.

Usage: python loadtest/concurrency_tests.py [--url http://localhost:8000] [--out file.json]
"""
import argparse
import json
import random
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import requests

URL = "http://localhost:8000"


def post(path, body, tries=10):
    for i in range(tries):
        try:
            r = requests.post(URL + path, json=body, timeout=60)
            if r.status_code < 500:
                return r
        except requests.RequestException:
            pass
        time.sleep(0.05 * 2 ** i * random.random())
    raise RuntimeError(f"POST {path} failed after {tries} tries")


def get(path):
    return requests.get(URL + path, timeout=60).json()


def new_customer(tag):
    return post("/customers", {"full_name": f"Test {tag}",
                               "email": f"{tag}-{uuid.uuid4().hex[:8]}@test.local"}).json()["id"]


def new_account(cust, balance):
    return post("/accounts", {"customer_id": cust, "opening_balance": str(balance)}).json()["id"]


def t1_idempotency_storm(n=50):
    cust = new_customer("t1")
    a, b = new_account(cust, "1000.00"), new_account(cust, "0")
    tid = str(uuid.uuid4())
    body = {"transfer_id": tid, "from_account_id": a, "to_account_id": b, "amount": "75.00"}
    with ThreadPoolExecutor(n) as ex:
        res = list(ex.map(lambda _: post("/transfers", body).json(), range(n)))
    applied = sum(1 for r in res if r.get("replayed") is False)
    replays = sum(1 for r in res if r.get("replayed") is True)
    bal_a, bal_b = Decimal(get(f"/accounts/{a}")["balance"]), Decimal(get(f"/accounts/{b}")["balance"])
    entries = len(get(f"/accounts/{a}/statement")["entries"])
    ok = applied == 1 and replays == n - 1 and bal_a == Decimal("925.00") and bal_b == Decimal("75.00") and entries == 1
    return {"test": "T1 idempotency storm", "requests": n, "applied": applied, "replays": replays,
            "balance_from": str(bal_a), "balance_to": str(bal_b), "ledger_entries_from": entries,
            "expected": "applied=1, replays=49, 925.00 / 75.00, 1 ledger entry", "pass": ok}


def t2_overdraft_race(n=40):
    cust = new_customer("t2")
    a, b = new_account(cust, "100.00"), new_account(cust, "0")

    def send(_):
        return post("/transfers", {"transfer_id": str(uuid.uuid4()), "from_account_id": a,
                                   "to_account_id": b, "amount": "10.00"}).json()
    with ThreadPoolExecutor(n) as ex:
        res = list(ex.map(send, range(n)))
    st = Counter(r["status"] for r in res)
    retries = sum(r.get("attempts", 1) - 1 for r in res)
    bal_a, bal_b = Decimal(get(f"/accounts/{a}")["balance"]), Decimal(get(f"/accounts/{b}")["balance"])
    ok = st["COMPLETED"] == 10 and st["REJECTED"] == n - 10 and bal_a == 0 and bal_b == Decimal("100.00")
    return {"test": "T2 overdraft race", "requests": n, "completed": st["COMPLETED"],
            "rejected_insufficient_funds": st["REJECTED"], "server_retries": retries,
            "balance_from": str(bal_a), "balance_to": str(bal_b),
            "expected": "10 completed, 30 rejected, 0.00 / 100.00", "pass": ok}


def t3_concurrent_inserts(n=200, dup=30):
    t0 = time.time()
    with ThreadPoolExecutor(64) as ex:
        custs = list(ex.map(lambda i: new_customer(f"t3-{i}"), range(n)))
        accts = list(ex.map(lambda c: new_account(c, "50.00"), custs))
    took = time.time() - t0
    owner = custs[0]
    acc_id = str(uuid.uuid4())
    body = {"customer_id": owner, "opening_balance": "5.00", "account_id": acc_id}
    with ThreadPoolExecutor(dup) as ex:
        res = list(ex.map(lambda _: post("/accounts", body).json(), range(dup)))
    created = sum(1 for r in res if r.get("created") is True)
    ok = len(set(custs)) == n and len(set(accts)) == n and created == 1
    return {"test": "T3 concurrent inserts", "customers_created": len(set(custs)),
            "accounts_created": len(set(accts)), "seconds": round(took, 2),
            "same_account_id_requests": dup, "same_account_id_rows_created": created,
            "expected": f"{n} distinct customers and accounts; duplicate-id create -> 1 row", "pass": ok}


def t4_hotspot(threads=48, per_thread=25, n_accounts=4):
    cust = new_customer("t4")
    accts = [new_account(cust, "100000.00") for _ in range(n_accounts)]

    def run(_):
        out = []
        for _ in range(per_thread):
            a, b = random.sample(accts, 2)
            out.append(post("/transfers", {"transfer_id": str(uuid.uuid4()), "from_account_id": a,
                                           "to_account_id": b, "amount": "1.00"}).json())
        return out
    t0 = time.time()
    with ThreadPoolExecutor(threads) as ex:
        res = [r for batch in ex.map(run, range(threads)) for r in batch]
    took = time.time() - t0
    total = sum(Decimal(get(f"/accounts/{a}")["balance"]) for a in accts)
    retries = sum(r.get("attempts", 1) - 1 for r in res)
    completed = sum(1 for r in res if r.get("status") == "COMPLETED")
    ok = completed == threads * per_thread and total == Decimal("100000.00") * n_accounts
    return {"test": "T4 hot-spot contention", "transfers": threads * per_thread, "completed": completed,
            "server_retries": retries, "max_attempts": max(r.get("attempts", 1) for r in res),
            "seconds": round(took, 1), "tps": round(len(res) / took, 1),
            "sum_of_balances": str(total), "expected_sum": str(Decimal("100000.00") * n_accounts),
            "pass": ok}


def main():
    global URL
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=URL)
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    URL = a.url
    results = []
    for t in (t1_idempotency_storm, t2_overdraft_race, t3_concurrent_inserts, t4_hotspot):
        r = t()
        print(json.dumps(r, indent=2))
        results.append(r)
    time.sleep(1.5)   # audit reads a snapshot 1s in the past
    audit = get("/audit")
    print("AUDIT", json.dumps(audit, indent=2))
    results.append({"test": "Bank-wide audit", **audit, "pass": audit["consistent"]})
    print("\nALL PASS" if all(r["pass"] for r in results) else "\nSOME TESTS FAILED")
    if a.out:
        with open(a.out, "w") as f:
            json.dump(results, f, indent=2)


if __name__ == "__main__":
    main()
