#!/usr/bin/env python3
"""Plot results written by download_test.py.

    python single_device_test\\plot_download.py                    # every run in results/download/
    python single_device_test\\plot_download.py --match baseline   # only runs whose path contains "baseline"

Writes PNGs to <runs-dir>/plots (default results/download/plots):
  timelines/<batch>/<run>.png  per run: throughput each second (top) and ping RTT over time (bottom)
  overview.png           all runs side by side: throughput per second, and idle vs loaded RTT
  cdf.png                distributions pooled by label: throughput, and idle vs loaded RTT

Runs that failed (no throughput.csv, e.g. "unable to receive parameters from client") are skipped.
Requires: pip install pandas matplotlib
"""
import argparse, glob, json, os, sys
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

# --- palette (reference categorical order; validated light-mode steps) ---------------------
SERIES = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948"]
IDLE, LOADED = SERIES[0], SERIES[1]          # blue = idle, orange = under load (fixed everywhere)
TRANSITION = "#a3a29c"                       # neutral gray for ramp-up/ramp-down pings
SURFACE, INK, INK2, GRID = "#fcfcfb", "#0b0b0b", "#52514e", "#e4e3df"

plt.rcParams.update({
    "figure.facecolor": SURFACE, "axes.facecolor": SURFACE, "savefig.facecolor": SURFACE,
    "axes.edgecolor": GRID, "axes.labelcolor": INK2, "xtick.color": INK2, "ytick.color": INK2,
    "text.color": INK, "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.8,
    "axes.spines.top": False, "axes.spines.right": False, "axes.axisbelow": True,
    "font.size": 10, "axes.titlesize": 11, "axes.titleweight": "bold", "axes.titlelocation": "left",
    "legend.frameon": False, "lines.linewidth": 2,
})



def find_run_dirs(runs_dir, match=None):
    """Yield (run_id, path) for every run folder (one holding iperf_server.json), skipping plots/."""
    for root, dirs, files in os.walk(runs_dir):
        dirs[:] = sorted(d for d in dirs if d != "plots")
        if "iperf_server.json" in files:
            rid = os.path.relpath(root, runs_dir).replace(os.sep, "/")
            if not match or match in rid:
                yield rid, root


def timeline_path(out_dir, run_id):
    """plots/timelines/<batch>/<run>.png"""
    p = os.path.join(out_dir, "timelines", *run_id.split("/")) + ".png"
    os.makedirs(os.path.dirname(p), exist_ok=True)
    return p


def load_runs(runs_dir, match):
    runs = []
    for name, d in find_run_dirs(runs_dir, match):
        tp_path, sm_path = os.path.join(d, "throughput.csv"), os.path.join(d, "summary.json")
        if not (os.path.exists(tp_path) and os.path.exists(sm_path)):
            print(f"skip {name}: no results (failed run)")
            continue
        with open(sm_path) as f:
            summary = json.load(f)
        ping_path = os.path.join(d, "ping.csv")
        runs.append({
            "id": name, "label": summary.get("label", "?"), "summary": summary,
            "tp": pd.read_csv(tp_path),
            "ping": pd.read_csv(ping_path) if os.path.exists(ping_path) else None,
        })
    return runs


def short_name(run):
    # "2026-11-20_00-07-50_baseline/run1" -> "00:07:50 run1" (batch start time + run)
    batch, _, rn = run["id"].partition("/")
    return f"{batch[11:19].replace('-', ':')} {rn}" if len(batch) >= 19 else run["id"]


