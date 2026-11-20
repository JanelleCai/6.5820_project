#!/usr/bin/env python3
"""Plot results written by upload_test.py.

    python single_device_test\\plot_upload.py                  # every run in results/upload/
    python single_device_test\\plot_upload.py --match sweep    # only runs whose path contains "sweep"

Writes PNGs to <runs-dir>/plots (default results/upload/plots):
  sweep_<label>.png     for labels with 2+ different target rates: throughput & goodput,
                        loss %, and jitter against the rate the phone was asked to send
  timelines/<batch>/<run>.png  per run: goodput, loss % and jitter for each second
"""
import argparse, glob, json, os, sys
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import FixedLocator, NullLocator

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from plot_download import SERIES, SURFACE, INK, INK2, GRID, find_run_dirs, timeline_path  # shared style

THR, GOOD = SERIES[0], SERIES[1]   # blue = throughput (sent), orange = goodput (arrived)


def load_runs(runs_dir, match):
    runs = []
    for name, d in find_run_dirs(runs_dir, match):
        sm, iv = os.path.join(d, "summary.json"), os.path.join(d, "intervals.csv")
        if not (os.path.exists(sm) and os.path.exists(iv)):
            print(f"skip {name}: no results (failed run)")
            continue
        with open(sm) as f:
            s = json.load(f)
        apf = os.path.join(d, "ap_link.csv")
        runs.append({"id": name, "label": s.get("label", "?"), "s": s, "iv": pd.read_csv(iv),
                     "ap": pd.read_csv(apf) if os.path.exists(apf) else None})
    return runs


def strip(ax, xs, ys, color, marker, label, filled=True, dx=0.0):
    """Per-run dots plus a line through the per-rate means."""
    xs, ys = np.asarray(xs, float), np.asarray(ys, float)
    ax.scatter(xs * (1 + dx), ys, s=44, marker=marker, zorder=3,
               facecolors=color if filled else SURFACE, edgecolors=color if not filled else SURFACE,
               linewidths=1.6 if not filled else 0.8, label=label)
    ux = np.unique(xs)
    means = [np.nanmean(ys[xs == x]) for x in ux]
    ax.plot(ux * (1 + dx), means, color=color, linewidth=2, zorder=2)
    return ux, means


def plot_sweep(runs, label, out):
    rs = [r for r in runs if r["label"] == label and r["s"].get("target_mbps")]
    tgt = [r["s"]["target_mbps"] for r in rs]
    if len(set(tgt)) < 2:
        return None
    col = lambda k: [r["s"].get(k) if r["s"].get(k) is not None else np.nan for r in rs]
    ticks = sorted(set(tgt))

    fig, (a1, a2, a3) = plt.subplots(3, 1, figsize=(8, 10), sharex=True,
                                     gridspec_kw=dict(height_ratios=[1.6, 1, 1]))
    ref = np.geomspace(min(ticks), max(ticks), 200)
    a1.plot(ref, ref, color=INK2, linewidth=1, linestyle="--", zorder=1)
    a1.annotate("sent = asked", xy=(ticks[-1], ticks[-1]), xytext=(-8, 0), textcoords="offset points",
                ha="right", va="center", fontsize=9, color=INK2)
    ux, m_thr = strip(a1, tgt, col("throughput_mbps"), THR, "o", "throughput (phone sent)", filled=False, dx=-0.03)
    _, m_good = strip(a1, tgt, col("goodput_mbps"), GOOD, "o", "goodput (arrived)", dx=0.03)
    best = int(np.nanargmax(m_good))
    a1.annotate(f"peak {m_good[best]:.1f} Mbps", xy=(ux[best], m_good[best]), xytext=(0, -22),
                textcoords="offset points", ha="center", fontsize=9, color=INK)
    a1.set_ylabel("Mbps")
    a1.set_ylim(0, max(ticks) * 1.05)
    a1.set_title(f"Upload rate sweep ({label}): what the phone sent and what arrived")
    a1.legend(loc="upper left", fontsize=9, title="each dot = one run; line = mean per rate",
              title_fontsize=8.5, alignment="left")

    strip(a2, tgt, col("loss_pct"), GOOD, "o", None)
    a2.set_ylabel("Packet loss (%)")
    a2.set_ylim(bottom=0)
    a2.set_title("Packet loss")

    strip(a3, tgt, col("jitter_ms"), GOOD, "o", None)
    a3.set_ylabel("Jitter (ms)")
    a3.set_ylim(bottom=0)
    a3.set_title("Jitter (iperf3's end-of-run value)")
    a3.set_xscale("log", base=2)
    a3.xaxis.set_major_locator(FixedLocator(ticks))
    a3.xaxis.set_minor_locator(NullLocator())
    a3.set_xticklabels([f"{t:g}" for t in ticks])
    a3.set_xlabel("Rate the phone was asked to send, -b (Mbps, log scale)")

    fig.tight_layout()
    path = os.path.join(out, f"sweep_{label}.png")
    fig.savefig(path, dpi=150)
    plt.close(fig)
    return path


