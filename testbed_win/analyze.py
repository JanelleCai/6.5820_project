#!/usr/bin/env python3
"""Turn the recordings of one or more runs into per-second tables and plots.

  python3 analyze.py runs/v4_burst                 # one run  -> timeline.png
  python3 analyze.py --sweep runs/v0 runs/v1 ...   # many runs -> sweep.png
  (optional) runs/<run>/roles.csv or ./roles.csv:  mac,role   role = streamer|viewer|chat

Traffic classes are separated by port (see run_server.sh):
  streamer upload  = packets TO   port 5201          (client -> server)
  viewer download  = packets FROM ports 5210-5229    (server -> viewer, iperf3 -R)
                     or packets from the server TO ports 5210-5229 (server -> phone running iperf3 -s)
  viewer_mbps is therefore what the server SENT (the wired side, before the WiFi hop).
  What arrived: viewer_ap_mbps (AP's bytes sent to viewer stations, ap_sta.csv) and, for runs
  that saved them, viewer_rx_mbps / viewer_rx_loss_pct (the viewers' own iperf3 reports,
  viewer<k>_<port>.json).
  chat             = UDP port 9999, RTT from chat.csv. The headline chat metrics use the
                     streamer's own probes (client "streamer"); viewer devices' probes are
                     reported separately (chat_viewers_*), since an idle viewer's WiFi power
                     saving adds 100s of ms that say nothing about the network.
All times come from the server laptop's clock, so no cross-device sync is needed.

Packets: server.pcap is boiled down to server_pkts.csv.gz (t, cls, key, bytes: everything
used here, timestamps exact) the first time it's read. That file is what gets committed;
pcaps are gitignored, and the analysis runs from server_pkts.csv.gz when the pcap is gone.

Requires: pip install dpkt pandas matplotlib
"""
import argparse, glob, json, os, re, socket, sys
from decimal import Decimal
import dpkt
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

STREAMER_PORT = 5201
VIEWER_PORTS = range(5210, 5230)
SERVER_IP = "172.16.42.42"     # the laptop; phone viewers receive FROM it on their own 5210+k
CHAT_PORT = 9999

# Colour follows the traffic class everywhere (validated categorical slots 1-3)
C = {"streamer": "#2a78d6", "viewer": "#eb6834", "chat": "#1baf7a"}
INK, INK2, GRID = "#1f1f1e", "#6b6a64", "#e4e3de"

# Drop-off rules (tune to your project's QoE targets)
STREAMER_FRAC = 0.90    # streamer goodput below 90% of its target rate ...
STREAMER_LOSS = 2.0     # ... or loss above 2% ...
SUSTAIN = 3             # ... for 3 consecutive seconds
CHAT_FACTOR = 2.0       # chat p50 RTT above 2x its pre-viewer baseline (and +20 ms)
STALL_FRAC = 0.5        # a "stall second": streamer goodput below 50% of its target rate


# ---------------------------------------------------------------- loading
def _safe_iter(rdr):
    it = iter(rdr)
    while True:
        try:
            yield next(it)
        except Exception:      # StopIteration or a half-written last packet
            return

