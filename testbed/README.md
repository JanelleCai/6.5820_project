# Pineapple testbed: data collection + plots

Everything is recorded on the **server laptop** (plugged into the Pineapple's USB-C port), so all data shares one clock.

## Who runs what (one run)

| Device | Command |
|---|---|
| Server laptop | `./run_server.sh <run> <usb_iface> <viewer_streams> 6 wlan0`  (Ctrl-C when done) |
| Streamer | `iperf3 -c <SERVER> -p 5201 -u -b 6M -l 1200 -t 60` |
| Viewer k (k = 0,1,2…) | `iperf3 -c <SERVER> -p $((5210+k)) -R -u -b 5M -P <streams> -t 40` |
| Any device with chat | `python3 chat.py client <SERVER> --name <name>` |

How the classes are separated: **streamer = traffic to port 5201, viewers = traffic from ports 5210–5229, chat = UDP 9999.**

Burst test: start the server, chat and streamer, then start the viewers about 20 s later. analyze.py finds the onset on its own.

## Files per run (`runs/<run>/`)
- `server.pcap`: headers of every packet → throughput per class, per second
- `streamer_iperf.json`: streamer goodput, loss and jitter as received by the server
- `chat.csv`: RTT of each chat probe (blank = lost)
- `ap_survey.csv`, `ap_sta.csv`, `ap_tc.csv`: channel busy time, per-station bytes/bitrate/retries, and queue drops, polled from the Pineapple
- `roles.csv` (you write this): `mac,role`, used to split airtime by streamer/viewer/chat. Get the MACs from `iw dev wlan0 station dump`.

## Analyze
```
pip install dpkt pandas matplotlib
python3 analyze.py runs/burst1                      # -> runs/burst1/timeline.png, timeseries.csv, events.json
python3 analyze.py --sweep --out runs 'runs/v*'     # -> runs/sweep.png, sweep.csv
```
Drop-off rules are at the top of analyze.py: streamer below 90% of target or above 2% loss for 3 s; chat median RTT above 2× its baseline.

Try the pipeline without hardware: `python3 make_demo_data.py demo_runs` (a toy model, fake numbers).
