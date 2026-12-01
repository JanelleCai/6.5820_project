#!/usr/bin/env python3
"""Device agent: start ONE of these on every streamer / viewer device and leave it running.

  python3 agent.py streamer          [--server 172.16.42.42]
  python3 agent.py viewer --k 0      [--server 172.16.42.42]     (k = 0, 1, 2 ... one per device)

The agent
  * keeps the chat probe client going (UDP 9999, same as `chat.py client`), named
    "streamer" or "viewer<k>";
  * connects to the server laptop's run_e2.py on TCP 9990 and runs iperf3 whenever
    run_e2.py tells it to, then reports the exit code back. When run_e2.py asks for
    --json (viewer streams), the whole iperf3 report goes back too, run_e2.py files it in
    the run folder, and a copy stays in iperf_logs/ next to this script.
It reconnects by itself, so it can be started before or after run_e2.py and stay up
across runs and experiments. Ctrl-C to quit (kills any iperf3 it started).

Only needs Python 3 (standard library) and iperf3 on PATH (Linux: apt install iperf3;
Termux: pkg install iperf3 python).
"""
import argparse, json, os, select, socket, subprocess, sys, threading, time

CTRL_PORT = 9990
CHAT_PORT = 9999
LOG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "iperf_logs")


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def chat_client(server_ip, name, stop):
    """Same behaviour as chat.py client: say HELLO every second, echo probes straight back."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    hello = b"HELLO " + name.encode()
    last_hello = 0.0
    while not stop.is_set():
        now = time.time()
        if now - last_hello > 1.0:
            try:
                s.sendto(hello, (server_ip, CHAT_PORT))
            except OSError:
                pass                # network not up yet; retry next second
            last_hello = now
        r, _, _ = select.select([s], [], [], 0.5)
        if r:
            try:
                data, addr = s.recvfrom(2048)
            except OSError:
                continue            # Windows: server not listening yet
            if data[:1] == b"P":
                try:
                    s.sendto(data, addr)
                except OSError:
                    pass


class Agent:
    def __init__(self, a):
        self.a = a
        self.name = "streamer" if a.role == "streamer" else f"viewer{a.k}"
        self.procs = set()          # a viewer runs one iperf3 per stream, all at once
        self.send_lock = threading.Lock()

    def send(self, sock, obj):
        with self.send_lock:
            sock.sendall((json.dumps(obj) + "\n").encode())

    def run_iperf(self, sock, msg):
        argv = [self.a.iperf3] + msg["args"]
        as_json = "--json" in argv
        tag = msg["id"].split("/")[-1]
        log(f"run {msg['id']}: {' '.join(argv)}")
        tail, out = [], []
        try:
            p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 text=True, encoding="utf-8", errors="replace")
        except OSError as e:
            rc, tail = -1, [f"could not start iperf3: {e}"]
        else:
            self.procs.add(p)
            for ln in p.stdout:
                ln = ln.rstrip()
                if as_json:
                    out.append(ln)              # one JSON document at the end; summarized below
                else:
                    print(f"   {tag} |", ln, flush=True)
                tail = (tail + [ln])[-12:]
            rc = p.wait()
            self.procs.discard(p)
        done = {"done": msg["id"], "rc": rc, "tail": tail}
        if as_json and out:
            done["json"] = "\n".join(out)
            # keep a local copy too, so a dropped control link doesn't lose the receiver's numbers
            os.makedirs(LOG_DIR, exist_ok=True)
            with open(os.path.join(LOG_DIR, msg["id"].replace("/", "_") + ".json"), "w") as f:
                f.write(done["json"])
            print(f"   {tag} | {iperf_summary(done['json'])}", flush=True)
        log(f"run {msg['id']} finished, exit code {rc}")
        try:
            self.send(sock, done)
        except OSError:
            pass

    def kill(self):
        for p in list(self.procs):
            if p.poll() is None:
                log("stopping iperf3")
                p.terminate()
                try:
                    p.wait(3)
                except subprocess.TimeoutExpired:
                    p.kill()

    def serve(self, sock):
        self.send(sock, {"hello": self.name, "role": self.a.role, "k": self.a.k,
                         "iperf3": iperf3_version(self.a.iperf3)})
        for line in sock.makefile("r", encoding="utf-8", errors="replace"):
            msg = json.loads(line)
            cmd = msg.get("cmd")
            if cmd == "run":
                threading.Thread(target=self.run_iperf, args=(sock, msg), daemon=True).start()
            elif cmd == "kill":
                self.kill()
            elif cmd == "reject":
                log(f"server rejected this agent: {msg.get('why')}")
                sys.exit(1)

    def main(self):
        stop = threading.Event()
        threading.Thread(target=chat_client, args=(self.a.server, self.name, stop), daemon=True).start()
        log(f"agent '{self.name}' -> {self.a.server}  (chat probes on, waiting for run_e2.py)")
        waiting_logged = False
        try:
            while True:
                try:
                    sock = socket.create_connection((self.a.server, CTRL_PORT), timeout=3)
                except OSError:
                    if not waiting_logged:
                        log(f"run_e2.py not reachable on {self.a.server}:{CTRL_PORT} yet; retrying")
                        waiting_logged = True
                    time.sleep(2)
                    continue
                sock.settimeout(None)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
                log("connected to run_e2.py")
                waiting_logged = False
                try:
                    self.serve(sock)
                except (OSError, ValueError):
                    pass
                log("lost connection to run_e2.py; reconnecting")
                self.kill()             # never leave an iperf3 running without a run
                sock.close()
                time.sleep(2)
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            self.kill()


def iperf_summary(text):
    """One line from an iperf3 --json report: what this end received (it's the receiver with -R)."""
    try:
        o = json.loads(text)
    except ValueError:
        return "iperf3 output was not JSON"
    if o.get("error"):
        return f"iperf3 error: {o['error']}"
    end = o.get("end", {})
    s = end.get("sum") if "lost_packets" in end.get("sum", {}) else end.get("sum_received", {})
    line = f"received {s.get('bits_per_second', 0) / 1e6:.2f} Mbit/s over {s.get('seconds', 0):.1f} s"
    if "lost_packets" in s:
        line += f", lost {s['lost_packets']}/{s.get('packets', 0)} ({s.get('lost_percent', 0):.1f}%)"
    return line


def iperf3_version(exe):
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=5).stdout
        return out.splitlines()[0] if out else "?"
    except (OSError, subprocess.TimeoutExpired):
        sys.exit(f"iperf3 not found ('{exe}'); install it or pass --iperf3 /path/to/iperf3")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("role", choices=["streamer", "viewer"])
    ap.add_argument("--k", type=int, default=None, help="viewer number (0, 1, ...), one per viewer device")
    ap.add_argument("--server", default="172.16.42.42", help="server laptop IP (its 172.16.42.x address)")
    ap.add_argument("--iperf3", default="iperf3", help="path to iperf3")
    a = ap.parse_args()
    if a.role == "viewer" and (a.k is None or not 0 <= a.k <= 19):
        ap.error("viewers need --k between 0 and 19")
    Agent(a).main()
