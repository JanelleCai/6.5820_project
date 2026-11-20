# Single-device tests: one phone over the Pineapple's Wi-Fi

Download and upload tests between one phone and the laptop, through the Pineapple.

```
single_device_test/
  download_test.py   plot_download.py      phone downloads (laptop sends)
  upload_test.py     plot_upload.py        phone uploads (laptop receives)
  ap_link.py                               Pineapple link-stats poller (used by upload_test --ap)
  results/
    download/  summary.csv                 one row per run, all batches
               <date>_<time>_<label>/run<k>/              one folder per run
               plots/  overview.png  cdf.png  timelines/<batch>/<run>.png
    upload/    summary.csv
               <date>_<time>_<label>/<rate>_run<k>/
               plots/  sweep_<label>.png  timelines/<batch>/<run>.png
```
Each time you run a test script it creates one **batch** folder (e.g. `2026-11-20_00-30-53_sweep`), and `run_id` in
`summary.csv` is `<batch>/<run>`. The scripts write to `results/` next to themselves, whichever folder you
run them from. Failed runs are deleted automatically.

# Download test

```
laptop (iperf3 server, 172.16.42.42) ──USB──► Pineapple ──Wi-Fi──► phone (iperf3 client, -R)
          sends data ─────────────────────────────────────────────► receives data
          pings phone ◄───────────────────────────────────────────► (latency under load)
```

Strictly, the data comes from the laptop, *through* the Pineapple. The Pineapple's
Wi-Fi radio is still the bottleneck: 2.4 GHz channel 11 at 20 MHz tops out well below
the 100 Mbps USB link.

## One-time setup

1. **Firewall** (PowerShell **as Administrator**). The USB link is on the "Public" profile:
   ```powershell
   New-NetFirewallRule -DisplayName "iperf3 5201" -Direction Inbound -Protocol TCP -LocalPort 5201 -Action Allow -Profile Any
   New-NetFirewallRule -DisplayName "iperf3 5201 udp" -Direction Inbound -Protocol UDP -LocalPort 5201 -Action Allow -Profile Any
   ```
2. **iperf3 on the phone** (must be iperf**3**, not iperf2):
   - Android: Termux → `pkg install iperf3` (best: real CLI), or an "iperf3" app such as Magic iPerf.
   - iOS: an iperf3 client app (e.g. "iPerf3 Wifi Speed Test" or HE.NET Network Tools).
3. **Phone's IP**: Wi-Fi settings on the phone, or `arp -a` on the laptop (look for an address in
   the 172.16.42.x range). It was `172.16.42.234` last time.
4. **(Optional) Pineapple key login**, so `--ap` can read the phone's link stats without a password:
   ```powershell
   Get-Content $env:USERPROFILE\.ssh\id_ed25519.pub | ssh root@172.16.42.1 "mkdir -p /root/.ssh /etc/dropbear && tee -a /root/.ssh/authorized_keys >> /etc/dropbear/authorized_keys && chmod 600 /root/.ssh/authorized_keys /etc/dropbear/authorized_keys"
   ```

## Each test

From the repo root on the laptop:
```powershell
python single_device_test\download_test.py --phone 172.16.42.234 --runs 3 --label baseline
# add --ap once key login works
```
The script pings the phone for 5 s to get an idle baseline, then starts a one-shot server and prints
the command to run on the phone:
```
iperf3 -c 172.16.42.42 -p 5201 -R -t 20
```
`-R` is what makes it a **download**. The script warns you if you forgot it. Keep the phone's
screen **on** and the phone still during the test. Phones put Wi-Fi to sleep when idle, which
makes ping times jump around and can stop the phone answering pings at all.

Use `--label` to tag the condition (`near`, `far`, `P4` for `-P 4`, etc.) so runs are easy to compare.

## Output

```
results/download/summary.csv      one row per run (all metrics below); open in Excel or pandas
results/download/<batch>/run<k>/
  iperf_server.json               raw iperf3 output
  throughput.csv                  Mbps for each 1 s interval
  ping.csv                        each ping: time relative to start, RTT, idle/loaded/transition
  ap_station.json                 Pineapple's counters for the phone, before and after (--ap)
  summary.json                    same as the summary.csv row
```

## Metrics and why they're there

