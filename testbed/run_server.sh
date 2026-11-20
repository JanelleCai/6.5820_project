#!/usr/bin/env bash
# Start every server-side recorder for ONE run. Run on the laptop plugged into
# the Pineapple's USB-C port. Stop with Ctrl-C when the run is over.
#
#   ./run_server.sh <run_name> <usb_iface> <viewer_streams> [streamer_mbps] [ap_iface]
#   e.g. ./run_server.sh v4_burst en7 4 6 wlan0
#
# <usb_iface>      the Pineapple's USB-Ethernet interface on this laptop (ip a / ifconfig;
#                  the one with a 172.16.42.x address)
# <viewer_streams> total viewer download streams in this run (only recorded in
#                  meta.json so analyze.py can build the sweep plot)
#
# Port plan (this is how analyze.py tells the traffic classes apart):
#   5201         streamer upload        (streamer runs: iperf3 -c SERVER -p 5201 -u ...)
#   5210..5229   viewer downloads       (viewer k runs: iperf3 -c SERVER -p $((5210+k)) -R ...)
#   9999/udp     chat probes            (every device runs: chat.py client SERVER --name ...)
set -euo pipefail
RUN=${1:?run name}; IF=${2:?usb iface}; NV=${3:?viewer streams}
MBPS=${4:-6}; APIF=${5:-wlan0}
DIR="$(cd "$(dirname "$0")" && pwd)"
OUT="$DIR/runs/$RUN"; mkdir -p "$OUT"

printf '{"run":"%s","viewer_streams":%s,"streamer_mbps":%s,"start":%s}\n' \
  "$RUN" "$NV" "$MBPS" "$(date +%s)" > "$OUT/meta.json"

PIDS=()
cleanup() {
  echo; echo "stopping..."
  sudo pkill -INT -f "tcpdump -i $IF -s 128 -n -w $OUT" 2>/dev/null || true
  kill "${PIDS[@]}" 2>/dev/null || true
  wait 2>/dev/null || true
  echo "saved to $OUT"; ls -la "$OUT"
}
trap cleanup INT TERM EXIT

# 1. packet capture: headers only (128 B snaplen) -> per-class throughput on one clock
sudo tcpdump -i "$IF" -s 128 -n -w "$OUT/server.pcap" 'udp or tcp' &
PIDS+=($!)

# 2. streamer receiver: server-side JSON has per-second goodput, loss and jitter
iperf3 -s -p 5201 -1 --json --logfile "$OUT/streamer_iperf.json" &
PIDS+=($!)

# 3. viewer senders, one port per viewer device (iperf3 serves one test per port)
for i in $(seq 0 19); do
  iperf3 -s -p $((5210 + i)) >/dev/null 2>&1 &
  PIDS+=($!)
done

# 4. chat probes (server measures RTT to every chat client)
python3 "$DIR/chat.py" server --out "$OUT/chat.csv" &
PIDS+=($!)

# 5. AP counters: channel busy time, per-station bytes/bitrate/retries, qdisc drops
python3 "$DIR/ap_poll.py" --out "$OUT" --iface "$APIF" &
PIDS+=($!)

echo "recording run '$RUN' -> $OUT   (Ctrl-C to stop)"
wait
