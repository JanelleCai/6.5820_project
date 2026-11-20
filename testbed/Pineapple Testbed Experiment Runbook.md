# Pineapple Testbed: Experiment Runbook

Nov 16, 2026 · @reb

## Overview

This runbook is for five experiments on the Pineapple. Each run lasts 60 s, and each condition is repeated 3 times. The five experiments are: baseline, load sweep, burst, bandwidth vs. airtime bottleneck, and a preview of prioritization. Every device's role is fixed. Only the server laptop records data, so all timestamps come from one clock.

| Device | Role | Connects to Pineapple via | Runs |
| --- | --- | --- | --- |
| Server laptop | Ingest/CDN server + recorder | USB-C cable (WiFi off) | `run_server.sh`, `analyze.py` |
| Streamer laptop | Uploads the "video" | Pineapple WiFi | `iperf3` UDP upload to port 5201, `chat.py client` |
| Viewer devices (2+ laptops, Android phones with Termux) | Download the stream | Pineapple WiFi | `iperf3 -R` on their own port 5210+k, `chat.py client` |
| Pineapple | The AP under test | — | AP, `tc`, `iw` (controlled over SSH from the server laptop) |

The traffic classes are separated by port: **streamer = to 5201, viewers = from 5210–5229, chat = UDP 9999**. Viewer *k* always uses port 5210+*k*.

**Equipment:** the Pineapple plus a 2 A USB power source and its USB-C cable, 1 server laptop, 1 streamer laptop, at least 2 viewer devices (more devices give more realistic contention), tape to mark device positions, and the `pineapple_testbed` scripts on every laptop.

&#91;embedded content: testbed topology · 3 WiFi roles, 1 wired server\]

Upload and download both pass through the Pineapple's single radio, so any contention shows up there. The server sits on the wired side, so it never competes for airtime.

## One-time setup

Do this once, about 1 hour before the first experiment day.

### Pineapple

1. Attach the antennas and power the Pineapple from a 2 A USB source. Wait for the LED to turn solid blue.
2. Plug the USB-C cable into the server laptop. The laptop gets a 172.16.42.x address. Open `http://172.16.42.1:1471` and finish setup: set a root password and a **management AP** with an SSID (e.g. `6582-testbed`) and a WPA2 password. All test devices will join this network.
3. In the web UI, **turn off every PineAP feature**: PineAP, any capture, impersonation and deauth. Disable or hide the Open AP. The Pineapple should behave as a plain WPA2 access point.
4. From the server laptop: `ssh-copy-id root@172.16.42.1`, then `ssh root@172.16.42.1`. Run `iw dev` and write down which `wlanX` is `type AP` with your SSID. This is **AP\_IF** below. Also run `brctl show br-lan` and write down the wired (USB) interface name. This is **WIRED\_IF**.
5. Install the tools. This needs internet once. In the UI, use WiFi client mode to join a network you have credentials for, then run `opkg update && opkg install tc-full kmod-sched kmod-sched-core iw-full tcpdump`. **Turn client mode off afterwards.** Otherwise it uses up airtime during the tests.
6. Choose a channel. Run `iw dev <spare wlan> scan | grep -E 'freq|signal|SSID'` (or use Recon in the UI) to see which of channels 1, 6 and 11 has the fewest strong neighbors. Set the AP to that channel in the UI, or set `option channel` under the radio in `/etc/config/wireless` and then run `wifi reload`. Record the channel and keep it the same for every run.
7. Check the counters you'll log: `iw dev AP_IF survey dump` should show `channel busy time` for the `[in use]` frequency. If it doesn't, the busy-% panel will be empty, and you can use the monitor-mode capture in Experiment 4 instead.

### Server laptop

1. Install iperf3 (`brew install iperf3` or `sudo apt install iperf3`), python3 and `pip install dpkt pandas matplotlib`. Unzip `pineapple_testbed`.
2. **Turn its WiFi off.** All of its traffic must go over the USB-C link.
3. Find the USB interface name and IP: `ifconfig` (macOS, usually `en<N>`) or `ip a` (Linux). Look for the 172.16.42.x address. That IP is **SERVER** in every command below.
4. Allow incoming connections on ports 5201, 5210–5229 and UDP 9999. On macOS, allow iperf3 and python in the firewall prompt. On Linux, use `sudo ufw allow` for those ports.