def read_pcap(path):
    """-> DataFrame t, cls, key, bytes  (one row per packet)."""
    rows = []
    with open(path, "rb") as f:
        try:
            rdr = dpkt.pcap.Reader(f)
        except ValueError:
            f.seek(0); rdr = dpkt.pcapng.Reader(f)
        dl = rdr.datalink()
        for ts, buf in _safe_iter(rdr):
            try:
                ip = (dpkt.ethernet.Ethernet(buf).data if dl == dpkt.pcap.DLT_EN10MB
                      else dpkt.sll.SLL(buf).data if dl == 113 else dpkt.ip.IP(buf))
                if not isinstance(ip, dpkt.ip.IP):
                    continue
                l4 = ip.data
                if not isinstance(l4, (dpkt.udp.UDP, dpkt.tcp.TCP)):
                    continue
                sp, dp, n = l4.sport, l4.dport, ip.len
            except Exception:
                continue
            if dp == STREAMER_PORT:
                rows.append((ts, "streamer", socket.inet_ntoa(ip.src), n))
            elif sp in VIEWER_PORTS:
                rows.append((ts, "viewer", f"{socket.inet_ntoa(ip.dst)}:{sp}", n))
            elif dp in VIEWER_PORTS and socket.inet_ntoa(ip.src) == SERVER_IP:
                rows.append((ts, "viewer", f"{socket.inet_ntoa(ip.dst)}:{dp}", n))
            elif CHAT_PORT in (sp, dp):
                rows.append((ts, "chat", "", n))
    return pd.DataFrame(rows, columns=["t", "cls", "key", "bytes"])


PKTS = "server_pkts.csv.gz"

def read_packets(run):
    """server.pcap if present (refreshing server_pkts.csv.gz from it), else server_pkts.csv.gz."""
    pcap, pkts = os.path.join(run, "server.pcap"), os.path.join(run, PKTS)
    if os.path.exists(pcap):
        pk = read_pcap(pcap)
        pk.to_csv(pkts, index=False)                 # Decimal t is written exactly
        return pk
    return read_pkts_csv(pkts)

def read_pkts_csv(path):
    pk = pd.read_csv(path, dtype={"t": str, "cls": str, "key": str, "bytes": "int64"},
                     keep_default_na=False)
    pk["t"] = pk["t"].map(Decimal).astype(object)
    return pk


def read_streamer_json(path):
    """iperf3 server-side JSON (receiver) -> t, goodput_mbps, loss_pct, jitter_ms"""
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        return None
    txt = open(path, encoding="utf-8", errors="replace").read()
    dec, i, objs = json.JSONDecoder(), 0, []
    while i < len(txt):                      # file may hold several JSON objects
        txt_i = txt[i:].lstrip()
        if not txt_i: break
        o, n = dec.raw_decode(txt_i); objs.append(o); i = len(txt) - len(txt_i) + n
    rows = []
    for o in objs:
        t0 = o["start"]["timestamp"]["timesecs"]
        for iv in o.get("intervals", []):
            s = iv["sum"]
            rows.append((t0 + s["end"], s["bits_per_second"] / 1e6,
                         s.get("lost_percent", np.nan), s.get("jitter_ms", np.nan)))
    return pd.DataFrame(rows, columns=["t", "goodput_mbps", "loss_pct", "jitter_ms"])


_IV_TEXT = re.compile(r"\[\s*\d+\]\s+([\d.]+)-([\d.]+)\s+sec\s+\S+ \w?Bytes\s+([\d.]+) ([KMG]?)bits/sec"
                      r"(?:\s+[\d.]+ ms\s+(\d+)/(\d+))?")


def read_viewer_reports(run):
    """viewer<k>_<port>.json (saved by run_e2.py) -> {port: DataFrame start, mbps, lost, packets}
    giving what that viewer stream actually RECEIVED each second:
      agent viewers run iperf3 -R, so their own intervals are the receiver's;
      phones are the iperf3 server, so their receiver report is server_output_text
      (or server_output_json if the phone's server ran with --json)."""
    out = {}
    for path in glob.glob(os.path.join(run, "viewer*_*.json")):
        port = int(os.path.splitext(path)[0].rsplit("_", 1)[-1])
        try:
            o = json.load(open(path, encoding="utf-8"))
        except ValueError:
            continue
        rows = []
        if o.get("server_output_json") or not o["start"]["test_start"].get("reverse"):
            so = o.get("server_output_json")
            if so:
                for iv in so.get("intervals", []):
                    s = iv["sum"]
                    rows.append((s["start"], s["bits_per_second"] / 1e6, s.get("lost_packets"), s.get("packets")))
            for m in _IV_TEXT.finditer(o.get("server_output_text", "")):
                a, b = float(m[1]), float(m[2])
                if b - a > 1.5:                       # the end-of-test summary line
                    continue
                mbps = float(m[3]) * {"": 1e-6, "K": 1e-3, "M": 1, "G": 1e3}[m[4]]
                rows.append((a, mbps, m[5] and int(m[5]), m[6] and int(m[6])))
        else:
            for iv in o.get("intervals", []):
                s = iv["sum"]
                rows.append((s["start"], s["bits_per_second"] / 1e6, s.get("lost_packets"), s.get("packets")))
        if rows:
            out[port] = pd.DataFrame(rows, columns=["start", "mbps", "lost", "packets"]).astype(float)
    return out


