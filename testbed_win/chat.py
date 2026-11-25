#!/usr/bin/env python3
"""Chat-message latency probe (Windows-safe).

The SERVER drives the probes and does all the timing, so every RTT is stamped
on the server laptop's clock (the same clock as the packet capture, the iperf3
logs and the AP poller). No clock sync between laptops is needed.

  server laptop:  python chat.py server --out runs/<run>/chat.csv [--stop-file F]
  each client:    python chat.py client <server_ip> --name viewer1

Every 200 ms the server sends a ~100-byte "chat message" to each registered
client; the client echoes it straight back. Server logs one row per probe:
    t_send, client, seq, rtt_ms        (rtt_ms empty = lost / >2 s)
"""
import argparse, csv, os, select, socket, struct, sys, time

PORT = 9999
INTERVAL = 0.2      # 5 chat messages / s per client
TIMEOUT = 2.0       # a probe unanswered after 2 s counts as lost
PAD = b"x" * 100    # typical chat message size

# time.time() can tick only every ~15 ms on older Windows Pythons, which would
# quantize RTTs. Use perf_counter for the elapsed part, anchored to wall-clock
# once at start so timestamps still line up with the pcap / iperf3 logs.
_W0, _P0 = time.time(), time.perf_counter()
def now_s():
    return _W0 + (time.perf_counter() - _P0)


def server(out_path, stop_file=None):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("", PORT))
    clients = {}        # addr -> name
    pending = {}        # (addr, seq) -> t_send
    seq = 0
    next_tx = now_s()
    f = open(out_path, "w", newline="")
    w = csv.writer(f)
    w.writerow(["t_send", "client", "seq", "rtt_ms"])
    print(f"chat server on :{PORT}, logging to {out_path}", file=sys.stderr)
    try:
        while True:
            if stop_file and os.path.exists(stop_file):
                break
            now = now_s()
            r, _, _ = select.select([s], [], [], max(0.0, min(0.2, next_tx - now)))
            now = now_s()
            if r:
                try:
                    data, addr = s.recvfrom(2048)
                except ConnectionResetError:
                    data = None     # Windows: ICMP port-unreachable from a client that went away
                if data:
                    if data.startswith(b"HELLO "):
                        name = data[6:].decode(errors="replace").strip()
                        if clients.get(addr) != name:
                            print(f"client {name} @ {addr[0]}", file=sys.stderr)
                        clients[addr] = name
                    elif data[:1] == b"P" and len(data) >= 13:
                        n, t0 = struct.unpack("!Id", data[1:13])
                        if pending.pop((addr, n), None) is not None:
                            w.writerow([f"{t0:.3f}", clients.get(addr, addr[0]), n,
                                        f"{(now - t0) * 1000:.2f}"])
            if now >= next_tx:
                for addr in list(clients):
                    try:
                        s.sendto(b"P" + struct.pack("!Id", seq, now) + PAD, addr)
                    except OSError:
                        pass        # client unreachable right now; it will show up as lost
                    pending[(addr, seq)] = now
                seq += 1
                next_tx += INTERVAL
                # expire lost probes
                for key, t0 in list(pending.items()):
                    if now - t0 > TIMEOUT:
                        del pending[key]
                        w.writerow([f"{t0:.3f}", clients.get(key[0], key[0][0]), key[1], ""])
                f.flush()
    except KeyboardInterrupt:
        pass
    finally:
        f.close()


def client(server_ip, name):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    hello = b"HELLO " + name.encode()
    last_hello = 0.0
    print(f"chat client '{name}' -> {server_ip}:{PORT}  (Ctrl-C to stop)", file=sys.stderr)
    try:
        while True:
            now = time.time()
            if now - last_hello > 1.0:
                try:
                    s.sendto(hello, (server_ip, PORT))
                except OSError:
                    pass            # network not up yet; retry next second
                last_hello = now
            r, _, _ = select.select([s], [], [], 0.5)
            if r:
                try:
                    data, addr = s.recvfrom(2048)
                except ConnectionResetError:
                    continue        # Windows: server not listening yet
                if data[:1] == b"P":
                    try:
                        s.sendto(data, addr)    # echo immediately
                    except OSError:
                        pass
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="mode", required=True)
    sp = sub.add_parser("server")
    sp.add_argument("--out", default="chat.csv")
    sp.add_argument("--stop-file", default=None, help="exit when this file exists")
    cp = sub.add_parser("client"); cp.add_argument("server_ip"); cp.add_argument("--name", required=True)
    a = ap.parse_args()
    server(a.out, a.stop_file) if a.mode == "server" else client(a.server_ip, a.name)