# ---------------------------------------------------------------- per-run timeline
def plot_timeline(run, out_dir):
    s, tp, ping = run["summary"], run["tp"], run["ping"]
    has_ping = ping is not None and ping["rtt_ms"].notna().any()
    fig, axes = plt.subplots(2 if has_ping else 1, 1, figsize=(9, 6 if has_ping else 3.4),
                             sharex=True, squeeze=False)
    ax = axes[0, 0]
    mid = (tp["t_start_s"] + tp["t_end_s"]) / 2
    ax.plot(mid, tp["mbps"], color=SERIES[0], marker="o", markersize=4)
    ax.axhline(s["mean_mbps"], color=INK2, linewidth=1, linestyle="--")
    ax.annotate(f"mean {s['mean_mbps']:.1f} Mbps", xy=(1, s["mean_mbps"]), xycoords=("axes fraction", "data"),
                xytext=(0, 4), textcoords="offset points", color=INK2, fontsize=9, ha="right",
                bbox=dict(boxstyle="square,pad=0.15", fc=SURFACE, ec="none"))
    ax.set_ylim(0, max(tp["mbps"].max() * 1.15, 1))
    ax.set_ylabel("Throughput (Mbps)")
    ax.set_title(f"Download throughput per second ({run['id']})")

    if has_ping:
        ax = axes[1, 0]
        dur = s.get("duration_s") or tp["t_end_s"].max()
        ax.axvspan(0, dur, color=LOADED, alpha=0.07, linewidth=0, label="download running")
        ok = ping[ping["rtt_ms"].notna()]
        for phase, color, lab in [("idle", IDLE, "idle"), ("loaded", LOADED, "under load"),
                                  ("transition", TRANSITION, "ramp up/down")]:
            p = ok[ok["phase"] == phase]
            if len(p):
                ax.scatter(p["t_rel_s"], p["rtt_ms"], s=18, color=color, label=lab,
                           edgecolors=SURFACE, linewidths=0.6, zorder=3)
        lost = ping[ping["rtt_ms"].isna()]
        if len(lost):
            ax.scatter(lost["t_rel_s"], np.full(len(lost), ok["rtt_ms"].max() * 1.3 if len(ok) else 1),
                       marker="x", s=30, color=INK, linewidths=1.2, label=f"lost ({len(lost)})", zorder=3)
        ax.set_yscale("log")
        ax.set_ylabel("Ping RTT to phone (ms, log scale)")
        ax.set_xlabel("Time since download started (s)")
        ax.set_title(f"Latency: idle median {s.get('idle_rtt_median_ms')} ms, "
                     f"loaded median {s.get('loaded_rtt_median_ms')} ms, p95 {s.get('loaded_rtt_p95_ms')} ms")
        ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.24), ncol=5, fontsize=9)
    else:
        axes[0, 0].set_xlabel("Time since download started (s)")

    fig.tight_layout()
    path = timeline_path(out_dir, run["id"])
    fig.savefig(path, dpi=150)
    plt.close(fig)
    return path


# ---------------------------------------------------------------- overview across runs
def plot_overview(runs, out_dir):
    names = [short_name(r) for r in runs]
    labels = sorted({r["label"] for r in runs})
    multi_label = len(labels) > 1
    x = np.arange(len(runs))
    rng = np.random.default_rng(0)

    fig, (a1, a2) = plt.subplots(2, 1, figsize=(max(6, 1.3 * len(runs) + 3), 7.5), sharex=True)

    # throughput: per-second dots + box, mean as a bar tick
    data = [r["tp"]["mbps"].values for r in runs]
    a1.boxplot(data, positions=x, widths=0.45, showfliers=False, patch_artist=True,
               boxprops=dict(facecolor=SURFACE, edgecolor=INK2), medianprops=dict(color=INK2),
               whiskerprops=dict(color=INK2), capprops=dict(color=INK2))
    for i, (r, vals) in enumerate(zip(runs, data)):
        color = SERIES[labels.index(r["label"]) % len(SERIES)] if multi_label else SERIES[0]
        a1.scatter(i + rng.uniform(-0.15, 0.15, len(vals)), vals, s=22, color=color,
                   alpha=0.75, edgecolors=SURFACE, linewidths=0.6, zorder=3)
        m = r["summary"]["mean_mbps"]
        a1.text(i, 1.0, f"{m:.1f}", transform=a1.get_xaxis_transform(), ha="center", va="bottom",
                fontsize=9, color=INK)
    a1.set_ylim(0, max(np.concatenate(data).max() * 1.15, 1))
    a1.set_ylabel("Throughput per second (Mbps)")
    a1.set_title("Throughput per run (number on top = mean)", pad=16)
    a1.text(0, -0.02, "dots = 1 s intervals, box = middle 50%, line = median", transform=a1.transAxes,
            ha="left", va="top", fontsize=8.5, color=INK2)
    if multi_label:
        for k, lab in enumerate(labels):
            a1.scatter([], [], s=22, color=SERIES[k % len(SERIES)], label=lab)
        a1.legend(loc="lower right", fontsize=9)

    # latency: idle vs loaded boxes side by side
    have_ping = False
    for i, r in enumerate(runs):
        p = r["ping"]
        if p is None:
            continue
        for off, phase, color in [(-0.18, "idle", IDLE), (0.18, "loaded", LOADED)]:
            vals = p.loc[(p["phase"] == phase) & p["rtt_ms"].notna(), "rtt_ms"].values
            if len(vals) == 0:
                continue
            have_ping = True
            a2.boxplot([vals], positions=[i + off], widths=0.3, showfliers=False, patch_artist=True,
                       boxprops=dict(facecolor=color, edgecolor=color, alpha=0.25),
                       medianprops=dict(color=color, linewidth=2),
                       whiskerprops=dict(color=color), capprops=dict(color=color))
            a2.scatter(i + off + rng.uniform(-0.08, 0.08, len(vals)), vals, s=10, color=color,
                       alpha=0.6, linewidths=0, zorder=3)
    if have_ping:
        a2.set_yscale("log")
        a2.scatter([], [], s=22, color=IDLE, label="idle (before/after)")
        a2.scatter([], [], s=22, color=LOADED, label="during download")
        a2.legend(loc="upper left", ncol=2, fontsize=9)
    a2.set_ylabel("Ping RTT to phone (ms, log scale)")
    a2.set_title("Latency at idle vs under load")
    a2.set_xticks(x)
    a2.set_xticklabels([f"{n}\n{r['label']}" if multi_label else n for n, r in zip(names, runs)])
    a2.set_xlabel("Run (batch start time and run number)")

    fig.tight_layout()
    path = os.path.join(out_dir, "overview.png")
    fig.savefig(path, dpi=150)
    plt.close(fig)
    return path


