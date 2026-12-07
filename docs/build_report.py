"""Builds docs/Report.pdf from the test results (HTML -> PDF with headless Chrome).

Usage: python docs/build_report.py
"""
import html
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
R = ROOT / "loadtest/results"
IMG = ROOT / "docs/img"

TEAM = [("محمد عباس حنفي", "23012022"), ("فارس وليد حسين بلبع", "22010187"),
        ("خطاب محمد عبدالرحيم", "22010088"), ("عبدالرحمن محمد فريد", "22011962")]
REPO_URL = "https://github.com/&lt;your-team&gt;/dist-db-bank"   # <- replace before submitting


def j(p):
    return json.loads((R / p).read_text())


base, fail, cont, before = j("baseline/summary.json"), j("failover/summary.json"), \
    j("contention/summary.json"), j("contention_before_fix/summary.json")
conc = j("concurrency_tests.json")
scal = {w: j(f"scaling/w{w}/summary.json") for w in (1, 4, 8, 16, 32, 64)}
t1, t2, t3, t4, aud = conc

nd = base["node_metric_deltas"]
gw_tot = sum(nd[str(n)]["sql_txn_commit_count"] for n in range(1, 5))
kv_tot = sum(nd[str(n)]["exec_success"] for n in range(1, 5))
schema_sql = html.escape((ROOT / "db/schema.sql").read_text())
retry_code = html.escape("""def run_transaction(fn, max_retries=12, base_delay=0.02, max_delay=2.0):
    attempt = 0
    while True:
        attempt += 1
        try:
            with pool.connection() as conn:          # pinged first; dead conns dropped
                with conn.transaction():             # BEGIN ... COMMIT
                    result = fn(conn)
            return result
        except RETRYABLE as e:   # 40001, 40003, OperationalError, InterfaceError
            if attempt > max_retries:
                raise TransactionRetryExhausted(...) from e
            delay = min(max_delay, base_delay * 2 ** attempt)
            time.sleep(random.uniform(0, delay))     # exponential backoff, full jitter
        # any other error (bad input, constraint violation) is raised immediately""")
transfer_code = html.escape("""def txn(conn):
    # 1. lock both accounts, one at a time in id order (no deadlocks)
    for acc_id in sorted((src, dst)):
        SELECT balance, currency, status FROM accounts WHERE id = %s FOR UPDATE
    # 2. claim the idempotency key BEFORE any money moves
    INSERT INTO transfers (id, from_account_id, to_account_id, amount, currency, status)
         VALUES (%s, %s, %s, %s, %s, 'COMPLETED')
    ON CONFLICT (id) DO NOTHING RETURNING id
    if nothing returned:                       # replay of a request already applied
        compare stored payload -> same: return stored result (replayed=True)
                               -> different: 409 IdempotencyConflict
    # 3. business rules; a rejection is stored so replays get the same answer
    if insufficient funds / inactive / currency mismatch:
        UPDATE transfers SET status='REJECTED', failure_reason=... ; return
    # 4. move the money + double-entry ledger (same transaction)
    UPDATE accounts SET balance = balance - amt WHERE id = src RETURNING balance
    UPDATE accounts SET balance = balance + amt WHERE id = dst RETURNING balance
    INSERT INTO ledger_entries ... ('DEBIT', -amt), ('CREDIT', +amt)""")
cli_excerpt = html.escape("\n".join(
    l.rstrip() for l in (R / "failover_cli_watch.log").read_text().splitlines()[49:58]))


def pct(v, tot):
    return f"{100 * v / tot:.0f}%"


def ms(v):
    return f"{v:,.0f}"


team_rows = "".join(f'<tr><td class="ar">{n}</td><td>{i}</td></tr>' for n, i in TEAM)
node_rows = "".join(
    f"<tr><td>roach{n}</td><td>{nd[str(n)]['sql_txn_commit_count']:,.0f}</td>"
    f"<td>{pct(nd[str(n)]['sql_txn_commit_count'], gw_tot)}</td>"
    f"<td>{nd[str(n)]['exec_success']:,.0f}</td><td>{pct(nd[str(n)]['exec_success'], kv_tot)}</td>"
    f"<td>{lh}</td><td>{rp}</td></tr>"
    for n, lh, rp in ((1, 3, 16), (2, 7, 18), (3, 7, 19), (4, 8, 22)))
scal_rows = "".join(
    f"<tr><td>{w}</td><td>{s['throughput_tps']}</td><td>{ms(s['latency_ms']['p50'])}</td>"
    f"<td>{ms(s['latency_ms']['p95'])}</td><td>{s['server_txn_retries']}</td><td>{s['failed_after_resends']}</td></tr>"
    for w, s in scal.items())

