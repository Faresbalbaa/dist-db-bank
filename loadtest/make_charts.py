"""Builds the report charts from loadtest/results/ into docs/img/."""
import csv
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parent.parent
R = ROOT / "loadtest/results"
OUT = ROOT / "docs/img"
OUT.mkdir(parents=True, exist_ok=True)

# categorical slots in fixed order (one per node), text inks, recessive grid
NODE_COLORS = {1: "#257de0", 2: "#f47230", 3: "#00b894", 4: "#f2a600"}
BLUE, INK, INK2, GRID = "#257de0", "#191919", "#666666", "#e6e6e6"
plt.rcParams.update({
    "font.family": "DejaVu Sans", "font.size": 9, "axes.edgecolor": GRID,
    "axes.labelcolor": INK2, "xtick.color": INK2, "ytick.color": INK2,
    "axes.titlecolor": INK, "axes.titlesize": 10, "axes.titleweight": "bold",
    "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.6,
    "axes.spines.top": False, "axes.spines.right": False, "legend.frameon": False,
    "figure.dpi": 160, "savefig.bbox": "tight",
})


def rows(p):
    with open(p) as f:
        return list(csv.DictReader(f))


def node_rates(nodes_csv, metric):
    """Per-node rate (per second) of a counter metric from the 2s scrapes."""
    by = {}
    for r in rows(nodes_csv):
        by.setdefault(int(r["node"]), []).append(r)
    out = {}
    for n, rs in by.items():
        xs, ys, prev = [], [], None
        for r in rs:
            t, up = float(r["t"]), r["up"] == "True"
            v = float(r[metric]) if up and r[metric] else None
            if prev and v is not None and prev[1] is not None and v >= prev[1]:
                xs.append(t); ys.append((v - prev[1]) / (t - prev[0]))
            elif not up:
                xs.append(t); ys.append(0)
            prev = (t, v)
        out[n] = (xs, ys)
    return out


def failover_chart():
    d = R / "failover"
    s = json.loads((d / "summary.json").read_text())
    ev = {e["action"]: e["t"] for e in s["events"]}
    tl = rows(d / "timeline.csv")
    t = [int(r["second"]) for r in tl]
    ok = [int(r["ok"]) for r in tl]
    p95 = [float(r["p95_ms"]) if r["p95_ms"] else None for r in tl]
    rates = node_rates(d / "nodes.csv", "sql_txn_commit_count")
    under = {}
    for r in rows(d / "nodes.csv"):
        if r["up"] == "True" and r["ranges_underreplicated"]:
            under[float(r["t"])] = under.get(float(r["t"]), 0) + float(r["ranges_underreplicated"])
    # one timestamp per scrape round (node rows share a round within ~0.1s)
    ut, uv = zip(*sorted(under.items()))

    fig, ax = plt.subplots(4, 1, figsize=(7.2, 8.4), sharex=True,
                           gridspec_kw={"height_ratios": [1.2, 1, 1.2, 0.9]})
    for a in ax:
        a.axvspan(ev["kill"], ev["start"], color="#f1f1f1", zorder=0, lw=0)
        a.axvline(ev["kill"], color=INK2, lw=0.8, ls="--")
        a.axvline(ev["start"], color=INK2, lw=0.8, ls="--")
    ax[0].plot(t, ok, color=BLUE, lw=1.6)
    ax[0].set_title("Committed transfers per second")
    ax[0].set_ylabel("transfers / s")
    ax[0].text(ev["kill"] + 2, max(ok) * 0.97, "roach2 killed (SIGKILL)", color=INK, fontsize=8, va="top")
    ax[0].text(ev["start"] + 2, max(ok) * 0.97, "roach2 restarted", color=INK, fontsize=8, va="top")
    ax[1].plot(t, p95, color=BLUE, lw=1.6)
    ax[1].set_title("p95 request latency")
    ax[1].set_ylabel("ms")
    for n, (xs, ys) in sorted(rates.items()):
        ax[2].plot(xs, ys, color=NODE_COLORS[n], lw=1.6, label=f"node {n}")
    ax[2].set_title("Transactions committed per node (gateway)")
    ax[2].set_ylabel("txn / s")
    ax[2].legend(ncol=4, loc="upper right", fontsize=8)
    ax[3].step(ut, uv, where="post", color=BLUE, lw=1.6)
    ax[3].set_title("Under-replicated ranges (fewer than 3 live replicas)")
    ax[3].set_ylabel("ranges")
    ax[3].set_xlabel("seconds since test start")
    fig.tight_layout()
    fig.savefig(OUT / "failover_timeline.png")
    plt.close(fig)


