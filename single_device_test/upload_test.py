#!/usr/bin/env python3
"""Repeatable iperf3 UPLOAD test: phone (client, sender) -> Pineapple -> laptop (server, receiver).

The laptop is the RECEIVER, so it measures everything that matters for an upload:
how much arrived, how many packets were lost, and the jitter. Default is UDP at a fixed
send rate (-b), because only UDP exposes loss and jitter. TCP retransmits lost data, and
Windows iperf3 can't see those retransmits.

Usage (from the repo root, in PowerShell):
    python single_device_test\\upload_test.py --runs 2 --label sweep            # sweep 5,10,20,40,80 Mbps (default)
    python single_device_test\\upload_test.py --rate 20M --runs 3 --label baseline   # a single rate
    python single_device_test\\upload_test.py --phone 172.16.42.234 ...   # also measure ping latency during upload

For each run the script prints the exact command to run on the phone, e.g.
    iperf3 -c 172.16.42.42 -p 5201 -u -b 20M -l 1200 -t 20

Metrics (per run, from the laptop's receiver-side measurements):
    throughput_mbps  rate the phone put on the air = (received + lost packets) x packet size / time
    goodput_mbps     rate of useful data that actually ARRIVED at the laptop = received bytes / time
    loss_pct         lost packets / packets sent (from iperf3 sequence-number gaps)
    jitter_ms        iperf3's smoothed packet-delay variation (RFC 3550), at end of run;
                     also the median / max of the per-second values
Output (next to this script): results/upload/<date>_<time>_<label>/<rate>_run<k>/ for each run,
plus one row per run in results/upload/summary.csv
"""
import argparse, csv, json, os, shutil, statistics, subprocess, sys, time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from download_test import Pinger, pct, rnd, ping_stats, mac_for_ip, LAPTOP_IP, IDLE_LEAD_S, IDLE_TAIL_S
from ap_link import ApPoller, FIELDS as AP_FIELDS

HERE = os.path.dirname(os.path.abspath(__file__))

SUMMARY_FIELDS = [
    "run_id", "label", "wall_time", "protocol", "target_mbps", "packet_bytes", "duration_s",
    "throughput_mbps", "goodput_mbps", "goodput_p10_mbps", "goodput_median_mbps", "goodput_p90_mbps",
    "goodput_stdev_mbps",
    "packets_sent", "packets_lost", "loss_pct", "loss_max_1s_pct", "out_of_order",
    "jitter_ms", "jitter_median_1s_ms", "jitter_max_1s_ms",
    "idle_rtt_median_ms", "loaded_rtt_median_ms", "loaded_rtt_p95_ms", "added_delay_ms",
    "loaded_ping_loss_pct",
    # --ap: the Pineapple's view of the phone's link during the run (rx = phone -> Pineapple)
    "ap_signal_dbm", "ap_rx_bitrate_median_mbps", "ap_rx_bitrate_min_mbps", "ap_rx_bitrate_max_mbps",
    "ap_rx_mcs_median", "ap_expected_tput_mbps", "ap_rx_drop_misc", "ap_samples",
]


def append_summary(path, row):
    """Append a row; if the file has an older header (fewer columns), rewrite it with the new one."""
    rows = []
    if os.path.exists(path):
        with open(path, newline="") as f:
            r = csv.DictReader(f)
            if r.fieldnames == SUMMARY_FIELDS:
                rows = None
            else:
                rows = list(r)
    if rows is None:
        with open(path, "a", newline="") as f:
            csv.DictWriter(f, fieldnames=SUMMARY_FIELDS).writerow(row)
        return
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=SUMMARY_FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows + [row])


def parse_rate(r):
    """'20M' -> '20M' (validated). iperf3 accepts K/M/G suffixes."""
    r = r.strip()
    float(r.rstrip("KkMmGg"))
    return r


def phone_command(args, rate):
    if args.tcp:
        return f"iperf3 -c {LAPTOP_IP} -p {args.port} -t {args.duration}"
    return f"iperf3 -c {LAPTOP_IP} -p {args.port} -u -b {rate} -l {args.length} -t {args.duration}"


