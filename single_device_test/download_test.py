#!/usr/bin/env python3
"""Repeatable iperf3 DOWNLOAD test: laptop (server) -> Pineapple -> phone (client).

The laptop runs a one-shot iperf3 server for each run. You start the client on the
phone with -R (reverse), so the laptop SENDS and the phone RECEIVES (a download).
While that happens, this script pings the phone from the laptop so it can measure
latency at idle and under load. Optionally it snapshots the Pineapple's view of
the phone's Wi-Fi link over SSH.

Usage (from the repo root, in PowerShell):
    python single_device_test\\download_test.py --phone 172.16.42.234 --runs 3 --label baseline
    python single_device_test\\download_test.py --phone 172.16.42.234 --ap      # + Pineapple radio stats

Phone command (iperf3 client app / Termux):
    iperf3 -c 172.16.42.42 -p 5201 -R -t 20

Output (next to this script): results/download/<date>_<time>_<label>/run<k>/ for each run,
plus one row per run in results/download/summary.csv
"""
import argparse, csv, json, os, re, shutil, statistics, subprocess, sys, threading, time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
LAPTOP_IP = "172.16.42.42"     # laptop's address on the Pineapple's USB Ethernet link
AP_HOST = "root@172.16.42.1"
IDLE_LEAD_S = 5                # seconds of idle pings collected before the run (baseline)
IDLE_TAIL_S = 3                # seconds of pings after the run ends

SUMMARY_FIELDS = [
    "run_id", "label", "wall_time", "protocol", "reverse", "streams", "duration_s",
    "total_MB", "mean_mbps", "p10_mbps", "median_mbps", "p90_mbps", "min_mbps", "max_mbps",
    "stdev_mbps", "cov",
    "idle_rtt_median_ms", "loaded_rtt_median_ms", "loaded_rtt_p95_ms", "loaded_rtt_max_ms",
    "added_delay_ms", "idle_ping_loss_pct", "loaded_ping_loss_pct",
    "ap_signal_dbm", "ap_tx_bitrate_mbps", "ap_tx_packets", "ap_tx_retries", "ap_tx_failed",
    "ap_retry_pct",
]


# ---------------------------------------------------------------- ping
class Pinger(threading.Thread):
    """Pings `ip` about every `interval` s with Windows ping.exe; stores (t_send, rtt_ms|None)."""
    RTT_RE = re.compile(r"time[=<](\d+)ms")

    def __init__(self, ip, interval=0.2):
        super().__init__(daemon=True)
        self.ip, self.interval = ip, interval
        self.samples, self._stop = [], threading.Event()

    def run(self):
        while not self._stop.is_set():
            t0 = time.time()
            rtt = None
            try:
                out = subprocess.run(["ping", "-n", "1", "-w", "1000", self.ip],
                                     capture_output=True, text=True, timeout=3).stdout
                # Only count genuine echo replies from the phone ("Reply from <ip>: ... time=Xms")
                for line in out.splitlines():
                    if line.strip().startswith(f"Reply from {self.ip}:"):
                        m = self.RTT_RE.search(line)
                        if m:
                            rtt = float(m.group(1))
            except subprocess.TimeoutExpired:
                pass
            self.samples.append((t0, rtt))
            self._stop.wait(max(0.0, self.interval - (time.time() - t0)))

    def stop(self):
        self._stop.set()
        self.join(timeout=5)


# ---------------------------------------------------------------- Pineapple (optional)
def ap_station_snapshot(phone_mac):
    """Return dict of counters for phone_mac from `iw dev wlan0 station dump` on the Pineapple."""
    try:
        out = subprocess.run(["ssh", "-o", "ConnectTimeout=5", AP_HOST,
                              "iw dev wlan0 station dump"],
                             capture_output=True, text=True, timeout=60).stdout
    except Exception as e:
        print(f"  [ap] ssh failed: {e}")
        return None
    blocks = re.split(r"(?m)^Station ", out)
    for b in blocks:
        if b.lower().startswith(phone_mac.lower()):
            def num(key, cast=int):
                m = re.search(rf"{key}:\s*(-?[\d.]+)", b)
                return cast(m.group(1)) if m else None
            return {
                "signal_dbm": num("signal"),
                "tx_bitrate_mbps": num("tx bitrate", float),
                "tx_packets": num("tx packets"),
                "tx_retries": num("tx retries"),
                "tx_failed": num("tx failed"),
            }
    print(f"  [ap] phone MAC {phone_mac} not found in station dump")
    return None


def mac_for_ip(ip):
    """Look up the phone's MAC in the laptop's ARP table (Windows format aa-bb-..)."""
    out = subprocess.run(["arp", "-a", ip], capture_output=True, text=True).stdout
    m = re.search(rf"{re.escape(ip)}\s+([0-9a-fA-F-]{{17}})", out)
    return m.group(1).replace("-", ":").lower() if m else None