def load_roles(run):
    for p in (os.path.join(run, "roles.csv"), "roles.csv"):
        if os.path.exists(p):
            r = pd.read_csv(p, encoding="utf-8-sig")
            return dict(zip(r["mac"].str.lower(), r["role"]))
    return {}


def per_second(run):
    """Build the 1-second table for one run."""
    meta = json.load(open(os.path.join(run, "meta.json")))
    pk = read_packets(run)
    t0 = np.floor(pk["t"].min()) if len(pk) else meta["start"]
    pk["s"] = np.floor(pk["t"] - t0).astype(int)
    thr = (pk.pivot_table(index="s", columns="cls", values="bytes", aggfunc="sum", fill_value=0)
             * 8 / 1e6)
    df = pd.DataFrame(index=pd.RangeIndex(0, int(pk["s"].max()) + 1 if len(pk) else 1, name="s"))
    for c in ("streamer", "viewer", "chat"):
        df[f"{c}_mbps"] = thr[c] if c in thr else 0.0
    df = df.fillna(0.0)
    df["viewer_flows"] = (pk[pk.cls == "viewer"].groupby("s")["key"].nunique()
                          .reindex(df.index, fill_value=0))

    # What the viewers received, from their own iperf3 reports. Their clocks aren't synced to
    # this laptop's, so each stream's interval 0 is placed at that port's first packet in
    # server.pcap (the server starts sending the moment the stream starts).
    vr = read_viewer_reports(run)
    if vr:
        parts = []
        for port, r in vr.items():
            first = pk.loc[(pk.cls == "viewer") & pk["key"].str.endswith(f":{port}"), "t"]
            if not len(first):
                continue
            r = r.copy()
            r["s"] = np.floor(float(first.min() - t0) + r["start"]).astype(int)   # pcap times are Decimal
            parts.append(r)
        if parts:
            r = pd.concat(parts).groupby("s")[["mbps", "lost", "packets"]].sum(min_count=1)
            df["viewer_rx_mbps"] = r["mbps"].reindex(df.index)
            if r["packets"].notna().any():          # UDP only: TCP reports no packet counts
                df["viewer_rx_lost"] = r["lost"].reindex(df.index)
                df["viewer_rx_packets"] = r["packets"].reindex(df.index)
                df["viewer_rx_loss_pct"] = (100 * df["viewer_rx_lost"] /
                                            df["viewer_rx_packets"].replace(0, np.nan))

    sj = read_streamer_json(os.path.join(run, "streamer_iperf.json"))
    if sj is not None and len(sj):
        sj["s"] = np.floor(sj["t"] - t0 - 0.5).astype(int)
        sj = sj.groupby("s").mean()
        for c in ("goodput_mbps", "loss_pct", "jitter_ms"):
            df[f"streamer_{c}"] = sj[c].reindex(df.index)

    cp = os.path.join(run, "chat.csv")
    if os.path.exists(cp):
        ch = pd.read_csv(cp)
        # Force numeric types. Anything that isn't a number becomes NaN (lost probe)
        # or is dropped (bad timestamp), instead of breaking the groupby.
        ch["t_send"] = pd.to_numeric(ch["t_send"], errors="coerce")
        ch["rtt_ms"] = pd.to_numeric(ch["rtt_ms"], errors="coerce")
        ch = ch.dropna(subset=["t_send"])
        if len(ch):
            ch["s"] = np.floor(ch["t_send"] - t0).astype(int)
            ch["is_streamer"] = ch["client"] == "streamer"
            if not ch["is_streamer"].any():     # no streamer client (e.g. e1_empty): use all probes
                ch["is_streamer"] = True
            for pre, c in (("chat", ch[ch["is_streamer"]]), ("chat_viewers", ch[~ch["is_streamer"]])):
                if not len(c):
                    continue
                g = c.groupby("s")["rtt_ms"]
                df[f"{pre}_rtt_p50"] = g.median().reindex(df.index)
                df[f"{pre}_rtt_p95"] = g.quantile(0.95).reindex(df.index)
                df[f"{pre}_loss_pct"] = (c["rtt_ms"].isna().groupby(c["s"]).mean() * 100).reindex(df.index)
            meta["_chat"] = ch                  # raw probes, for window percentiles in steady()

    sv = os.path.join(run, "ap_survey.csv")
    if os.path.exists(sv):
        # only require the columns used here: rx_ms is always blank on the Pineapple's driver
        a = pd.read_csv(sv).dropna(subset=["t", "active_ms", "busy_ms"])
        if len(a) > 1:
            d = a.diff().iloc[1:]
            busy = (d["busy_ms"] / d["active_ms"].replace(0, np.nan) * 100).clip(0, 100)
            s = np.floor(a["t"].iloc[1:] - t0).astype(int)
            df["chan_busy_pct"] = pd.Series(busy.values, index=s.values).groupby(level=0).mean().reindex(df.index)

    st = os.path.join(run, "ap_sta.csv")
    roles = load_roles(run)
    if os.path.exists(st) and roles:
        a = pd.read_csv(st)
        a["role"] = a["mac"].str.lower().map(roles)
        a = a.dropna(subset=["role"]).sort_values(["mac", "t"])
        for col in ("rx_bytes", "tx_bytes", "tx_retries"):
            a["d_" + col] = a.groupby("mac")[col].diff()
        # rough airtime: bytes / PHY rate (ignores preambles, ACKs, contention)
        a["air"] = (a["d_tx_bytes"] * 8 / (a["tx_bitrate_mbps"] * 1e6) +
                    a["d_rx_bytes"] * 8 / (a["rx_bitrate_mbps"] * 1e6)) * 100
        a["s"] = np.floor(a["t"] - t0).astype(int)
        air = a.pivot_table(index="s", columns="role", values="air", aggfunc="sum")
        for r in air.columns:
            df[f"airtime_{r}_pct"] = air[r].reindex(df.index)
        # What the AP actually sent over the air to the viewers. viewer_mbps (server.pcap) is
        # what the server offered on the wired side; for UDP the AP drops whatever the radio
        # can't carry, so only this one is "delivered". Checked against the viewers' own iperf3
        # receiver reports (e2, 2026-11-27): it reads ~4.5% above them (802.11/LLC headers).
        v = a[a["role"] == "viewer"].copy()
        if len(v):
            v["rate"] = v["d_tx_bytes"] * 8 / v.groupby("mac")["t"].diff() / 1e6
            per_mac = v.groupby(["s", "mac"])["rate"].mean()
            df["viewer_ap_mbps"] = per_mac.groupby(level=0).sum().reindex(df.index)
    return df, meta