def utilisation_chart():
    s = json.loads((R / "baseline/summary.json").read_text())
    deltas = s["node_metric_deltas"]
    nodes = [1, 2, 3, 4]
    gw = [deltas[str(n)]["sql_txn_commit_count"] for n in nodes]
    kv = [deltas[str(n)]["exec_success"] for n in nodes]
    fig, ax = plt.subplots(1, 2, figsize=(7.2, 2.8))
    for a, vals, title in ((ax[0], gw, "SQL transactions served (gateway)"),
                           (ax[1], kv, "KV requests executed (leaseholder work)")):
        total = sum(vals)
        bars = a.bar([f"node {n}" for n in nodes], vals, color=[NODE_COLORS[n] for n in nodes],
                     width=0.6, edgecolor="white", linewidth=2)
        for b, v in zip(bars, vals):
            a.text(b.get_x() + b.get_width() / 2, v, f"{100 * v / total:.0f}%", ha="center",
                   va="bottom", fontsize=8, color=INK)
        a.set_title(title)
        a.set_ylim(0, max(vals) * 1.15)
        a.grid(axis="x", visible=False)
    fig.tight_layout()
    fig.savefig(OUT / "node_utilisation.png")
    plt.close(fig)

    rates = node_rates(R / "baseline/nodes.csv", "sql_txn_commit_count")
    fig, a = plt.subplots(figsize=(7.2, 2.6))
    for n, (xs, ys) in sorted(rates.items()):
        a.plot(xs, ys, color=NODE_COLORS[n], lw=1.6, label=f"node {n}")
    a.set_title("Baseline: transactions committed per node over time")
    a.set_ylabel("txn / s"); a.set_xlabel("seconds")
    a.legend(ncol=4, loc="lower center", fontsize=8)
    a.set_ylim(bottom=0)
    fig.tight_layout()
    fig.savefig(OUT / "baseline_per_node.png")
    plt.close(fig)


def scaling_chart():
    ws, tps, p50, p95 = [], [], [], []
    for w in (1, 4, 8, 16, 32, 64):
        p = R / f"scaling/w{w}/summary.json"
        if p.exists():
            s = json.loads(p.read_text())
            ws.append(w); tps.append(s["throughput_tps"])
            p50.append(s["latency_ms"]["p50"]); p95.append(s["latency_ms"]["p95"])
    fig, ax = plt.subplots(1, 2, figsize=(7.2, 2.7))
    ax[0].plot(ws, tps, color=BLUE, lw=1.6, marker="o", ms=5)
    ax[0].set_title("Throughput vs concurrent clients"); ax[0].set_ylabel("transfers / s")
    ax[1].plot(ws, p50, color=NODE_COLORS[1], lw=1.6, marker="o", ms=5, label="p50")
    ax[1].plot(ws, p95, color=NODE_COLORS[2], lw=1.6, marker="o", ms=5, label="p95")
    ax[1].set_title("Latency vs concurrent clients"); ax[1].set_ylabel("ms"); ax[1].legend()
    for a in ax:
        a.set_xscale("log", base=2); a.set_xticks(ws); a.set_xticklabels(ws)
        a.set_xlabel("concurrent clients (workers)"); a.set_ylim(bottom=0)
    fig.tight_layout()
    fig.savefig(OUT / "scaling.png")
    plt.close(fig)


if __name__ == "__main__":
    failover_chart()
    utilisation_chart()
    scaling_chart()
    print("charts ->", OUT)
