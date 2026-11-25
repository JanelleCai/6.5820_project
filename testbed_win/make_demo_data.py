#!/usr/bin/env python3
"""Generate FAKE runs in the same format the real recorders produce, so you can
try analyze.py before touching hardware.  The numbers come from a toy model
(30 Mbps of airtime, shared proportionally) - they are NOT measurements.

  python3 make_demo_data.py demo_runs
  python3 analyze.py --sweep --out demo_runs 'demo_runs/*'
"""
import json, os, socket, sys
import numpy as np
import dpkt

SERVER, STREAMER = "172.16.42.10", "172.16.42.101"
VIEWERS = ["172.16.42.102", "172.16.42.103"]
CAP, TARGET, PER_VIEWER, DUR, BURST = 30.0, 6.0, 5.0, 60, 20
rng = np.random.default_rng(1)


def frame(src, dst, sport, dport, payload_len):
    udp = dpkt.udp.UDP(sport=sport, dport=dport, data=b"\0" * payload_len)
    udp.ulen = len(udp)
    ip = dpkt.ip.IP(src=socket.inet_aton(src), dst=socket.inet_aton(dst), p=17, data=udp)
    ip.len = len(ip)
    return bytes(dpkt.ethernet.Ethernet(type=dpkt.ethernet.ETH_TYPE_IP, data=ip))


def make_run(root, nv):
    run = os.path.join(root, f"v{nv}"); os.makedirs(run, exist_ok=True)
    t0 = 1_763_330_000.0
    json.dump({"run": f"v{nv}", "viewer_streams": nv, "streamer_mbps": TARGET, "start": t0},
              open(os.path.join(run, "meta.json"), "w"))
    pk, intervals, chat, survey = [], [], [], []
    sent_air = {"streamer": 0, "viewer": 0}
    sta_rows, busy_cum, act_cum, sta_cum = [], 0.0, 0.0, {"s": [0, 0], "v": [0, 0]}
    for s in range(DUR):
        viewers = nv if s >= BURST else 0
        stream_on = 2 <= s < DUR - 2
        offer_s = TARGET if stream_on else 0
        offer_v = viewers * PER_VIEWER
        total = offer_s + offer_v
        scale = min(1.0, CAP / total) if total else 1
        got_s = offer_s * scale * rng.uniform(0.97, 1.0)
        got_v = offer_v * scale * rng.uniform(0.97, 1.0)
        util = min(99, 12 + 88 * total / CAP) + rng.normal(0, 2)
        # packets (1400-byte payloads) spread across the second
        for mbps, src, dst, sp, dp in ([(got_s, STREAMER, SERVER, 40000, 5201)] +
                                       [(got_v / max(viewers, 1), SERVER, VIEWERS[i % 2], 5210 + i % 2, 40001 + i)
                                        for i in range(viewers)]):
            n = int(mbps * 1e6 / 8 / 1428)
            for ts in np.sort(rng.uniform(s, s + 1, n)):
                pk.append((t0 + ts, frame(src, dst, sp, dp, 1400)))
        if stream_on:
            lost = 100 * (1 - scale) + abs(rng.normal(0, 0.15))
            intervals.append({"sum": {"start": s - 2.0, "end": s - 1.0, "bits_per_second": got_s * 1e6,
                                      "lost_percent": lost, "jitter_ms": 0.4 + 6 * (1 - scale) + util / 100}})
        # chat: 5 probes/s, queueing delay grows sharply as the channel saturates
        for k in range(5):
            q = 4 + 60 * max(0, total / CAP - 0.7) ** 1.5 * rng.exponential(1)
            ts = t0 + s + k * 0.2
            lost = total > CAP and rng.random() < 0.08 * (total / CAP - 1)
            chat.append(f"{ts:.3f},viewer1,{s*5+k},{'' if lost else f'{q:.2f}'}")
        act_cum += 1000; busy_cum += 10 * util
        survey.append(f"{t0+s+0.5:.3f},{act_cum:.0f},{busy_cum:.0f},0,0")
        # per-station byte counters (AP view): streamer rx, viewers tx
        sta_cum["s"][0] += got_s * 1e6 / 8; sta_cum["v"][1] += got_v * 1e6 / 8
        sta_rows.append(f"{t0+s+0.5:.3f},aa:aa:aa:00:00:01,{sta_cum['s'][0]:.0f},0,0,0,-45,65,52")
        sta_rows.append(f"{t0+s+0.5:.3f},aa:aa:aa:00:00:02,0,{sta_cum['v'][1]:.0f},0,0,-50,58.5,58.5")
    pk.sort(key=lambda p: p[0])
    with open(os.path.join(run, "server.pcap"), "wb") as f:
        w = dpkt.pcap.Writer(f)
        for ts, b in pk: w.writepkt(b, ts)
    json.dump({"start": {"timestamp": {"timesecs": int(t0 + 2)}}, "intervals": intervals},
              open(os.path.join(run, "streamer_iperf.json"), "w"))
    open(os.path.join(run, "chat.csv"), "w").write("t_send,client,seq,rtt_ms\n" + "\n".join(chat) + "\n")
    open(os.path.join(run, "ap_survey.csv"), "w").write("t,active_ms,busy_ms,rx_ms,tx_ms\n" + "\n".join(survey) + "\n")
    open(os.path.join(run, "ap_sta.csv"), "w").write(
        "t,mac,rx_bytes,tx_bytes,tx_retries,tx_failed,signal_dbm,tx_bitrate_mbps,rx_bitrate_mbps\n"
        + "\n".join(sta_rows) + "\n")
    open(os.path.join(run, "roles.csv"), "w").write("mac,role\naa:aa:aa:00:00:01,streamer\naa:aa:aa:00:00:02,viewer\n")


if __name__ == "__main__":
    root = sys.argv[1] if len(sys.argv) > 1 else "demo_runs"
    for nv in (0, 1, 2, 4, 6, 8):
        make_run(root, nv); print("made", nv)