# --------------------------------------------------------- drop-off detection
def first_sustained(mask, n=SUSTAIN):
    run = mask.astype(int).groupby((~mask).cumsum()).cumsum()
    hit = run[run >= n]
    return int(hit.index[0]) - n + 1 if len(hit) else None


def events(df, meta):
    ev = {}
    on = df.index[df["viewer_mbps"] > 1.0]
    ev["viewers_on"] = int(on[0]) if len(on) else None
    target = meta.get("streamer_mbps", 6)
    gp = df.get("streamer_goodput_mbps", df["streamer_mbps"])
    active = df.index >= (gp > 0.2 * target).idxmax() + 2      # skip ramp-up
    bad = ((gp < STREAMER_FRAC * target) |
           (df.get("streamer_loss_pct", pd.Series(0, index=df.index)) > STREAMER_LOSS)) & active
    bad &= df.index < df.index[gp > 0.2 * target].max() - 1  # skip ramp-down
    ev["streamer_drop"] = first_sustained(pd.Series(bad, index=df.index))
    if "chat_rtt_p50" in df:
        base_win = df.loc[: (ev["viewers_on"] or len(df)) - 1, "chat_rtt_p50"].dropna()
        base = base_win.median() if len(base_win) else df["chat_rtt_p50"].median()
        thr = max(CHAT_FACTOR * base, base + 20)
        ev["chat_baseline_ms"], ev["chat_threshold_ms"] = base, thr
        ev["chat_drop"] = first_sustained((df["chat_rtt_p50"] > thr) |
                                          (df.get("chat_loss_pct", 0) > 10))
    return ev


