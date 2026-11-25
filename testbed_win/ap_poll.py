#!/usr/bin/env python3
"""Poll the Pineapple once a second over SSH and log radio / queue counters.

Runs on the SERVER laptop; every sample is stamped with the server laptop's
clock when it arrives, so it lines up with the capture and the other logs.

  python3 ap_poll.py --out runs/<run> [--host root@172.16.42.1] [--iface wlan0]

Writes (all counters are cumulative; analyze.py takes per-second deltas):
  ap_survey.csv  t, active_ms, busy_ms, rx_ms, tx_ms         (channel in use)
  ap_sta.csv     t, mac, rx_bytes, tx_bytes, tx_retries, tx_failed,
                 signal_dbm, tx_bitrate_mbps, rx_bitrate_mbps
  ap_tc.csv      t, sent_bytes, dropped, overlimits, backlog_bytes  (root qdisc)

Set up key login once so this doesn't prompt:  ssh-copy-id root@172.16.42.1
Find the AP interface with `iw dev` on the Pineapple (the one of type AP on
the channel your clients join).
"""
import argparse, csv, os, re, subprocess, sys, time

REMOTE = ("IF={iface}; while true; do echo '=== SAMPLE'; iw dev $IF survey dump 2>/dev/null; "
          "iw dev $IF station dump 2>/dev/null; echo '=== TC'; "
          "tc -s qdisc show dev $IF 2>/dev/null | head -4; sleep 1; done")
num = lambda s: float(re.findall(r"-?[\d.]+", s)[0])


def parse(lines, t, w_sv, w_st, w_tc):
    in_use = False
    sta = None
    stas = []
    tc_lines = []
    mode = "radio"
    for ln in lines:
        s = ln.strip()
        if ln.startswith("=== TC"):
            mode = "tc"; continue
        if mode == "tc":
            tc_lines.append(s); continue
        if s.startswith("frequency:"):
            in_use = "[in use]" in s
            sv = {}
        elif in_use and s.startswith("channel ") and "time:" in s:
            key = s.split("time:")[0].replace("channel", "").strip()
            sv[key] = num(s.split("time:")[1])
            if key == "transmit":
                w_sv.writerow([f"{t:.3f}", sv.get("active", ""), sv.get("busy", ""),
                               sv.get("receive", ""), sv.get("transmit", "")])
                in_use = False
        elif s.startswith("Station "):
            sta = {"mac": s.split()[1]}; stas.append(sta)
        elif sta is not None and ":" in s:
            k, v = [x.strip() for x in s.split(":", 1)]
            if k in ("rx bytes", "tx bytes", "tx retries", "tx failed", "signal",
                     "tx bitrate", "rx bitrate") and re.search(r"[\d]", v):
                sta[k] = num(v)
    for st in stas:
        w_st.writerow([f"{t:.3f}", st["mac"], st.get("rx bytes", ""), st.get("tx bytes", ""),
                       st.get("tx retries", ""), st.get("tx failed", ""), st.get("signal", ""),
                       st.get("tx bitrate", ""), st.get("rx bitrate", "")])
    txt = " ".join(tc_lines)
    m = re.search(r"Sent (\d+) bytes .*?dropped (\d+), overlimits (\d+)", txt)
    b = re.search(r"backlog (\d+)([KMG]?)b", txt)
    if m:
        mult = {"": 1, "K": 1e3, "M": 1e6, "G": 1e9}[b.group(2)] if b else 1
        w_tc.writerow([f"{t:.3f}", m.group(1), m.group(2), m.group(3),
                       int(int(b.group(1)) * mult) if b else ""])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--host", default="root@172.16.42.1")
    ap.add_argument("--iface", default="wlan0")
    ap.add_argument("--stop-file", default=None, help="exit when this file exists")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    files = [open(os.path.join(a.out, n), "w", newline="") for n in ("ap_survey.csv", "ap_sta.csv", "ap_tc.csv")]
    w_sv, w_st, w_tc = [csv.writer(f) for f in files]
    w_sv.writerow(["t", "active_ms", "busy_ms", "rx_ms", "tx_ms"])
    w_st.writerow(["t", "mac", "rx_bytes", "tx_bytes", "tx_retries", "tx_failed",
                   "signal_dbm", "tx_bitrate_mbps", "rx_bitrate_mbps"])
    w_tc.writerow(["t", "sent_bytes", "dropped", "overlimits", "backlog_bytes"])
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
           "-o", "ServerAliveInterval=5", a.host, REMOTE.format(iface=a.iface)]
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True, encoding="utf-8",
                             errors="replace", bufsize=1)
    except FileNotFoundError:
        sys.exit("ssh not found on PATH (Git Bash ships it; Windows OpenSSH also works)")
    print(f"polling {a.host} {a.iface} -> {a.out}/ap_*.csv  (Ctrl-C to stop)", file=sys.stderr)
    block, t = [], None
    try:
        for ln in p.stdout:
            if ln.startswith("=== SAMPLE"):
                if t is not None:
                    parse(block, t, w_sv, w_st, w_tc)
                    for f in files: f.flush()
                if a.stop_file and os.path.exists(a.stop_file):
                    break
                block, t = [], time.time()
            else:
                block.append(ln.rstrip("\r\n"))
    except KeyboardInterrupt:
        pass
    finally:
        rc = p.poll()
        p.terminate()
        if t is None:
            print(f"ap_poll: no samples received (ssh exit code {rc}). "
                  f"Check 'ssh {a.host}' works without a password prompt.", file=sys.stderr)
        for f in files: f.close()

if __name__ == "__main__":
    main()
