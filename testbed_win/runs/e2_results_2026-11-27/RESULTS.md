# e2 load sweep: results (2026-11-27)

Setup, data provenance and file layout are in [README.md](README.md). In short: one streamer
laptop (6 Mbps UDP upload), one viewer laptop (N × 5 Mbps UDP downloads), the Pineapple on
2.4 GHz channel 11, levels 0–20 streams, 3 repeats each (24 runs). Plots:
`sweep_all/sweep.png` (all runs) and `sweep_r*/sweep.png` (one per repeat).

## Headline

- **The streamer's throughput never broke.** Even at 20 streams (~94 Mbps of downloads,
  channel ~91% busy), it kept ≥99.4% of its 6 Mbps on average, with ≤0.85% loss. N\* by the
  runbook's streamer criterion is **beyond 20 streams**, and 20 is the most this setup can
  produce (one port per stream, 5210–5229).
- **Chat latency is what breaks.** The streamer's chat RTT goes from ~3 ms idle to ~10 ms
  at 4 streams, ~50 ms at 8–12 and ~200 ms at 20. It jumps at 8 streams (~40 Mbps), which is
  where the channel passes ~85–90% busy. **N\* by the chat criterion is ≈ 8 streams.**
- **The streamer's risk is occasional multi-second stalls, not a lower average.** Under
  heavy load the uplink occasionally starved for several seconds, then caught up in a burst:
  7 stall seconds in one 6-stream run and 2 in one 8-stream run. A third, at 12 streams,
  stalled for 2–3 s right as the viewers started (outside the analysis window). Averages
  hide these.
