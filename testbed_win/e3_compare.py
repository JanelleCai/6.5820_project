"""e3 burst vs ramp: per-run summary table + an aligned comparison figure.

  python e3_compare.py runs/e3_results_2026-11-27     (from testbed_win/)
-> e3_summary.csv and burst_vs_ramp.png in that folder.
Times are aligned to the first viewer start (t = 0 here = t ~ 23 s in each run).
"""
import glob, json, os, sys
import numpy as np, pandas as pd, matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

root = sys.argv[1]
COL = {"burst": "#2a78d6", "ramp": "#eb6834"}
INK, INK2, GRID = "#1f1f1e", "#6b6a64", "#e4e3de"
rows, series = [], {"burst": [], "ramp": []}
for d in sorted(glob.glob(os.path.join(root, "e3_*_v*_r*"))):
    name = os.path.basename(d)
    kind = "burst" if name.startswith("e3_burst") else "ramp"
    t = pd.read_csv(os.path.join(d, "timeseries.csv"), index_col=0)
    ev = json.load(open(os.path.join(d, "events.json")))
    on = int(t.index[t["viewer_mbps"] > 1.0][0])
    g = t["streamer_goodput_mbps"]
    a = t.loc[on - 10: on + 40].copy(); a.index = a.index - on
    series[kind].append(a)

    def per(c, lo, hi, f):
        return f(t[c].loc[on + lo: on + hi])
    rows.append({
        "run": name.split("_2026")[0], "condition": kind,
        "stall_s_first20": int((g.loc[on: on + 19] < 3).sum()),
        "stall_s_last15": int((g.loc[on + 20: on + 34] < 3).sum()),
        "loss_pct_first20": per("streamer_loss_pct", 0, 19, np.mean),
        "loss_pct_last15": per("streamer_loss_pct", 20, 34, np.mean),
        "chat_p50_ms_first20": per("chat_rtt_p50", 0, 19, np.median),
        "chat_p50_ms_last15": per("chat_rtt_p50", 20, 34, np.median),
        "viewer_mbps_first20": per("viewer_mbps", 0, 19, np.mean),
        "viewer_mbps_last15": per("viewer_mbps", 20, 34, np.mean),
        # viewer_mbps is what the server sent; viewer_ap_mbps is what the AP delivered over the air
        "viewer_ap_mbps_first20": per("viewer_ap_mbps", 0, 19, np.mean) if "viewer_ap_mbps" in t else np.nan,
        "viewer_ap_mbps_last15": per("viewer_ap_mbps", 20, 34, np.mean) if "viewer_ap_mbps" in t else np.nan,
        "chan_busy_pct_last15": per("chan_busy_pct", 20, 34, np.mean),
        "streamer_drop_s": ev.get("streamer_drop"), "chat_drop_s": ev.get("chat_drop")})
tab = pd.DataFrame(rows)
tab.round(2).to_csv(os.path.join(root, "e3_summary.csv"), index=False)

panels = [("streamer_goodput_mbps", "Streamer goodput (Mbps)", False),
          ("chat_rtt_p50", "Streamer chat RTT, median (ms, log scale)", True),
          ("viewer_ap_mbps", "Viewer download, sent by AP (Mbps)", False)]
fig, axs = plt.subplots(len(panels), 1, figsize=(10, 8.2), sharex=True)
for ax, (col, title, log) in zip(axs, panels):
    ax.set_title(title, loc="left", fontsize=10.5, color=INK, pad=6)
    for s in ("top", "right"): ax.spines[s].set_visible(False)
    for s in ("left", "bottom"): ax.spines[s].set_color(GRID)
    ax.tick_params(colors=INK2, labelsize=8.5, length=0); ax.grid(axis="y", color=GRID, lw=0.8)
    for kind, runs in series.items():
        for a in runs:
            ax.plot(a.index, a[col], color=COL[kind], lw=0.8, alpha=0.3)
        med = pd.concat([a[col] for a in runs], axis=1).median(axis=1)
        ax.plot(med.index, med, color=COL[kind], lw=2.2, label=f"{kind} (median of {len(runs)})")
    ax.axvline(0, color=INK2, lw=1, ls=(0, (3, 3)))
    if log: ax.set_yscale("log")
    else: ax.set_ylim(bottom=0)
axs[0].axhline(6, color=INK2, lw=0.8, ls=(0, (1, 2)))
axs[0].legend(loc="lower left", fontsize=8.5, frameon=False, ncol=2)
axs[-1].axvspan(20, 34, color=INK2, alpha=0.08, lw=0)
axs[-1].annotate("both at full load (8 streams)", (20, 1), xycoords=("data", "axes fraction"),
                 xytext=(3, -12), textcoords="offset points", fontsize=8, color=INK2)
axs[-1].set_xlabel("seconds since the first viewer started", fontsize=9, color=INK2)
fig.suptitle("e3 at 8 streams: burst (all start at once) vs ramp (starts spread over 20 s)",
             x=0.01, ha="left", fontsize=12, color=INK)
fig.tight_layout(rect=(0, 0, 1, 0.96))
fig.savefig(os.path.join(root, "burst_vs_ramp.png"), dpi=150)
print(tab.groupby("condition")[[c for c in tab if c.endswith(("first20", "last15"))]].median().round(1).T.to_string())
