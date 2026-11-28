# Experiment 2: load sweep — how to run it

## What e2 measures

How much viewer download traffic the AP can carry before the streamer's 6 Mbps upload
breaks (and, separately, before chat latency degrades).

Every run is the same 60 s script, only the viewer load changes:

| t (s)   | what happens                                                     |
|---------|------------------------------------------------------------------|
| 0       | streamer starts uploading 6 Mbps UDP to the laptop (port 5201)   |
| 20      | viewers start downloading, 5 Mbps per stream                     |
| 55      | viewers stop                                                     |
| 60 (+3) | streamer stops; recording ends 3 s later                         |

Chat probes (UDP 9999) run the whole time from the streamer.

- **Load levels:** 0, 1, 2, 4, 6, 8, 12 viewer streams in total, split across the viewers.
- **Repeats:** 3. Run order is r1 of every level, then r2, then r3, so slow drift
  (neighbours' WiFi, battery, heat) hits every level equally.
- **Result:** N\*, the first level where the streamer stays under 90% of 6 Mbps or over
  2% loss for 3 s, or chat's median RTT doubles compared to level 0. Single-device download
  capacity was about 20 Mbps, so expect N\* around 4.
- **Variant e2t:** the same sweep with greedy TCP viewers instead of 5 Mbps UDP.

The full sweep is 21 runs and takes about 30 min. It runs unattended.

## The devices

| Device | Role | Runs |
|---|---|---|
| Windows laptop, wired to the Pineapple's USB-C | server + all measurements | `run_e2.py` (starts `run_server.sh` per run) |
| Linux laptop A | streamer | `agent.py streamer` |
| Linux laptop B | viewer 0 | `agent.py viewer --k 0` |
| Phone (iperf3 app only) | viewer 1 | an iperf3 **server**: `-s -p 5211` |

The agents are long-running. They connect to `run_e2.py` on the laptop (TCP 9990) and run
iperf3 whenever it tells them to. They also send the chat probes.

The phone can't run an agent, so it runs one iperf3 server for the whole session, and the
laptop sends the phone's share of the download traffic itself. The phone listens on
**5211** because agent viewers are numbered first and phones after them: Linux laptop B =
viewer 0, phone = viewer 1, and phone viewer k listens on 5210 + k.

Start each device once. Everything stays running across all 21 runs and across e2/e2t.

---

## One-time setup

### Windows laptop (server)
Already done on Janelle's laptop. Check these if you use a different laptop:
- Pineapple plugged into USB-C, with a `172.16.42.42` address (`ipconfig`).
- Git Bash at `C:\Program Files\Git\bin\bash.exe`.
- Wireshark + Npcap (for `dumpcap`), and `iperf3` on PATH (`iperf3 --version` in PowerShell).
- Windows Firewall allows inbound for `iperf3.exe` and `python.exe` (Public profile), plus
  ICMPv4 echo.
- Project venv: `.venv` at the project root, with `pip install -r requirements.txt`.
- SSH key login to the Pineapple works (`ssh root@172.16.42.1` doesn't ask for a password).
  `ap_poll.py` needs this for the AP stats.

### Both Linux laptops
```bash
sudo apt install iperf3 python3     # say "No" if asked to start iperf3 as a daemon
```
Get the latest `testbed_win/agent.py` onto each laptop. Either `git pull` in your clone of
the repo, or copy it from the Windows laptop:
```powershell
scp testbed_win\agent.py <user>@<linux-laptop-ip>:~/
```
Connect both laptops to the Pineapple's WiFi, **`nms_b`**, and turn off any other network
(wired Ethernet, other WiFi), so all traffic goes through the Pineapple.

### Phone
- Install an iperf3 app that has a **server mode** (it must accept `-s`). On Android,
  "Magic iPerf" or similar. Many iOS apps are client-only; check before relying on one.
- Connect to `nms_b`, and turn **mobile data off**.
- Keep the screen on and the app in front during the session. On Android, also turn off
  battery optimisation for the app.

### Find every device's IP (and MAC)
From PowerShell on the Windows laptop:
```powershell
ssh root@172.16.42.1 "cat /tmp/dhcp.leases; iw dev wlan0-1 station dump | grep Station"
```
- The **leases** list every device that has ever been given an address, one per line:
  `<expiry> <MAC> <IP> <hostname> ...`. The list includes devices that are no longer connected.
- The **`Station`** lines are the devices connected to `nms_b` right now. Use them to tell
  current devices from old leases.

To be sure which MAC is which, check on the device itself and match it to the output above:

| Device | Where to find the MAC it uses on `nms_b` |
|---|---|
| Linux laptop | `iw dev`, the `addr` line under the WiFi interface (or `ip link`, the `link/ether` of `wl...`) |
| iPhone | Settings → Wi-Fi → ⓘ next to `nms_b` → **Wi-Fi Address** |
| Android | Settings → Network/Wi-Fi → `nms_b` → details/advanced → **MAC address** |

Phones use a random "private" MAC per network, so its address won't match the one in the
phone's "About" screen. On an iPhone, set **Rotate Wi-Fi Address** (or "Private Wi-Fi
Address: Rotating") to **Off/Fixed** for `nms_b`, so the MAC and IP don't change mid-study.

Note the **phone's IP**; you'll pass it to `run_e2.py`.

Optional, but recommended: put all three MACs in `testbed_win/roles.csv`. `analyze.py` then
breaks the AP's per-station airtime and retries down by role:
```csv
mac,role
84:3a:4b:d6:da:4c,streamer
<linux-laptop-B-mac>,viewer
<phone-mac>,viewer
```
Extra columns (like a `tag` for your own notes) are ignored. Every role gets its own airtime
column, so mark a device that's connected but not part of the session as `idle` rather than
`viewer`. Each run saves a copy of `roles.csv` in its folder, and `analyze.py` uses that copy.
So editing `roles.csv` later doesn't change how earlier runs are analyzed.
(`84:3a:4b:d6:da:4c` is the current streamer laptop. Phones often use a random MAC per
network, so take the phone's MAC from the leases file, not from its "About" screen.)

---

## Running the sweep

Start things in this order. Steps 1–3 can be done in any order, and `run_e2.py` waits for
whatever is missing. But step 4 checks the phone right away, so start the phone first.

**1. Phone: start the server.** In the iperf3 app, server mode, arguments:
```
-s -p 5211
```

**2. Linux laptop A (streamer):**
```bash
python3 agent.py streamer
```
It prints `run_e2.py not reachable ... retrying` until step 4. That's expected.

**3. Linux laptop B (viewer 0):**
```bash
python3 agent.py viewer --k 0
```

**4. Windows laptop: PowerShell, from the project folder:**
```powershell
.venv\Scripts\Activate.ps1
cd testbed_win
python run_e2.py --viewers 1 --phones <phone_ip>
```
`--viewers 1` is the number of agent viewers (laptop B). `--phones` lists the phone viewers.

What happens next:
1. `phone 1 (<ip>:5211) ok`: a 1-second test against the phone passed.
2. `agent streamer connected`, `agent viewer0 connected`.
3. Then, for each of the 21 runs:
   - a leftover-process check
   - `[run_server] recording run ...`
   - `t=0 streamer started`
   - `t=20 viewers started: v0:2 v1:2 ...`
   - `[run_server] saved to ...`
   - a one-line verdict: `OK`, or `CHECK: <what went wrong>`
4. After each repeat: `repeat rN done -> .../sweep.png`.

Don't touch anything until it prints `session folder: ...` at the end.

### Simpler first session: one laptop viewer, no phone

To do a sweep with only Linux laptop B as the viewer, skip the phone entirely (no server, no
`--phones`):

1. Linux laptop A: `python3 agent.py streamer`
2. Linux laptop B: `python3 agent.py viewer --k 0`
3. Windows laptop:
   ```powershell
   .venv\Scripts\Activate.ps1
   cd testbed_win
   python run_e2.py --viewers 1
   ```

Every stream then comes from laptop B, as separate 5 Mbps flows: 12 streams = 12 iperf3s
on laptop B. The output and everything else are the same as below. Write down that a session
was single-viewer: N\* may come out higher than with several viewer devices, since one
station is easier for the AP to serve than several.

To check the setup before committing 30 min, do a short trial first:
```powershell
python run_e2.py --viewers 1 --levels 0,4 --repeats 1
```
Two runs, about 3 min. Both should end in `OK`.

### How the streams are split

| Total streams | Linux laptop B (viewer 0) | Phone (viewer 1) |
|---|---|---|
| 0 | – | – |
| 1 | 1 × 5 Mbps | – |
| 2 | 1 × 5 Mbps | 5 Mbps |
| 4 | 2 × 5 Mbps | 10 Mbps |
| 6 | 3 × 5 Mbps | 15 Mbps |
| 8 | 4 × 5 Mbps | 20 Mbps |
| 12 | 6 × 5 Mbps | 30 Mbps |

The Linux viewer runs one iperf3 per stream (`iperf3 -c 172.16.42.42 -p 5210.. -R -u -b 5M -t 35`).
The phone gets **one** UDP flow at the combined rate. The laptop's Windows iperf3 hangs on
UDP with `-P` > 1, so multiple streams can't be sent to the phone as separate flows. For
UDP at a fixed rate this is the same load on the network. In e2t (TCP), the phone really
does get `-P <streams>` separate flows.

### Afterwards: the TCP variant (e2t)
Leave the phone server and both agents running, and on the Windows laptop:
```powershell
python run_e2.py --viewers 1 --phones <phone_ip> --tcp
```

---

## Output

Everything from one session goes in `testbed_win/runs/e2_<date>_<time>/`
(`e2t_...` with `--tcp`):

```
e2_2026-11-27_21-00-00/
  session.json              settings used
  runlog.csv                one row per run: folder, stream split, exit codes, problems
  e2_v0_r1_<time>/          one folder per run (pcap, iperf JSON, chat.csv, AP stats, plots)
  e2_v1_r1_<time>/
  ...
  sweep_r1/sweep.png        goodput / loss / chat RTT vs. load, one plot per repeat
  sweep_r2/  sweep_r3/
```
`analyze.py` runs on each run as soon as the run finishes. To re-analyze one by hand:
`python analyze.py runs/<session>/<run_folder>`.

## Redoing a run

At the end, `run_e2.py` lists the runs marked `CHECK`. To redo one, for example 4 streams
of repeat 2:
```powershell
python run_e2.py --viewers 1 --phones <phone_ip> --levels 4 --repeats 1 --first-repeat 2
```
This makes a new small session folder. Replace the bad run with it when you collect results.

**Ctrl-C** on the Windows laptop stops the current run cleanly: it kills every iperf3, and
the agents stop theirs. Start `run_e2.py` again to continue. The agents and the phone server
don't need restarting.

---

## Troubleshooting

| Message | Meaning / fix |
|---|---|
| `phone 1 (...) did not answer on port 5211` | Phone server not running, wrong port, wrong IP, or the phone left `nms_b`. Restart the server with `-s -p 5211` and recheck the IP in the leases file. |
| `waiting for agent(s): viewer0` (forever) | Laptop B's agent isn't running or can't reach `172.16.42.42`. Check it's on `nms_b`, then `ping 172.16.42.42` from it. |
| `rejected a second viewer0 from ...` | Two devices were both started with `--k 0`. |
| `viewer1 ... the server is busy running a test` | The phone's iperf3 server is stuck from an earlier test. Stop and restart it in the app, then redo that run. |
| `viewerN ... failed` / `streamer iperf3 failed` | The device lost WiFi or went to sleep. See `runlog.csv` for the iperf3 error, then redo the run. |
| `WARNING before run: N iperf3 ... left over, killed` | Something else was running iperf3 on the Windows laptop. It's killed automatically. Don't run iperf3 by hand on the laptop during a session. |
| `run_server.sh exited before recording started` | Usually the Pineapple USB link is down (no `172.16.42.x` in `ipconfig`) or dumpcap failed. The session stops; fix it and start again. |
| `analyze.py failed: ...` | The data is still saved. Re-run `python analyze.py runs/<session>/<run>` to see the full error. |

## Known limits

- The phone sends no chat probes, so chat latency comes from the streamer only. That's the
  user who matters most here.
- The phone's share of the load arrives as one UDP flow rather than separate 5 Mbps
  streams (see above).
- The full setup has been tested only on the Windows laptop itself, with stand-in devices.
  It hasn't run yet with real devices over the Pineapple. If the first run (level 0) or the
  first viewer run comes back `CHECK`, look at the message before letting the rest of the
  session run.