# ------------------------------------------------------------------ plotting
def style(ax, title):
    ax.set_title(title, loc="left", fontsize=10.5, color=INK, pad=6)
    for s in ("top", "right"): ax.spines[s].set_visible(False)
    for s in ("left", "bottom"): ax.spines[s].set_color(GRID)
    ax.tick_params(colors=INK2, labelsize=8.5, length=0)
    ax.grid(axis="y", color=GRID, lw=0.8); ax.set_axisbelow(True)


def vline(ax, x, label, top=False):
    if x is None: return
    ax.axvline(x, color=INK2, lw=1, ls=(0, (3, 3)))
    if top:
        ax.annotate(label, (x, 1), xycoords=("data", "axes fraction"), xytext=(3, 2),
                    textcoords="offset points", fontsize=8, color=INK, va="bottom")


def endlabel(ax, x, y, text, color):
    ax.annotate(text, (x, y), xytext=(4, 0), textcoords="offset points",
                fontsize=8.5, color=INK, va="center")
    ax.plot([x], [y], "o", ms=4, color=color)


def plot_timeline(df, meta, ev, out):
    has_air = any(c.startswith("airtime_") for c in df)
    n = 4 if ("chan_busy_pct" in df or has_air) else 3
    fig, axs = plt.subplots(n, 1, figsize=(10, 2.3 * n + 0.8), sharex=True)
    x = df.index.values
    target = meta.get("streamer_mbps", 6)
    gp = df.get("streamer_goodput_mbps", df["streamer_mbps"])

    ax = axs[0]; style(ax, "Throughput by class (Mbps)")
    ax.plot(x, gp, color=C["streamer"], lw=2, label="Streamer upload (goodput)")
    ax.plot(x, df["viewer_mbps"], color=C["viewer"], lw=1.2, ls=(0, (4, 2)),
            label="Viewer download, sent by server")
    if "viewer_ap_mbps" in df:
        ax.plot(x, df["viewer_ap_mbps"], color=C["viewer"], lw=2, label="Viewer download, sent by AP")
    if "viewer_rx_mbps" in df:
        ax.plot(x, df["viewer_rx_mbps"], color=C["viewer"], lw=1.2, ls=(0, (1, 1.5)),
                label="Viewer download, received (iperf3)")
    ax.axhline(target, color=C["streamer"], lw=1, ls=(0, (1, 2)))
    ax.annotate(f"streamer target {target} Mbps", (0, target), xytext=(2, 3),
                textcoords="offset points", fontsize=8, color=INK2)
    ax.legend(loc="upper right", fontsize=8, frameon=False, ncol=2)
    ax.set_ylim(bottom=0)

    ax = axs[1]; style(ax, "Streamer packet loss (%)")
    if "streamer_loss_pct" in df:
        ax.plot(x, df["streamer_loss_pct"], color=C["streamer"], lw=2)
    ax.axhline(STREAMER_LOSS, color=INK2, lw=0.8, ls=(0, (1, 2)))
    ax.set_ylim(bottom=0)

    ax = axs[2]; style(ax, "Chat message round-trip time, streamer's probes (ms, log scale)")
    if "chat_viewers_rtt_p50" in df:
        ax.plot(x, df["chat_viewers_rtt_p50"], color=INK2, lw=1, alpha=0.6,
                label="viewer devices' median")
    if "chat_rtt_p50" in df:
        ax.plot(x, df["chat_rtt_p50"], color=C["chat"], lw=2, label="median")
        ax.plot(x, df["chat_rtt_p95"], color=C["chat"], lw=1, ls=(0, (4, 2)), label="95th pct")
        lost = df.index[df.get("chat_loss_pct", pd.Series(0, index=df.index)) > 0]
        if len(lost):
            ax.plot(lost, [df["chat_rtt_p95"].max() * 1.3] * len(lost), "x", ms=5,
                    color=INK, label="probes lost")
        ax.set_yscale("log")
        ax.legend(loc="upper left", fontsize=8, frameon=False, ncol=4)

    if n == 4:
        ax = axs[3]; style(ax, "Channel airtime (% of each second)")
        for lo, hi, lab in ((30, 84, "moderate"), (84, 100, "high")):
            ax.axhspan(lo, hi, color=INK2, alpha=0.06 if lab == "moderate" else 0.12, lw=0)
            ax.annotate(f"{lab} congestion (Jardosh)", (0, hi), xytext=(2, -10),
                        textcoords="offset points", fontsize=7.5, color=INK2)
        if "chan_busy_pct" in df:
            ax.plot(x, df["chan_busy_pct"], color=INK, lw=2, label="channel busy (AP survey)")
        for r in ("streamer", "viewer", "chat"):
            if f"airtime_{r}_pct" in df:
                ax.plot(x, df[f"airtime_{r}_pct"], color=C[r], lw=1.2, ls=(0, (4, 2)),
                        label=f"{r} stations (est.)")
        ax.set_ylim(0, 100); ax.legend(loc="upper right", fontsize=8, frameon=False, ncol=2)

    axs[0].set_ylim(0, max(gp.max(), df["viewer_mbps"].max(), target) * 1.3)
    for ax in axs:
        vline(ax, ev.get("viewers_on"), "")
        for key in ("streamer_drop", "chat_drop"):
            if ev.get(key) is not None:
                ax.axvline(ev[key], color=C[key.split("_")[0]], lw=1.2, alpha=0.8)
    fmt = lambda k: "—" if ev.get(k) is None else f"{ev[k]} s"
    sub = (f"viewers start (dashed): {fmt('viewers_on')}    ·    streamer degrades (blue line): "
           f"{fmt('streamer_drop')}    ·    chat degrades (green line): {fmt('chat_drop')}")
    axs[-1].set_xlabel("seconds since capture start", fontsize=9, color=INK2)
    fig.suptitle(f"Run: {meta.get('run')}  ·  {meta.get('viewer_streams', '?')} viewer streams",
                 x=0.01, y=0.995, ha="left", fontsize=12, color=INK)
    fig.text(0.01, 0.965, sub, fontsize=8.5, color=INK2, ha="left")
    fig.tight_layout(rect=(0, 0, 1, 0.955))
    fig.savefig(out, dpi=150); plt.close(fig)


