#!/usr/bin/env python3
"""Experiment 2 (load sweep) driver: runs every run of the sweep by itself.

Start order (each device runs ONE script and leaves it running):
  1. every streamer / viewer device:  python3 agent.py streamer
                                      python3 agent.py viewer --k 0     (--k 1 on the next viewer, ...)
  2. server laptop (venv active):     python run_e2.py --viewers 2
     It waits until the streamer and every viewer agent are connected, then runs the plan.

Each run follows the runbook's 60 s script:
  check   no iperf3 / dumpcap left over from before (killed and logged if found)
  start   run_server.sh e2_v<N>_r<k> auto <N> 6 <ap_if> auto, wait for 'recording run'
  t=0     streamer: iperf3 -c SERVER -p 5201 -u -b 6M -l 1200 -t 60
  t=20    N viewer streams spread evenly over the viewer devices; each stream is its own
          iperf3 -c SERVER -p <5210, 5211, ...> -R -u -b 5M -t 35 --json   (no -P: the Windows
          iperf3 server hangs on UDP -R with -P > 1)
  end     run_server.sh stops itself 3 s after the streamer's test ends
  after   each viewer stream's iperf3 report -> <run>/viewer<k>_<port>.json (what the viewer
          actually received; server.pcap only shows what was sent), leftover check,
          analyze.py on the run, short pause
Plan order: r1 of every level, then r2 of every level, ... so slow drift hits every level
equally. After each repeat, analyze.py --sweep -> <session>/sweep_r<k>/sweep.png.

Output: runs/e2_<date>_<time>/ (or e2t_ with --tcp) holding every run folder, runlog.csv
(one row per run, including failures) and the sweep folders.

  python run_e2.py --viewers 2                         # full sweep, 3 repeats
  python run_e2.py --viewers 2 --tcp                   # e2t: greedy TCP viewers
  python run_e2.py --viewers 2 --levels 4 --repeats 1 --first-repeat 2   # redo one run
Ctrl-C stops the current run cleanly and ends the session.

Phones that only have an iperf3 app (no agent.py): run ONE iperf3 server on each phone and
leave it up for the whole session. Phones are numbered after the agent viewers, and viewer k
listens on 5210+k. E.g. one agent viewer (viewer0) plus one phone (viewer1):
      phone:  -s -p 5211
  python run_e2.py --viewers 1 --phones 172.16.42.A
The laptop then sends that phone's viewer traffic itself (iperf3 -c <phone> -p 5210+k -t 35):
UDP is ONE flow per phone at streams x 5 Mbps (the Windows iperf3 hangs on UDP -P > 1);
--tcp uses -P <streams>. Viewer phones get no chat probes (the streamer still does).
"""
import argparse, csv, json, os, shutil, socket, subprocess, sys, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
GIT_BASH = r"C:\Program Files\Git\bin\bash.exe"
CTRL_PORT = 9990
# analyze.py needs dpkt/pandas/matplotlib from the project venv; use it even if it isn't activated
VENV_PY = os.path.join(HERE, "..", ".venv", "Scripts", "python.exe")
PY = os.path.abspath(VENV_PY) if os.path.exists(VENV_PY) else sys.executable


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


# ------------------------------------------------------------------ agent hub
class Hub:
    """Accepts agent.py connections; tracks who is connected and collects their results."""

    def __init__(self, port):
        self.agents = {}            # name -> (sock, ip, hello, send_lock)
        self.done = {}              # command id -> result message
        self.cv = threading.Condition()
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            srv.bind(("", port))
        except OSError as e:
            sys.exit(f"can't listen on TCP {port} ({e}); is another run_e2.py still running?")
        srv.listen()
        threading.Thread(target=self._accept, args=(srv,), daemon=True).start()

    def _accept(self, srv):
        while True:
            c, addr = srv.accept()
            threading.Thread(target=self._serve, args=(c, addr[0]), daemon=True).start()

    def _serve(self, c, ip):
        name = None
        try:
            for line in c.makefile("r", encoding="utf-8", errors="replace"):
                msg = json.loads(line)
                if "hello" in msg:
                    with self.cv:
                        old = self.agents.get(msg["hello"])
                        if old and old[1] != ip:    # two devices claim the same role / --k
                            c.sendall((json.dumps({"cmd": "reject", "why": f"{msg['hello']} is already "
                                                   f"connected from {old[1]}; use another --k"}) + "\n").encode())
                            log(f"rejected a second {msg['hello']} from {ip} (already on {old[1]})")
                            return
                        name = msg["hello"]
                        self.agents[name] = (c, ip, msg, threading.Lock())
                        self.cv.notify_all()
                    if old and old[0] is not c:
                        old[0].close()      # same device reconnected; drop the stale link
                    log(f"agent {name} connected from {ip}  ({msg.get('iperf3')})")
                elif "done" in msg:
                    with self.cv:
                        self.done[msg["done"]] = msg
                        self.cv.notify_all()
        except (OSError, ValueError):
            pass
        finally:
            with self.cv:
                if name and name in self.agents and self.agents[name][0] is c:
                    del self.agents[name]
                    log(f"agent {name} disconnected")
                self.cv.notify_all()
            c.close()

    def send(self, name, obj):
        a = self.agents.get(name)
        if not a:
            return False
        try:
            with a[3]:
                a[0].sendall((json.dumps(obj) + "\n").encode())
            return True
        except OSError:
            return False

    def wait_for(self, names):
        last = None
        with self.cv:
            while True:
                missing = [n for n in names if n not in self.agents]
                if not missing:
                    return
                if missing != last:
                    log(f"waiting for agent(s): {', '.join(missing)}")
                    last = missing
                self.cv.wait(1)

    def results(self, ids, timeout):
        with self.cv:
            self.cv.wait_for(lambda: all(i in self.done for i in ids), timeout)
            return {i: self.done.get(i) for i in ids}


