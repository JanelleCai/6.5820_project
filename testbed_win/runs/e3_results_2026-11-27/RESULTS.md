# e3 burst vs. ramp: results (2026-11-27)

**Question (runbook e3):** does a flash crowd hurt the streamer more than the same audience
arriving gradually?

## Setup

- **Streamer:** one laptop uploading 6 Mbps UDP.
- **Viewers:** one viewer laptop, 8 streams at 5 Mbps UDP each, ending at t = 55 s. That's
  e2's chat N\* (≈ 8 streams). The streamer never reached its own N\* in e2.
  - **burst:** all 8 streams start at t = 20 s.
  - **ramp:** the streams start at t = 20, 23, 26, 29, 31, 34, 37 and 40 s
    (`run_e2.py --ramp 20`). There's only one viewer device, so the ramp adds individual
    streams, not devices. The runbook's 5 s spacing would put the last start at t = 55, so
    the starts are spread over 20 s instead.
- **Repeats:** 5 per condition, alternating burst / ramp (r1–r5), from 22:28 to 22:46.
- **Other settings:** WiFi power saving off on both laptops; Pineapple channel 11 (2.4 GHz).

## Files

| File | What |
|---|---|
| `burst_vs_ramp.png` | Streamer goodput, streamer chat and viewer load, aligned to the first viewer start. Faint lines are single runs; thick lines are the medians. |
| `e3_summary.csv` | One row per run, with the metrics below. |
| `e3_<cond>_v8_r<k>_<time>/` | One run each, with `timeline.png`. |
| `runlog.csv`, `sessions/` | One session per run (10 sessions). |

## Results

Times are measured from the first viewer start (t ≈ 23 s in each run's capture):

- **First 20 s:** the burst is at full load, while the ramp is still building up.
- **Last 15 s:** both conditions are running all 8 streams, ~92% channel busy. The server
  offers ~41 Mbps, but the AP delivers ~34 Mbps in both conditions. That's the radio's ceiling
  (see e2's "Offered vs delivered"), so "full load" here means the AP's queue is saturated
  and dropping, not 41 Mbps on the air. *Corrected 2026-11-29:* this line first gave ~41 Mbps
  as the load.

| Run | Stall s, first 20 s | Stall s, last 15 s | Loss, first 20 s | Loss, last 15 s | Chat p50, first 20 s | Chat p50, last 15 s | Streamer drop flagged |
|---|---|---|---|---|---|---|---|
| burst r1 | **14** | **9** | 1.96% | 0.72% | 70 ms | 141 ms | at 28 s |
| ramp r1 | 0 | 0 | 0.07% | 0.00% | 10 ms | 52 ms | – |
| burst r2 | 2 | 3 | 0.82% | 1.12% | 52 ms | 68 ms | at 47 s |
| ramp r2 | 1 | 0 | 0.67% | 0.54% | 11 ms | 49 ms | – |
| burst r3 | 1 | 1 | 1.07% | 1.31% | 52 ms | 51 ms | – |
| ramp r3 | 1 | 2 | 0.69% | 6.34% | 11 ms | 63 ms | – |
| burst r4 | 0 | 2 | 0.77% | 1.94% | 50 ms | 65 ms | – |
| ramp r4 | 0 | 0 | 0.17% | 0.42% | 10 ms | 55 ms | – |
| burst r5 | 0 | 1 | 0.74% | 1.71% | 55 ms | 55 ms | – |
| ramp r5 | 0 | 0 | 0.24% | 0.60% | 9 ms | 56 ms | – |
| **median, burst** | **1** | **2** | 0.8% | 1.3% | 52 ms | 60 ms | 2 of 5 |
| **median, ramp** | **0** | **0** | 0.2% | 0.5% | 10 ms | 55 ms | 0 of 5 |

A **stall second** is a second in which the streamer delivered under 50% of 6 Mbps. Chat is
measured with the streamer's own probes.

## Findings

- **During arrival, the ramp is far gentler, but mostly because its load is lower.** It
  averages ~19 Mbps of viewer traffic over the first 20 s, against ~33 Mbps delivered for the
  burst (~40 Mbps offered).
  In the figure, the ramp's chat RTT rises step by step with each added stream (10 → 60 ms),
  while the burst's jumps to ~50 ms at once. This is expected by construction, so it isn't
  evidence that a burst does extra damage.
- **At equal full load, the burst runs were still slightly worse.** Over the last 15 s, the
  burst had a median of 2 stall seconds against 0, loss of 1.3% against 0.5%, and chat
  p50 of 60 against 55 ms. Only burst runs triggered the streamer-degradation rule (2 of 5).
- **The effect is modest and partly driven by one run.** Burst r1 alone had 23 stall
  seconds. Without it, burst and ramp overlap: burst shows slightly more frequent short
  stalls, and ramp r3 had one 6% loss stretch.
- **Conclusion:** at 8 UDP streams, a flash crowd is somewhat riskier for the streamer: more
  frequent short stalls, and the only flagged drops. But the difference is small next to
  run-to-run variation, and far smaller than the effect of load level (e2) or of TCP viewers
  (e2t). The arrival pattern matters less than how much load arrives and what kind.

## Caveats

- **The 8-stream e2 runs were also bursts** (all streams start at t = 20). Their stall
  seconds (0, 0, 3, and 6 in the power-saving check) fit the burst spread seen here.
- **One viewer device.** The ramp adds streams to one station; a real crowd adds stations.
- **UDP only, one level.** A TCP-viewer e3, or a level nearer saturation, may separate the
  two conditions more clearly. In e2t a single TCP viewer already disrupted the streamer.
- **The recovery after t = 55 s** (runbook step 4) isn't analyzed here. In the figure, both
  conditions are back to baseline within ~2 s of the viewers stopping.