### Streamer and viewer devices

1. Laptops: install iperf3 and python3, and copy `chat.py`. Android phones: install Termux, then run `pkg install iperf3 python` and copy `chat.py`. iPhones can't run these tools, so leave them out.
2. Remove sources of noise: turn off VPNs, cloud sync (iCloud, Dropbox, Drive), OS updates and Bluetooth audio. Make each device "forget" other networks so it doesn't roam during a run.

## Connecting the streamer and viewers

Do this at the start of every session. It takes about 15 minutes.

1. **Place the devices.** Put the Pineapple on a table, and put each device in a taped spot 2–3 m away. Every device stays in the same spot for every run, except where an experiment says otherwise.
2. **Join the WiFi.** On each streamer and viewer device, join the management SSID. Check that it has a 172.16.42.x address: `ipconfig getifaddr en0` (macOS) or `ip a` (Linux/Termux).
3. **Check the path.** From each device, `ping -c 5 SERVER` should show 0% loss and an RTT of a few ms.
4. **Write down the MACs.** On the Pineapple, run `iw dev AP_IF station dump | grep -E 'Station|signal'`. Disconnect devices one at a time to match each MAC to its device. Phones and Macs use a private MAC per network, so record the one the AP sees.
5. **Write `roles.csv`** in the testbed folder on the server laptop. This lets the plots split airtime by role:

```csv
mac,role
aa:bb:cc:00:00:01,streamer
aa:bb:cc:00:00:02,viewer
aa:bb:cc:00:00:03,viewer
```

6. **Fill in the device sheet** below, and keep it the same for the whole project.

| Device | Role | k | iperf3 port | Chat name | MAC | Signal (dBm) |
| --- | --- | --- | --- | --- | --- | --- |
| Laptop A | streamer | — | 5201 | streamer |  |  |
| Laptop B | viewer | 0 | 5210 | viewer0 |  |  |
| Laptop C | viewer | 1 | 5211 | viewer1 |  |  |

7. **Measure single-device capacity.** These numbers set the load levels in Experiment 2. On the server, run a temporary `iperf3 -s -p 5300`. Then run each test alone:
   1. Streamer: `iperf3 -c SERVER -p 5300 -t 10`. This is the upload capacity, **C\_up**.
   2. One viewer: `iperf3 -c SERVER -p 5300 -R -t 10`. This is the download capacity, **C\_down**.
   3. While these run, watch `top` on the Pineapple. If `sirq` (time spent processing packets) is near 100%, the router CPU is the bottleneck. In that case, lower the rates you test with.
8. **Start chat clients and leave them running** for the whole session, one on each device: `python3 chat.py client SERVER --name <chat name>`. They reconnect to each new run's server by themselves.

## Standard run procedure

Every run in every experiment follows the same 60-second script. Only the run name, the viewer flags and the Pineapple settings change between runs. One person runs the server and calls out the times; everyone else starts their command on the call.

1. **Apply the experiment's Pineapple settings** over SSH, if it has any. Check them with `tc qdisc show dev AP_IF` and `iw dev AP_IF info`.
2. **Start the recorders** on the server: `./run_server.sh <run> <USB_IF> <viewer_streams> 6 AP_IF`. Wait for `recording run ...` and for a `client <name>` line from each chat client.
3. **t = 0 s, streamer:** `iperf3 -c SERVER -p 5201 -u -b 6M -l 1200 -t 60`.
4. **t = 20 s, viewers** (unless the experiment says otherwise): viewer *k* runs `iperf3 -c SERVER -p <5210+k> -R -u -b 5M -P <streams on this device> -t 35`. These end at about t = 55 s, so the end of the plot shows recovery.
5. **t ≈ 62 s:** the streamer's iperf3 exits. Press Ctrl-C on the server. It prints the run folder.
6. **Check the run right away:** `python3 analyze.py runs/<run>`, then open `runs/<run>/timeline.png`. Redo the run if a line is missing or a device dropped off WiFi.
7. **Log it** in the run log (below), then wait 10 s before the next run.

