# Holdout evaluation: breath and onset rules (#1273)

Evaluation of [#1273](https://github.com/calebn/sharecut-studio/issues/1273) across five private owner-catalogue holdout episodes (first slice of three episodes on `origin/main` at `fe8e143dc8f5f16eaf05d87b714b87ea437ef0b2`, 2026-10-13 to 2026-10-14; [second slice](#second-slice-two-more-sessions-from-different-conditions-1273) of two episodes at `d5380ee7a12f09c85de878167bb703f5ceb34cb2`, 2026-10-16 to 2026-10-17) with shipped defaults. Source status lives in [fixture-catalog.md](fixture-catalog.md#source-sessions-provenance-and-developmentholdout-status). Audio stays local and private; this page records numbers, commands, and hashes only.

## Verdict

Bounded to three Slice 1 episodes (five total across both slices), ten edited listening pairs with owner feedback per slice, two unscored untouched controls per slice, and shipped Whisper plus forced-aligner words:

1. **Runs on unseen recordings.** Slice 1 finished on the 2020 room recording (`030`) and 2019 quiet-guest episode (`016`); the 2024 Zoom episode (`111`) stopped at `fill_gate_holes` ([#1451](https://github.com/calebn/sharecut-studio/issues/1451), closed, outside breath/onset rules).
2. **Tighten proposals are not gain invariant on two-track recordings at the pipeline tighten position (negative).** Scaling one track of `111` by -12 dB drops 61/207 proposals (-24 dB drops 87/207); single-track `030` drops 3/247 at both gains with zero edge moves. After `balance_tracks`, the `111` test is invariant, isolating the exposure to pre-balance steps. On `016`, `-12 dB` inverts reconcile (the guest's own words become `bleed`). The cause sits in cross-track reads, not breath thresholds (scaling those by ±20% moves at most 9/207 edges).
3. **Edge placement depends on the 10 ms frame grid and WAV sample format (negative, audibility unknown).** A 7.313 s offset moves 49/207 edges on `111` (27 > 30 ms) with identical words; 7.310 s moves 4. A 32-bit float copy moves 68/207 edges; a 32-bit integer copy moves 0.
4. **Track order and reruns are exactly stable (positive).**
5. **Threshold sensitivity is small and concentrated.** Across 26 one-at-a-time ±20% perturbations, 57/207 (`111`) and 27/247 (`030`) proposals changed in at least one run, mostly from the 12 dB burst-onset contrast (`edits/word_onset.py::_BURST_DB`) and 6 dB rise (`_RISE_DB`), not breath level offsets.
6. **Owner listening reports residual fillers and a mid-breath join concern.** [Corrected October 15 feedback](https://github.com/calebn/sharecut-studio/issues/1273#issuecomment-6204646233) covers all ten Slice 1 edited pairs; later clarification locates L01 near output 2.5 s and L09 at gap entry near output 2 s. Following-word clipping is unconfirmed; overall acceptance/usefulness remain incomplete, audibility of gain/grid/format shifts is unisolated, and **no threshold was tuned**.

Not covered: native 48 kHz audio, three-speaker episodes (`podcast_073` reserved), non-English speech, runs without the forced aligner, live ASR under transformed inputs (variants reuse one seeded transcript), or statistical assurance (12 items/pack is a practical budget).

## Where each result belongs

| Class | What | Section |
| --- | --- | --- |
| Lab regressions | Committed Lab fixtures and synthetic gain-invariance tests | [Lab regressions](#lab-regressions) |
| Transformed-input checks | Gain, offset, reorder, and sample-format variants of a session | [Transformed-input checks](#transformed-input-checks) |
| Independent-session results | Shipped pipeline runs, sensitivity sweeps, listening packs | [Independent-session results](#independent-session-results) |

One session counts once regardless of variant count; transformed-input checks reuse the independent sessions as inputs.

## Provenance

Read-only copies from the owner's catalogue, SHA-256 verified post-copy. Speaker identity is inferred from filenames and recording conditions from envelope correlation.

| Episode | Year | Setup | Audio sha256 (speech tracks) | Status |
| --- | --- | --- | --- | --- |
| `podcast_111` | 2024 | Two mono 16-bit Zoom exports, 2128.2 s, one gated to digital silence (27% active) | `fd9f06d5dbe8db1358ff0f7b1024f769b9e7e74469b77cfffa540fad3a349e66`, `c2e353f783176ee4cf09727846d0ae3ea5bc31f15c0f24bc327d69e7621da274` | Holdout |
| `podcast_030` | 2020 | One 16-bit stereo room-recorder file, 4047.0 s, floor near -52 dBFS, channel correlation 0.86 | `991437ca3df1f0b1787f50507aef33cd332fa558e64ae5a05dc06048cd8add04` | Holdout |
| `podcast_016` | 2019 | Two mono 24-bit raws, 3550.5 s, guest mic ~7 dB under host | `4052b63da2feba029b40a9cfa94413286f1753d94a80a16fc97f98badc15d2e5`, `354d70e24782df87799048d07befa77733b209a9dbb1f23533a26292f42838b7` | Holdout |
| `podcast_073` | 2021 | Three hot gated bounces, already edited | not run | Holdout, reserved |
| `podcast_040`, `podcast_018` | 2020, 2019 | Slice 2 (remote + two-mic room) | see [Slice 2 provenance](#provenance-of-the-second-slice-sessions) | Holdout |

Owner `rough_cut.mp3` and `full_episode.mp3` bounces were not scored (content cuts/levels only). Because the owner holds all rights, public-corpus licensing gates (Open Yap, AMI, DiPCo) do not apply. Scratch projects are deleted after use.

**Leakage guard:** Any episode that later guides a code/threshold fix must be moved from holdout to development in [fixture-catalog.md](fixture-catalog.md#source-sessions-provenance-and-developmentholdout-status) in the same PR. Neither slice tuned any threshold, so all sessions remain holdout.

## Method

- **Environment:** Worktree provisioned via `make worktree-setup`; `faster-whisper` 1.2.1 (`large-v3-turbo`), FFmpeg 9.0.2, macOS arm64 shared host (`nice -n 10`, load average 10–70 in Slice 1, 5–27 in Slice 2; wall times omitted except whole shipped runs and stalled steps).
- **Shipped pipeline:** `podcast pipeline run --unattended` with defaults from [pipeline.yaml](../.agents/defaults/pipeline.yaml) (`tighten.enabled: false`). Slice 1 ran at `fe8e143dc8f5f16eaf05d87b714b87ea437ef0b2` (ingest, ASR with forced aligner, align, `fill_gate_holes`, merge, stems, reconcile, precorrect, prosody, FX, balance, master, export); on current `develop`, `ORDERED_STEP_NAMES` in `src/podcast_mcp/pipeline/runner.py` also includes `debleed_tracks`, `extract_room_tone_beds`, `require_align_accept`, `require_transcript_refine`, `analyze_focus_cuts`/`focus_from_transcript` (off by default), `analyze_fillers_pauses`/`tighten_from_transcript` (`tighten.enabled: false`), `apply_sound_actions`, `clean_audio`, `compress_tracks`, and `assemble_timeline`.
- **Tighten proposals:** `propose_tighten_edits` (`podcast_mcp.edits.tighten`) after `merge_transcript`, `render_dialogue_stems`, `reconcile_transcript`, and `precorrect_transcript` with align and refine gates waived (`podcast align waive`, `podcast transcript refine-waive`), medium intensity, ripple mode, shipped defaults. Matches compare proposals of the same kind on the same track by overlap.
- **Seeded transcript:** First ASR (with forced aligner) is saved and seeded into every variant via `podcast fixture seed-transcript`, isolating audio transforms from ASR nondeterminism. Each variant clones the freshly ingested seeded project, transforms `raw/`, reruns the four prep steps, and re-runs `propose_tighten_edits`.
- **Transforms** (tolerances fixed pre-run, except format controls added after float shifted edges):

| Transform | How | Expected / Tolerance |
| --- | --- | --- |
| Rerun | Same input twice | Identical (exact) |
| Track reorder | Swap manifest speaker order and reference speaker | Identical set and edges (exact) |
| Format control | Re-encode raw WAV at 0 dB as 32-bit int and 32-bit float | Identical (exact) |
| Gain | Scale one track by -12 / -24 dB (`ffmpeg -af volume`, 32-bit int WAV to avoid clipping/requantization); other track untouched (only track on `030`) | Same proposal set; edges within 10 ms (relative-level rule from `#1443`) |
| Offset | Prepend sample-exact silence to every track and shift transcript equally: `7.313 s` (off 10 ms grid) and `7.310 s` (on grid) | Same proposal set; edges within 10 ms after removing offset |

## Lab regressions

`pytest tests/test_lab_bleed_fixtures.py tests/test_lab_tighten_fixtures.py tests/test_tighten_gain_invariance.py` on `fe8e143dc`: initial run (60 s per-test limit) hit 49 passed, 6 failed, 3 errors (all timeouts under load, including a 10 s `ffprobe -version` probe); rerun with `--timeout=900` gave **58 passed, no Lab regression**. Synthetic gain-invariance passes while real two-track `111` fails at the pre-balance tighten position; expanding synthetic coverage belongs to `#1443` (since closed).

## Transformed-input checks

Proposals at the pipeline tighten position (`before` = unmodified control, `after` = variant; edges within 10 ms count as identical):

| Episode | Transform | Before | After | Identical (10 ms) | Edge moved | Moved >30 ms | Disappeared | Appeared |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `111` | Rerun of same input | 207 | 207 | 207 | 0 | 0 | 0 | 0 |
| `111` | Track reorder (order & reference swapped) | 207 | 207 | 207 | 0 | 0 | 0 | 0 |
| `111` | Gain 0 dB, 32-bit int WAV | 207 | 207 | 207 | 0 | 0 | 0 | 0 |
| `111` | Gain 0 dB, 32-bit float WAV | 207 | 207 | 139 | 68 | 12 | 0 | 0 |
| `111` | Gain -12 dB on busy track | 207 | 146 | 144 | 2 | 1 | 61 | 0 |
| `111` | Gain -24 dB on busy track | 207 | 121 | 119 | 1 | 0 | 87 | 1 |
| `111` | Offset 7.313 s (off grid) | 207 | 207 | 153 | 49 | 27 | 5 | 5 |
| `111` | Offset 7.310 s (on grid) | 207 | 208 | 203 | 4 | 4 | 0 | 1 |
| `111` (finished) | Gain -12 dB on busy track, full pipeline before proposal | 145 | 146 | 144 | 0 | 0 | 1 | 2 |
| `030` | Gain 0 dB, 32-bit int WAV | 247 | 247 | 247 | 0 | 0 | 0 | 0 |
| `030` | Gain -12 dB | 247 | 244 | 244 | 0 | 0 | 3 | 0 |
| `030` | Gain -24 dB | 247 | 244 | 244 | 0 | 0 | 3 | 0 |
| `030` | Offset 7.313 s (off grid) | 247 | 250 | 181 | 61 | 38 | 5 | 8 |
| `016` | Gain -12 dB on quiet guest | 88 | 117 | 68 | 8 | 3 | 12 | 41 |
| `016` | Gain -24 dB on quiet guest | 88 | 137 | 58 | 5 | 3 | 25 | 74 |

Failed expectations:

- **Gain, two tracks (`111`):** `breath` rejections rise from 39 to 102 (-12 dB) and 125 (-24 dB); all 61 lost at -12 dB are on the scaled track (57 "um"). `protect_cut_breaths` returns the same result on shared calls, pointing upstream (inferred: cross-track reads, as `peer_speaking` skips change). After `balance_tracks` (~+10 dB on scaled track), counts converge (145 control with 106 `breath` skips vs 146 scaled with 105). Logged on `#1443` (closed); L03/L08 test vanished items. (Note: original re-run `111` finished project gave 189 proposals / 136 `breath` skips vs 145 / 106 from seeded project due to history/reconcile differences; treat exact finished-project counts as soft.)
- **Gain, one track (`030`):** 3 "um" proposals (1 `voiced_edge`, 2 plain) drop at both -12 and -24 dB (step, not slope; 0 edge moves).
- **Gain, quiet guest (`016`):** Reconcile inverts at -12 dB: guest `bleed` words jump from 3,217/8,289 to 7,329 (8,004 at -24 dB), host from 4,680/9,302 to 553 (239 at -24 dB); `peer_speaking` skips fall 205 -> 5, creating 74 new proposals (`#1376`, closed). Historical `apply-bleed-mute --dry-run` (since replaced by `podcast edit debleed`) planned 1,075/0 host/guest spans as recorded, 592/0 at -12 dB, 0/0 at -24 dB (`#1374`, closed).
- **Offset & sample format:** Off-grid 7.313 s shifts edges across the 10 ms frame grid; frame-aligned 7.310 s removes most drift (4 moved, 1 new pause). 32-bit float WAV hits a different read path than int WAV (`#1449`, open).

## Independent-session results

### Shipped pipeline on the holdout sessions

| Episode | Result | Wall time | Notes |
| --- | --- | --- | --- |
| `111` (2024 Zoom, 2 tracks) | Stopped at `fill_gate_holes` (`cannot reshape array of size 0`); `--skip fill_gate_holes` finished, export QC ok | 1054 s to crash | [#1451](https://github.com/calebn/sharecut-studio/issues/1451) (closed): 48/60 gate closures had <5 ms audio before closure. 5,411 words; `align_tracks` locked near identity. |
| `030` (2020 room, 1 track) | Finished, export QC ok with 1 warning (13 zero-length ASR words) | 2316 s | `align_tracks` skipped (1 clip). 11,473 words, 96 inaudible. |
| `016` (2019, 2 tracks) | Finished, export QC ok with 2 warnings | 4853 s | 17,591 words; 7,611 (43%) flagged bleed (4,964 host, 2,647 guest). 300-word spot check puts flagged host words ~8 dB under guest mic and guest words ~28 dB under host mic (0.5 s envelope correlation 0.03 understated bleed). |

### Tighten proposals at the pipeline position

| Episode | Proposals | Kinds | `voiced_edge` | Review required | Notable skips |
| --- | ---: | --- | ---: | ---: | --- |
| `111` | 207 | 187 filler, 20 pause | 115 | 120 | `discourse:like` 209, `acoustic:kept_voice` 264, `breath` 39 |
| `030` | 247 | 243 filler, 3 repetition, 1 restart | 127 | 136 | `discourse:like` 246, `acoustic:breath` 235, `acoustic:kept_voice` 180 |
| `016` | 88 | 69 filler, 19 pause | 5 | 76 | `acoustic:peer_speaking` 205, `discourse:like` 399, `backchannel:mm hmm` 69 |

### Sensitivity check

One-at-a-time ±20% (0.8x / 1.2x) in-process perturbation of 13 thresholds (26 runs/episode; repo untouched). At the `fe8e143dc` evaluation SHA these lived in `edits/word_onset.py`, `edits/breath_detect.py`, and the `BREATH_BELOW_SPEECH_DB = (7.0, 40.0)` pair; on current `develop`:
- `edits/word_onset.py`: `_BURST_DB` (12), `_RISE_DB` (6), `_BURST_FLOOR_UNDER_VOICE_FLOOR_DB` (28), `_BURST_KIND_DB` (18), `_FALL_DB` (3), `_VALLEY_DEPTH_DB` (15), `_VALLEY_SLACK_DB` (3); `HEARD_APART_DEPTH_DB` (10, tested as `separation_depth_db`) lives in `edits/voiced_runs.py`.
- `edits/breath_detect_frames.py` (re-exported by `edits/breath_detect.py`): `_BREATH_ABOVE_FLOOR_DB` (9.5), `_CLEAR_PITCH_PEAK` (0.55). Fixed `sibilant_high_band_fraction` (0.5 at eval SHA) was replaced on `develop` by track-calibrated classification in `edits/sibilant.py` (`SibilantProfile`, `SIBILANT_LOW_BAND_HZ = (100.0, 2500.0)`, `SIBILANT_HIGH_BAND_HZ = (2500.0, 8000.0)`).
- `edits/room_model.py`: `BREATH_BELOW_SPEECH_DB = (7.0, 40.0)`, read across five modules (`edits/room_model.py`, `edits/breath_detect_frames.py`, `edits/sound_window.py`, `edits/band_levels.py`, `edits/acoustic_gap.py`).

A canary pushing five "no change" constants to extremes moved 7 edges, confirming patching reached them. Cells report `moved >30 ms / lost / new`. Totals changed in ≥1 run: **57/207** (`111`) and **27/247** (`030`).

| Threshold (shipped) | `111` 0.8x | `111` 1.2x | `030` 0.8x | `030` 1.2x |
| --- | --- | --- | --- | --- |
| `burst_db` (12) | 23 / 0 / 2 | 19 / 2 / 0 | 5 / 1 / 1 | 9 / 1 / 0 |
| `rise_db` (6) | 6 / 0 / 1 | 2 / 0 / 0 | 8 / 0 / 1 | 1 / 0 / 0 |
| `burst_floor_under_voice_floor_db` (28) | 1 / 0 / 0 | 2 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| `burst_kind_db` (18) | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| `fall_db` (3) | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| `valley_depth_db` (15) | 0 / 0 / 0 | 1 / 0 / 0 | 2 / 0 / 1 | 0 / 0 / 0 |
| `valley_slack_db` (3) | 0 / 1 / 0 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 1 |
| `separation_depth_db` (10) | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| `breath_above_floor_db` (9.5) | 0 / 0 / 0 | 1 / 0 / 0 | 0 / 0 / 0 | 0 / 3 / 0 |
| `clear_pitch_peak` (0.55) | 3 / 0 / 0 | 2 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| `sibilant_high_band_fraction` (0.5) | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| `below_speech_quietest_db` (7) | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 1 / 0 |
| `below_speech_loudest_db` (40) | 8 / 0 / 0 | 4 / 1 / 1 | 0 / 0 / 0 | 0 / 0 / 0 |

**Reading:** Breath level offsets move few edges; raising `breath_above_floor_db` 20% drops 3 plain "um"s on `030` (matching the 3 dropped in the gain test). Contrast jumps (`_BURST_DB`, `_RISE_DB`) dominate edge motion and cannot be replaced by per-recording level estimates. Since breath levels already come from flanking track audio and gain dependence comes from cross-track reads, the sweep gives no basis to change any threshold (**none tuned**).

### Listening pack

Local pack (`issue-1273/listen/`, built by `tools/build_listen_1273.py` via `podcast play pending-preview` at `fe8e143dc`; files `answers.csv`, `answers-inference-receipt.md`, `_items-*.json`, `results/r{111,030,016}-ctl.json`, `asr/`): 12 items (4 risky, 2 that vanish at -12 dB, 4 seeded-random, 2 untouched controls). [Corrected October 15 feedback](https://github.com/calebn/sharecut-studio/issues/1273#issuecomment-6204646233) covers all 10 edited pairs; L06/L10 are untouched controls. Only the three entries in the inference column are inferred; useful-edit scoring is incomplete with no aggregate rate claimed.

| Item | Explicit answer / owner perception | Separate conservative inference |
| --- | --- | --- |
| L01-111-A | Initially reported possible clipping/end of "like"; later clarified as residual filler near output 2.5 s. Following-word clipping unconfirmed. | None |
| L02-111-A | No clipping/lost speech. | None |
| L03-111-B | "Sounds good, no bad edits". | No clipping/lost speech |
| L04-111-C | "Sounds good". | None |
| L05-111-C | Sounds good; source and output sounded identical to owner. | None (measured below) |
| L06-111-D | Unanswered untouched control. | None |
| L07-030-A | No clipping/lost speech, sounds good; owner confirms Victoria's speech. | None |
| L08-030-B | Sounds good, cuts a breath, misses "um" immediately after. | Useful edit = yes, qualified by residual filler |
| L09-030-C | Seems to cut mid-breath; clarified near gap entry around output 2 s. | None |
| L10-030-D | Unanswered untouched control. | None |
| L11-016-A | No clipping heard. | None |
| L12-016-C | Other speaker preserved, start of long "um" remains. | No clipping/lost speech; residual filler remains |

#### Read-only artifact checks on October 16

Local WAV/metadata inspection (establishes audio changes, not perceived quality or a new listening verdict):

| Item | Measured / saved evidence | Interpretation and remaining work |
| --- | --- | --- |
| L01 | Cut source 178.225–178.520 s, 0.350 s replacement gap; audio resumes ~output 2.350 s; 20 ms PCM block at output 2.500 s matches source 178.670 s. Adjacent Whisper "like" tokens (second low confidence). | Retained source present; PCM match does not isolate trailing residue vs repeated-token/alignment error. |
| L05 | Source 214,086 frames vs output 208,433 at 44,100 Hz (~128 ms shorter); file & PCM SHA-256 differ; signal near local 2.0–2.7 s is at noise floor in output. | Output is not an identical copy or no-op (paced gap accounts for net delta); usefulness unknown. |
| L08 | Cut ends source 2927.590 s (0.799 s gap); ASR labels "Um" 2927.390–2927.730 s. | Ending-boundary acoustic diagnosis needed (ASR is not ground truth). |
| L09 | Cut source 3937.280–3938.340 s (0.901 s gap starting ~output 2 s); ASR labels 20 ms low-confidence "Um". | Inspect gap-entry boundary acoustically without inferring speech loss. |
| L12 | Cut source 2621.7655–2622.53025 s (0.6500375 s gap). | Diagnose remaining filler acoustically. |

## Second slice: two more sessions from different conditions (#1273)

Frozen code: `origin/main` at `d5380ee7a12f09c85de878167bb703f5ceb34cb2`, shipped defaults ([pipeline.yaml](../.agents/defaults/pipeline.yaml)), medium intensity, ripple mode. Same leakage guard and no threshold tuning.

### Provenance of the second-slice sessions

| Episode | Year | Setup | Audio sha256 (speech tracks) | Inferred condition | Status |
| --- | --- | --- | --- | --- | --- |
| `podcast_040` | 2020 | Two mono tracks: 24-bit local recorder Host (3466.0 s, floor -85 dBFS, 23% active) + 16-bit Zoom `audio_only` Guest (3465.3 s, floor -69 dBFS, 62% active, 1% digital silence); 0.5 s env corr -0.44 | `83e15755647313b179a6aae6a9ed2b7623315fbff3a736754cfd1fb6e76cdeb8`, `53ca4b622997f44c128b410df3ace74d0b9b79280da915d52325130a96f13f00` | Remote, separate sources, Zoom lane gated | Holdout |
| `podcast_018` | 2019 | Two equal-length 24-bit mono raws (2673.5 s, no digital silence; floors -56/-68 dBFS, 55–56% active, 0 dBFS peaks; 0.5 s env corr 0.22) | `cb975eb6c371768d0b063a96e15ff165bb1dfa47416752d2bb8c6e1284c7ee18`, `fd5d68dd6559a845eca54e499ceb6f62d1a28eaf15d728adc99de2f3d1a414a7` | Two mics in one room | Holdout |

`040` mixes a local recorder with one Zoom export; `018` pairs two mics in one room (testing both bleed and per-lane reads, unlike `016`). `018` has no catalogue bounce; `040` bounces were excluded.

### Shipped pipeline

| Episode | Result | Notes |
| --- | --- | --- |
| `040` | Finished, export QC ok with 1 warning (1 zero-length ASR word), 1811 s | 8,888 words; `align_tracks` locked near identity; `fill_gate_holes` filled 151 guest holes (39.4 s) with comfort noise without crashing. |
| `018` | `reconcile_transcript` stalled (>105 min and >70 min in two runs) | [#1685](https://github.com/calebn/sharecut-studio/issues/1685) (closed, fixed by PR `#1689`). ASR finished (12,424 words). Stack: `compute_word_audibility_map` -> `copy_lag_at_timeline` -> `lag_steps_for_lane` -> `measure_lane_lag_steps`, where `None` (no lag steps) was treated as unmeasured and recomputed per word. |

To continue `018` evaluation past ASR at `d5380ee7a`, post-ASR `018`/`040` steps used a process-local memo wrapper around `podcast_mcp.engines.bleed_audibility_lag.lag_steps_for_lane` (reconcile on `018` finished in 16 s with identical values; `040` shipped run above did not use it). On current `develop`, `TrackRmsCacheSet.lane_lag_steps` (`src/podcast_mcp/engines/pcm_cache.py`) caches `None` directly.

### Tighten proposals, second slice

Same seeded-transcript prep and `propose_tighten_edits` definition as Slice 1 (`040` transcribe log carried 16 suspect hallucinations and 7 aligned words without acoustic evidence into all `040` variants):

| Episode | Proposals | Kinds | `voiced_edge` | Review required | Notable skips |
| --- | ---: | --- | ---: | ---: | --- |
| `040` | 163 | 138 filler, 23 pause, 2 repetition | 52 | 85 | `discourse:like` 518, `acoustic:peer_speaking` 511, `acoustic:breath` 244 |
| `018` | 51 | 51 filler | 7 | 46 | `acoustic:peer_speaking` 326, `discourse:like` 303, `acoustic:kept_voice` 157 |

### Transformed-input checks, second slice

Same equivalence rules ("identical" also requires matching applied/review state and normalized reason); gain scales the busy track (`040` Guest, `018` Track11) in 32-bit int WAV:

| Episode | Transform | Before | After | Identical (10 ms) | Moved | Moved >30 ms | Disappeared | Appeared |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `040` | Rerun of same input | 163 | 163 | 162 | 1 | 0 | 0 | 0 |
| `040` | Track reorder | 163 | 163 | 161 | 2 | 0 | 0 | 0 |
| `040` | Gain 0 dB, 32-bit int WAV | 163 | 163 | 161 | 2 | 0 | 0 | 0 |
| `040` | Gain -12 dB on Guest | 163 | 163 | 163 | 0 | 0 | 0 | 0 |
| `040` | Gain -24 dB on Guest | 163 | 163 | 160 | 3 | 0 | 0 | 0 |
| `040` | Offset 7.313 s (off grid) | 163 | 165 | 133 | 26 | 10 | 4 | 6 |
| `040` | Offset 7.310 s (on grid) | 163 | 163 | 158 | 3 | 1 | 2 | 2 |
| `018` | Rerun of same input | 51 | 51 | 51 | 0 | 0 | 0 | 0 |
| `018` | Track reorder | 51 | 51 | 51 | 0 | 0 | 0 | 0 |
| `018` | Gain 0 dB, 32-bit int WAV | 51 | 51 | 51 | 0 | 0 | 0 | 0 |
| `018` | Gain -12 dB on Track11 | 51 | 51 | 50 | 1 | 0 | 0 | 0 |
| `018` | Gain -24 dB on Track11 | 51 | 51 | 50 | 1 | 0 | 0 | 0 |
| `018` | Offset 7.313 s (off grid) | 51 | 50 | 33 | 14 | 6 | 4 | 3 |
| `018` | Offset 7.310 s (on grid) | 51 | 50 | 49 | 1 | 1 | 1 | 0 |

Findings:
- **Gain (positive on both):** 0 proposals lost and 0 edges moved at -12/-24 dB, showing `#1443`'s two-track exposure is recording-specific (`peer_speaking` skips unchanged). On `018`, `cut_filler_2241120_2241420` gains `:other_speaking:track11` in its reason at -12/-24 dB with unchanged edges (ledger note for `#1443`).
- **Review-flag label drift (`040`):** The 8 "moved" rows across `040` rerun/reorder/gain reflect `acoustic` vs `acoustic:possible_word` across 4 borderline spans with unchanged edges/applied/review state (`#1449`).
- **Track order & reruns:** Exact on `018`; only the flag-label drift above on `040`.
- **Offset (negative, audibility unknown):** Reproduces grid sensitivity: 7.313 s moves 6/51 (`018`) and 10/163 (`040`) edges >30 ms (7 and 10 proposals swapped); 7.310 s cuts >30 ms moves to 1 on each (`#1449`).

### Sensitivity check, second slice

Same 26-run ±20% sweep. Totals changed (disappeared or moved >30 ms in ≥1 run): **67/163** (`040`) and **11/51** (`018`).

| Threshold (shipped) | `040` 0.8x | `040` 1.2x | `018` 0.8x | `018` 1.2x |
| --- | --- | --- | --- | --- |
| `burst_db` (12) | 7 / 4 / 1 | 9 / 0 / 4 | 4 / 1 / 0 | 2 / 0 / 0 |
| `rise_db` (6) | 8 / 0 / 1 | 8 / 0 / 0 | 2 / 0 / 0 | 0 / 0 / 0 |
| `burst_floor_under_voice_floor_db` (28) | 1 / 0 / 0 | 1 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| `burst_kind_db` (18) | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| `fall_db` (3) | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| `valley_depth_db` (15) | 1 / 0 / 1 | 0 / 2 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| `valley_slack_db` (3) | 0 / 1 / 0 | 0 / 0 / 0 | 0 / 1 / 0 | 0 / 0 / 0 |
| `separation_depth_db` (10) | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| `breath_above_floor_db` (9.5) | 1 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 | 1 / 0 / 0 |
| `clear_pitch_peak` (0.55) | 0 / 0 / 0 | 0 / 0 / 1 | 0 / 0 / 0 | 0 / 0 / 0 |
| `sibilant_high_band_fraction` (0.5) | 1 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| `below_speech_quietest_db` (7) | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| `below_speech_loudest_db` (40) | 1 / 8 / 2 | 1 / 23 / 8 | 0 / 1 / 46 | 0 / 0 / 0 |

**Reading:** `burst_db` and `rise_db` again drive edge shifts, while `below_speech_loudest_db` (40 dB relative to each track's own speech) drives proposal-count sensitivity here (+46 on `018` at 0.8x; -23/+8 on `040` at 1.2x). Whether those marginal edits help is a listening question (**no threshold tuned**).

### Listening pack 2

Local pack (`holdout-1273b/work/listen/`, README + `answers.csv`), seeded draw (`A=2, C=3, D=1` per episode; 12 items, none "vanishes at -12 dB" since gain lost none):

| Item | Ep | Kind | What the edit is | Risk to hear |
| --- | --- | --- | --- | --- |
| H01 | `018` | risky | `like` while other mic talks (`other_speaking`) | Other voice lost, clipped preceding word end |
| H02 | `018` | risky | `like` at sentence start, other mic talking | Clipped onset of next word |
| H03 | `018` | random | `you know` + 0.5 s silence | Clipped `b` of next word (5 ms post-cut) |
| H04 | `018` | random | Long `um` (0.86 s) | Join/residue |
| H05 | `018` | random | Short `um` in 1.3 s trim | Next word onset (0.1 s after) |
| H06 | `018` | control | Untouched 8 s | Missed filler/pause/breath |
| H07 | `040` | risky | `um` with `voiced_edge` | Clipped `b` of next word (starts 20 ms pre-cut-end) |
| H08 | `040` | risky | 0.4 s out of 13.9 s silence (`join_review`) | Click or room-tone jump |
| H09 | `040` | random | `like`, 70 ms / 120 ms from neighbours | Clipped neighbour ends |
| H10 | `040` | random | 1.0 s out of 8.6 s pause while peer says `um` | Peer `um` cut by 0.35 s |
| H11 | `040` | random | 0.5 s out of 14.9 s pause | Click at join |
| H12 | `040` | control | Untouched 8 s | Miss |

**Owner listening:** `clipped word or lost speech` = **no on all 10 edited pairs** (H01–H05, H07–H11); `useful edit` = **yes on 9/10, no on H01** (taste finding: `like` spoken with a laugh that carries tone, [#1691](https://github.com/calebn/sharecut-studio/issues/1691), closed); H06/H12 untouched controls fine (owner expected a later step to catch H06).

### Bounded verdict

Bounded to Slice 2 (two recordings, ten edited pairs + two controls heard, shipped Whisper + forced aligner):

1. **Runs on 1/2 recordings:** `040` finished; `018` stalled in `reconcile_transcript` ([#1685](https://github.com/calebn/sharecut-studio/issues/1685), later closed by PR `#1689`).
2. **Gain invariance held on both (positive; does not retire `#1443`):** 0 lost, 0 edges moved at -12/-24 dB.
3. **10 ms grid sensitivity reproduced (negative, audibility unknown):** 6/51 (`018`) and 10/163 (`040`) edges move >30 ms at 7.313 s.
4. **Reruns and track order stable in sets/edges (positive);** 4 `040` spans flip review-flag label (`#1449`).
5. **Sensitivity concentrated:** 11/51 (`018`) and 67/163 (`040`) changed; `below_speech_loudest_db` drives +46 (`018` 0.8x) / -23 (`040` 1.2x).
6. **Listening (10 edited pairs):** 0/10 clipped speech, 9/10 useful, 1 taste finding (H01, `#1691`). No threshold tuned; 12 items claim no statistical assurance.

Not covered in Slice 2: native 48 kHz audio, ≥3 speakers, non-English speech, runs without forced aligner, live ASR under transforms, shipped run past `reconcile_transcript` on `018` (unmemoized), or statistical assurance.

## Defects and where they went

| Finding | Reachable on a real recording | Where |
| --- | --- | --- |
| `fill_gate_holes` crash on Zoom per-participant export (`111`) | Yes, default pipeline failed | [#1451](https://github.com/calebn/sharecut-studio/issues/1451) (`beta:blocker`, J1; closed) |
| Quiet-guest reconcile inversion (-12 dB) and per-lane peer reads (`016`) | Yes, real recording | Evidence on [#1376](https://github.com/calebn/sharecut-studio/issues/1376) (closed) |
| Bleed gate plans 0 spans on quieter lane as recorded (`016`) | Yes, real recording | Evidence on [#1374](https://github.com/calebn/sharecut-studio/issues/1374) (closed) |
| Tighten proposals not gain invariant on two tracks (`111`) + `018` flag suffix | Yes, real recording | Ledger of [#1443](https://github.com/calebn/sharecut-studio/issues/1443) (closed) |
| Frame-grid phase, sample-format edge drift, and `040` flag-label drift (`acoustic` vs `acoustic:possible_word`) | Precision; audibility unknown | Ledger of [#1449](https://github.com/calebn/sharecut-studio/issues/1449) (open) |
| Residual filler in L01, L08, L12; mid-breath gap entry in L09 | Owner concerns; speech loss unestablished | Bounded diagnosis on [#1273](https://github.com/calebn/sharecut-studio/issues/1273) (closed) |
| `reconcile_transcript` re-measures lane lag steps per word on two-mic recording (`018`, >105 min) | Yes, default pipeline stalled | [#1685](https://github.com/calebn/sharecut-studio/issues/1685) (`beta:blocker`, J1; closed by PR `#1689`) |
| Filler spoken with a laugh proposed for removal (`018` H01) | Yes, taste finding | [#1691](https://github.com/calebn/sharecut-studio/issues/1691) (closed) |

## Commands

`$H` is the holdout copy folder (`recreate.sh` rebuilds it locally), `$R` a scratch project dir, `$P` `$R/episode.sharecut`, all run at `nice -n 10`. `ingest.yaml` sets `session_start_in_file_sec: 0` and `session_offset_sec: 0` per speaker. Some commands are refused from a coding agent's terminal ([setup.md § Commands in a coding agent's terminal](setup.md#commands-in-a-coding-agents-terminal)). On-demand only — stays out of per-PR CI per [contributing.md](contributing.md#choose-recurring-tests-deliberately).

```sh
# ASR once + shipped pipeline
podcast episode init --dir $R --name holdout
podcast ingest consolidate --audio-dir $H/podcast_111 --manifest ingest.yaml --project $P
podcast pipeline run --project $P --unattended                          # 111 stopped at fill_gate_holes (#1451)
podcast pipeline run --project $P --unattended --from analyze_prosody --skip fill_gate_holes

# Variant: clone seeded ingest, transform raw/, prep, propose
podcast fixture seed-transcript --project $P --from seed.json
ffmpeg -i $R/raw/<track>.wav -af volume=-12dB -c:a pcm_s32le out.wav   # offset: adelay=322503S:all=1 (7.313 s)
for s in merge_transcript render_dialogue_stems reconcile_transcript precorrect_transcript; do
  podcast pipeline run --project $P --only $s; done
podcast transcript refine-waive --project $P --reason holdout
podcast align waive --project $P --reason holdout
python holdout_eval.py propose $P out.json                              # --patch module.CONST=val for sweeps
python holdout_eval.py diff base.json out.json --shift-b <offset-sec>

# Bleed gate: Slice 1 ran `podcast edit apply-bleed-mute --project $P --track <id> --dry-run` (removed on develop; replaced by `podcast edit debleed --project $P`)
podcast edit debleed --project $P

# Listening pack items
podcast propose-edits --project $P
podcast play pending-preview --project $P --edit-id <id> --mode current --padding 2 --dry-run
podcast play pending-preview --project $P --edit-id <id> --mode suggested --padding 2 --dry-run
```

`holdout_eval.py` (local evaluation driver, not in repo) wraps `propose_tighten_edits` in-process so `--patch` sets module constants across worker threads before the call:

```python
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.tighten import propose_tighten_edits
from podcast_mcp.services.app import ProjectWorkspace

project = ProjectWorkspace.open(path).project.model_copy(deep=True)
proposal = propose_tighten_edits(project, load_defaults())
rows = sorted(
    (
        {
            "track": d.track_id,
            "kind": (d.reason or "").split(":")[0],
            "start": d.start,
            "end": d.end,
            "applied": d.applied,
            "review": d.review_required,
            "reason": d.reason,
        }
        for d in proposal.decisions
    ),
    key=lambda r: (r["track"], r["start"]),
)
# Patch: setattr(importlib.import_module(module), name, value) before call.
# Diff: greedy overlap match on same track and kind; identical when both edges
# lie within 10 ms (after subtracting offset) and (applied, review, normalized reason) match.
```

### Second-slice commands

Reuses the commands and driver above with `holdout-1273b/`, `adelay=322371S:all=1` (7.310 s), `A=2,C=3,D=1` seeded pack draw (`podcast play compose` for untouched controls), and (at `d5380ee7a`, prior to PR `#1689`) an evaluation-only memo wrapper around `podcast_mcp.engines.bleed_audibility_lag.lag_steps_for_lane`.