- **The AP can deliver about 33 Mbps to the viewer, however much is offered.** Up to 6
  streams (30 Mbps) it delivers everything. From 8 streams on, delivery stays at 30–34 Mbps
  and the rest is dropped at the AP: 17% of packets at 8 streams, ~48% at 12 and ~67% at 20
  (the viewer's own iperf3 reports). That is the same ceiling greedy TCP hits in e2t.
  *Corrected 2026-11-29:* this file first said the AP delivered 94–97 of 100 Mbps at
  20 streams. That figure came from `server.pcap`, the wired side before the WiFi hop,
  so it measured what the server sent, not what arrived. See "Offered vs delivered" below.

## Results by level

These are medians of the 3 repeats, measured over the steady window: 5 s after the viewers
start until 3 s before the streamer ends. Values separated by `/` are r1 / r2 / r3.

| Streams | Sent by server | Delivered by AP | Channel busy | Streamer goodput | Streamer loss | Worst 1 s loss | Stall seconds | Streamer chat p50 | Streamer chat p95 |
|---|---|---|---|---|---|---|---|---|---|
| 0 | – | – | 21% | 100% | 0% | 0% | 0/0/0 | 3 ms | 6 ms |
| 1 | 5 Mbps | 5 Mbps | 32% | 100% | 0.00% | 0% | 0/0/0 | 4 ms | 8 ms |
| 2 | 10 Mbps | 10 Mbps | 41% | 100% | 0.01% | 0% | 0/0/0 | 7 ms | 10 ms |
| 4 | 19 Mbps | 20 Mbps | 60% | 99.9% | 0.11% | 0/1/3% | 0/0/0 | 10 ms | 72 ms |
| 6 | 29 Mbps | 30 Mbps | 80% | 99.5% | 0.20/0.54/**3.95**% | 3/5/**23**% | 0/0/**7** | 16 ms (32 in r3) | 115 ms |
| 8 | 39 Mbps | **34 Mbps** | 90% | 99.7% | 0.49% | 4/8/12% | 0/0/2 | **50 ms** | 167 ms |
| 12 | 59 Mbps | **31 Mbps** | 90% | 99.5% | 0.61% | 6/2/7% | 0/0/0 | 51 ms | 147 ms |
| 20 | 94 Mbps | **32 Mbps** | 91% | 99.6% | 0.78% | 6/7/7% | 0/1/0 | **~200 ms** | ~440 ms |

"Sent by server" is `viewer_mbps` (from `server.pcap`, the wired side). "Delivered by AP" is
`viewer_ap_mbps` (the AP's own count of bytes sent to the viewer, from `ap_sta.csv`).

Definitions:
- **Stall second:** a second in which the streamer delivered under 50% of its 6 Mbps target.
- **Chat:** the streamer's own probes only (see "Measurement notes").

When the per-run detector (`events.json`) flagged degradation:

| What | Flagged in |
|---|---|
| Chat: p50 above max(2× baseline, baseline + 20 ms) for 3 s | every run at 8, 12 and 20 streams; 2 of 3 at 6; 1 of 3 at 4 |
| Streamer: under 90% goodput or over 2% loss for 3 s | `e2_v6_r3` at 27 s and `e2_v12_r3` at 23 s |

## The stall in `e2_v6_r3`

This run had two stalls: about 4 s starting at 27 s, and about 7 s starting at 43 s. In each,
the streamer's goodput fell to ~2 Mbps with up to 23% loss per second, and chat rose above
100 ms. Each was followed by a 10–17 Mbps catch-up burst as the queued packets drained.

The AP's per-station stats (`ap_sta.csv`) show what happened during the stalls:

- **The streamer's link was fine.** Signal stayed around −33 dBm, and its PHY rate only
  dipped from ~65 to ~52 Mbps.
- **It got far less airtime.** The bytes received from it fell to about a third of what a
  6 Mbps stream needs, and the AP's retries toward it spiked (up to ~90 per second, against
  ~10–15 normally).
- **The viewers were unaffected.** Their downloads stayed at the full 30 Mbps.

So the uplink was **starved of medium access, not losing signal**. r3 was noisier overall:
chat p95 was 236–358 ms at 6–12 streams, against ~100–170 ms in r1 and r2. That makes
outside traffic on channel 11, which is shared with MIT's network, a likely trigger, hitting
a channel that was already ≥80% busy.

## Interpretation

- **UDP viewers can't push the streamer out on average.** With UDP downloads, the AP is the
  only device sending to the viewers, so the streamer competes with a single transmitter
  however many viewers there are. Airtime fairness also limits the AP's share. This matches
  the prediction in `pineapple_notes.md` that a naive UDP experiment may show no throughput
  effect.
- **Delay is the cost instead.** Chat probes to the streamer wait in the AP's queue behind
  the download traffic. Once the channel is past ~85% busy, queueing delay grows quickly:
  ~50 ms at 8 streams and ~200 ms at 20.
- **The chat jump at 8 streams is where the offered load passes the radio's capacity.** At
  8 streams the server offers ~40 Mbps against a ~33 Mbps ceiling, so the AP's queue toward
  the viewer stays full and every chat probe waits behind it. Offering more (12, 20 streams)
  delivers no more data. It only keeps the queue fuller and drops more, which is why chat
  delay keeps rising while delivered throughput stays flat.
- **For an interactive stream, the limit is latency, not bandwidth.** The audience can grow
  to about 8 UDP streams (~40 Mbps) before chat lag becomes noticeable, while the stream
  itself survives to at least 20.

## Measurement notes

- **Chat uses the streamer's probes only.** The viewer laptop had WiFi power saving on, so
  while idle its probe replies were delayed by 50–70 ms at the median and 400+ ms at p95.
  Pooling all probes, as `analyze.py` first did, inflated the chat baseline and caused false
  chat flags. The viewer's numbers are still saved as `chat_viewers_*`.
- **Power saving was on** for both laptops during e2. It didn't affect the streamer's chat,
  because its constant upload kept its radio awake.
- **One run was lost and redone.** `e2_v1_r2` was lost when the streamer laptop was suspended
  mid-run. It was redone in a separate session, and the redo matches r1 and r3.
- **Windows Internet Connection Sharing was on**, so the WiFi devices had internet access
  through the server laptop. Their background traffic was minor but non-zero.

## Power-saving check (`powersave_check/`)

WiFi power saving was on during e2. So at 22:11, levels 8, 12 and 20 were re-run once with
power saving **off** on both laptops:

| Streams | Streamer chat p50: e2 / off | Delivered by AP: e2 / off | Stall seconds: e2 (r1/r2/r3) / off |
|---|---|---|---|
| 8 | ~50 / 63 ms | 33.5 / 33.3 Mbps | 0/0/2 / 6 |
| 12 | ~51 / 49 ms | 30.6 / 32.6 Mbps | 0/0/0 / 2 |
| 20 | ~200 / 198 ms | 32.2 / 32.7 Mbps | 0/1/0 / 1 |

Chat and throughput match. Power saving doesn't affect e2's conclusions. Stalls were slightly
more frequent, but that's within e2's run-to-run spread from a single run per level, and
conditions may have drifted through the evening.

## Offered vs delivered (added 2026-11-29)

`viewer_mbps` counts viewer traffic in `server.pcap`, which is captured on the laptop's
USB link to the Pineapple, before the WiFi hop. UDP iperf3 sends at the requested rate
whether or not the radio can carry it, so that column is the **offered** load. The ~94 Mbps
at 20 streams also sits right at the USB adapter's 100 Mbps cap.

What reached the viewer comes from two sources:

- **The viewer's own iperf3 receiver reports**, recovered from laptop B's terminal
  scrollback: `viewer0_agent_log.txt`, parsed into `viewer0_receiver.csv`. They cover
  12 runs: r3 at every level, r2 at 8, 12 and 20, the `e2_v1_r2` redo, and all of the 20s.
  The rest had scrolled off. `e2_v8_r2` has 7 of its 8 streams.
- **The AP's bytes sent to the viewer** (`tx_bytes` in `ap_sta.csv`), now reported by
  `analyze.py` as `viewer_ap_mbps` for every run.

On the 11 complete runs, the AP count is 4–6% above the receiver total every time (it
includes 802.11/LLC header bytes that iperf3 doesn't count). So the AP count is a reliable
measure of delivery, and it exists for all runs, including e2t and e3.

| Streams | Sent by server | Delivered by AP | Received by viewer (iperf3) | Viewer-side loss |
|---|---|---|---|---|
| 1 | 5.0 | 5.2 | 5.0 (r2, r3) | 0% |
| 2 | 10.0 | 10.4 | 10.0 (r3) | 0.3% |
| 4 | 20.0 | 20.4 | 19.2 (r3) | 3.7% |
| 6 | 29.8 | 30.7 | 29.4 (r3) | 1.9% |
| 8 | 39.9 | 34.9 | 33.5 (r3) | 16% |
| 12 | 59.6–60.9 | 31.7–33.0 | 30.3–31.4 (r2, r3) | 47–49% |
| 20 | 95–97 | 32.1–33.6 | 30.8–32.0 (r1–r3) | 66–68% |

All values in Mbps, for the runs that have receiver reports. Window: while the server was
sending to viewers.

## Limitations

- **One viewer device.** With a single viewer station, the AP aggregates downloads to it
  efficiently. Several viewer devices would add per-station overhead.
- **UDP only.** TCP viewers send ACKs back up the channel, so each viewer device becomes
  another sender competing with the streamer. `e2t` tests this.
- **Levels above 8 add no delivered load.** Delivery tops out at ~33 Mbps from 8 streams on,
  so 12 and 20 streams test a deeper AP queue, not more traffic on the air. Raising
  `--viewer-mbps` wouldn't change that.

## Next

Done since then:

- **`e2t`** (greedy TCP viewers, 3 repeats): see `../e2t_results_2026-11-27/RESULTS.md`.
  A single TCP viewer fills the channel and degrades the streamer (N\* ≈ 1–2): persistent
  loss, stalls, and chat p95 of 0.5–1.3 s.
- **e3** (burst vs. ramp at 8 streams): see `../e3_results_2026-11-27/RESULTS.md`. A burst
  is somewhat riskier, but the effect is small next to load level and TCP.

Still to do:

1. **`e2t` with a second viewer device** (laptop + phone), to test whether the number of
   viewer devices matters for TCP.