HTML = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Distributed Banking System — Report</title>
<style>
@page {{ size: A4; margin: 18mm 17mm 18mm 17mm; }}
body {{ font-family: 'DejaVu Sans', sans-serif; font-size: 10.5pt; line-height: 1.45; color: #191919; }}
h1 {{ font-size: 17pt; margin: 0 0 6pt; color: #1757ac; border-bottom: 2px solid #257de0; padding-bottom: 4pt; }}
h2 {{ page-break-after: avoid; font-size: 13pt; margin: 16pt 0 5pt; color: #1757ac; }}
h3 {{ page-break-after: avoid; font-size: 11pt; margin: 11pt 0 4pt; }}
p {{ margin: 0 0 6pt; text-align: justify; }}
ul, ol {{ margin: 0 0 6pt 0; padding-left: 18pt; }} li {{ margin-bottom: 2pt; }}
table {{ border-collapse: collapse; width: 100%; margin: 4pt 0 9pt; font-size: 9.5pt; page-break-inside: avoid; }}
th {{ background: #257de0; color: white; text-align: left; padding: 4pt 6pt; font-weight: bold; }}
td {{ border-bottom: 1px solid #ddd; padding: 3.5pt 6pt; vertical-align: top; }}
tr:nth-child(even) td {{ background: #f6f9fd; }}
code {{ font-family: 'DejaVu Sans Mono', monospace; font-size: 9pt; background: #f1f1f1; padding: 0 2pt; }}
pre {{ font-family: 'DejaVu Sans Mono', monospace; font-size: 7.8pt; background: #f6f6f6; border-left: 3px solid #257de0;
       padding: 6pt 8pt; white-space: pre-wrap; line-height: 1.35; page-break-inside: avoid; margin: 4pt 0 9pt; }}
pre.long {{ page-break-inside: auto; }}
figure {{ margin: 6pt 0 10pt; text-align: center; page-break-inside: avoid; }}
figure img {{ max-width: 100%; }}
figcaption {{ font-size: 9pt; color: #555; margin-top: 3pt; }}
.pass {{ color: #006c10; font-weight: bold; }}
.box {{ background: #eef5fd; border: 1px solid #b6d5f8; padding: 6pt 9pt; margin: 6pt 0 9pt; page-break-inside: avoid; }}
.pb {{ page-break-before: always; }}
.cover {{ text-align: center; padding-top: 50pt; page-break-after: always; }}
.cover h1 {{ border: none; font-size: 24pt; margin-bottom: 4pt; }}
.cover .sub {{ font-size: 13pt; color: #555; margin-bottom: 30pt; }}
.cover table {{ width: 70%; margin: 0 auto 26pt; font-size: 11pt; }}
.cover td {{ padding: 6pt 10pt; }}
.ar {{ direction: rtl; text-align: right; font-size: 12pt; }}
.meta {{ font-size: 11pt; line-height: 1.9; }}
.todo {{ background: #fff2b3; padding: 0 3pt; }}
.toc li {{ margin: 0; }}
</style></head><body>

<div class="cover">
  <div style="font-size:11pt;color:#555">Faculty of Computers and Data Sciences, Alexandria University</div>
  <div style="font-size:11pt;color:#555;margin-bottom:60pt">Distributed Database Systems — Fall 2026</div>
  <h1>Distributed Banking Transfer System</h1>
  <div class="sub">on a 4-node CockroachDB v23.1 cluster<br>Final Project Report</div>
  <table><tr><th>Team member</th><th>ID</th></tr>{team_rows}</table>
  <div class="meta">Professor: Dr. Hatem<br>TAs: Eng. Zeina Sherif, Eng. Aly Sewelam<br>
  Repository: <span class="todo">{REPO_URL}</span><br>December 2026</div>
</div>

<h1>Contents</h1>
<ol class="toc">
<li>Overview and requirements</li><li>System architecture</li><li>Database schema and ERD</li>
<li>Designing for a distributed database</li><li>The application (REST API and CLI)</li>
<li>Handling failed transactions</li><li>Testing methodology</li><li>Results: simultaneous insertions</li>
<li>Results: load test and node utilisation</li><li>Results: hot-spot contention and the lock-ordering fix</li>
<li>Results: taking a node down while the app runs (with repeat runs)</li><li>Challenges and lessons learned</li>
<li>Limitations and future work</li><li>How to run</li><li>Appendix A — Full schema (DDL)</li><li>References</li>
</ol>

<h2>1. Overview and requirements</h2>
<p>We built a <b>simple banking transfer system</b> (topic 1): customers own accounts, and money moves between
accounts through transfers recorded in a double-entry ledger. Banking was chosen because a transfer updates two
accounts atomically, so it shows the hard parts of a distributed database: serializable transactions,
contention, retries, and exactly-once effects under failures. There is no UI; the app exposes a
<b>REST API</b> (FastAPI) and a <b>CLI</b>, both built on Python and psycopg 3.</p>
<table><tr><th style="width:38%">Requirement</th><th>How it is met</th></tr>
<tr><td>Schema designed for the app</td><td>4 tables — customers, accounts, transfers, ledger_entries (Section 3, Appendix A)</td></tr>
<tr><td>Suited for a distributed database</td><td>Random UUID keys, client-generated idempotency keys, hash-sharded time index, pre-split and scattered ranges, replication factor 3 (Section 4)</td></tr>
<tr><td>2–4 nodes</td><td>4 CockroachDB v23.1.28 nodes behind HAProxy (Section 2)</td></tr>
<tr><td>Retry on failed serialization</td><td>Whole-transaction retry on SQLSTATE 40001 with exponential backoff and jitter (Section 6.1)</td></tr>
<tr><td>Idempotent sends</td><td>Client-generated transfer id claimed with <code>INSERT … ON CONFLICT DO NOTHING</code> inside the transfer transaction (Section 6.2)</td></tr>
<tr><td>Connection failover</td><td>HAProxy readiness checks, pool health checks, fallback hosts, retry on connection errors (Section 6.4)</td></tr>
<tr><td>Load test, all nodes utilised</td><td>Each node served 24–25% of transactions (Section 9)</td></tr>
<tr><td>Stress: take a node down</td><td>Node killed with SIGKILL mid-load: 0 failed requests out of {fail['requests_ok']:,} (Section 11)</td></tr>
<tr><td>Stress: multiple insertions at once</td><td>4 concurrent tests, all pass (Section 8)</td></tr>
<tr><td>Deliverables</td><td>Schema, ERD, GitHub repository with code and documentation, this report</td></tr>
</table>

<h2>2. System architecture</h2>
<figure><svg viewBox="0 0 700 215" width="100%" xmlns="http://www.w3.org/2000/svg" font-family="DejaVu Sans" font-size="11">
<defs><marker id="a" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="#666"/></marker></defs>
<rect x="5" y="70" width="105" height="70" rx="6" fill="#eef5fd" stroke="#257de0"/>
<text x="57" y="95" text-anchor="middle" font-weight="bold">Clients</text><text x="57" y="112" text-anchor="middle" font-size="9.5">curl / CLI /</text><text x="57" y="125" text-anchor="middle" font-size="9.5">load generator</text>
<rect x="140" y="55" width="150" height="100" rx="6" fill="#eef5fd" stroke="#257de0"/>
<text x="215" y="78" text-anchor="middle" font-weight="bold">Bank app</text><text x="215" y="95" text-anchor="middle" font-size="9.5">FastAPI / CLI</text>
<text x="215" y="110" text-anchor="middle" font-size="9.5">retry + idempotency</text><text x="215" y="125" text-anchor="middle" font-size="9.5">psycopg3 pool</text><text x="215" y="140" text-anchor="middle" font-size="9.5">(health-checked)</text>
<rect x="320" y="70" width="110" height="70" rx="6" fill="#fff4e6" stroke="#f47230"/>
<text x="375" y="95" text-anchor="middle" font-weight="bold">HAProxy</text><text x="375" y="112" text-anchor="middle" font-size="9.5">:26257 leastconn</text><text x="375" y="125" text-anchor="middle" font-size="9.5">/health?ready=1</text>
<line x1="110" y1="105" x2="138" y2="105" stroke="#666" marker-end="url(#a)"/><line x1="290" y1="105" x2="318" y2="105" stroke="#666" marker-end="url(#a)"/>
<rect x="470" y="5" width="225" height="205" rx="8" fill="none" stroke="#bbb" stroke-dasharray="4 3"/>
<text x="582" y="22" text-anchor="middle" font-size="9.5" fill="#666">CockroachDB v23.1 cluster (Raft, 3 replicas/range)</text>
""" + "".join(
    f'<rect x="490" y="{32 + i * 44}" width="185" height="36" rx="5" fill="#e6f8f4" stroke="#00b894"/>'
    f'<text x="582" y="{54 + i * 44}" text-anchor="middle">roach{i + 1}  (node {i + 1}, zone {"abcd"[i]})</text>'
    f'<line x1="430" y1="105" x2="488" y2="{50 + i * 44}" stroke="#666" marker-end="url(#a)"/>'
    for i in range(4)) + f"""
</svg><figcaption>Figure 1 — Architecture. All containers run with Docker Compose on one host.</figcaption></figure>
<ul>
<li><b>CockroachDB cluster</b>: 4 nodes (<code>cockroachdb/cockroach:v23.1.28</code>), each with its own volume, DB Console
on ports 8080–8083 and direct SQL ports 26258–26261 for debugging. Every range is replicated 3 times with Raft, so any one node
can fail without losing data or availability.</li>
<li><b>HAProxy</b> (the template's load balancer, extended): TCP mode on port 26257, <code>leastconn</code> balancing, and an HTTP
health check on each node's <code>/health?ready=1</code> every 2 s. A node is marked down after 2 failed checks (about 4 s), and
<code>on-marked-down shutdown-sessions</code> closes its open connections so clients reconnect immediately instead of hanging.</li>
<li><b>Bank application</b>: <code>app/db.py</code> (pool and retrying transaction runner), <code>app/bank.py</code>
(business logic), <code>app/api.py</code> (REST) and <code>app/cli.py</code> (CLI).</li>
</ul>
<p><b>Test environment.</b> All results in this report were measured on one cloud VM with <b>2 vCPUs and 7.8 GB RAM</b>, which ran
the 4 database nodes, HAProxy, the API (2 uvicorn workers) and the load generator together. Absolute throughput is therefore
limited by those 2 CPUs; what matters is the behaviour: distribution, retries, failover and correctness.</p>

<h2>3. Database schema and ERD</h2>
<figure><img src="file://{IMG}/erd.png"><figcaption>Figure 2 — Entity-relationship diagram (PK primary key, FK foreign key, UQ unique, CHK check constraint).</figcaption></figure>
<table><tr><th style="width:18%">Table</th><th>Purpose and key constraints</th></tr>
<tr><td>customers</td><td>Bank customers. <code>email</code> is UNIQUE, which also makes "create customer" idempotent.</td></tr>
<tr><td>accounts</td><td>One row per account: <code>balance</code> DECIMAL(19,2) with <code>CHECK (balance &gt;= 0)</code>, currency (ISO-4217 check),
status (ACTIVE / FROZEN / CLOSED), and <code>opening_balance</code> (money brought in when opened), which lets us audit that
<code>balance = opening_balance + Σ ledger amounts</code> for every account.</td></tr>
<tr><td>transfers</td><td>One row per transfer request. The primary key is the <b>client-generated idempotency key</b>. Status is
COMPLETED or REJECTED (with <code>failure_reason</code>). Checks: amount &gt; 0, from ≠ to.</td></tr>
<tr><td>ledger_entries</td><td>Double-entry ledger: every completed transfer writes one DEBIT (negative) and one CREDIT (positive)
row, so the sum over the whole table is always 0. <code>UNIQUE (transfer_id, account_id)</code> guarantees a transfer posts
to an account at most once.</td></tr></table>
<p>Relationships: a customer owns many accounts (1:N); an account sends and receives many transfers (two 1:N FKs); an account has many
ledger entries (1:N); a completed transfer has exactly two ledger entries, a rejected one has none.</p>

<h2>4. Designing for a distributed database</h2>
<p>CockroachDB stores each table as a sorted key-value map split into <i>ranges</i> (512 MiB max by default). Each range is a Raft group of 3
replicas; one replica holds the <i>lease</i> and serves reads and coordinates writes for that range. Whichever node a client connects to
acts as the <i>gateway</i> and sends each request to the right leaseholder. Our design decisions follow from this:</p>
<ol>
<li><b>Random UUID primary keys</b> (<code>gen_random_uuid()</code> or client-generated) instead of SERIAL or sequences. Sequential keys
send every insert to the last range, so one node takes all writes (a hotspot). Random UUIDs spread inserts evenly over the key space.</li>
<li><b>Client-generated transfer ids.</b> Because the key is known before the request is sent, the client can safely resend it
(Section 6.2), and no node has to hand out ids.</li>
<li><b>Hash-sharded time index.</b> <code>INDEX (created_at) USING HASH WITH (bucket_count = 8)</code> prefixes the timestamp with a
hash bucket, so the always-increasing timestamp is written to 8 places instead of one hot range.</li>
<li><b>Locality-friendly ledger key.</b> <code>PRIMARY KEY (account_id, created_at, id)</code> stores an account's history
together (a statement is one range scan), while different accounts still spread across nodes because <code>account_id</code> is random.</li>
<li><b>Pre-splitting and scattering.</b> A new table is a single range, so one node would serve all of it until the table reaches the split size.
<code>db/distribute.sql</code> splits accounts, transfers and ledger_entries into 8 ranges each at UUID boundaries (0x20…, 0x40…, …)
and runs <code>ALTER TABLE … SCATTER</code>, which spreads replicas and leases over the four nodes from the start.</li>
<li><b>Replication factor 3</b> (<code>num_replicas = 3</code>): each range survives one node failure (a Raft majority of 2 of 3 stays
up). With 4 nodes, a dead node's replicas can be rebuilt on the remaining three. For the demo,
<code>server.time_until_store_dead</code> is lowered from 5 min to the minimum of 1m15s so re-replication is visible in the test.</li>
<li><b>Correctness lives in the database</b>: CHECK constraints (no negative balances, positive amounts), foreign keys, and
SERIALIZABLE isolation (CockroachDB's default), so a bug in the app cannot overdraw an account.</li>
</ol>
<p>After the tests, the bank database had <b>25 ranges × 3 = 75 replicas</b>, spread 16 / 18 / 19 / 22 over nodes 1–4, with
3 / 7 / 7 / 8 leaseholders (from <code>SHOW RANGES FROM DATABASE bank WITH DETAILS</code>).</p>

<h2>5. The application (REST API and CLI)</h2>
<table><tr><th style="width:36%">Endpoint</th><th>Purpose</th></tr>
<tr><td><code>POST /customers</code></td><td>Create a customer (idempotent on email)</td></tr>
<tr><td><code>POST /accounts</code></td><td>Open an account; optional client <code>account_id</code> makes it idempotent</td></tr>
<tr><td><code>GET /accounts/{{id}}</code>, <code>/statement</code></td><td>Balance; latest ledger entries</td></tr>
<tr><td><code>POST /transfers</code></td><td>Transfer money. <code>transfer_id</code> (or an <code>Idempotency-Key</code> header) is <b>required</b></td></tr>
<tr><td><code>GET /transfers/{{id}}</code></td><td>Transfer status</td></tr>
<tr><td><code>GET /audit</code></td><td>Consistency checks over the whole bank (Section 7)</td></tr>
<tr><td><code>GET /cluster</code>, <code>/metrics</code></td><td>Node liveness and leaseholders per node; retry counters and pool stats</td></tr></table>
<p>Status codes: 400 invalid input, 404 unknown account, 409 idempotency key reused with a different payload, and 503 when retries
are exhausted (the response says it is safe to resend with the same key). Every response includes <code>attempts</code> (how many
times the transaction ran) and <code>gateway_node</code> (which CockroachDB node served it), which makes retries and failover
visible. The CLI provides the same operations, plus <code>watch</code>, which sends one transfer per interval and prints the serving
node, for live failover demos.</p>
<h3>The transfer transaction</h3>
<pre>{transfer_code}</pre>
<p>All four steps run in one SERIALIZABLE transaction, so the transfer is atomic: either the key is claimed <i>and</i> the money
moves <i>and</i> both ledger rows exist, or none of it happened.</p>

<h2>6. Handling failed transactions</h2>
<h3>6.1 Retry on failed serialization</h3>
<p>Under contention CockroachDB may abort a transaction with SQLSTATE <b>40001</b> ("restart transaction") instead of allowing a
non-serializable result. The client must re-run the <i>whole</i> transaction. <code>run_transaction()</code> does this with
exponential backoff and full jitter (random delay up to 20 ms·2<sup>attempt</sup>, capped at 2 s, max 12 retries), so competing
clients don't retry in lockstep:</p>
<pre>{retry_code}</pre>
<p>We also reduce how often retries happen: the transfer locks both account rows first with <code>SELECT … FOR UPDATE</code>.
Concurrent transfers on the same account then <i>wait</i> for the lock rather than being aborted late. Section 10 shows why the
locks must be taken in a fixed order.</p>
<h3>6.2 Idempotent sends</h3>
<p>A retry is only safe if repeating a request cannot apply it twice. The client generates a UUID per logical transfer and reuses it
for every resend. Inside the transaction, the first write is <code>INSERT INTO transfers … ON CONFLICT (id) DO NOTHING RETURNING id</code>:</p>
<ul><li>If a row is returned, this is the first time the key is seen and the transfer proceeds.</li>
<li>If nothing is returned, the transfer was already processed (by an earlier attempt that did commit, or a concurrent duplicate).
We compare the stored from/to/amount with the request: if they match we return the stored outcome with <code>replayed: true</code>
and move no money; if they differ we return 409.</li>
<li>Rejected transfers (e.g. insufficient funds) are stored too, so a resend gets the same answer and can't "succeed later".</li>
<li><code>UNIQUE (transfer_id, account_id)</code> on the ledger is a second, independent guarantee.</li></ul>
<h3>6.3 Ambiguous commits</h3>
<p>If the gateway node dies while <code>COMMIT</code> is in flight, the client can't know whether it committed (SQLSTATE
<b>40003</b>, or just a broken connection). Because of 6.2, the right answer is simply to retry: if it had committed, the retry
finds the claimed key and returns the stored result.</p>
<h3>6.4 Connection failover</h3>
<ol><li><b>HAProxy</b> only routes new connections to nodes reporting ready, removes a dead node within about 4 s, and kills its
sessions.</li>
<li><b>Pool health checks</b>: psycopg's <code>ConnectionPool(check=check_connection)</code> pings each connection before handing it
out and discards broken ones; <code>max_lifetime=60s</code> recycles connections, so a recovered node gets traffic again.</li>
<li><b>Retry on connection errors</b>: <code>OperationalError</code> and <code>InterfaceError</code> are retryable, so a transaction
cut off mid-flight runs again on a fresh connection through a healthy node.</li>
<li><b>Fallback hosts</b>: the default DSN is <code>postgresql://root@localhost:26257,localhost:26258,…,localhost:26261/bank</code>.
libpq tries HAProxy first and falls back to the nodes directly, so the app keeps working even if HAProxy itself is down.</li>
<li><b>Client-side resend</b>: the load generator resends the same transfer id on connection errors or HTTP 5xx (up to 20 times).
In the final runs this was never needed.</li></ol>

<h2>7. Testing methodology</h2>
<ul>
<li><b>Data</b>: 1,000 seeded customers, each with one account of 10,000.00 EGP; the tests add their own accounts.</li>
<li><b>Load generator</b> (<code>loadtest/loadtest.py</code>): N threads send random transfers (0.01–50.00) between randomly chosen
accounts through the REST API, as fast as possible. It records throughput, latency and errors every second, and every 2 s scrapes
each node's <code>/_status/vars</code> for <code>sql_txn_commit_count</code> (transactions the node served as gateway),
<code>exec_success</code> (KV requests the node executed as leaseholder) and <code>ranges_underreplicated</code>. It can also run
<code>docker compose kill/start</code> at set times.</li>
<li><b>Audit</b> (<code>GET /audit</code>, run after every test): total balances = total opening balances (money is neither created nor
destroyed); ledger sum = 0; no negative balances; every account's balance = opening balance + its ledger sum; every completed
transfer has exactly 2 ledger rows. It reads a consistent snapshot with <code>AS OF SYSTEM TIME '-1s'</code>, so it never blocks
or aborts live traffic. <b>Every test in this report ended with the audit consistent.</b></li>
<li>All runs were done in one go by <code>scripts/run_all_tests.sh</code> on a freshly reset database; the raw data is in
<code>loadtest/results/</code>.</li></ul>

<h2>8. Results: simultaneous insertions</h2>
<table><tr><th style="width:24%">Test</th><th>What was sent at the same time</th><th>Result</th><th>Pass</th></tr>
<tr><td>T1 Idempotency storm</td><td>The <b>same</b> transfer (same id, 75.00) sent by {t1['requests']} threads at once</td>
<td>Applied {t1['applied']}×, {t1['replays']} replays; balances {t1['balance_from']} / {t1['balance_to']}; {t1['ledger_entries_from']} ledger entry</td><td class="pass">✔</td></tr>
<tr><td>T2 Overdraft race</td><td>{t2['requests']} transfers of 10.00 out of an account holding 100.00</td>
<td>{t2['completed']} completed, {t2['rejected_insufficient_funds']} rejected (insufficient funds); final {t2['balance_from']} / {t2['balance_to']}; never negative</td><td class="pass">✔</td></tr>
<tr><td>T3 Concurrent inserts</td><td>200 customers + 200 accounts created by 64 threads; then 30 creates of <b>one</b> account id</td>
<td>{t3['customers_created']} customers and {t3['accounts_created']} accounts in {t3['seconds']} s, no duplicates; the repeated id created {t3['same_account_id_rows_created']} row</td><td class="pass">✔</td></tr>
<tr><td>T4 Hot-spot</td><td>48 threads × 25 transfers among only 4 accounts</td>
<td>{t4['completed']}/{t4['transfers']} completed, {t4['server_retries']} serialization retry (max {t4['max_attempts']} attempts), {t4['tps']} TPS; sum of balances {t4['sum_of_balances']} = expected</td><td class="pass">✔</td></tr>
<tr><td>Audit</td><td>Whole bank after T1–T4</td><td>{aud['accounts']:,} accounts, {aud['transfers'].get('COMPLETED', 0):,} completed and {aud['transfers'].get('REJECTED', 0)} rejected transfers, ledger sum {aud['ledger_sum']}, 0 mismatches</td><td class="pass">✔</td></tr></table>
<p>T1 and T2 are the two classic failure modes of a naïve implementation: double-applying a retried payment, and two withdrawals
both passing the balance check. Both are prevented by the database (key claim and row locks inside a serializable transaction),
not by luck or timing.</p>

<h2>9. Results: load test and node utilisation</h2>
<p>Baseline: 32 concurrent clients for 60 s over all accounts. <b>{base['requests_ok']:,} transfers in {base['duration_s']:.0f} s
({base['throughput_tps']} TPS)</b>, latency p50 {ms(base['latency_ms']['p50'])} ms / p95 {ms(base['latency_ms']['p95'])} ms /
p99 {ms(base['latency_ms']['p99'])} ms, <b>0 failed requests</b>, {base['server_txn_retries']} serialization retries handled
automatically. {base['rejected']} transfers were correctly rejected for insufficient funds (some test accounts from Section 8 hold small balances).</p>
<figure><img src="file://{IMG}/node_utilisation.png"><figcaption>Figure 3 — Work per node during the 60 s baseline.</figcaption></figure>
<table><tr><th>Node</th><th>Txns as gateway</th><th>Share</th><th>KV requests as leaseholder</th><th>Share</th><th>Leaseholders</th><th>Replicas</th></tr>{node_rows}</table>
<figure><img src="file://{IMG}/baseline_per_node.png"><figcaption>Figure 4 — Transactions committed per node per second during the baseline.</figcaption></figure>
<p><b>All four nodes are used.</b> At the SQL layer the load is almost perfectly even (24–25% each), because HAProxy spreads client
connections and every node can act as gateway for any query. At the storage layer the work follows the <i>leaseholders</i>: nodes 3 and 4
hold more leases on the busiest ranges and do more KV work (41% and 31%). This is expected; CockroachDB's load-based rebalancer
moves leases toward an even spread over time, and more pre-split ranges would even it out faster.</p>
<h3>Scaling with concurrency</h3>
<figure><img src="file://{IMG}/scaling.png"><figcaption>Figure 5 — Throughput and latency vs concurrent clients (25 s per level).</figcaption></figure>
<table><tr><th>Clients</th><th>TPS</th><th>p50 ms</th><th>p95 ms</th><th>Retries</th><th>Failed</th></tr>{scal_rows}</table>
<p>Throughput rises steadily up to 16 clients, then levels off at about 65–80 TPS (run-to-run noise is around ±10%): the
2 vCPUs shared by the whole cluster are saturated, and extra clients only queue (latency grows, throughput doesn't). A single transfer takes
about 70 ms with no contention: around 7 statements, each a network round trip, plus a Raft consensus write.</p>

<h2>10. Results: hot-spot contention and the lock-ordering fix</h2>
<p>To stress conflicts, 32 clients sent transfers among only <b>10 accounts</b> for 30 s, so nearly every pair of transfers touches a
shared row. Our first version locked both rows with one statement, <code>SELECT … WHERE id IN (a, b) ORDER BY id FOR UPDATE</code>.
<code>ORDER BY</code> only orders the <i>result</i>; it does not guarantee the order in which the two row locks are acquired (the rows can be looked up and locked in parallel). So a
transfer A→B and one B→A could each hold one lock and wait for the other — a <b>deadlock</b>, which CockroachDB eventually
detects and breaks by aborting one transaction, but only after a delay. Locking the rows one at a time, in id order, makes deadlocks impossible:</p>
<table><tr><th>Hot-spot test (32 clients, 10 accounts, 30 s)</th><th>Before: one IN (…) FOR UPDATE</th><th>After: one row at a time, ordered</th></tr>
<tr><td>Throughput</td><td>{before['throughput_tps']} TPS</td><td><b>{cont['throughput_tps']} TPS</b> (×{cont['throughput_tps'] / before['throughput_tps']:.1f})</td></tr>
<tr><td>Latency p50</td><td>{ms(before['latency_ms']['p50'])} ms</td><td><b>{ms(cont['latency_ms']['p50'])} ms</b></td></tr>
<tr><td>Latency p95</td><td>{ms(before['latency_ms']['p95'])} ms</td><td><b>{ms(cont['latency_ms']['p95'])} ms</b></td></tr>
<tr><td>Latency p99</td><td>{ms(before['latency_ms']['p99'])} ms</td><td><b>{ms(cont['latency_ms']['p99'])} ms</b></td></tr>
<tr><td>Serialization retries</td><td>{before['server_txn_retries']}</td><td>{cont['server_txn_retries']}</td></tr>
<tr><td>Audit consistent</td><td>yes</td><td>yes</td></tr></table>
<p>Both versions were <i>correct</i> (money was conserved), but the fix gave 3.5× the throughput and cut median latency by about 8×.
Tail latency stays high in this test because transfers on the same row must run one after another — the cost of a hot row in any
serializable database. Real banks avoid funnelling traffic through a single account (e.g. by sharding a settlement account into
sub-accounts). (The "before" run was made with an earlier version of the load generator, which counted 1 request still in flight at the
end of the run as failed; the current version counts such requests separately.)</p>

<h2>11. Results: taking a node down while the app runs</h2>
<p>24 clients ran for 200 s. At <b>t = {fail['events'][0]['t']:.0f} s</b> roach2 was killed with SIGKILL
(<code>docker compose kill roach2</code>, i.e. a crash, not a graceful shutdown). At <b>t = {fail['events'][1]['t']:.0f} s</b> it was
started again. Separately, the CLI <code>watch</code> command sent a transfer every 0.5 s.</p>
<figure><img src="file://{IMG}/failover_timeline.png" style="max-width:92%"><figcaption>Figure 6 — Node-failure test (grey band: roach2 down).</figcaption></figure>
<div class="box"><b>Outcome:</b> {fail['requests_ok']:,} transfers completed ({fail['completed']:,} completed, {fail['rejected']} rejected for
insufficient funds), <b>0 failed requests, 0 client resends</b>; {fail['server_txn_retries']} transaction retries absorbed the failure
inside the app; audit consistent afterwards. The CLI watcher completed all 248 of its transfers with no errors.</div>
<table><tr><th style="width:16%">Time</th><th>What happened</th></tr>
<tr><td>0–40 s</td><td>Normal operation, about 68 transfers/s, all 4 nodes serving equally.</td></tr>
<tr><td>40 s</td><td>roach2 killed. Its connections break; requests in flight on it fail with connection errors and are retried by
<code>run_transaction()</code> on the other nodes. HAProxy marks it DOWN within about 4 s.</td></tr>
<tr><td>41–43 s</td><td>Throughput drops to 0 for about 2 s, and p95 latency peaks at about 5.4 s (max {ms(fail['latency_ms']['max'])} ms):
ranges whose lease was on roach2 are unavailable until the surviving replicas see that roach2's liveness has expired and one of
them takes over the lease (a new Raft leader). No request failed; they waited and were retried.</td></tr>
<tr><td>44–150 s</td><td>Fully recovered on 3 nodes (about 68 transfers/s). Throughput did not drop on the 3 nodes because, on this single 2-vCPU host, the
killed node also freed CPU; on separate machines you would lose about a quarter of capacity.</td></tr>
<tr><td>~50 s</td><td>74 ranges (bank plus system ranges) are under-replicated: 2 of 3 replicas alive. They are still fully available (majority up).</td></tr>
<tr><td>~121 s</td><td>About 80 s after the crash (time_until_store_dead = 75 s), roach2 is declared dead and the cluster starts rebuilding its
replicas on nodes 1, 3 and 4: under-replicated ranges fall 74 → 64 → 52 → 40 → 35.</td></tr>
<tr><td>150 s</td><td>roach2 restarted; it rejoins and catches up from Raft logs or snapshots. Under-replicated ranges reach 0 at about 161 s.</td></tr>
<tr><td>~158 s+</td><td>roach2 serves transactions again (Figure 6, third panel) as pooled connections are recycled and HAProxy marks it UP.</td></tr></table>
<p>CLI output at the moment of the crash: the transfer in flight took 2.6 s (it waited for a lease to move), then everything continued
on nodes 1, 3 and 4 on the first attempt:</p>
<pre>{cli_excerpt}</pre>
<h3>11.1 Repeating the failure test</h3>
<p>To check that this was not a lucky run, we repeated the crash test three more times on a <b>second, freshly created cluster</b>,
with the API running in its Docker container. Raw data is in <code>loadtest/results/repeat_runs/</code>.</p>
<table><tr><th>Run</th><th>Node killed</th><th>Throughput stall</th><th>Max latency</th><th>Failed requests</th><th>Audit</th></tr>
<tr><td>Main run (above)</td><td>roach2</td><td>about 2 s</td><td>5.6 s</td><td>0 of 12,960</td><td>consistent</td></tr>
<tr><td>Repeat 1 (fresh cluster)</td><td>roach3</td><td>7 s</td><td>14.1 s</td><td>0 of 2,707</td><td>consistent</td></tr>
<tr><td>Repeat 2</td><td>roach4 (held the node-liveness range lease)</td><td>4 s</td><td>6.3 s</td><td>0</td><td>consistent</td></tr>
<tr><td>Repeat 3</td><td>roach1</td><td>5 s</td><td>8.3 s</td><td>0</td><td>consistent</td></tr></table>
<p><b>Every crash was survived with zero failed requests and a consistent bank</b>, but the length of the pause varied from about 2 to 7 s
between runs. We suspected that killing the node holding the lease on CockroachDB's node-liveness range would cause the longest pause,
but Repeats 2 and 3 do not support this (4 s vs 5 s), so we cannot attribute the variation to a single cause from these runs.</p>
<p>Repeat 1 also revealed a <b>load-balancing side effect</b>: during the pause the <i>surviving</i> nodes briefly answered
<code>/health?ready=1</code> with 503, so HAProxy marked two healthy nodes DOWN as well. For a few seconds only one node accepted new
connections, the connection pool refilled through it, and those connections stayed there: 2,001 of the 2,707 requests in that run
went through one node. Nothing failed, but the load stayed uneven until the pool recycled its connections (<code>max_lifetime</code> = 60 s).
Possible improvements: a shorter <code>max_lifetime</code>, or a slightly more tolerant HAProxy check (<code>fall 3</code>), each a
trade-off against how fast a truly dead node is detected.</p>

<h2>12. Challenges and lessons learned</h2>
<ul>
<li><b>Lock order matters even with <code>ORDER BY</code>.</b> Our biggest performance problem (Section 10) came from assuming
<code>ORDER BY … FOR UPDATE</code> acquires locks in order. We only found it by measuring tail latency under contention: correctness
tests passed either way.</li>
<li><b>Retries are only safe with idempotency.</b> A retry loop without idempotency keys can double-charge a customer after an ambiguous
commit. Claiming the key <i>first</i>, in the same transaction as the money movement, is what makes the retry loop safe.</li>
<li><b>A new table is one range.</b> At first, all data lived in a few ranges whose leases sat on one or two nodes. Pre-splitting and
scattering spread the work from the start instead of waiting for automatic splits.</li>
<li><b>Measure the right thing.</b> "Are all nodes utilised" has two answers in CockroachDB: gateway (SQL) work, which the load balancer
controls, and leaseholder (KV) work, which data placement controls. We report both.</li>
<li><b>Failover needs several layers.</b> HAProxy alone isn't enough: pooled connections to a dead node must be detected (pool check,
<code>shutdown-sessions</code>), and in-flight transactions must be retried. Recycling connections (<code>max_lifetime</code>) is what
lets a recovered node get traffic back.</li>
<li><b>Reads for reports should not fight writes.</b> The audit scans every account; running it as a normal transaction during load would
conflict with transfers. <code>AS OF SYSTEM TIME '-1s'</code> reads a consistent snapshot without blocking.</li>
<li><b>CockroachDB v23.1 changed <code>SHOW RANGES</code></b>; the new output (with <code>WITH DETAILS</code> for leaseholders) is
enabled by <code>sql.show_ranges_deprecated_behavior.enabled = false</code>.</li></ul>

<h2>13. Limitations and future work</h2>
<ul>
<li>All nodes share one 2-vCPU host, so the absolute numbers are low and a node failure doesn't reduce capacity as it would on real
hardware. Running each node on its own machine (or across zones and regions with locality-aware lease preferences) is the natural next step.</li>
<li>The cluster runs in <code>--insecure</code> mode (no TLS, no passwords), as in the course template. Production would use certificates and SQL users.</li>
<li>HAProxy is a single point of entry; the fallback-host DSN covers it for this app, but production would run 2+ HAProxy instances.</li>
<li>Hot accounts limit throughput (Section 10). Future work: split hot accounts into sub-accounts, or batch credits to them.</li>
<li>After a crash, HAProxy can briefly mark healthy nodes DOWN, which concentrates pooled connections on the remaining node until they are recycled (Section 11.1).</li>
<li>No authentication or authorisation in the API.</li></ul>

<h2>14. How to run</h2>
<pre>docker compose up -d                           # 4 CockroachDB nodes + HAProxy
./scripts/setup_db.sh                          # schema, seed data, range distribution
pip install -r app/requirements.txt
uvicorn app.api:app --port 8000 --workers 2    # REST API -> http://localhost:8000/docs
python -m app.cli audit                        # CLI
./scripts/run_all_tests.sh                     # every test in this report (~12 min)
docker compose kill roach2 / docker compose start roach2   # manual failure demo</pre>
<p>Repository layout: <code>docker-compose.yml</code>, <code>haproxy/</code>, <code>db/</code> (schema, seed, distribution),
<code>app/</code> (db, bank, api, cli), <code>loadtest/</code> (load generator, concurrency tests, charts, raw results),
<code>scripts/</code>, <code>docs/</code> (ERD, figures, this report). The README has full API and CLI usage.</p>

<h2 class="pb">Appendix A — Full schema (DDL)</h2>
<pre class="long">{schema_sql}</pre>
<p>Range distribution (<code>db/distribute.sql</code>): <code>ALTER DATABASE bank CONFIGURE ZONE USING num_replicas = 3</code>;
<code>ALTER TABLE accounts | transfers | ledger_entries SPLIT AT VALUES</code> at 7 UUID boundaries
(<code>'20000000-…'</code> … <code>'e0000000-…'</code>), then <code>SCATTER</code>.</p>

<h2>References</h2>
<ol style="font-size:9.5pt">
<li>Cockroach Labs — Transaction Retry Error Reference: https://www.cockroachlabs.com/docs/stable/transaction-retry-error-reference</li>
<li>Cockroach Labs — Transaction Retry Error Example: https://www.cockroachlabs.com/docs/stable/transaction-retry-error-example</li>
<li>psycopg 3 documentation (transactions, errors, connection pool): https://www.psycopg.org/psycopg3/docs/</li>
<li>HAProxy 3.4 documentation: https://docs.haproxy.org/3.4/intro.html</li>
<li>The Raft consensus algorithm: https://raft.github.io/</li>
<li>Course template repository: https://github.com/LinlyBoi/dist-db-template</li></ol>
</body></html>"""

out_html = ROOT / "docs/report.html"
out_html.write_text(HTML, encoding="utf-8")
subprocess.run(["google-chrome", "--headless=new", "--no-sandbox", "--disable-gpu",
                "--no-pdf-header-footer", f"--print-to-pdf={ROOT / 'docs/Report.pdf'}",
                out_html.as_uri()], check=True, capture_output=True)
print("wrote", ROOT / "docs/Report.pdf")