def steady(df, ev, meta):
    """Summary over the loaded part of the run (viewers on +5 s .. streamer end -3 s)."""
    target = meta.get("streamer_mbps", 6)
    gp = df.get("streamer_goodput_mbps", df["streamer_mbps"])
    on = gp > 0.2 * target
    start = (ev.get("viewers_on") or on.idxmax()) + 5
    end = on[on].index.max() - 3
    w = df.loc[start:end]
    if len(w) < 3: w = df[on]
    wgp = w.get("streamer_goodput_mbps", w["streamer_mbps"])
    has_loss = "streamer_loss_pct" in w
    out = {"viewer_streams": meta.get("viewer_streams"),
           "streamer_goodput_pct": 100 * wgp.mean() / target,
           "streamer_loss_pct": w["streamer_loss_pct"].mean() if has_loss else np.nan,
           "streamer_loss_max_1s": w["streamer_loss_pct"].max() if has_loss else np.nan,
           "streamer_stall_s": int((wgp < STALL_FRAC * target).sum()),
           "viewer_mbps": w["viewer_mbps"].mean(),
           "viewer_ap_mbps": w["viewer_ap_mbps"].mean() if "viewer_ap_mbps" in w else np.nan,
           "viewer_rx_mbps": w["viewer_rx_mbps"].mean() if "viewer_rx_mbps" in w else np.nan,
           "viewer_rx_loss_pct": (100 * w["viewer_rx_lost"].sum() / w["viewer_rx_packets"].sum()
                                  if "viewer_rx_packets" in w and w["viewer_rx_packets"].sum() else np.nan),
           "chan_busy_pct": w["chan_busy_pct"].mean() if "chan_busy_pct" in w else np.nan}
    # chat percentiles over the raw probes in the window: a per-second p95 of ~5 probes is
    # really a max, so a median of those would misstate the tail
    ch = meta.get("_chat")
    if ch is not None and len(w):
        cw = ch[(ch["s"] >= w.index.min()) & (ch["s"] <= w.index.max())]
        for pre, c in (("chat", cw[cw["is_streamer"]]), ("chat_viewers", cw[~cw["is_streamer"]])):
            r = c["rtt_ms"]
            out[f"{pre}_rtt_p50"] = r.median() if r.notna().any() else np.nan
            out[f"{pre}_rtt_p95"] = r.quantile(0.95) if r.notna().any() else np.nan
            out[f"{pre}_loss_pct"] = r.isna().mean() * 100 if len(r) else np.nan
    return out


