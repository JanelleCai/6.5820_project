# e2t: load sweep with greedy TCP viewers, results (2026-11-27)

**Question:** this is e2's load sweep with greedy TCP downloads (no rate cap) instead of
5 Mbps UDP streams. It's the runbook's worst case, and it tests the prediction in
`pineapple_notes.md` that TCP viewers hurt the uplink, because their ACKs make every viewer
another sender competing for the air.

## Setup

- **Same as e2:** one streamer laptop (6 Mbps UDP upload), one viewer laptop, Pineapple
  channel 11.
- **Viewers:** N greedy TCP streams, `iperf3 -R` with no rate limit, at t = 20–55 s.
- **Levels:** 0, 1, 2, 4, 6, 8, 12 and 20 streams, **3 repeats** (24 runs):
  - r1 at 22:15–22:28;
  - r2 and r3 unattended at 23:16–23:40.
- **WiFi power saving was off** on both laptops. It was on during e2; see e2's
  `powersave_check/`, which shows this doesn't change the UDP results.

## Files

| File | What |
|---|---|
| `sweep_all/sweep.png` | All 24 runs: faint points are single runs, the line is the median per level |
| `sweep_r1/`, `sweep_r2/`, `sweep_r3/` | One sweep per repeat |
| `e2t_v<N>_r<k>_<time>/` | One run each, with `timeline.png` |
| `runlog.csv`, `sessions/` | Run log (2 driver sessions) and settings |

## Results

All values are from the steady window. Chat is the streamer's own probes. A stall second is
a second with streamer goodput under 50% of 6 Mbps. Values shown as `a/b/c` are r1/r2/r3;
the others are medians.

| Streams | Viewers received | Channel busy | Streamer goodput | Streamer loss | Stall seconds | Streamer chat p50 | Streamer chat p95 |
|---|---|---|---|---|---|---|---|
| 0 | – | 21% | 100% | 0.0% | 0/0/0 | 4 ms | 5 ms |
| 1 | 31 Mbps | 89% | 80/99/99% | 13.6/1.4/1.7% | 19/1/1 | 58 ms | 533 ms |
| 2 | 32 | 90% | 99.5% | 3.3/4.2/5.8% | 3/4/12 | 67 ms | 933 ms |
| 4 | 30 | 89% | 99.5% | 5.2/5.5/1.0% | 4/4/1 | 72 ms | 863 ms |
| 6 | 31 | 88% | 82/99/102% | 9.6/1.0/1.0% | 20/1/2 | 58 ms | 541 ms |
| 8 | 30 | 89% | 99.5% | 1.4/1.6/1.1% | 4/2/2 | 65 ms | 826 ms |
| 12 | 31 | 91% | 99.5% | 1.8/3.0/7.7% | 5/5/8 | 75 ms | 1184 ms |
| 20 | 31 | 89% | 99.7% | 6.0/5.5/1.2% | 5/8/3 | 74 ms | 1345 ms |

The **streamer-degradation rule** (under 90% goodput or over 2% loss, for 3 s) fired in
**10 of the 21 loaded runs**, at every level except 1 and 6, where it fired in 1 of 3. The
**chat rule** fired in every loaded run, within ~1 s of the viewers starting.

## Findings

- **A single greedy TCP viewer already fills the channel.** With 1 stream, the channel is
  ~89% busy and the viewer gets ~30 Mbps. More streams change nothing: 29–34 Mbps and
  87–92% busy at every level. For TCP, the number of streams doesn't matter; one backlogged
  flow is enough.
- **The streamer's average throughput mostly holds, but its delivery doesn't:**
  - median goodput is ≥99% at every level;
  - loss is persistent: median 1–5.5%, above the 2% threshold in half the levels and in
    many single runs;
  - every loaded run has stall seconds (median 1–5 per run);
  - half the loaded runs trip the degradation rule.

  r1's 80–82% goodput at 1 and 6 streams didn't repeat (99% in r2 and r3), so those were
  bad runs, not a level effect.
- **Chat is badly hurt from the first viewer:** median 58–75 ms and **p95 0.5–1.3 s** at
  every level. Compare UDP viewers at a similar channel busy (e2, 8–12 streams): ~50 ms
  median, ~150 ms p95. Greedy TCP keeps the AP's queue full; fixed-rate UDP doesn't.
- **N\* for TCP viewers is 1–2 streams**, against more than 20 for UDP viewers (e2). The
  sweep's median rule marks 2 streams (median loss 4.2%). At 1 stream, 1 of 3 runs already
  broke the rule, and all of them had multi-hundred-ms chat tails. This matches the
  prediction: with TCP, the viewer's ACKs and the AP's downloads both compete with the
  streamer for airtime. With UDP viewers, the AP was the only device sending downloads.
- **TCP and UDP deliver the same total:** ~31–33 Mbps. *Corrected 2026-11-29:* this
  bullet first compared TCP's ~31 Mbps with "up to 94 Mbps for UDP". That UDP figure was what
  the server sent, not what the AP delivered. Measured at the AP, UDP also tops out at
  ~33 Mbps from 8 streams on (see e2's RESULTS.md, "Offered vs delivered"). For TCP the two
  agree, since TCP can't send faster than the link delivers. The difference between the
  two cases is **how the ceiling is reached**:
  - one TCP flow reaches it on its own and keeps the AP's queue full;
  - UDP reaches it only once the offered load passes ~33 Mbps (8 streams). Below that,
    the queue drains between packets.
- **The damage doesn't grow with more streams:** 1 stream and 20 look alike. What matters
  is that a backlogged TCP viewer exists, not how many flows it has.

## Caveats and next steps

- **One viewer device.** The notes predict each additional TCP viewer *device* adds another
  competing sender. So `e2t` with a second device (laptop + phone) is the natural
  follow-up: it would show whether the number of devices, not of streams, drives the damage.
- **r1 ran an hour before r2 and r3,** and r1's two bad runs may reflect conditions at the
  time. r2 and r3 agree closely with each other.
