"""
Load test for the banking API.

Many worker threads send random transfers between seeded accounts as fast as
they can. Each request carries a client-generated transfer id; if the request
fails (connection error / 5xx) the client RESENDS THE SAME ID, so a request
that actually succeeded is never applied twice (idempotent sends).

Every second it records throughput, latency and errors; every 2 seconds it
scrapes every CockroachDB node's /_status/vars to see how much SQL (gateway)
and KV (leaseholder) work each node is doing.

Optional --events lets you kill/start nodes during the run, e.g.
  --events "30:kill:roach2,120:start:roach2"

Usage:
  python loadtest/loadtest.py --duration 60 --workers 32 --out loadtest/results/baseline
"""
import argparse
import csv
import json
import os
import random
import statistics
import subprocess
import threading
import time
import uuid
from collections import defaultdict
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
NODES = {1: "http://localhost:8080", 2: "http://localhost:8081",
         3: "http://localhost:8082", 4: "http://localhost:8083"}
NODE_METRICS = ("sql_query_count", "sql_txn_commit_count", "exec_success",
                "ranges_underreplicated", "replicas_leaseholders")


def load_account_ids(limit):
    """Pick accounts from the DB (through HAProxy) to transfer between."""
    import psycopg
    dsn = os.getenv("DATABASE_URL", "postgresql://root@localhost:26257/bank?sslmode=disable")
    with psycopg.connect(dsn) as c:
        rows = c.execute("SELECT id FROM accounts WHERE status='ACTIVE' ORDER BY random() LIMIT %s",
                         (limit,)).fetchall()
    return [str(r[0]) for r in rows]


def scrape_node(node_url):
    try:
        txt = requests.get(node_url + "/_status/vars", timeout=1.5).text
    except requests.RequestException:
        return None
    out = defaultdict(float)
    for line in txt.splitlines():
        if line.startswith("#"):
            continue
        name = line.split("{", 1)[0].split(" ", 1)[0]
        if name in NODE_METRICS:
            try:
                out[name] += float(line.rsplit(" ", 1)[1])
            except ValueError:
                pass
    return dict(out)


class Stats:
    def __init__(self):
        self.lock = threading.Lock()
        self.per_sec = defaultdict(lambda: defaultdict(float))   # sec -> counters
        self.lat = defaultdict(list)                               # sec -> latencies (ms)
        self.all_lat = []
        self.totals = defaultdict(int)
        self.by_node = defaultdict(int)

    def add(self, sec, **kw):
        with self.lock:
            for k, v in kw.items():
                self.per_sec[sec][k] += v
                self.totals[k] += v

    def latency(self, sec, ms):
        with self.lock:
            self.lat[sec].append(ms)
            self.all_lat.append(ms)