Name runs `e<experiment>_<condition>_r<repeat>`, e.g. `e2_v4_r1`. Do one full pass of all conditions before starting repeat 2, so slow drift (neighbors' traffic, battery) doesn't line up with one condition. The 5201 receiver accepts exactly one test per run, so never point a sanity test at 5201 while recording.

## The experiments

Run them in order. Experiment 2's drop-off point sets the load for Experiments 3–5. Before each experiment, reset the Pineapple to its defaults:

```bash
tc qdisc del dev AP_IF root 2>/dev/null; tc qdisc del dev WIRED_IF root 2>/dev/null
iw dev AP_IF set bitrates          # no arguments = all rates allowed again
iw dev AP_IF set txpower auto
```

### Experiment 1: Baseline (about 10 min)

**Question:** what do the streamer, chat and the channel look like with no audience?

1. Reset the Pineapple. Make sure every chat client is connected.
2. Runs `e1_idle_r1..3`: start `run_server.sh` with `viewer_streams` = 0, run the streamer, and **start no viewers**.
3. One run `e1_empty`: the recorders only, with no streamer and no viewers, for 30 s. This gives the background busy % from neighboring networks.

**Expect:** streamer goodput near 6 Mbps with about 0% loss, chat median RTT under 10 ms, and channel busy well below 30%. If background busy is already above 30%, change the channel before going on.

### Experiment 2: Load sweep, finding the drop-off (about 45 min)

**Question:** at what audience load does the streamer's upload, and then chat, start to fail?

1. Reset the Pineapple.
2. Choose levels of total viewer streams: **0, 1, 2, 4, 6, 8, 12** (5 Mbps each). Spread the streams over as many devices as you have. For example, with 2 viewer laptops, 4 streams = `-P 2` on each. Pass the total as `viewer_streams` to `run_server.sh`.
3. Run each level once as `e2_v<N>_r1`, then repeat the whole set for r2 and r3.
4. Draw one sweep per repeat: `python3 analyze.py --sweep --out runs/e2_r1 'runs/e2_v*_r1'`. Repeat for r2 and r3.
5. Variant `e2t`: the same levels with greedy TCP viewers (drop `-u -b 5M`). This shows the worst case.

**Expect:** flat curves until the total offered load nears C\_down. Then streamer loss rises and goodput falls, chat RTT climbs, and busy % passes 84%. The first level that breaks the rule (goodput under 90% or loss over 2%) is **N\***. Use N\* in Experiments 3–5.

### Experiment 3: Sudden burst vs. gradual ramp (about 20 min)

**Question:** does a flash crowd hurt more than the same audience arriving gradually, and how quickly does the streamer recover?

1. Reset the Pineapple. Use N\* total streams for every run.
2. Runs `e3_burst_r1..3`: every viewer starts at t = 20 s exactly (one person counts down).
3. Runs `e3_ramp_r1..3`: viewers start one device at a time at t = 20, 25, 30, ... s, each with `-t` set so it stops at t = 55 s.
4. Compare `events.json` (`viewers_on` against `streamer_drop` and `chat_drop`) and the timeline after t = 55 s, which shows recovery.

### Experiment 4: Bandwidth bottleneck vs. airtime bottleneck (about 40 min)

**Question:** when the audience hurts the streamer, is the cause a full link or full airtime? This is the main question in the proposal.

**4a. Wired caps, fast WiFi.** This is how an ISP link behaves: separate caps for upload and download.

1. On the Pineapple, cap the download at 20 Mbit and the upload at 10 Mbit:

```bash
tc qdisc add dev AP_IF    root tbf rate 20mbit burst 32kbit latency 50ms   # toward clients = download
tc qdisc add dev WIRED_IF root tbf rate 10mbit burst 32kbit latency 50ms   # toward server = upload
```

2. Runs `e4a_v<N*>_r1..3` and `e4a_v<2N*>_r1..3`.

**4b. No caps, slow WiFi.** The AP sends at a low rate, so each byte to a viewer takes much more airtime.

1. Reset, then `iw dev AP_IF set bitrates legacy-2.4 6`. This forces the AP's own transmissions (the downloads) to 6 Mbps. The streamer's upload rate is unaffected.
2. Use smaller viewer loads, because the downlink now holds only about 4 Mbps: viewers at `-b 1M`, with 1, 2, 3 and 4 total streams. Runs `e4b_v<N>_r1..3`.

**4c. One slow viewer.** This is the "performance anomaly" case: one distant client slows everyone down.

1. Reset. Move one viewer laptop to another room, or behind several walls, until `station dump` shows a signal of about -75 dBm or worse.
2. Runs `e4c_r1..3`: only that viewer downloads, 1 stream at 3 Mbps. All other devices stay in place.

**How to read it:** in 4a the viewers saturate their own 20 Mbit cap, but busy % stays moderate and the streamer barely changes, so a bandwidth cap alone doesn't create the problem. In 4b and 4c, a small amount of download traffic drives busy % past 84% and the streamer degrades, so **the bottleneck is airtime**. To check the busy % numbers independently, capture with a spare radio during one 4b run: `iw dev wlan1 set type monitor; ip link set wlan1 up; iw dev wlan1 set channel <ch>; tcpdump -i wlan1 -w /tmp/e4b.pcap`. Then open the capture in Wireshark and look at each frame's rate and duration.

### Experiment 5: Prioritization preview (about 30 min)

**Question:** how much of the streamer's quality do simple marking and audience caps win back? This is the baseline your own scheme has to beat.

Use the Experiment 2 setup at N\* streams. Run 3 repeats of each:

1. `e5_none`: no changes (the control).
2. `e5_dscp`: the streamer adds `-S 0xb8` (DSCP EF) to its iperf3 command. Its WiFi card should then send through the higher-priority WMM queue. Check that the marking survives: `sudo tcpdump -i USB_IF -v -c 5 udp port 5201` on the server should show `tos 0xb8`.
3. `e5_cap`: cap the audience and prioritize chat on the AP's downlink, with no marking:

```bash
AP=AP_IF; CAP=10mbit        # cap at about 60% of the C_down you measured
tc qdisc add dev $AP root handle 1: htb default 20
tc class add dev $AP parent 1:  classid 1:1  htb rate 100mbit
tc class add dev $AP parent 1:1 classid 1:10 htb rate 1mbit ceil 100mbit prio 0   # chat
tc class add dev $AP parent 1:1 classid 1:20 htb rate $CAP ceil $CAP prio 1      # audience
tc filter add dev $AP parent 1: protocol ip prio 1 u32 match ip sport 9999 0xffff flowid 1:10
```

4. `e5_both`: DSCP marking plus the cap.

Compare streamer goodput and loss, chat p95 RTT, and busy % across the four conditions. Use `tc -s class show dev AP_IF` to confirm that the classes counted packets.

## Run log and troubleshooting

Log every run here, including runs you throw away. A run with no notes can't be explained later.

| Run | Viewer streams | Devices active | Pineapple settings | Channel | Streamer drop (s) | Chat drop (s) | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- |
| e1\_idle\_r1 | 0 | streamer | default |  |  |  |  |
|  |  |  |  |  |  |  |  |

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| `server.pcap` is empty or the throughput panel is flat | Wrong `USB_IF`, or the server's WiFi is on | Check the interface with `ifconfig`, turn WiFi off, and run again |
| iperf3 says "the server is busy" | An iperf3 from an earlier run is still running | `pkill iperf3` on the server, then restart `run_server.sh` |
| No `client <name>` line from chat | Firewall, or the client started before the server | Allow UDP 9999. The client re-registers every second, so wait 2 s |
| Busy % panel is empty | The driver doesn't report survey times | Use the monitor-mode capture from Experiment 4 instead |
| Airtime-by-role lines are missing | `roles.csv` is missing, or a MAC changed | Run `station dump` again and update `roles.csv` |
| Results vary a lot between repeats | Neighboring networks' traffic, or devices moved | Compare `e1_empty`'s busy %, recheck the tape marks, and run at a quieter time of day |
| The streamer degrades even with no viewers | The Pineapple's CPU is saturated, or the channel is busy | Check `top` for `sirq`, lower `-b`, or change the channel |