# ------------------------------------------------------------ process hygiene
def running(image):
    out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {image}", "/FO", "CSV", "/NH"],
                         capture_output=True, text=True).stdout
    return sum(1 for ln in out.splitlines() if ln.lower().startswith(f'"{image.lower()}"'))


def kill_leftovers(when):
    """Return a note if anything was left over (and kill it), '' if clean."""
    n_ip, n_dc = running("iperf3.exe"), running("dumpcap.exe")
    if not (n_ip or n_dc):
        return ""
    note = f"{when}: {n_ip} iperf3 + {n_dc} dumpcap left over, killed"
    log("WARNING " + note)
    for image, n in (("iperf3.exe", n_ip), ("dumpcap.exe", n_dc)):
        if n:
            subprocess.run(["taskkill", "/F", "/IM", image], capture_output=True)
    time.sleep(1)
    return note


# ------------------------------------------------- laptop-side iperf3 (phones)
def local_iperf(a, hub, vid, args):
    """Run iperf3 on the laptop and file the result in hub.done, like an agent would."""
    tail, out = [], []
    try:
        p = subprocess.Popen([a.iperf3, *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, encoding="utf-8", errors="replace")
        for ln in p.stdout:
            out.append(ln.rstrip())
            tail = (tail + [ln.rstrip()])[-12:]
        rc = p.wait()
    except OSError as e:
        rc, tail = -1, [f"could not start iperf3: {e}"]
    done = {"done": vid, "rc": rc, "tail": tail}
    if "--json" in args and out:
        done["json"] = "\n".join(out)
    with hub.cv:
        hub.done[vid] = done
        hub.cv.notify_all()


def iperf_error(res):
    """Short reason for a failed iperf3 run: its JSON 'error' if it sent one, else its last lines."""
    if res is None:
        return "no result"
    try:
        err = json.loads(res.get("json") or "{}").get("error")
    except ValueError:
        err = None
    return err or " / ".join(res["tail"][-2:])


def save_viewer_reports(run_dir, res, vids):
    """Write each viewer stream's iperf3 --json report into the run folder as
    viewer<k>_<port>.json; analyze.py reads them as what the viewers actually received."""
    n = 0
    for vid, k in vids.items():
        r = res.get(vid)
        if r and r.get("json"):
            port = vid.rsplit("/", 1)[-1].rsplit(":", 1)[-1]      # agent: .../5213, phone: .../ip:5211
            with open(os.path.join(run_dir, f"viewer{k}_{port}.json"), "w", encoding="utf-8") as f:
                f.write(r["json"])
            n += 1
    return n


def check_phones(a):
    """1 s test against every phone's iperf3 server; exit with a hint if one doesn't answer."""
    for j, ip in enumerate(a.phones):
        k = a.viewers + j                   # phones are numbered after the agent viewers
        port = 5210 + k
        try:
            p = subprocess.run([a.iperf3, "-c", ip, "-p", str(port), "-u", "-b", "1M", "-t", "1"],
                               capture_output=True, text=True, timeout=30)
            err = "" if p.returncode == 0 else ((p.stdout + p.stderr).strip().splitlines() or ["?"])[-1]
        except subprocess.TimeoutExpired:
            err = "no answer in 30 s"
        if err:
            sys.exit(f"phone {k} ({ip}) did not answer on port {port}: {err}\n"
                     f"  start the server in its iperf3 app with:  -s -p {port}")
        log(f"phone {k} ({ip}:{port}) ok")


# ------------------------------------------------------------------ one run
def split_streams(n, viewers):
    """Spread n streams over the viewer devices as evenly as possible: {k: streams}."""
    shares = {k: n // viewers + (1 if k < n % viewers else 0) for k in range(viewers)}
    return {k: p for k, p in shares.items() if p}


def do_run(a, hub, session, run_name, n_streams):
    row = {"run": run_name, "viewer_streams": n_streams, "folder": "", "streams_per_viewer": "",
           "streamer_rc": "", "viewer_rcs": "", "notes": []}
    shares = split_streams(n_streams, a.viewers + len(a.phones)) if n_streams else {}
    row["streams_per_viewer"] = " ".join(f"v{k}:{p}" for k, p in shares.items())

    hub.wait_for(["streamer"] + [f"viewer{k}" for k in range(a.viewers)])
    pre = kill_leftovers("before run")
    if pre:
        row["notes"].append(pre)

    env = os.environ.copy()
    env["PATH"] = os.path.dirname(PY) + os.pathsep + env.get("PATH", "")   # venv python
    env["RUNS_SUBDIR"] = session
    srv = subprocess.Popen([GIT_BASH, "./run_server.sh", run_name, a.usb_if, str(n_streams),
                            str(a.streamer_mbps), a.ap_if, "auto"],
                           cwd=HERE, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           text=True, encoding="utf-8", errors="replace", bufsize=1)
    recording = threading.Event()
    folder = {}

    def pump():
        for ln in srv.stdout:
            ln = ln.rstrip()
            if ln.startswith("recording run"):
                recording.set()
            if ln.startswith("saved to "):
                folder["path"] = ln[len("saved to "):].strip()
            if ln.startswith(("recording run", "streamer test", "WARNING", "ERROR", "saved to", "using")):
                print("    [run_server]", ln, flush=True)
    threading.Thread(target=pump, daemon=True).start()

    while not recording.wait(0.5):
        if srv.poll() is not None:
            row["notes"].append("run_server.sh exited before recording started")
            return row, False                       # setup problem: stop the session
    time.sleep(2)                                   # let chat clients re-register

    t0 = time.monotonic()
    sid = f"{run_name}/streamer"
    hub.send("streamer", {"cmd": "run", "id": sid,
                          "args": ["-c", a.server_ip, "-p", "5201", "-u", "-b", f"{a.streamer_mbps}M",
                                   "-l", "1200", "-t", str(a.duration)]})
    log(f"t=0   streamer started ({a.streamer_mbps} Mbps UDP, {a.duration} s)")
    vids = {}                                       # command id -> viewer k
    if shares:
        # Agent viewers (k < a.viewers): one iperf3 -R per stream, each on its own laptop
        # port (5210, 5211, ...), because the laptop's Windows iperf3 hangs on UDP -R with -P > 1.
        # Phone viewers (k >= a.viewers): the laptop sends to the phone's iperf3 server on
        # port 5210+k: one UDP flow at streams x rate (UDP -P > 1 hangs here too), or TCP -P.
        launches = []                               # (vid, k, start function taking -t seconds)
        port = 5210
        for k, p in shares.items():
            if k < a.viewers:
                mode = [] if a.tcp else ["-u", "-b", f"{a.viewer_mbps}M"]
                for _ in range(p):
                    vid = f"{run_name}/viewer{k}/{port}"
                    launches.append((vid, k, lambda dur, vid=vid, k=k, port=port, mode=mode: hub.send(
                        f"viewer{k}", {"cmd": "run", "id": vid,
                                       "args": ["-c", a.server_ip, "-p", str(port), "-R", *mode,
                                                "-t", str(dur), "--json"]})))
                    port += 1
            else:
                pport, ip = 5210 + k, a.phones[k - a.viewers]
                mode = ["-P", str(p)] if a.tcp else ["-u", "-b", f"{p * a.viewer_mbps}M"]
                vid = f"{run_name}/viewer{k}/{ip}:{pport}"
                launches.append((vid, k, lambda dur, vid=vid, ip=ip, pport=pport, mode=mode: threading.Thread(
                    target=local_iperf, daemon=True,
                    # --get-server-output: the phone is the receiver here, so pull its report back
                    args=(a, hub, vid, ["-c", ip, "-p", str(pport), *mode, "-t", str(dur),
                                        "--json", "--get-server-output"])).start()))
        # --ramp S: launches start evenly spread over S seconds (whole seconds), and each is
        # shortened so they all still end at viewer_start + viewer_duration (e3 "ramp")
        n = len(launches)
        offs = [round(i * a.ramp / (n - 1)) if n > 1 else 0 for i in range(n)]
        for (vid, k, start), off in zip(launches, offs):
            time.sleep(max(0.0, t0 + a.viewer_start + off - time.monotonic()))
            start(max(1, a.viewer_duration - off))
            vids[vid] = k
        log(f"t={a.viewer_start}  viewers started: {row['streams_per_viewer']}"
            f" ({'greedy TCP' if a.tcp else f'{a.viewer_mbps} Mbps UDP'} per stream)"
            + (f", ramped over t={a.viewer_start}..{a.viewer_start + offs[-1]} s" if a.ramp else ""))
        row["start_offsets_s"] = " ".join(map(str, offs)) if a.ramp else ""

    try:
        srv.wait(timeout=a.duration + 240)
    except subprocess.TimeoutExpired:
        row["notes"].append("run_server.sh did not stop by itself")
        srv.kill()
    res = hub.results([sid] + list(vids), timeout=10)
    # run_server prints a Git Bash path (/c/.../testbed_win/runs/<session>/<run>); keep the part under runs/
    row["folder"] = folder["path"].split("/runs/", 1)[-1] if "/runs/" in folder.get("path", "") else ""

    sr = res.get(sid)
    row["streamer_rc"] = "" if sr is None else sr["rc"]
    if sr is None or sr["rc"] != 0:
        row["notes"].append("streamer iperf3 failed: " +
                            ("no result" if sr is None else " / ".join(sr["tail"][-2:])))
    rcs = []
    for vid, k in vids.items():
        vr = res.get(vid)
        port = vid.rsplit("/", 1)[-1]
        rcs.append(f"v{k}@{port}:{'?' if vr is None else vr['rc']}")
        if vr is None or vr["rc"] != 0:
            row["notes"].append(f"viewer{k} port {port} iperf3 failed: " + iperf_error(vr))
    row["viewer_rcs"] = " ".join(rcs)
    if row["folder"] and vids:
        got = save_viewer_reports(os.path.join(HERE, "runs", row["folder"]), res, vids)
        if got < len(vids):
            row["notes"].append(f"viewer reports saved for {got} of {len(vids)} streams")
    for name in ["streamer"] + [f"viewer{k}" for k in set(vids.values()) if k < a.viewers]:
        hub.send(name, {"cmd": "kill"})            # in case anything is still running

    post = kill_leftovers("after run")
    if post:
        row["notes"].append(post)
    if row["folder"]:
        err = analyze([os.path.join("runs", row["folder"])])
        if err:
            row["notes"].append(f"analyze.py failed: {err}")
    return row, True


def analyze(args):
    """Run analyze.py; return '' on success or its last error line."""
    p = subprocess.run([PY, "analyze.py", *args], cwd=HERE, capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    if p.returncode == 0:
        return ""
    lines = (p.stderr or p.stdout).strip().splitlines()
    return lines[-1] if lines else f"exit code {p.returncode}"


# ---------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--viewers", type=int, default=0, help="number of viewer devices running agent.py (viewer0..)")
    ap.add_argument("--phones", default="", help="comma-separated IPs of viewer phones running 'iperf3 -s -p 5210+k'; "
                                                 "they are numbered after the agent viewers")
    ap.add_argument("--iperf3", default=shutil.which("iperf3"), help="laptop's iperf3 (for --phones)")
    ap.add_argument("--levels", default="0,1,2,4,6,8,12", help="total viewer streams per run")
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--first-repeat", type=int, default=1, help="number of the first repeat (to redo r2 etc.)")
    ap.add_argument("--tcp", action="store_true", help="e2t: greedy TCP viewers instead of 5 Mbps UDP")
    ap.add_argument("--server-ip", default="172.16.42.42")
    ap.add_argument("--usb-if", default="auto")
    ap.add_argument("--ap-if", default="wlan0-1")
    ap.add_argument("--streamer-mbps", type=int, default=6)
    ap.add_argument("--viewer-mbps", type=int, default=5)
    ap.add_argument("--duration", type=int, default=60, help="streamer test length (s)")
    ap.add_argument("--viewer-start", type=int, default=20, help="viewers start at this t (s)")
    ap.add_argument("--viewer-duration", type=int, default=35, help="viewer test length (s)")
    ap.add_argument("--pause", type=int, default=10, help="seconds between runs")
    ap.add_argument("--ramp", type=int, default=0,
                    help="e3 ramp: spread the viewer starts evenly over this many seconds "
                         "(0 = all at viewer-start, i.e. burst); all still end together")
    ap.add_argument("--exp", default=None,
                    help="experiment name used for the session folder and run names "
                         "(default e2, or e2t with --tcp); e.g. e3_burst, e3_ramp")
    a = ap.parse_args()
    if os.name == "nt":
        # keep Windows from idle-sleeping mid-session (unattended runs); ends when we exit
        import ctypes
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
    a.phones = [ip.strip() for ip in a.phones.split(",") if ip.strip()]
    if not a.viewers and not a.phones:
        sys.exit("give --viewers N (agent.py viewers) and/or --phones IP,IP (iperf3-app viewers)")
    if a.phones and not a.iperf3:
        sys.exit("iperf3 not on PATH; pass --iperf3 C:/path/to/iperf3.exe")
    if subprocess.run([PY, "-c", "import dpkt, pandas, matplotlib"], capture_output=True).returncode:
        sys.exit(f"{PY} can't import dpkt/pandas/matplotlib (needed by analyze.py); "
                 r"create the venv: python -m venv .venv, then .venv\Scripts\pip install -r requirements.txt")
    if not os.path.exists(GIT_BASH):
        sys.exit(f"Git Bash not found at {GIT_BASH}")
    levels = [int(x) for x in a.levels.split(",")]
    if max(levels) > 20:
        sys.exit("at most 20 viewer streams (one port each, 5210-5229)")

    exp = a.exp or ("e2t" if a.tcp else "e2")
    session = f"{exp}_{time.strftime('%Y-%m-%d_%H-%M-%S')}"
    sdir = os.path.join(HERE, "runs", session)
    os.makedirs(sdir)
    json.dump(vars(a), open(os.path.join(sdir, "session.json"), "w"), indent=1)
    plan = [(r, n) for r in range(a.first_repeat, a.first_repeat + a.repeats) for n in levels]
    log(f"session {session}: {len(plan)} runs (levels {levels} x repeats "
        f"r{a.first_repeat}..r{a.first_repeat + a.repeats - 1}), about {len(plan) * 85 // 60} min")

    if a.phones:
        check_phones(a)
    hub = Hub(CTRL_PORT)
    fields = ["run", "folder", "viewer_streams", "streams_per_viewer", "start_offsets_s",
              "streamer_rc", "viewer_rcs", "notes"]
    runlog = open(os.path.join(sdir, "runlog.csv"), "w", newline="")
    w = csv.DictWriter(runlog, fieldnames=fields, extrasaction="ignore")
    w.writeheader()
    done_by_repeat, failed = {}, []
    try:
        for i, (r, n) in enumerate(plan, 1):
            name = f"{exp}_v{n}_r{r}"
            log(f"===== run {i}/{len(plan)}: {name}")
            row, ok = do_run(a, hub, session, name, n)
            row["notes"] = "; ".join(row["notes"])
            w.writerow(row); runlog.flush()
            log(f"{name}: {'OK' if not row['notes'] else 'CHECK: ' + row['notes']}  -> runs/{row['folder']}")
            if row["notes"]:
                failed.append(name)
            if not ok:
                log("stopping: fix the problem above and start run_e2.py again")
                break
            if row["folder"]:
                done_by_repeat.setdefault(r, []).append(os.path.join("runs", row["folder"]))
            if i == len(plan) or plan[i][0] != r:    # repeat finished -> sweep plot
                runs = done_by_repeat.get(r, [])
                if len(runs) > 1:
                    out = os.path.join("runs", session, f"sweep_r{r}")
                    os.makedirs(os.path.join(HERE, out), exist_ok=True)
                    err = analyze(["--sweep", "--out", out, *runs])
                    log(f"repeat r{r} done -> " + (f"sweep FAILED: {err}" if err else f"{out}/sweep.png"))
            if i < len(plan):
                time.sleep(a.pause)
    except KeyboardInterrupt:
        log("Ctrl-C: stopping")
        for name in list(hub.agents):
            hub.send(name, {"cmd": "kill"})
        time.sleep(3)
        kill_leftovers("after Ctrl-C")
    finally:
        runlog.close()
    log(f"session folder: runs/{session}   (runlog.csv lists every run)")
    if failed:
        log(f"runs to check / redo: {', '.join(failed)}")


if __name__ == "__main__":
    main()