| Metric | What it tells you |
|---|---|
| `mean_mbps` | Headline throughput: total bytes ÷ time |
| `median / p10 / p90 / min / max_mbps`, `stdev`, `cov` | **Stability.** Wi-Fi throughput varies from second to second. p10 is the "bad second" throughput. CoV = stdev/mean (around 0.1 is steady; above 0.3 is unstable) |
| `total_MB`, `duration_s` | Sanity check |
| `idle_rtt_median_ms` | Latency to the phone with no load (baseline) |
| `loaded_rtt_median / p95 / max_ms` | Latency **while the download runs**. The pings join the same Pineapple→phone queue as the data, so this is queueing delay ("bufferbloat") |
| `added_delay_ms` | loaded − idle: how much delay the download adds. Central to the project's congestion / airtime story |
| `idle/loaded_ping_loss_pct` | Packet loss seen by the pings |
| `ap_signal_dbm` | Signal strength at the Pineapple (above −50 is great; below −70 is weak) |
| `ap_tx_bitrate_mbps` | Wi-Fi rate the Pineapple uses to send to the phone (the link's ceiling, not real throughput) |
| `ap_retry_pct`, `ap_tx_failed` | Wi-Fi frames that had to be resent (or were dropped) during the run. Shows interference or contention |

### Limitations (iperf3 on Windows)
- **No TCP retransmits, congestion window (cwnd) or RTT from iperf3.** Windows iperf3 doesn't report them, which is why latency comes from ping.
- **Throughput is measured at the sender (laptop).** For TCP downloads of 10 s or more this matches what
  the phone receives to within about 1%. The client's own summary on the phone is the "receiver" number, if you want to compare.
- **UDP downloads** (`-u -b 30M -R`): loss and jitter are measured by the *phone*, so read them from
  the phone's output. The laptop only knows what it sent.
- Wi-Fi varies a lot from run to run: do at least 3 runs per condition and compare medians.

## Plotting

```powershell
python single_device_test\plot_download.py                   # all runs -> results/download/plots/
python single_device_test\plot_download.py --match baseline  # only runs whose <batch>/<run> contains "baseline"
```
- `timelines/<batch>/<run>.png`: throughput each second, and every ping over time (idle / under load / lost)
- `overview.png`: all runs side by side: per-second throughput, and idle vs loaded RTT
- `cdf.png`: distributions (cumulative) pooled by `--label`, which makes it easy to compare conditions


Note: idle pings often show a long tail (100–400 ms) that loaded pings don't. That's the phone's
Wi-Fi power saving (it dozes between packets when idle), not the network. Compare **medians** for
idle vs loaded.

# Upload test: phone → Pineapple → laptop

`upload_test.py` uses the same steps, but the phone **sends** (no `-R`) and the laptop is the receiver,
so the laptop measures everything. UDP at a fixed rate is the default, because only UDP exposes loss and jitter.

```powershell
python single_device_test\upload_test.py --runs 2 --label sweep                 # sweep 5,10,20,40,80 Mbps (default)
python single_device_test\upload_test.py --rate 20M --runs 3 --label baseline       # a single rate
python single_device_test\upload_test.py --rates 30M,50M,60M --runs 2 --label fine  # custom rates
python single_device_test\upload_test.py --tcp --runs 3                             # TCP: goodput only
# add --phone 172.16.42.234 to also measure ping latency during the upload
# add --ap --phone 172.16.42.234 to log the phone's Wi-Fi link from the Pineapple each second
```

`--ap` needs key-based SSH to the Pineapple (one-time setup step 4). It never prompts for a
password, so without the key it prints a warning and the run continues without link stats. Each second it records
the Pineapple's view of the phone: signal, the **link rate the phone is sending at** (`rx bitrate`, and
the MCS index, i.e. which modulation/coding setting it uses), and receive drops. This goes to `ap_link.csv` for each
run, with summary columns `ap_*`. If the link rate falls partway through a run, the phone's
Wi-Fi switched to a slower setting (weaker signal or interference). That explains goodput drops
that loss alone doesn't. `plot_upload.py` adds a link-rate panel to the timeline when this data exists.

Failed runs (e.g. `unable to receive parameters from client`) are deleted automatically by both test scripts.
Phone command (printed by the script for each run): `iperf3 -c 172.16.42.42 -p 5201 -u -b 20M -l 1200 -t 20`

Plot with `python single_device_test\plot_upload.py`, which writes to `results\upload\plots\`:
- `sweep_<label>.png`: throughput/goodput, loss and jitter against the requested rate, for labels covering 2+ rates
- `timelines/<batch>/<run>.png`: goodput, loss and jitter for each second of a run

Output goes to `results/upload/`: `summary.csv`, plus `intervals.csv`, `summary.json` and (with `--ap`) `ap_link.csv` for each run.

| Metric | Definition |
|---|---|
| `throughput_mbps` | What the phone **put on the air**: (received + lost packets) × packet size ÷ time |
| `goodput_mbps` | Useful data that **arrived** at the laptop: received bytes ÷ time (also p10 / median / p90 of the per-second values) |
| `loss_pct` | Lost ÷ sent packets, from gaps in iperf3's sequence numbers. `loss_max_1s_pct` = worst second |
| `jitter_ms` | iperf3's smoothed packet-delay variation (RFC 3550). Also the median and max of the per-second values |
| `target_mbps` | The `-b` the phone actually used. If throughput is well below it, the phone itself couldn't send that fast |

How to read a rate sweep: below capacity, goodput ≈ throughput ≈ target, with about 0% loss. Past capacity,
goodput flattens (that flat level is the upload capacity), loss climbs and jitter rises.
Rates are interleaved (5M, 10M, … then repeat) so background changes affect every rate equally.

Caveats: packets lost at the very end of a run can't be detected (no later sequence number arrives), so
loss is very slightly underestimated. `-l 1200` keeps each packet under the 1500-byte MTU (maximum
packet size), so packets aren't split in transit.