def plot_timeline(run, out):
    s, iv = run["s"], run["iv"]
    iv = iv[(iv["t_end_s"] - iv["t_start_s"]) > 0.5]  # drop trailing partial second
    mid = (iv["t_start_s"] + iv["t_end_s"]) / 2
    udp = s.get("protocol") == "UDP"
    ap = run.get("ap")
    has_ap = ap is not None and ap["rx_bitrate_mbps"].notna().any()
    n = (3 if udp else 1) + (1 if has_ap else 0)
    fig, axes = plt.subplots(n, 1, figsize=(9, 2.7 * n + 0.4), sharex=True, squeeze=False)

    a = axes[0, 0]
    if s.get("target_mbps"):
        a.axhline(s["target_mbps"], color=INK2, linewidth=1, linestyle="--")
        a.annotate(f"asked for {s['target_mbps']:g} Mbps", xy=(1, s["target_mbps"]),
                   xycoords=("axes fraction", "data"), xytext=(0, 4), textcoords="offset points",
                   ha="right", fontsize=9, color=INK2)
    a.plot(mid, iv["goodput_mbps"], color=GOOD, marker="o", markersize=4)
    a.set_ylim(0, max(iv["goodput_mbps"].max(), s.get("target_mbps") or 0) * 1.15)
    a.set_ylabel("Goodput (Mbps)")
    a.set_title(f"Upload goodput per second ({run['id']}), mean {s.get('goodput_mbps')} Mbps")

    if udp:
        a = axes[1, 0]
        a.bar(mid, iv["loss_pct"], width=0.7, color=GOOD)
        a.set_ylabel("Loss (%)")
        a.set_ylim(0, max(iv["loss_pct"].max() * 1.3, 0.1))
        a.set_title(f"Packet loss per second: {s.get('packets_lost')} of {s.get('packets_sent')} "
                    f"packets lost overall ({s.get('loss_pct')}%)")
        a = axes[2, 0]
        a.plot(mid, iv["jitter_ms"], color=GOOD, marker="o", markersize=4)
        a.set_ylim(bottom=0)
        a.set_ylabel("Jitter (ms)")
        a.set_title(f"Jitter per second (end of run {s.get('jitter_ms')} ms)")
    if has_ap:
        a = axes[-1, 0]
        a.axvspan(0, s.get("duration_s") or mid.max(), color=GOOD, alpha=0.07, linewidth=0)
        a.step(ap["t_rel_s"], ap["rx_bitrate_mbps"], where="post", color=THR)
        a.plot(mid, iv["goodput_mbps"], color=GOOD, linewidth=1.5, linestyle="--")
        a.annotate("Wi-Fi link rate (PHY)", xy=(ap["t_rel_s"].iloc[0], ap["rx_bitrate_mbps"].iloc[0]),
                   xytext=(0, 6), textcoords="offset points", fontsize=9, color=INK2)
        a.annotate("goodput", xy=(mid.iloc[-1], iv["goodput_mbps"].iloc[-1]), xytext=(4, -12),
                   textcoords="offset points", fontsize=9, color=INK2)
        a.set_ylim(0, max(ap["rx_bitrate_mbps"].max(), iv["goodput_mbps"].max()) * 1.2)
        a.set_ylabel("Mbps")
        a.set_title(f"Phone -> Pineapple link rate (shaded = upload running); "
                    f"signal {s.get('ap_signal_dbm')} dBm, median MCS {s.get('ap_rx_mcs_median')}")
    axes[-1, 0].set_xlabel("Time since upload started (s)")

    fig.tight_layout()
    path = timeline_path(out, run["id"])
    fig.savefig(path, dpi=150)
    plt.close(fig)
    return path


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--runs-dir", default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                       "results", "upload"))
    ap.add_argument("--match")
    ap.add_argument("--out")
    args = ap.parse_args()
    out = args.out or os.path.join(args.runs_dir, "plots")
    os.makedirs(out, exist_ok=True)
    runs = load_runs(args.runs_dir, args.match)
    if not runs:
        sys.exit(f"no completed runs in {args.runs_dir}")
    print(f"{len(runs)} runs")
    for lab in sorted({r["label"] for r in runs}):
        p = plot_sweep(runs, lab, out)
        if p:
            print("  wrote", p)
    for r in runs:
        print("  wrote", plot_timeline(r, out))


if __name__ == "__main__":
    main()