def do_run(args, run_dir, run_id, rate):
    os.makedirs(run_dir, exist_ok=True)
    srv_json = os.path.join(run_dir, "iperf_server.json")

    poller = None
    if args.phone_mac:
        poller = ApPoller(args.phone_mac)
        poller.start()
        if not poller.wait_first():
            print(f"  [ap] no link stats from the Pineapple: {poller.error or 'timeout'}")
            poller.stop()
            poller = None

    pinger = None
    if args.phone:
        pinger = Pinger(args.phone)
        pinger.start()
        print(f"  measuring idle latency to the phone for {IDLE_LEAD_S} s...")
        time.sleep(IDLE_LEAD_S)

    with open(srv_json, "w") as f:
        server = subprocess.Popen([args.iperf3, "-s", "-1", "-J", "-p", str(args.port)],
                                  stdout=f, stderr=subprocess.PIPE, text=True)
    print(f"\n  >>> server ready. On the phone run:\n      {phone_command(args, rate)}\n"
          f"  (waiting for the phone; Ctrl-C to abort)\n")
    try:
        server.wait()
    except KeyboardInterrupt:
        server.terminate()
        for x in (pinger, poller):
            if x:
                x.stop()
        shutil.rmtree(run_dir, ignore_errors=True)
        raise
    if pinger:
        time.sleep(IDLE_TAIL_S)
        pinger.stop()
    if poller:
        poller.stop()

    try:
        with open(srv_json) as f:
            d = json.load(f)
        err = d.get("error")
    except (json.JSONDecodeError, OSError) as e:
        err = f"could not parse iperf3 output: {e}"
    if err:
        print(f"  !! run failed ({err}); deleted {run_dir}")
        shutil.rmtree(run_dir, ignore_errors=True)
        return None

    ts = d["start"]["test_start"]
    if ts.get("reverse"):
        print("  !! WARNING: phone used -R, so this was a DOWNLOAD. Drop -R for an upload test.")
    udp = ts.get("protocol") == "UDP"
    blk = ts.get("blksize") or 0
    t_start = d["start"]["timestamp"]["timesecs"]

    # ---- per-second
    gp, loss_1s, jit_1s = [], [], []
    with open(os.path.join(run_dir, "intervals.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["t_start_s", "t_end_s", "goodput_mbps", "throughput_mbps",
                    "packets", "lost_packets", "loss_pct", "jitter_ms"])
        for iv in d["intervals"]:
            s = iv["sum"]
            if s.get("omitted"):
                continue
            secs = s["seconds"] or 1e-9
            g = s["bits_per_second"] / 1e6
            if udp:
                thr = s["packets"] * blk * 8 / secs / 1e6
                row = [g, thr, s["packets"], s["lost_packets"], s["lost_percent"], s["jitter_ms"]]
            else:
                row = [g, "", "", "", "", ""]
            w.writerow([round(s["start"], 3), round(s["end"], 3)] +
                       [round(x, 4) if isinstance(x, float) else x for x in row])
            if secs > 0.5:  # skip a short trailing partial interval
                gp.append(g)
                if udp:
                    if s["packets"]:
                        loss_1s.append(s["lost_percent"])
                    jit_1s.append(s["jitter_ms"])

    # ---- totals (receiver side)
    rcv = d["end"]["sum_received"] if "sum_received" in d["end"] else d["end"]["sum"]
    dur = rcv["seconds"]
    row = {
        "run_id": run_id, "label": args.label,
        "wall_time": datetime.fromtimestamp(t_start).isoformat(timespec="seconds"),
        "protocol": ts.get("protocol"),
        "target_mbps": rnd(ts.get("target_bitrate", 0) / 1e6) if udp else None,
        "packet_bytes": blk if udp else None, "duration_s": rnd(dur),
        "goodput_mbps": rnd(rcv["bytes"] * 8 / dur / 1e6),
        "goodput_p10_mbps": rnd(pct(gp, 10)), "goodput_median_mbps": rnd(pct(gp, 50)),
        "goodput_p90_mbps": rnd(pct(gp, 90)),
        "goodput_stdev_mbps": rnd(statistics.stdev(gp)) if len(gp) > 1 else None,
    }
    if udp:
        stream = d["end"]["streams"][0].get("udp", {}) if d["end"].get("streams") else {}
        sent_pk = rcv["packets"]
        row.update({
            "throughput_mbps": rnd(sent_pk * blk * 8 / dur / 1e6),
            "packets_sent": sent_pk, "packets_lost": rcv["lost_packets"],
            "loss_pct": rnd(100 * rcv["lost_packets"] / sent_pk, 3) if sent_pk else None,
            "loss_max_1s_pct": rnd(max(loss_1s), 2) if loss_1s else None,
            "out_of_order": stream.get("out_of_order"),
            "jitter_ms": rnd(rcv["jitter_ms"], 3),
            "jitter_median_1s_ms": rnd(pct(jit_1s, 50), 3),
            "jitter_max_1s_ms": rnd(max(jit_1s), 3) if jit_1s else None,
        })
        if row["target_mbps"] and row["throughput_mbps"] < 0.9 * row["target_mbps"]:
            print(f"  note: the phone only sent {row['throughput_mbps']} of {row['target_mbps']} Mbps target "
                  f"(phone CPU/app limit, or the Wi-Fi link is full and the phone's driver is holding packets back)")
    else:
        row["throughput_mbps"] = row["goodput_mbps"]  # TCP: no loss visible, so they're the same

    if pinger:
        idle = [(t, r) for t, r in pinger.samples if t < t_start or t > t_start + dur + 1]
        loaded = [(t, r) for t, r in pinger.samples if t_start + 1 <= t <= t_start + dur]
        with open(os.path.join(run_dir, "ping.csv"), "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["t_rel_s", "rtt_ms", "phase"])
            for t, r in pinger.samples:
                ph = "idle" if (t, r) in idle else "loaded" if (t, r) in loaded else "transition"
                w.writerow([round(t - t_start, 3), r if r is not None else "", ph])
        ip, lp = ping_stats(idle), ping_stats(loaded)
        row.update({
            "idle_rtt_median_ms": rnd(ip["median"]), "loaded_rtt_median_ms": rnd(lp["median"]),
            "loaded_rtt_p95_ms": rnd(lp["p95"]),
            "added_delay_ms": rnd(lp["median"] - ip["median"]) if ip["median"] is not None and lp["median"] is not None else None,
            "loaded_ping_loss_pct": rnd(lp["loss_pct"], 1),
        })

    if poller and poller.samples:
        with open(os.path.join(run_dir, "ap_link.csv"), "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["t_rel_s", "phase"] + AP_FIELDS + ["rx_mbps_from_bytes"])
            prev = None
            for t, s in poller.samples:
                phase = "upload" if t_start <= t <= t_start + dur else "idle"
                rate_mbps = ""
                if prev and s["rx_bytes"] is not None and prev[1]["rx_bytes"] is not None and t > prev[0]:
                    rate_mbps = round((s["rx_bytes"] - prev[1]["rx_bytes"]) * 8 / (t - prev[0]) / 1e6, 3)
                w.writerow([round(t - t_start, 3), phase] + [s[k] for k in AP_FIELDS] + [rate_mbps])
                prev = (t, s)
        during = [s for t, s in poller.samples if t_start <= t <= t_start + dur]
        vals = lambda k: [s[k] for s in during if s[k] is not None]
        drops = [s["rx_drop_misc"] for t, s in poller.samples if s["rx_drop_misc"] is not None]
        row.update({
            "ap_signal_dbm": pct(vals("signal_dbm"), 50),
            "ap_rx_bitrate_median_mbps": rnd(pct(vals("rx_bitrate_mbps"), 50)),
            "ap_rx_bitrate_min_mbps": min(vals("rx_bitrate_mbps"), default=None),
            "ap_rx_bitrate_max_mbps": max(vals("rx_bitrate_mbps"), default=None),
            "ap_rx_mcs_median": pct(vals("rx_mcs"), 50),
            "ap_expected_tput_mbps": rnd(pct(vals("expected_tput_mbps"), 50)),
            "ap_rx_drop_misc": drops[-1] - drops[0] if len(drops) > 1 else None,
            "ap_samples": len(during),
        })

    with open(os.path.join(run_dir, "summary.json"), "w") as f:
        json.dump(row, f, indent=2)
    return row


def print_row(r):
    def g(k, unit=""):
        v = r.get(k)
        return "n/a" if v is None else f"{v}{unit}"
    tgt = f" (target {g('target_mbps')})" if r.get("target_mbps") else ""
    print(f"  throughput {g('throughput_mbps',' Mbps')}{tgt} | goodput {g('goodput_mbps',' Mbps')} "
          f"(p10-p90 {g('goodput_p10_mbps')}-{g('goodput_p90_mbps')})")
    if r.get("protocol") == "UDP":
        print(f"  loss {g('loss_pct','%')} ({g('packets_lost')}/{g('packets_sent')} pkts, worst second "
              f"{g('loss_max_1s_pct','%')}) | jitter {g('jitter_ms',' ms')} "
              f"(1 s median {g('jitter_median_1s_ms')}, max {g('jitter_max_1s_ms')})")
    if r.get("loaded_rtt_median_ms") is not None:
        print(f"  latency idle {g('idle_rtt_median_ms',' ms')} -> loaded {g('loaded_rtt_median_ms',' ms')} "
              f"(p95 {g('loaded_rtt_p95_ms')})")
    if r.get("ap_samples"):
        print(f"  wifi link (phone->Pineapple): signal {g('ap_signal_dbm',' dBm')} | rate median "
              f"{g('ap_rx_bitrate_median_mbps',' Mbps')} (min {g('ap_rx_bitrate_min_mbps')}, max "
              f"{g('ap_rx_bitrate_max_mbps')}) | MCS {g('ap_rx_mcs_median')} | rx drops {g('ap_rx_drop_misc')}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rates", default="5M,10M,20M,40M,80M", help="comma list of UDP send rates to sweep (-b)")
    ap.add_argument("--rate", help="run a single rate instead of the sweep, e.g. 20M")
    ap.add_argument("--runs", type=int, default=1, help="runs per rate")
    ap.add_argument("--duration", type=int, default=20, help="test length on the phone (-t), seconds")
    ap.add_argument("--length", type=int, default=1200,
                    help="UDP payload bytes per packet (-l); 1200 avoids IP fragmentation")
    ap.add_argument("--tcp", action="store_true", help="TCP upload instead (goodput only; no loss/jitter)")
    ap.add_argument("--phone", help="phone IP: also ping it during the upload to measure latency")
    ap.add_argument("--ap", action="store_true",
                    help="poll the Pineapple over SSH each second for the phone's Wi-Fi link "
                         "(signal, link rate, MCS); needs key login and --phone or --phone-mac")
    ap.add_argument("--phone-mac", help="phone's MAC (default: looked up from --phone in the ARP table)")
    ap.add_argument("--port", type=int, default=5201)
    ap.add_argument("--label", default="upload")
    ap.add_argument("--out", default=os.path.join(HERE, "results", "upload"), help="results directory")
    ap.add_argument("--iperf3", default="iperf3")
    args = ap.parse_args()

    rates = [parse_rate(args.rate)] if args.rate else [parse_rate(r) for r in args.rates.split(",")]
    if args.tcp:
        rates = ["tcp"]
    if args.ap and not args.phone_mac:
        args.phone_mac = mac_for_ip(args.phone) if args.phone else None
        if not args.phone_mac:
            sys.exit("--ap needs the phone's MAC: pass --phone <ip> (phone must be connected) or --phone-mac")
        print(f"[ap] phone MAC {args.phone_mac}")
    if not args.ap:
        args.phone_mac = None
    os.makedirs(args.out, exist_ok=True)
    summary_csv = os.path.join(args.out, "summary.csv")
    batch = f"{datetime.now():%Y-%m-%d_%H-%M-%S}_{args.label}"

    # Interleave rates (r1 of every rate, then r2 of every rate...) so drift over time
    # (people walking by, neighbouring networks) hits every rate equally.
    plan = [(k, rate) for k in range(1, args.runs + 1) for rate in rates]
    rows = []
    for i, (k, rate) in enumerate(plan, 1):
        run_id = f"{batch}/{rate}_run{k}"
        print(f"\n=== run {i}/{len(plan)}: {run_id}")
        try:
            row = do_run(args, os.path.join(args.out, batch, f"{rate}_run{k}"), run_id, rate)
        except KeyboardInterrupt:
            print("\naborted.")
            break
        if row:
            rows.append(row)
            print_row(row)
            append_summary(summary_csv, row)
        if i < len(plan):
            input("\n  press Enter for the next run...")

    try:
        os.rmdir(os.path.join(args.out, batch))  # only succeeds if every run failed (folder empty)
    except OSError:
        pass
    if len(rows) > 1:
        print("\n=== summary (mean over runs)")
        by_target = {}
        for r in rows:
            by_target.setdefault(r.get("target_mbps") or r["protocol"], []).append(r)
        for tgt, rs in by_target.items():
            m = lambda k: statistics.mean([x[k] for x in rs if x.get(k) is not None]) if any(x.get(k) is not None for x in rs) else float("nan")
            print(f"  target {tgt}: throughput {m('throughput_mbps'):.2f} | goodput {m('goodput_mbps'):.2f} Mbps"
                  f" | loss {m('loss_pct'):.2f}% | jitter {m('jitter_ms'):.2f} ms  ({len(rs)} runs)")
    print(f"\nresults appended to {summary_csv}")


if __name__ == "__main__":
    main()
