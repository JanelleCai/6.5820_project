"""Poll the Pineapple once a second over SSH for one client's Wi-Fi link stats.

Used by upload_test.py --ap. Needs key-based SSH (no password prompt), see README.
Each sample is stamped with the LAPTOP's clock when it arrives, so it lines up with
the iperf3 timestamps (a few ms of SSH delay, which is fine at 1 s resolution).

From the Pineapple's point of view (`iw dev <if> station get <mac>`):
  rx_* = phone -> Pineapple (the UPLOAD direction), tx_* = Pineapple -> phone
"""
import re, subprocess, threading, time

AP_HOST = "root@172.16.42.1"

# Finds the station on whichever interface it is associated with (no need to know wlan0 vs wlan1)
REMOTE = r"""M={mac}
while true; do
  echo '=== SAMPLE'
  for i in $(iw dev | awk '/Interface/{{print $2}}'); do iw dev $i station get $M 2>/dev/null; done
  sleep 1
done"""

FIELDS = ["signal_dbm", "rx_bitrate_mbps", "rx_mcs", "tx_bitrate_mbps", "tx_mcs",
          "rx_bytes", "rx_packets", "rx_drop_misc", "tx_retries", "tx_failed", "expected_tput_mbps"]


def parse_station(text):
    """Parse one `iw station get` block into a dict (missing fields -> None)."""
    def num(pattern, cast=float):
        m = re.search(pattern, text, re.MULTILINE)
        return cast(m.group(1)) if m else None
    if "Station" not in text:
        return None
    return {
        "signal_dbm": num(r"^\s*signal:\s*(-?\d+)", int),
        "rx_bitrate_mbps": num(r"^\s*rx bitrate:\s*([\d.]+)"),
        "rx_mcs": num(r"^\s*rx bitrate:.*?(?:MCS|VHT-MCS|HE-MCS) (\d+)", int),
        "tx_bitrate_mbps": num(r"^\s*tx bitrate:\s*([\d.]+)"),
        "tx_mcs": num(r"^\s*tx bitrate:.*?(?:MCS|VHT-MCS|HE-MCS) (\d+)", int),
        "rx_bytes": num(r"^\s*rx bytes:\s*(\d+)", int),
        "rx_packets": num(r"^\s*rx packets:\s*(\d+)", int),
        "rx_drop_misc": num(r"^\s*rx drop misc:\s*(\d+)", int),
        "tx_retries": num(r"^\s*tx retries:\s*(\d+)", int),
        "tx_failed": num(r"^\s*tx failed:\s*(\d+)", int),
        "expected_tput_mbps": num(r"^\s*expected throughput:\s*([\d.]+)"),
    }


class ApPoller(threading.Thread):
    """Background SSH session streaming station stats; .samples = [(laptop_time, dict)]."""

    def __init__(self, mac, host=AP_HOST):
        super().__init__(daemon=True)
        self.mac, self.host = mac.lower(), host
        self.samples, self.error, self.proc = [], None, None

    def run(self):
        try:
            self.proc = subprocess.Popen(
                ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", self.host,
                 REMOTE.format(mac=self.mac)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
        except OSError as e:
            self.error = str(e)
            return
        block = []
        for line in self.proc.stdout:
            if line.startswith("=== SAMPLE"):
                self._flush(block)
                block = []
            else:
                block.append(line)
        self._flush(block)
        if not self.samples and self.proc.stderr:
            self.error = self.proc.stderr.read().strip() or "no samples (is the phone connected?)"

    def _flush(self, block):
        s = parse_station("".join(block)) if block else None
        if s:
            self.samples.append((time.time(), s))

    def wait_first(self, timeout=8):
        """Block until the first sample arrives (or the ssh session dies). True if OK."""
        t0 = time.time()
        while time.time() - t0 < timeout:
            if self.samples:
                return True
            if self.proc and self.proc.poll() is not None:
                break
            time.sleep(0.2)
        return bool(self.samples)

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
        self.join(timeout=5)
