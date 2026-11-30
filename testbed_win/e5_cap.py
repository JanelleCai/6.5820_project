#!/usr/bin/env python3
# TODO: before running:
    # Check the output formats. I assumed tx bitrate:, rx bytes: and channel transmit time: appear in your
    # driver's output. Run the iw commands once by hand first.
"""e5_cap.py -- scoped, per-viewer downlink shaping on the AP (fixed e5_cap + airtime budget).

Modes
  --mode bytes    static aggregate cap (--total_cap_kbit) shared by all viewers (fixed e5_cap)
  --mode airtime  per-viewer rate = budget/n * PHY_rate * eff   (approach A)

Who is a viewer
  --classify roles   MACs marked 'viewer' in roles.csv
  --classify auto    every station that is not uplink-heavy (port-free heuristic)

Examples
  python3 e5_cap.py --ifname wlan0 --mode bytes   --total_cap_kbit 10000 --log runs/e5_cap_r1/cap_log.csv
  python3 e5_cap.py --ifname wlan0 --mode airtime --budget 0.4 --eff 0.5  --log runs/e5_air_r1/cap_log.csv
Stop with Ctrl-C: it saves tc counters and removes the qdisc.
"""
import argparse, csv, os, re, signal, subprocess, sys, time

SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
       "-o", "ControlMaster=auto", "-o", "ControlPath=/tmp/e5cap-%C", "-o", "ControlPersist=120"]

def sh(ap, cmd):
    r = subprocess.run(SSH + [f"root@{ap}", cmd], capture_output=True, text=True, timeout=20)
    return r.returncode, r.stdout, r.stderr

def tc(ap, cmds):
    """Send several tc commands in one SSH call; return stderr."""
    if not cmds:
        return ""
    _, _, err = sh(ap, " ; ".join("tc " + c for c in cmds))
    if err.strip():
        print("tc error:", err.strip(), file=sys.stderr)
    return err

def num(pattern, string):
    m = re.search(pattern, string)
    return float(m.group(1)) if m else None

def parse_stations(txt):
    out = {}
    for blk in re.split(r"(?m)^Station ", txt)[1:]:
        out[blk[:17].lower()] = dict(
            tx_mbps=num(r"tx bitrate:\s+([\d.]+)", blk),
            rx_b=num(r"rx bytes:\s+(\d+)", blk) or 0,
            tx_b=num(r"tx bytes:\s+(\d+)", blk) or 0)
    return out

def parse_neigh(txt):
    d = {}
    for line in txt.splitlines():
        m = re.match(r"(\d+\.\d+\.\d+\.\d+)\s.*lladdr ([0-9a-fA-F:]{17})", line)
        if m:
            d[m.group(2).lower()] = m.group(1)
    return d

def parse_survey(txt):
    for blk in re.split(r"Survey data from", txt):
        if "[in use]" in blk:
            return {k: num(rf"channel {k} time:\s+(\d+)", blk)
                    for k in ("active", "busy", "transmit", "receive")}
    return None

def setup(a):
    i = a.ifname
    sh(a.ap, f"tc qdisc del dev {i} root 2>/dev/null")
    top = a.total_cap_kbit if a.mode == "bytes" else 1000000
    err = tc(a.ap, [
        f"qdisc add dev {i} root handle 1: htb default 20",
        f"class add dev {i} parent 1:  classid 1:1  htb rate 1000mbit",
        # chat: top priority, uncapped
        f"class add dev {i} parent 1:1 classid 1:10 htb rate 1mbit ceil 1000mbit prio 0",
        # default: everything NOT classified as audience (streamer's return traffic, ssh, ...) -> uncapped
        f"class add dev {i} parent 1:1 classid 1:20 htb rate 1mbit ceil 1000mbit prio 1",
        # audience parent: aggregate cap in 'bytes' mode, unlimited in 'airtime' mode
        f"class add dev {i} parent 1:1 classid 1:2  htb rate {top}kbit ceil {top}kbit prio 2",
        f"filter add dev {i} parent 1: protocol ip prio 1 u32 match ip sport 9999 0xffff flowid 1:10",
    ])
    if err.strip():
        sys.exit("setup failed: is tc-full / kmod-sched (sch_htb) installed on the AP?")