def plot_sweep(tab, out):
    """One faint point per run; the line joins the per-level medians (repeats share a level)."""
    tab = tab.sort_values("viewer_streams")
    med = tab.groupby("viewer_streams").median(numeric_only=True)
    lv = med.index.values
    knee = med[(med.streamer_goodput_pct < STREAMER_FRAC * 100) |
               (med.streamer_loss_pct > STREAMER_LOSS)].index
    knee = knee[0] if len(knee) else None
    panels = [("streamer_goodput_pct", "Streamer goodput (% of target)", C["streamer"]),
              ("streamer_loss_pct", "Streamer packet loss (%)", C["streamer"]),
              ("streamer_stall_s", f"Streamer stall seconds (< {STALL_FRAC:.0%} of target)", C["streamer"]),
              ("chat_rtt_p50", "Streamer chat RTT (ms): median, 95th pct (dashed)", C["chat"]),
              ("viewer_mbps", "Viewer download (Mbps): sent by AP, by server (dashed)", C["viewer"])]
    if tab["chan_busy_pct"].notna().any():
        panels.append(("chan_busy_pct", "Channel busy (%)", INK))
    ncol = 3
    nrow = -(-len(panels) // ncol)
    fig, axs = plt.subplots(nrow, ncol, figsize=(4.4 * ncol, 3.3 * nrow), squeeze=False)
    axs = axs.ravel()
    for ax, (col, title, color) in zip(axs, panels):
        style(ax, title)
        if col not in tab:
            continue
        ax.plot(tab["viewer_streams"], tab[col], "o", ms=4, color=color, alpha=0.4, mew=0)
        ax.plot(lv, med[col], color=color, lw=2, marker="o", ms=6, mec="white", mew=1.5)
        if col == "chat_rtt_p50" and "chat_rtt_p95" in tab:
            ax.plot(tab["viewer_streams"], tab["chat_rtt_p95"], "^", ms=4, color=color, alpha=0.3, mew=0)
            ax.plot(lv, med["chat_rtt_p95"], color=color, lw=1.2, ls=(0, (4, 2)),
                    marker="^", ms=5, mec="white", mew=1)
            ax.set_yscale("log")
        elif col == "viewer_mbps" and tab.get("viewer_ap_mbps", pd.Series(dtype=float)).notna().any():
            # solid = delivered over the air; the offered (server) line goes dashed
            ax.lines[-1].set_linestyle((0, (4, 2))); ax.lines[-1].set_linewidth(1.2)
            ax.plot(tab["viewer_streams"], tab["viewer_ap_mbps"], "s", ms=4, color=color, alpha=0.4, mew=0)
            ax.plot(lv, med["viewer_ap_mbps"], color=color, lw=2, marker="s", ms=6, mec="white", mew=1.5)
            ax.set_ylim(bottom=0)
        elif col == "streamer_goodput_pct":
            ax.axhline(STREAMER_FRAC * 100, color=INK2, lw=0.8, ls=(0, (1, 2)))
            ax.set_ylim(0, 110)
        elif col == "streamer_loss_pct":
            ax.axhline(STREAMER_LOSS, color=INK2, lw=0.8, ls=(0, (1, 2)))
            ax.set_ylim(bottom=0)
        else:
            ax.set_ylim(bottom=0)
        if knee is not None:
            ax.axvline(knee, color=INK2, lw=1, ls=(0, (3, 3)))
        ax.set_xlabel("viewer download streams", fontsize=8.5, color=INK2)
        ax.set_xticks(lv)
    for ax in axs[len(panels):]:
        ax.set_visible(False)
    if knee is not None:
        axs[0].annotate(f"drop-off at {knee} streams", (knee, 8), xytext=(4, 0),
                        textcoords="offset points", fontsize=8, color=INK)
    fig.suptitle(f"Load sweep: steady-state metrics ({len(tab)} runs; faint = one run, "
                 "line = median per level)", x=0.01, ha="left", fontsize=12, color=INK)
    fig.tight_layout(rect=(0, 0, 1, 0.94))
    fig.savefig(out, dpi=150); plt.close(fig)


# ---------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("runs", nargs="+")
    ap.add_argument("--sweep", action="store_true", help="also build sweep.png across runs")
    ap.add_argument("--out", default=".", help="where sweep.png / sweep.csv go")
    a = ap.parse_args()
    runs = sorted({r for p in a.runs for r in glob.glob(p)
                   if os.path.exists(os.path.join(r, "meta.json"))})
    summary = []
    for run in runs:
        df, meta = per_second(run)
        ev = events(df, meta)
        df.to_csv(os.path.join(run, "timeseries.csv"))
        json.dump({k: (None if v is None else float(v)) for k, v in ev.items()},
                  open(os.path.join(run, "events.json"), "w"), indent=1)
        plot_timeline(df, meta, ev, os.path.join(run, "timeline.png"))
        s = steady(df, ev, meta); 
        s["run"] = os.path.basename(os.path.normpath(run))
        summary.append(s)
        print(f"{run}: viewers_on={ev.get('viewers_on')}s streamer_drop={ev.get('streamer_drop')}s "
              f"chat_drop={ev.get('chat_drop')}s -> {run}/timeline.png")
    if a.sweep and len(summary) > 1:
        tab = pd.DataFrame(summary)
        tab.to_csv(os.path.join(a.out, "sweep.csv"), index=False)
        plot_sweep(tab, os.path.join(a.out, "sweep.png"))
        print(f"sweep -> {a.out}/sweep.png")


if __name__ == "__main__":
    main()
