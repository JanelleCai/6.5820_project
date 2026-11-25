#!/usr/bin/env bash
# Start every server-side recorder for ONE run.  WINDOWS / GIT BASH version.
# Run on the laptop plugged into the Pineapple's USB-C port.
#
#   ./run_server.sh <run_name> <usb_iface|auto> <viewer_streams> [streamer_mbps] [ap_iface] [duration_s]
#   e.g. ./run_server.sh e2_v4_r1 auto 4 6 wlan0
#        ./run_server.sh e1_empty "Ethernet 3" 0 6 wlan0 32
#
# <usb_iface>      the Windows adapter NAME of the Pineapple's USB-Ethernet link
#                  (ipconfig -> the adapter with 172.16.42.x, e.g. "Ethernet 3"),
#                  or the word "auto" to find it automatically.
# <viewer_streams> total viewer download streams (only recorded in meta.json)
# [duration_s]     optional. If > 0, everything stops by itself after that many
#                  seconds and dumpcap exits CLEANLY (recommended: 66 for a normal run,
#                  32 for e1_empty). If 0/omitted, press Ctrl-C to stop; dumpcap is then
#                  force-killed (Windows can't send it a graceful stop), so the last
#                  fraction of a second of packets may be missing.
#
# Port plan (how analyze.py tells the traffic classes apart):
#   5201         streamer upload
#   5210..5229   viewer downloads (viewer k = 5210+k)
#   9999/udp     chat probes
set -euo pipefail

RUN=${1:?run name}
IF=${2:?usb iface: Windows adapter name such as \"Ethernet 3\", or auto}
NV=${3:?viewer streams}
MBPS=${4:-6}; APIF=${5:-wlan0}; DURATION=${6:-0}

DIR="$(cd "$(dirname "$0")" && pwd)"
OUT="$DIR/runs/$RUN"; mkdir -p "$OUT"; rm -f "$OUT/.stop"
# Native Windows programs need C:/... paths, not /c/...
WDIR=$(cygpath -m "$DIR"); WOUT=$(cygpath -m "$OUT")

die() { echo "ERROR: $*" >&2; exit 1; }

# ---- find the tools --------------------------------------------------------
PY=""
for c in python python3 py; do
  if command -v "$c" >/dev/null 2>&1 &&
     "$c" -c "import sys; sys.exit(0 if sys.version_info[0] == 3 else 1)" >/dev/null 2>&1; then
    PY=$c; break
  fi
done
[ -n "$PY" ] || die "no working Python 3 on PATH (the Microsoft Store 'python3' stub doesn't count)"

DUMPCAP=$(command -v dumpcap || true)
if [ -z "$DUMPCAP" ] && [ -x "/c/Program Files/Wireshark/dumpcap.exe" ]; then
  DUMPCAP="/c/Program Files/Wireshark/dumpcap.exe"
fi
[ -n "$DUMPCAP" ] || die "dumpcap not found (install Wireshark + Npcap, or add C:\\Program Files\\Wireshark to PATH)"
command -v iperf3 >/dev/null 2>&1 || die "iperf3 not found on PATH"

if [ "$IF" = "auto" ]; then
  IF=$(ipconfig | tr -d '\r' | awk '
        /adapter .*:$/ { n=$0; sub(/^.* adapter /,"",n); sub(/:$/,"",n) }
        /IPv4/ && /172\.16\.42\./ && !d { print n; d=1 }')
  [ -n "$IF" ] || die "no adapter with a 172.16.42.x address; is the Pineapple plugged in? (check ipconfig)"
  echo "using interface: $IF"
fi

printf '{"run":"%s","viewer_streams":%s,"streamer_mbps":%s,"start":%s}\n' \
  "$RUN" "$NV" "$MBPS" "$(date +%s)" > "$OUT/meta.json"

# ---- start / stop ----------------------------------------------------------
PIDS=()
DONE=0
cleanup() {
  [ "$DONE" = 1 ] && return
  DONE=1
  echo; echo "stopping..."
  touch "$OUT/.stop"            # chat.py and ap_poll.py see this and exit by themselves
  sleep 2
  for p in "${PIDS[@]}"; do
    /usr/bin/kill -f "$p" 2>/dev/null || kill "$p" 2>/dev/null || true
  done
  rm -f "$OUT/.stop"
  echo "saved to $OUT"; ls -la "$OUT"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

# 1. packet capture: headers only (128 B snaplen) -> per-class throughput on one clock
CAPARGS=()
if [ "$DURATION" -gt 0 ]; then CAPARGS=(-a "duration:$DURATION"); fi
"$DUMPCAP" -q -i "$IF" -s 128 -f "udp or tcp" -F pcap -w "$WOUT/server.pcap" "${CAPARGS[@]}" &
CAP_PID=$!
PIDS+=($CAP_PID)
sleep 1
kill -0 "$CAP_PID" 2>/dev/null || die "dumpcap exited immediately. Run 'dumpcap -D' to list interfaces; try Git Bash as Administrator; check the name '$IF'"

# 2. streamer receiver: server-side JSON has per-second goodput, loss and jitter
iperf3 -s -p 5201 -1 --json --logfile "$WOUT/streamer_iperf.json" &
PIDS+=($!)

# 3. viewer senders, one port per viewer device (iperf3 serves one test per port)
for i in $(seq 0 19); do
  iperf3 -s -p $((5210 + i)) >/dev/null 2>&1 &
  PIDS+=($!)
done

# 4. chat probes
"$PY" -u "$WDIR/chat.py" server --out "$WOUT/chat.csv" --stop-file "$WOUT/.stop" &
PIDS+=($!)

# 5. AP counters: channel busy time, per-station bytes/bitrate/retries, qdisc drops
"$PY" -u "$WDIR/ap_poll.py" --out "$WOUT" --iface "$APIF" --stop-file "$WOUT/.stop" &
PIDS+=($!)

echo "recording run '$RUN' -> $OUT   (Ctrl-C to stop${DURATION:+; auto-stop after ${DURATION}s if >0})"
if [ "$DURATION" -gt 0 ]; then sleep "$DURATION"; else wait; fi