# ---------------------------------------------------------------- CDFs pooled by label
def ecdf(vals):
    v = np.sort(np.asarray(vals))
    return v, np.arange(1, len(v) + 1) / len(v)


def plot_cdf(runs, out_dir):
    labels = sorted({r["label"] for r in runs})
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(11, 4.2))

    for k, lab in enumerate(labels):
        vals = np.concatenate([r["tp"]["mbps"].values for r in runs if r["label"] == lab])
        v, y = ecdf(vals)
        n = sum(r["label"] == lab for r in runs)
        a1.step(v, y, where="post", color=SERIES[k % len(SERIES)], label=f"{lab} ({n} runs)")
    a1.set_xlim(left=0)
    a1.set_ylim(0, 1)
    a1.set_xlabel("Throughput per second (Mbps)")
    a1.set_ylabel("Fraction of 1 s intervals ≤ x")
    a1.set_title("Throughput distribution")
    a1.legend(loc="lower right", fontsize=9)

    styles = ["-", "--", ":", "-."]
    any_ping = False
    for k, lab in enumerate(labels):
        pings = [r["ping"] for r in runs if r["label"] == lab and r["ping"] is not None]
        if not pings:
            continue
        p = pd.concat(pings)
        for phase, color, name in [("idle", IDLE, "idle"), ("loaded", LOADED, "under load")]:
            vals = p.loc[(p["phase"] == phase) & p["rtt_ms"].notna(), "rtt_ms"]
            if len(vals):
                any_ping = True
                v, y = ecdf(vals)
                tag = f"{name} ({lab})" if len(labels) > 1 else name
                a2.step(v, y, where="post", color=color, linestyle=styles[k % len(styles)], label=tag)
    if any_ping:
        a2.set_xscale("log")
        a2.set_ylim(0, 1)
        a2.legend(loc="lower right", fontsize=9)
    a2.set_xlabel("Ping RTT to phone (ms, log scale)")
    a2.set_ylabel("Fraction of pings ≤ x")
    a2.set_title("Latency distribution, all runs pooled")

    fig.tight_layout()
    path = os.path.join(out_dir, "cdf.png")
    fig.savefig(path, dpi=150)
    plt.close(fig)
    return path


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--runs-dir", default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                       "results", "download"))
    ap.add_argument("--match", help="only include runs whose <batch>/<run> path contains this text")
    ap.add_argument("--out", help="output folder (default <runs-dir>/plots)")
    args = ap.parse_args()

    out = args.out or os.path.join(args.runs_dir, "plots")
    os.makedirs(out, exist_ok=True)
    runs = load_runs(args.runs_dir, args.match)
    if not runs:
        sys.exit(f"no completed runs found in {args.runs_dir}")
    print(f"{len(runs)} runs")
    for r in runs:
        print("  wrote", plot_timeline(r, out))
    print("  wrote", plot_overview(runs, out))
    print("  wrote", plot_cdf(runs, out))


if __name__ == "__main__":
    main()