def worker(base, accounts, stats, t0, stop, max_resends):
    s = requests.Session()
    while not stop.is_set():
        src, dst = random.sample(accounts, 2)
        amount = f"{random.randint(1, 5000) / 100:.2f}"
        tid = str(uuid.uuid4())
        start = time.time()
        resends = 0
        while True:
            try:
                r = s.post(f"{base}/transfers", json={"transfer_id": tid, "from_account_id": src,
                                                      "to_account_id": dst, "amount": amount},
                           timeout=30)
                if r.status_code == 200:
                    body = r.json()
                    sec = int(time.time() - t0)
                    stats.add(sec, ok=1, completed=body["status"] == "COMPLETED",
                              rejected=body["status"] == "REJECTED",
                              replayed=bool(body.get("replayed")),
                              server_retries=body.get("attempts", 1) - 1, client_resends=resends)
                    stats.latency(sec, (time.time() - start) * 1000)
                    with stats.lock:
                        stats.by_node[body.get("gateway_node")] += 1
                    break
                if r.status_code < 500:          # 4xx = our bug, not retryable
                    stats.add(int(time.time() - t0), client_error=1)
                    break
                raise requests.ConnectionError(f"HTTP {r.status_code}")
            except requests.RequestException:
                if stop.is_set():   # test is over: not a failure, just unfinished
                    stats.add(int(time.time() - t0), unfinished_at_stop=1)
                    break
                resends += 1
                if resends > max_resends:
                    stats.add(int(time.time() - t0), failed=1, client_resends=resends)
                    break
                time.sleep(min(2.0, 0.05 * 2 ** resends) * random.random())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--workers", type=int, default=32)
    ap.add_argument("--duration", type=int, default=60)
    ap.add_argument("--accounts", type=int, default=1000, help="how many accounts to use (fewer = more contention)")
    ap.add_argument("--events", default="", help='e.g. "30:kill:roach2,120:start:roach2"')
    ap.add_argument("--max-resends", type=int, default=20)
    ap.add_argument("--out", default=str(ROOT / "loadtest/results/run"))
    a = ap.parse_args()

    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    accounts = load_account_ids(a.accounts)
    print(f"{len(accounts)} accounts, {a.workers} workers, {a.duration}s")

    events = []
    for e in filter(None, a.events.split(",")):
        t, action, svc = e.split(":")
        events.append((int(t), action, svc))

    stats, stop = Stats(), threading.Event()
    node_rows, event_log = [], []
    t0 = time.time()
    before = {n: scrape_node(u) for n, u in NODES.items()}

    def node_poller():
        while not stop.is_set():
            ts = round(time.time() - t0, 1)
            for n, u in NODES.items():
                m = scrape_node(u)
                node_rows.append({"t": ts, "node": n, "up": m is not None, **(m or {})})
            stop.wait(2)

    def event_runner():
        for t, action, svc in sorted(events):
            if stop.wait(max(0, t - (time.time() - t0))):
                return
            cmd = ["docker", "compose", action, svc]
            subprocess.run(cmd, cwd=ROOT, capture_output=True)
            event_log.append({"t": round(time.time() - t0, 1), "action": action, "service": svc})
            print(f"[t={time.time()-t0:5.1f}s] docker compose {action} {svc}")

    threads = [threading.Thread(target=worker, args=(a.url, accounts, stats, t0, stop, a.max_resends), daemon=True)
               for _ in range(a.workers)]
    threads += [threading.Thread(target=node_poller, daemon=True), threading.Thread(target=event_runner, daemon=True)]
    for th in threads:
        th.start()
    try:
        last = 0
        while time.time() - t0 < a.duration:
            time.sleep(1)
            sec = int(time.time() - t0) - 1
            if sec >= 0 and sec != last:
                last = sec
                c = stats.per_sec[sec]
                print(f"t={sec:4d}s  ok/s={c['ok']:5.0f}  failed={c['failed']:.0f}  "
                      f"resends={c['client_resends']:.0f}  srv_retries={c['server_retries']:.0f}")
    finally:
        stop.set()
        for th in threads[:a.workers]:
            th.join(timeout=35)
    elapsed = time.time() - t0
    after = {n: scrape_node(u) for n, u in NODES.items()}

    # ---- write results ----
    secs = sorted(stats.per_sec)
    with open(out / "timeline.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["second", "ok", "completed", "rejected", "failed", "client_resends",
                    "server_retries", "replayed", "p50_ms", "p95_ms", "p99_ms", "max_ms"])
        for s_ in secs:
            c, L = stats.per_sec[s_], sorted(stats.lat.get(s_, []))
            q = (lambda p: L[min(len(L) - 1, int(p * len(L)))] if L else "")
            w.writerow([s_, int(c["ok"]), int(c["completed"]), int(c["rejected"]), int(c["failed"]),
                        int(c["client_resends"]), int(c["server_retries"]), int(c["replayed"]),
                        q(.5) and round(q(.5), 1), q(.95) and round(q(.95), 1),
                        q(.99) and round(q(.99), 1), L and round(L[-1], 1)])
    keys = ["t", "node", "up"] + list(NODE_METRICS)
    with open(out / "nodes.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys, extrasaction="ignore")
        w.writeheader(); w.writerows(node_rows)

    L = sorted(stats.all_lat)
    per_node_delta = {}
    for n in NODES:
        b, e = before.get(n), after.get(n)
        if b and e:
            per_node_delta[n] = {k: e.get(k, 0) - b.get(k, 0) for k in ("sql_query_count", "sql_txn_commit_count", "exec_success")}
        else:
            per_node_delta[n] = None
    audit = requests.get(f"{a.url}/audit", timeout=30).json()
    summary = {
        "duration_s": round(elapsed, 1), "workers": a.workers, "accounts": len(accounts),
        "requests_ok": stats.totals["ok"], "completed": stats.totals["completed"],
        "rejected": stats.totals["rejected"], "failed_after_resends": stats.totals["failed"],
        "unfinished_at_stop": stats.totals["unfinished_at_stop"],
        "client_errors_4xx": stats.totals["client_error"],
        "client_resends": stats.totals["client_resends"], "server_txn_retries": stats.totals["server_retries"],
        "idempotent_replays": stats.totals["replayed"],
        "throughput_tps": round(stats.totals["ok"] / elapsed, 1),
        "latency_ms": {"p50": round(L[len(L) // 2], 1), "p95": round(L[int(.95 * len(L))], 1),
                       "p99": round(L[int(.99 * len(L))], 1), "max": round(L[-1], 1)} if L else {},
        "requests_by_gateway_node": {str(k): v for k, v in sorted(stats.by_node.items(), key=lambda x: str(x[0]))},
        "node_metric_deltas": per_node_delta, "events": event_log, "audit_after": audit,
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps({k: summary[k] for k in ("throughput_tps", "requests_ok", "failed_after_resends",
                                               "client_resends", "server_txn_retries", "latency_ms",
                                               "requests_by_gateway_node")}, indent=2))
    print("audit consistent:", audit.get("consistent"))


if __name__ == "__main__":
    main()