def role_of(mac, d, a, roles):
    if a.classify == "roles":
        return roles.get(mac, "other")
    return "streamer" if (d["up"] > a.up_thresh and d["up"] > 2 * d["down"]) else "viewer"

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--ap", default="172.16.42.1")
    p.add_argument("--ifname", required=True, help="AP_IF, e.g. wlan0")
    p.add_argument("--mode", choices=["bytes", "airtime"], default="airtime")
    p.add_argument("--total_cap_kbit", type=int, default=10000, help="bytes mode: aggregate audience cap")
    p.add_argument("--budget", type=float, default=0.4, help="airtime mode: audience airtime fraction")
    p.add_argument("--eff", type=float, default=0.5, help="airtime mode: MAC efficiency (calibrate!)")
    p.add_argument("--classify", choices=["roles", "auto"], default="roles")
    p.add_argument("--roles", default="roles.csv")
    p.add_argument("--up_thresh", type=float, default=1.0, help="auto: Mbps uplink to count as streamer")
    p.add_argument("--min_kbit", type=int, default=300)
    p.add_argument("--interval", type=float, default=1.0)
    p.add_argument("--log", default="cap_log.csv")
    a = p.parse_args()

    roles = {}
    if a.classify == "roles":
        roles = {r["mac"].strip().lower(): r["role"].strip() for r in csv.DictReader(open(a.roles))}
    os.makedirs(os.path.dirname(a.log) or ".", exist_ok=True)

    def stop(*_): raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop)

    setup(a)
    i, S, next_cid, prev_t, prev_sv = a.ifname, {}, 100, None, None
    f = open(a.log, "w", newline=""); w = csv.writer(f)
    w.writerow(["t", "mac", "ip", "role", "phy_mbps", "cap_kbit", "delivered_mbps",
                "est_airtime", "est_airtime_total", "ap_tx_frac", "ap_busy_frac"])
    try:
        while True:
            now = time.time()
            cmd = (f"iw dev {i} station dump; echo ==NEIGH==; ip neigh show dev br-lan; "
                   f"echo ==SURVEY==; iw dev {i} survey dump")
            _, out, _ = sh(a.ap, cmd)
            sta_txt, rest = out.split("==NEIGH==")
            neigh_txt, sv_txt = rest.split("==SURVEY==")
            st, ip, sv = parse_stations(sta_txt), parse_neigh(neigh_txt), parse_survey(sv_txt)
            dt = now - prev_t if prev_t else None

            for mac, s in st.items():
                d = S.setdefault(mac, dict(cid=None, phy=None, up=0.0, down=0.0, deliv=0.0,
                                           prx=None, ptx=None, rate=None))
                if dt and d["prx"] is not None:
                    up = max(0, s["rx_b"] - d["prx"]) * 8 / dt / 1e6      # station -> AP
                    dn = max(0, s["tx_b"] - d["ptx"]) * 8 / dt / 1e6      # AP -> station
                    d["up"], d["down"], d["deliv"] = .5*d["up"] + .5*up, .5*d["down"] + .5*dn, dn
                d["prx"], d["ptx"] = s["rx_b"], s["tx_b"]
                if s["tx_mbps"]:
                    d["phy"] = s["tx_mbps"] if d["phy"] is None else .7*d["phy"] + .3*s["tx_mbps"]

            role = {m: role_of(m, S[m], a, roles) for m in st}
            viewers = [m for m in st if role[m] == "viewer" and m in ip]
            n = max(1, len(viewers))
            cmds, caps = [], {}
            for m in viewers:
                d, phy = S[m], (S[m]["phy"] or 6.0)
                if a.mode == "airtime":
                    # converts airtime budget to bits to cap viewer
                    kbit, ceil = a.budget / n * phy * a.eff * 1000, None
                else:
                    kbit, ceil = a.total_cap_kbit / n, a.total_cap_kbit      # may borrow within aggregate
                kbit = max(a.min_kbit, int(kbit)); ceil = int(ceil) if ceil else kbit
                caps[m] = kbit
                if d["cid"] is None:
                    cid = d["cid"] = next_cid; next_cid += 1
                    cmds += [f"class add dev {i} parent 1:2 classid 1:{cid} htb rate {kbit}kbit ceil {ceil}kbit prio 2",
                             f"qdisc add dev {i} parent 1:{cid} handle {cid}: pfifo limit 100",
                             f"filter add dev {i} parent 1: protocol ip prio 2 u32 match ip dst {ip[m]}/32 flowid 1:{cid}"]
                    d["rate"] = kbit
                elif abs(kbit - d["rate"]) / d["rate"] > 0.10:               # deadband: fewer tc calls
                    cmds.append(f"class change dev {i} parent 1:2 classid 1:{d['cid']} htb rate {kbit}kbit ceil {ceil}kbit prio 2")
                    d["rate"] = kbit
            for m, d in S.items():                                           # station became non-viewer: release it
                if d["cid"] is not None and m not in viewers and d["rate"] != 900000:
                    cmds.append(f"class change dev {i} parent 1:2 classid 1:{d['cid']} htb rate 900mbit ceil 900mbit prio 2")
                    d["rate"] = 900000
            tc(a.ap, cmds)

            txf = busyf = ""
            if sv and prev_sv and sv["active"] and prev_sv["active"] and sv["active"] > prev_sv["active"]:
                da = sv["active"] - prev_sv["active"]
                if sv["transmit"] is not None: txf = round((sv["transmit"] - prev_sv["transmit"]) / da, 3)
                if sv["busy"] is not None: busyf = round((sv["busy"] - prev_sv["busy"]) / da, 3)
            est = {m: (S[m]["deliv"] / ((S[m]["phy"] or 6.0) * a.eff)) for m in viewers}
            tot = round(sum(est.values()), 3)
            for m in viewers:
                w.writerow([round(now, 2), m, ip[m], role[m], round(S[m]["phy"] or 0, 1), caps[m],
                            round(S[m]["deliv"], 2), round(est[m], 3), tot, txf, busyf])
            f.flush()
            prev_t, prev_sv = now, sv
            time.sleep(max(0, a.interval - (time.time() - now)))
    except KeyboardInterrupt:
        pass
    finally:
        _, stats, _ = sh(a.ap, f"tc -s class show dev {i}")
        open(a.log + ".tc.txt", "w").write(stats)
        sh(a.ap, f"tc qdisc del dev {i} root 2>/dev/null")
        f.close()
        print("done; wrote", a.log, "and", a.log + ".tc.txt")

if __name__ == "__main__":
    main()