# ---------------------------------------------------------------- stats helpers
def pct(xs, p):
    if not xs:
        return None
    xs = sorted(xs)
    k = (len(xs) - 1) * p / 100
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def rnd(x, n=2):
    return None if x is None else round(x, n)


def ping_stats(samples):
    rtts = [r for _, r in samples if r is not None]
    loss = 100 * (1 - len(rtts) / len(samples)) if samples else None
    return {
        "n": len(samples),
        "median": pct(rtts, 50), "p95": pct(rtts, 95), "max": max(rtts) if rtts else None,
        "loss_pct": loss,
    }


# ---------------------------------------------------------------- one run
def do_run(args, run_dir, run_id):
    os.makedirs(run_dir, exist_ok=True)
    srv_json = os.path.join(run_dir, "iperf_server.json")

    phone_mac = mac_for_ip(args.phone) if (args.ap and args.phone) else None
    ap_before = ap_station_snapshot(phone_mac) if phone_mac else None
    if args.ap and not phone_mac:
        print("  [ap] could not find phone MAC in ARP table; skipping Pineapple stats")

    pinger = None
    if args.phone:
        pinger = Pinger(args.phone)
        pinger.start()
        print(f"  measuring idle latency to the phone for {IDLE_LEAD_S} s...")
        time.sleep(IDLE_LEAD_S)

    with open(srv_json, "w") as f:
        server = subprocess.Popen([args.iperf3, "-s", "-1", "-J", "-p", str(args.port)],
                                  stdout=f, stderr=subprocess.PIPE, text=True)
    print(f"\n  >>> server ready. On the phone run:\n"
          f"      iperf3 -c {LAPTOP_IP} -p {args.port} -R -t {args.duration}\n"
          f"  (waiting for the phone; Ctrl-C to abort)\n")
    try:
        server.wait()
    except KeyboardInterrupt:
        server.terminate()
        if pinger:
            pinger.stop()
        shutil.rmtree(run_dir, ignore_errors=True)
        raise
    if pinger:
        time.sleep(IDLE_TAIL_S)
        pinger.stop()

    ap_after = ap_station_snapshot(phone_mac) if phone_mac else None

    # ---- parse iperf3 server JSON
    try:
        with open(srv_json) as f:
            d = json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        print(f"  !! could not parse {srv_json}: {e}. stderr: {server.stderr.read()}; deleted {run_dir}")
        shutil.rmtree(run_dir, ignore_errors=True)
        return None
    if "error" in d:
        print(f"  !! iperf3 error: {d['error']}; deleted {run_dir}")
        shutil.rmtree(run_dir, ignore_errors=True)
        return None

    ts = d["start"]["test_start"]
    t_start = d["start"]["timestamp"]["timesecs"]
    if not ts.get("reverse"):
        print("  !! WARNING: phone did not use -R, so this was an UPLOAD test, not a download.")

    per_sec = []
    with open(os.path.join(run_dir, "throughput.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["t_start_s", "t_end_s", "mbps", "bytes"])
        for iv in d["intervals"]:
            s = iv["sum"]
            if s.get("omitted"):
                continue
            mbps = s["bits_per_second"] / 1e6
            w.writerow([round(s["start"], 3), round(s["end"], 3), round(mbps, 3), s["bytes"]])
            if s["seconds"] > 0.5:  # drop a short trailing partial interval
                per_sec.append(mbps)
    sent = d["end"]["sum_sent"]
    dur = sent["seconds"]
    t_end = t_start + dur

    row = {
        "run_id": run_id, "label": args.label,
        "wall_time": datetime.fromtimestamp(t_start).isoformat(timespec="seconds"),
        "protocol": ts.get("protocol"), "reverse": ts.get("reverse"),
        "streams": ts.get("num_streams"), "duration_s": rnd(dur),
        "total_MB": rnd(sent["bytes"] / 1e6),
        "mean_mbps": rnd(sent["bits_per_second"] / 1e6),
        "p10_mbps": rnd(pct(per_sec, 10)), "median_mbps": rnd(pct(per_sec, 50)),
        "p90_mbps": rnd(pct(per_sec, 90)),
        "min_mbps": rnd(min(per_sec)) if per_sec else None,
        "max_mbps": rnd(max(per_sec)) if per_sec else None,
        "stdev_mbps": rnd(statistics.stdev(per_sec)) if len(per_sec) > 1 else None,
    }
    row["cov"] = rnd(row["stdev_mbps"] / row["mean_mbps"], 3) if row["stdev_mbps"] and row["mean_mbps"] else None

    # ---- latency: idle = before start / after end, loaded = during transfer (skip first 1 s ramp-up)
    if pinger:
        with open(os.path.join(run_dir, "ping.csv"), "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["t_rel_s", "rtt_ms", "phase"])
            idle, loaded = [], []
            for t, r in pinger.samples:
                if t < t_start or t > t_end + 1:
                    phase = "idle"; idle.append((t, r))
                elif t >= t_start + 1 and t <= t_end:
                    phase = "loaded"; loaded.append((t, r))
                else:
                    phase = "transition"
                w.writerow([round(t - t_start, 3), r if r is not None else "", phase])
        ip, lp = ping_stats(idle), ping_stats(loaded)
        row.update({
            "idle_rtt_median_ms": rnd(ip["median"]), "loaded_rtt_median_ms": rnd(lp["median"]),
            "loaded_rtt_p95_ms": rnd(lp["p95"]), "loaded_rtt_max_ms": rnd(lp["max"]),
            "added_delay_ms": rnd(lp["median"] - ip["median"]) if ip["median"] is not None and lp["median"] is not None else None,
            "idle_ping_loss_pct": rnd(ip["loss_pct"], 1), "loaded_ping_loss_pct": rnd(lp["loss_pct"], 1),
        })

    # ---- Pineapple link stats (deltas over the run)
    if ap_before and ap_after:
        def delta(k):
            a, b = ap_before.get(k), ap_after.get(k)
            return b - a if a is not None and b is not None else None
        txp, txr = delta("tx_packets"), delta("tx_retries")
        row.update({
            "ap_signal_dbm": ap_after["signal_dbm"], "ap_tx_bitrate_mbps": ap_after["tx_bitrate_mbps"],
            "ap_tx_packets": txp, "ap_tx_retries": txr, "ap_tx_failed": delta("tx_failed"),
            "ap_retry_pct": rnd(100 * txr / txp, 1) if txp and txr is not None else None,
        })
        with open(os.path.join(run_dir, "ap_station.json"), "w") as f:
            json.dump({"mac": phone_mac, "before": ap_before, "after": ap_after}, f, indent=2)

    with open(os.path.join(run_dir, "summary.json"), "w") as f:
        json.dump(row, f, indent=2)
    return row


def print_row(row):
    def g(k, unit=""):
        v = row.get(k)
        return "n/a" if v is None else f"{v}{unit}"
    print(f"  throughput: mean {g('mean_mbps',' Mbps')} | median {g('median_mbps')} "
          f"| p10-p90 {g('p10_mbps')}-{g('p90_mbps')} | CoV {g('cov')} | {g('total_MB',' MB')} in {g('duration_s','s')}")
    if row.get("idle_rtt_median_ms") is not None or row.get("loaded_rtt_median_ms") is not None:
        print(f"  latency:    idle {g('idle_rtt_median_ms',' ms')} -> loaded {g('loaded_rtt_median_ms',' ms')} "
              f"(p95 {g('loaded_rtt_p95_ms')}, +{g('added_delay_ms')} ms) | ping loss idle {g('idle_ping_loss_pct','%')} loaded {g('loaded_ping_loss_pct','%')}")
    if row.get("ap_tx_packets") is not None:
        print(f"  wifi link:  signal {g('ap_signal_dbm',' dBm')} | PHY rate {g('ap_tx_bitrate_mbps',' Mbps')} "
              f"| retries {g('ap_retry_pct','%')} | failed {g('ap_tx_failed')}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--phone", help="phone's IP on the Pineapple network (enables latency measurement)")
    ap.add_argument("--runs", type=int, default=1, help="number of back-to-back runs")
    ap.add_argument("--duration", type=int, default=15, help="test length to use on the phone (-t), seconds")
    ap.add_argument("--port", type=int, default=5201)
    ap.add_argument("--label", default="download", help="tag for this batch, e.g. 'near', 'far', 'P4'")
    ap.add_argument("--out", default=os.path.join(HERE, "results", "download"), help="results directory")
    ap.add_argument("--ap", action="store_true", help="also grab phone's link stats from the Pineapple over SSH")
    ap.add_argument("--iperf3", default="iperf3", help="path to iperf3 executable")
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    summary_csv = os.path.join(args.out, "summary.csv")
    batch = f"{datetime.now():%Y-%m-%d_%H-%M-%S}_{args.label}"
    rows = []
    for k in range(1, args.runs + 1):
        run_id = f"{batch}/run{k}"
        print(f"\n=== run {k}/{args.runs}: {run_id}")
        try:
            row = do_run(args, os.path.join(args.out, batch, f"run{k}"), run_id)
        except KeyboardInterrupt:
            print("\naborted.")
            break
        if not row:
            continue
        rows.append(row)
        print_row(row)
        new = not os.path.exists(summary_csv)
        with open(summary_csv, "a", newline="") as f:
            w = csv.DictWriter(f, fieldnames=SUMMARY_FIELDS)
            if new:
                w.writeheader()
            w.writerow(row)
        if k < args.runs:
            input("\n  press Enter for the next run...")

    try:
        os.rmdir(os.path.join(args.out, batch))  # only succeeds if every run failed (folder empty)
    except OSError:
        pass
    if len(rows) > 1:
        means = [r["mean_mbps"] for r in rows]
        print(f"\n=== {len(rows)} runs: mean throughput {statistics.mean(means):.2f} Mbps "
              f"(sd {statistics.stdev(means):.2f}, range {min(means)}-{max(means)})")
    print(f"\nresults appended to {summary_csv}")


if __name__ == "__main__":
    main()
