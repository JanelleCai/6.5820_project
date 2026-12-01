# e2 load sweep results (2026-11-27)

The findings are in **[RESULTS.md](RESULTS.md)**. This file covers the setup and where the
data came from.

**Setup.** One streamer laptop (`agent.py streamer`, 6 Mbps UDP upload) and one viewer laptop
(`agent.py viewer --k 0`, all viewer streams at 5 Mbps UDP each). The Windows server laptop was
wired to the Pineapple. Channel 11, 2.4 GHz.

**Levels.** 0, 1, 2, 4, 6, 8, 12 and 20 viewer streams, each repeated 3 times (r1–r3): 24 runs.

## Where the runs came from

The runs come from three driver sessions, merged here:

| Session | What | Settings (`sessions/`) |
|---|---|---|
| `e2_2026-11-27_20-57-29` | Main sweep, levels 0–12 × r1–r3 | `main_sweep_levels0-12.json` |
| `e2_2026-11-27_21-34-38` | Redo of `e2_v1_r2`: the original was lost when the streamer laptop was suspended mid-run, and has been deleted | `redo_v1_r2.json` |
| `e2_2026-11-27_21-36-40` | Extension, level 20 × r1–r3 | `extension_v20.json` |

`runlog.csv` has one row per run, including which session each run came from.

## Files

- `e2_v<N>_r<k>_<time>/`: one run, holding the raw recordings plus `timeline.png`,
  `timeseries.csv` and `events.json`.
- `sweep_r1/`, `sweep_r2/`, `sweep_r3/`: one sweep per repeat.
- `powersave_check/`: levels 8, 12 and 20 re-run once at 22:11 with WiFi power saving off on
  both laptops, to check it wasn't a confound. It wasn't; see RESULTS.md.
- `sweep_all/`: all 24 runs. The faint points are single runs; the line joins the
  median of each level.

## How it was analyzed

Everything was analyzed with `analyze.py` as of the end of 2026-11-27:

- **Chat metrics** use the **streamer's own probes**. Laptop 2's WiFi power saving adds
  50–70 ms while it's idle, so its probes are reported separately as `chat_viewers_*`.
- **Stall seconds** count the seconds in which the streamer delivered under 50% of its
  target rate.
- **The steady window** runs from 5 s after the viewers start until 3 s before the
  streamer ends. Stalls at the moment the viewers start, as at 23–25 s in `e2_v12_r3`,
  fall outside it. Those onset effects are what e3 measures.

## Known caveats

- **Only one viewer device.** The AP is the only device sending downloads, and UDP viewers
  send nothing back.
- **WiFi power saving was on** on laptop 2. It matters only for the `chat_viewers_*`
  numbers.
- **r3 was noisier than r1 and r2**, most likely because of other traffic on channel 11,
  which is shared with MIT's network.
