# Audio engineering diagnostics

Objective diagnostics for judging recording and mix quality before cleanup or mastering.
Everything runs on FFmpeg filters and `numpy`; only RNNoise needs a one-time model fetch.
Implementation lives in [`engines/`](../src/podcast_mcp/engines/) and
[`edits/`](../src/podcast_mcp/edits/).

## Tools

| Tool | What it shows |
|---|---|
| `audio_diagnostics_tool` / `podcast edit audio-diagnostics --project <path> --track <id> [--start --end]` | Spectrogram PNG, waveform PNG, `astats` health, and hum flag for one track or window (if only one bound is given, from start or to end). Whole-track `measured` reports `track` (as it plays), `old_render` (edited since), or `recording` (no stem yet, still holds cut material). |
| `analyze_cleanup_tool` / `podcast edit analyze-cleanup --project <path>` | Per-track `health` (`astats` and hum on tracks with a processed stem) alongside gate, bleed, and fade findings. |

When `--start` / `--end` (MCP `start_sec` / `end_sec`) are set, `astats` and `hum` measure
**that extracted window**, not the whole stem. Never cite full-file diagnostics as evidence
about a mid-episode span.

## Reading a spectrogram

Log-scaled frequency (vertical) vs. time (horizontal), with color intensity showing energy.
Full-file plots keep the Hz legend; windowed plots from `audition_context` `detail=visual` use
the full width for timeline seconds ([NL editing](nl-editing.md#reading-audition-evidence)).

- **Thin horizontal bands at 50 Hz / 60 Hz and harmonics** — mains hum; cross-check with
  `detect_mains_hum` before trusting a low-res image.
- **Dense energy around 4–9 kHz** — sibilance/harshness; candidate for `deess` (FFmpeg
  `deesser`).
- **Broadband haze near the noise floor** — room tone, HVAC rumble, or hiss; candidate for
  `noise_reduction` / `noise_reduction_heavy` (`afftdn`) or `noise_reduction_rnnoise`
  (`arnndn`; fetch model once with `podcast bootstrap --component rnnoise`).
- **Hard flat ceiling at top of plot** — clipping; cross-check with `astats.peak_count` and
  `flat_factor` on the same window.

## Objective health stats (`FFmpegEngine.astats`)

Measured on the first audio stream (the one rendered):

- `dc_offset`: persistent nonzero offset eats headroom and indicates interface/driver issues.
- `peak_level_db` / `rms_level_db`: absolute levels for cross-track gain staging checks.
- `crest_factor`: peak-to-RMS ratio; very low values on dialogue suggest baked-in limiting or
  over-compression.
- `flat_factor`: consecutive samples at the crest. `clipping_indicated` (`engines/audio_audit.py`)
  ignores `flat_factor` when `peak_level_db < CLIPPING_MIN_PEAK_DB` (`-20.0` dBFS) so
  quantized quiet tones do not false-trigger; any `peak_level_db >= CLIPPING_PEAK_LEVEL_DB`
  (`-0.3` dBFS) triggers clipping on its own.
- `peak_count`: hits on the file's *own* peak, not `0` dBFS.
- `noise_floor_db` / `dynamic_range_db`: Analyze warns when `noise_floor_db > voice_db - NOISE_FLOOR_UNDER_VOICE_DB`
  (`35.0` dB) on the processed stem, keeping warnings gain-invariant.

Missing audio streams or FFmpeg failures return all fields as `null`.

## Detection levels

### Decision: Detection levels are offsets from each track's level profile

<!-- decision
id: D-relative-detection-levels
status: accepted
date: 2026-10-13
decided-by: calebn
evidence:
- #1443 beta plan D1, approved by the owner 2026-10-13
- #1374: the bleed gate planned 196 spans at 0 dB and none at -24 dB on the lab tape
- #1401: tighten proposals moved on the lab tape scaled -12 and -24 dB
- #1376: as-recorded pair loudness lost or inverted the echo pair when one mic was much quieter; discovery now uses voice floors plus optional normalized dominance
enforced-by:
- tests/test_level_literals.py::test_the_detectors_hold_no_absolute_level
- tests/test_tighten_gain_invariance.py::test_a_detector_decides_the_same_at_any_recording_level
- tests/test_tighten_gain_invariance.py::test_tighten_proposals_match_when_tracks_are_requantized_to_pcm_s16le
-->

No detector compares a signal level against a fixed dBFS threshold. Each track builds one
`LevelProfile` ([`engines/level_profile.py`](../src/podcast_mcp/engines/level_profile.py)):
`room_db`, `speech_db`, `loud_db`, and derived properties (`voice_floor_db`, `voice_db`,
`voice_reach_db`). Digital silence (`DIGITAL_SILENCE_DB`) reads identically at any gain.

Cross-track comparisons (which track in a pair is louder, copy level vs. source, reported
`level_db`) add the two track references back to compare as-recorded levels (pair discovery
itself does not add them back).

`scripts/check_level_literals.py` (`make lint-py`, `tests/test_level_literals.py`) bans
absolute negative dB literals in `edits/` and `engines/`, with documented `ALLOWED`
exceptions (such as ingest gates that cannot distinguish quiet voice from bleed).
`tests/test_tighten_gain_invariance.py` pins detector invariance across gain shifts.

Known limits:

- Re-quantizing a 16-bit file quieter pushes sub-LSB frames into digital silence, shifting
  room estimates and air-only pause trims; float-scaled audio decides identically.
- Voice edges sit on recording-relative grids; see
  [filler-cut-quality.md](filler-cut-quality.md) § Voice edges do not move with the file start.

## High-bleed warning

`analyze_cleanup` computes `bleed_ratio = bleed_words / total_words` per track. When
`bleed_ratio >= analysis.heuristics.bleed_ratio_warn_threshold` (default `0.2`), the track
receives `high_bleed_warning` (`HIGH BLEED (N% of words)`). Reconcile only suppresses
transcript text; see [podcast-mute-bleed](../.agents/skills/podcast-mute-bleed/SKILL.md)
for acoustic reduction (`debleed_tracks`). Flagged bleed louder on the off-mic track than
on the direct mic as recorded indicates gain-staging/placement issues at the source.
`audibility_map_tool` reports `own_rms_db` and `track_rms_db` relative to each track's own
voice level, not dBFS ([transcript-reconcile.md](transcript-reconcile.md)).

## Mains hum detector (`detect_mains_hum`)

Scans quiet pauses (falling back to live audio on continuous speech) for prominent narrow
50 Hz or 60 Hz fundamentals and harmonics audible against the speaker's voice level. Requiring
fundamental prominence avoids false positives on baritone 100/120 Hz voice harmonics. Reports
`hum_detected`, `dominant_frequency`, `hum_db`, and `recommendation`. Constants live in
[`engines/health_diagnostics.py`](../src/podcast_mcp/engines/health_diagnostics.py).

## Premix gain staging and headroom

`mix_with_music` (`engines/music_mix.py`) stages each music, intro, and outro track's
`gain_db` from its un-enveloped source loudness (`ebur128`) relative to the combined effective
loudness of audible dialogue stems (excluding lanes that play only saved segments; `fader_db`
stays untouched). Staging is skipped when no dialogue track is present or source loudness is
unmeasurable (silence or `< 400 ms`).

- With `mix.music_under_vo_db` (default `-18.0` dB) and `mix.duck_db` (default `-10.0` dB),
  music lands at `dialogue_lufs + music_under_vo_db` under speech and rises by `|duck_db|`
  during music-only sections.
- `mix.duck_db: 0.0` disables auto-ducking and holds music flat at
  `dialogue_lufs + music_under_vo_db`. Unducked `-duck_db` headroom applies only when
  auto-ducking wrote dips or no speech overlaps (excluding continuous uncontrasted speech);
  on point-cap overflow (`ducking_too_many_points`) the track stages flat.
- Tracks with explicit `ApplyDucking` dips (`duck:g:` or `duck:b:`) stage unducked unity to
  `dialogue_lufs` regardless of `mix.duck_db` so default `-18.0` dB dips land at
  `dialogue_lufs + music_under_vo_db` and custom `depth_db` dips land at
  `dialogue_lufs + depth_db` without double attenuation; dips re-track moved speech
  ([envelopes.md § Ducking](envelopes.md#ducking)).
- Active speech spans read transcript words first, falling back to track-relative
  `LevelProfile` detection on dialogue stems without transcripts.

Premix sums tracks at **unity** (`amix normalize=0`), then trims the whole mix down (`<= 0`
dB, never up) so its true peak is `<= mix.premix_peak_ceiling_db` (default `-1.0` dBTP).
`bounce` and composed playback share this ceiling; partial-track bounces reuse the episode
mix's trim. If true peak cannot be measured, a safety limiter at the ceiling guards the sum
and the premix is not cached. Changing the ceiling, volumes, mutes, mix rules, or any
included stem invalidates the premix.

Sample rate (`shared_rate` in `engines/ffmpeg/mix.py`): keeps the inputs' rate if all share
one `<= 96 kHz` (`MAX_RECORDED_RATE`); otherwise caps at `48 kHz` (`MAX_SHARED_RATE`). Tracks
with `loudnorm` in their chain render at source rate (resampling back from `loudnorm`'s
192 kHz output). WAV outputs over 4 GB use RF64 (`open_wav` in `util/wav.py`).

`check_loudness_tool` measures the exported WAV (else `premix.wav`) without rendering.
`pass` is `abs(measured - target) <= 1.5` LU (`edits/loudness.py`); `stale` and
`stale_reason` track render freshness independently (`stale: null`,
`stale_reason: "untracked_audio"` for unrelated files).

## Clip fade curves

`Clip.fade_in_curve` and `Clip.fade_out_curve` (`linear` default, `equal_power`, `s`)
follow `x`, `sin(pi x / 2)`, or `(1 - cos(pi x)) / 2` for fade-in and mirror for fade-out
(`tests/fixtures/gain_curve/fade_curve_cases.json`). A single `equal_power` edge fades to/from
silence along a quarter sine. Cut-join fades, timing-map micro-fades, and room-tone tiles
stay linear; blended joins use `render.crossfade_curve` (default `tri`). Live share links apply
curves in-browser; pinned Viewer/Commenter links play the published review mix; host playback
uses rebuilt stems/premix.

## Per-clip gain

`Clip.gain_db` (`-60..+12` dB from `contracts/audio-limits.json`, default `0.0`) sits first
in signal order: clip gain → track chain/FX → staging `gain_db` → `fader_db`. Applies after
edge fades and mute regions, and scales room tone tiled under that clip's mutes. Timing
holes inside a clip take its gain; inter-clip gaps take none. `strip_silence` preserves
`gain_db`; saved segments bake it in (inserted clips start at `0` dB). `balance_tracks`
ignores `gain_db` when measuring media.

## Channels of a recording

Channel handling (`engines/mono_downmix.py`, `track_channels`, `lane_channels`):

| Recording | On the track | Mono reads (transcript, levels, pauses) |
|---|---|---|
| Mono or stereo | As recorded | Channel mean |
| `> 2` channels, unnamed speakers (field recorder) | Mono mean of all channels | Same channel mean |
| Surround with named speakers | As recorded; FFmpeg stereo downmix in mix (no LFE) | FFmpeg `-ac 1` |

FFmpeg treats any unnamed 6-channel file as 5.1 (dropping channel 4 as LFE); plain WAVs stay
unnamed while `WAVE_FORMAT_EXTENSIBLE`/FLAC/MOV/AIFF may carry speaker masks. Across
mixed-channel clips on one track, `lane_channels` maps mono recordings to both stereo
channels at full level.

## Dialogue gain staging (`balance_tracks`)

Runs after `compress_tracks`. Measures each dialogue track through its processing chain,
gating 400 ms blocks on the speaker's non-suppressed words kept in clips
([`util/loudness.py`](../src/podcast_mcp/util/loudness.py)). A speaker's takes and pickups
measure and gate together; room tone, saved segments, and clips dragged from another
speaker's lane are excluded (`engines/balance.py`). Falls back to ungated BS.1770 (`ungated`)
with no transcript or `< 3.0` s (`MIN_SPEECH_BLOCKS = 30`) of kept speech (taking the louder
of ungated vs. speech under 3 s so silence/bleed is not boosted).

Sets `gain_db = target - measured` (`balance.dialogue_lufs`, default `-20.0`) only in the
mix, never baked into stems. Tracks with unmeasurable loudness or no kept speaker words keep
their `gain_db` (`not measured, gain kept`), except tracks previously boosted with no speech
now reset to `0` dB. Gains commit only after all tracks measure. Each track stores
`balance_basis` ([episode format](episode-format-v2.md)); `check_loudness_tool` surfaces its
freshness in `balance` (note: `balance_basis` does not track one-off CLI/MCP target
overrides).

## Mastering plan + mastering QC

`FFmpegEngine.master_loudness` measures the premix once (`ebur128`) and selects a plan in
[`engines/mastering.py`](../src/podcast_mcp/engines/mastering.py):

- **`loudnorm`**: chosen when `round(input_tp + gain_db, 2) <= master.true_peak_db`
  (`gain_db = round(integrated_lufs - input_i, 2)`). Runs two-pass linear `loudnorm` with
  effective LRA raised up to `max(configured_lra, MAX_LOUDNORM_LRA=20.0)` so natural
  11–20 LU dialogue stays linear; `> 20` LU falls back to dynamic mode and fails QC.
- **`limit`**: chosen otherwise. Applies static gain (`drive_db`), 4x-oversampled `alimiter`
  (`LIMITER_MARGIN_DB = 0.5` under ceiling, `attack=5.0`, `release=150.0`, `level=disabled`,
  `latency=1`), and final trim, retrying up to `LIMITER_MAX_RENDERS = 3` times if limiting
  costs more loudness than trim can recover under the ceiling (`converged: false` on failure).
- **Single-pass fallback**: premixes with missing stats, `input_i <= -70.0` LUFS, or
  `duration_sec < 0.4` s run single-pass `loudnorm`. Both plans keep premix sample rate and
  channels.

`master_loudness` re-measures the output and writes `artifacts/master_qc.json`:

- Top-level keys: `target_integrated_lufs`, `target_true_peak_db`, `measured`
  (`integrated_lufs`, `true_peak_db`, `lra`, `integrated_threshold_lufs`),
  `within_tolerance`, `issues`, `premix_input` (`null` on single-pass), `plan` (`loudnorm` |
  `limit`), `normalization_type` (`linear` | `dynamic` | `null`), `limiter` (`null` or
  `gain_db`, `drive_db`, `limit_db`, `renders`, `converged`, `trim_db`, `peak_reduction_db`,
  `loudness_reduction_lu`).
- QC fails (`within_tolerance: false`) when `abs(integrated - target_integrated_lufs) > qc_lufs_tolerance_lu`
  (default `0.5` LU), `true_peak > target_true_peak_db + qc_true_peak_tolerance_db` (default `0.3` dB),
  or `normalization_type == "dynamic"` on a `loudnorm` plan. **Always read `master_qc.json`
  after mastering** and surface `within_tolerance: false` before export. `PipelineService.export_audio`
  returns `master` in its result/JSON.

### Decision: Master levels are user-configurable

<!-- decision
id: D-master-levels-configurable
status: accepted
date: 2026-10-06
decided-by: calebn
evidence:
- #1007 owner requirement: "The final master levels must be user-configurable, with the sensible defaults we picked"
- #1008 owner listening on loudness-matched lab and demo clips: limiter master slightly preferred; "The default target stays −16 LUFS"
- #1008: the crest-taming retry it replaced left the demo at −17.2 LUFS; the limiter plan gives −16.0 LUFS / −1.7 dBTP
- #1009 retarget table: −19 LUFS staged re-masters to −19.0, back to −16 re-masters, unchanged settings hit the cache
enforced-by:
- tests/test_master_retarget.py::test_a_changed_loudness_target_re_masters_the_next_export
- tests/test_master_retarget.py::test_each_audio_setting_of_the_master_re_masters_a_cached_master
- tests/test_mastering.py::test_plan_master_limits_only_when_linear_gain_crosses_the_ceiling
- tests/test_pipeline_config.py::test_param_field_default_matches_yaml
- docs-sync: decision-mastering
-->

Host configures `master.integrated_lufs` (default `-16.0` LUFS) and `master.true_peak_db`
(default `-1.5` dBTP) in Pipeline settings. Values above `-5` LUFS or `> 0` dBTP are
refused before a run starts.

### Mastering cache

`mastered.wav` is reused while complete and `mastered.hash` matches the premix plus
`MasterTarget` (`master.integrated_lufs`, `master.true_peak_db`, `master.lra`) and mastering
rules. Changing `MasterQcLimits` (`qc_lufs_tolerance_lu`, `qc_true_peak_tolerance_db`)
re-derives `issues` and `within_tolerance` without re-mastering. Export reads `master.*` from
the staged working set ([pipeline.md § Configurable run](pipeline.md#configurable-run-gui--mcp)),
else shipped defaults; review publish judges only the premix.

One-off Studio variant exports use `-23` (`broadcast`), `-16` (`podcast`), and `-14`
(`streaming`) LUFS with configured true-peak ceiling and LRA, refusing unmeasured or
out-of-tolerance output and leaving `mastered.wav` / `master_qc.json` untouched.

`export_deliverables` also writes `artifacts/export_qc.json` (`ok`, `issues`, `warnings` for
missing de-bleed/gate-fill files; see
[podcast-master-export](../.agents/skills/podcast-master-export/SKILL.md#final-ship-gate-export_qcjson)).

## Gate fill (`fill_gate_holes`)

Fills digital-silence or near-floor conferencing noise-gate holes between live audio using
matched room tone ([`engines/gate_fill.py`](../src/podcast_mcp/engines/gate_fill.py),
[pipeline.md § Gate fill](pipeline.md#gate-fill)).

- **Holes are media-only**: leading/trailing silence and our own mutes, cuts, and pads are
  never filled.
- **Fill sources** (in order): clean recorded/extracted room-tone bed, else comfort noise
  synthesised from the track's own noise PSD (gate hangover hold first, else quiet room runs,
  DC removed, frames within `NOISE_SPREAD_DB` = `3.0` dB of median, zeroed below `20 Hz`).
  Never reads another track.
- **Silence floor guard**: stays silent when noise exceeds `speech_db - MIN_BELOW_SPEECH_DB`
  (`15.0` dB) or is unmeasurable.
- **Non-destructive**: separate FLAC under `artifacts/gate_fill/`, summed under track media
  with `gate_fill.fade_ms` (default `10` ms) raised-cosine fades inside each hole. `tests/test_gate_fill.py`
  pins comfort-noise accuracy within `2 dB` broadband (`>= 20 Hz`) and `3 dB` per band with
  no DC. `gate_fill.mode: off` clears fills; undo `after fill_gate_holes` restores them.
- **Limits**: gate holds `< 15 ms` (and single-frame AAC holds) are unmeasured; tighten mutes
  with `filler_pad_mode: room_tone` obey tighten settings, not gate fill.

### Extracted room-tone bed

Extracts a durable 3–8 s (`BED_MIN_USABLE_SEC = 3.0`, `BED_TARGET_SEC = 8.0`) clean stretch
from the track's own original audio near the middle of its longest quiet run to
`raw/room-tone-extracted/` ([`engines/room_tone_extract.py`](../src/podcast_mcp/engines/room_tone_extract.py)).
Requires the voice detector and bed validation; never uses processed stems, padding,
synthetic noise, or peer tracks. Never replaces a recorded/assigned bed; re-extracts only on
source change, extractor bump, or missing bed file.

Controls: Inspector **Room tone** row, `extract_room_tone_bed_tool` /
`clear_extracted_room_tone_bed_tool`, `podcast track room-tone extract|clear --project P --track T`,
and `extract_room_tone_beds` ([pipeline.md § Room-tone extraction](pipeline.md#room-tone-extraction)).
Explicit Clear sets `room_tone_auto_extract_disabled` until the next explicit Extract; Undo
restores prior state.

Bedless reasons: `has_bed`, `already_extracted`, `source_changed`, `auto_extract_disabled`,
`not_dialogue_track`, `missing_track`, `missing_media`, `missing_file`, `candidate_limit`,
`window_unreadable`, `voice_detector_missing`, `no_quiet_run`, `too_short`, `rejected`,
`gated_live`, `digital_silence`, `bed_changed`, `unreadable_file`, `unsafe_path`,
`access_denied`, `disk_full` (plus `recorded_bed` / `no_bed` on Clear). A later recorded bed
replaces an extracted bed; a later session bed over a recorded/assigned bed asks the host
([Recording session](recording-session.md#decision-a-recorded-room-tone-is-kept-a-new-session-asks-the-host-first)).

### Bleed room-floor preservation

Stage 2 of `debleed_tracks` pulls peer-only audio down toward the victim's own room floor
(`debleed.preserve_room_floor`, default `true`) without synthesising comfort noise.

## Gate overreach diagnostics

`analyze_gate_overreach` (`engines/audio_audit_cleanup.py`) runs on tracks with unbypassed
`agate` over retained words `>= 80 ms`, comparing the first 30 ms onset against the middle
35–65% body on raw media (`clipped_onset`) and processed stem (`processed_onset_chop`).
Reports `risk` (`none`, `moderate`, `high` at `>= 5` issues, or `unknown` with no transcript).
`none` does not verify tails, omitted words, or speaker ownership.

## Effect presets (source of truth)

[`effects/presets.py`](../src/podcast_mcp/effects/presets.py) owns `_BUILTIN_PRESETS`. The
`effects:` block in pipeline YAML is a by-name overlay (repo-tracked YAMLs cannot redefine
builtin names; enforced by `tests/test_effects_presets.py`, override only via
`PODCAST_MCP_PIPELINE_DEFAULTS`).

Analyze (`services/pipeline/tuning.py`) proposes `effects.gate` (`threshold_db` lowered by
`6` dB, once per run) on gate overreach, and flags `digital_silence` when
`digital_silence_fraction >= DIGITAL_SILENCE_VAD_RATIO` (`0.5`, measured in file
quantization steps so gain shifts do not move it).

## Automatic cleanup bypass

### Decision: Proven clean dialogue bypasses automatic cleanup

<!-- decision
id: D-clean-track-automatic-bypass
status: accepted
date: 2026-12-05
decided-by: calebn
evidence:
- #4456 (2026-12-05): retain the -60 dB relative-RMS clean-track null bar in the cleanup scorecard rather than loosening it, and bypass clean_audio and compress_tracks automatically when fresh mono dialogue proves clean
enforced-by:
- tests/test_cleanup_detection.py::test_real_source_and_exact_gain_only_float_conversion
- tests/test_cleanup_detection.py::test_uncertain_or_locally_dirty_sources_keep_cleanup
- tests/test_cleanup_detection.py::test_short_noisy_tail_cannot_hide_in_previous_clean_window
- tests/test_pipeline_steps.py::test_fresh_clean_dialogue_keeps_empty_chain
- tests/test_benchmark_cleanup_scorecard.py::test_null_exact_and_known_scalar
-->

For a fresh dialogue track with no effects, `clean_audio` and `compress_tracks` leave
objectively clean mono sources unfiltered and uncompressed; `balance_tracks` still runs.
Qualifying requires every short window of the raw mono file to show ungated room/voice
contrast (`voice_db - room_db >= 35.0` dB) and no mains hum, plus whole-file non-clipping and
`astats.noise_floor_db <= voice_db - 35.0` dB
([`engines/cleanup_detection.py`](../src/podcast_mcp/engines/cleanup_detection.py)). Stereo,
multi-stream files, active gate fills, any existing/bypassed effects, non-default
compression, or uncertain reads keep normal cleanup. Never removes prior effects or alters
explicit presets.

## Dynamics and cleanup calibration (`engines/dynamics_calibration.py`)

Parameters derive from `LevelProfile` and speaker pitch (`f0_p10_hz`), clamped to filter
bounds in `engines/effect_filters.py`:

- **Compression**: default `compression.threshold_db` calibrates to
  `loud_db - min(12.0, 3.0 / (1 - 1/ratio))` (~3 dB nominal GR); explicit thresholds stay
  as set.
- **Highpass**: `round(clamp(0.78 * f0_p10_hz, 58.0, 110.0))` Hz (`80` Hz fallback).
- **Gate (`agate`)**: `room_db + 6.0` dB, omitted if `> voice_db - 12.0` dB or no contrast.
- **Denoise (`afftdn`)**: `nf = room_db` (`nr = 12` default), skipped when
  `voice_db - room_db > 35.0` dB.

`EffectsService.add_effect` uses `effects.presets.calibrate_preset_specs`, omitting harmful
filters and failing with `effect_would_harm` when nothing remains. Unmeasured tracks keep
`afftdn` well below voice; tracks after an active `loudnorm` keep preset defaults.

## Cleanup quality scorecard (opt-in)

Evidence runner for [#4456](https://github.com/calebn/sharecut-studio/issues/4456)
(`scripts/benchmark_cleanup_scorecard.py`, tracked in [quality scorecard](quality-scorecard.md)):

```bash
uv run python scripts/benchmark_cleanup_scorecard.py build \
  --manifest /path/to/manifest.json --output /tmp/cleanup-proof --seed 4456
uv run python scripts/benchmark_cleanup_scorecard.py score \
  --key /tmp/cleanup-proof/key.json --answers /path/to/answers.csv
```

- **Input**: manifest of mono 16-bit PCM WAVs (`clean` with `presets: []`, `noisy` with
  explicit presets from `noise_reduction`, `noise_reduction_heavy`,
  `noise_reduction_rnnoise`, `gate`). Refuses silent/full-scale inputs, missing models (48 kHz
  required for RNNoise), or changed empty-chain renders.
- **Bar**: `-60` dB relative-RMS clean-track null (after known scalar gain simulation) and
  `>= 8`-of-`10` blinded listener preference with zero artifacts (`warble`, `pumping`,
  `metallic tone`, `swallowed onset`).

## RNNoise noise reduction (`noise_reduction_rnnoise`)

FFmpeg `arnndn` filter at 48 kHz, zero-padded to whole 480-sample frames for deterministic
renders (`engines/effect_filters.py`). Fetch model once and apply via:

```bash
podcast bootstrap --component rnnoise   # fetches somnolent-hogwash.rnnn
podcast doc submit AddEffect --project <path> \
  --payload '{"track_id": "host", "preset": "noise_reduction_rnnoise"}'
```

`podcast doctor` checks model presence. Override via `PODCAST_MCP_RNNOISE_MODEL` or effect
param `{"model": "/path/to/x.rnnn"}`.

## Silero-VAD breath detection (opt-in)

[`edits/breath_detect.py`](../src/podcast_mcp/edits/breath_detect.py) defaults to a
track-relative level band (`vad_backend: heuristic`). Setting
`tighten.breath_handling.vad_backend: silero` in `.agents/defaults/pipeline.yaml` switches to
Silero VAD speech-probability dips (`0.05..0.5` at 16 kHz, bundled with `faster-whisper`,
auto-fallback to heuristic if unavailable); `tighten.acoustic_gap_filler.vad_backend` is
configured separately. With either backend, candidate spans must be unvoiced and non-sibilant
and never extend cuts across voiced audio or kept words. Tune by ear before changing
defaults ([podcast-tighten-dialogue](../.agents/skills/podcast-tighten-dialogue/SKILL.md#tuning)).

## Agent audition context (v2)

Default `audition_context_tool` (`detail=summary`) runs windowed `astats` and `hum`
(`hum_in_window`, `clipping_in_window` in `hypotheses[]`) for spans `<= 60.0` s; longer
spans report `dsp_unavailable`. Reads fresh timeline stems or one continuous recording run.
Host `full`/`visual` detail adds speech-activity frames and pending cut edges
([NL editing](nl-editing.md#reading-audition-evidence)); `visual` PNGs annotate markers
(`events[]`, or `annotate_error` on annotation failure).

Boundary checks:

- **`speech_crosses_cut`**: detects voiced audio crossing a dialogue clip edge into removed
  material (`edits/join_speech.py`), ignoring `< 40 ms` removed runs and `< 100 ms` decaying
  remnants inside the clip (cut breaths excluded). Reports `voice_edge_source_sec`,
  `removed_ms`, `suggested_source_sec` (`60 ms` air beyond voice edge), `session_join`
  (all-track ripple vs. single-track punch), and a `trim_clip_edge_tool` `fix` validated by
  `check_suggested_trim` with `NUDGES_SEC` up to `160 ms` (`fix_check`: `passes` with
  `nudged_ms`, `held`, or `unchecked`). `suggest_handoff_cut_tool` is the alternative fix
  to move the cut to a handoff silence.
- **`echo_risk`**: detects consistent-lag cross-track bleed over up to `600.0` s centered on
  the window (`engines/bleed_echo.py`), scored against a time-shifted null on each track's
  `LevelProfile`. Reports pair, `lag_ms` (`> 0` means B lags A), `drift_ppm`, `level_db`,
  and `suggested_listen`. Missing fresh stems add `echo_check_needs_fresh_stems` to
  `limits`.
- **`clip_skew`**: flags `skewed` when two tracks' shifts from their first clip alignment
  diverge by `> skew_warn_sec` (`0.05` s default).

Read-only briefing; share guests use `guest_audition_context` ([host-online-relay.md](host-online-relay.md)),
and golden-ear runs measure rendered A/B files directly
([filler-cut-quality.md](filler-cut-quality.md#golden-ear-protocol)).

## Late-start audio (#2175)

Source time `0` is the first audio stream's first sample. Leads `> 20 ms` (`_AUDIO_START_GAP_SEC = 0.02`)
record in `AudioProbe.audio_start_sec` and are added to windowed reads
(`tests/test_timebase_guards.py`, `tests/test_late_start_clock.py`). Late-start MPEG
transport/program streams (`rebases_audio_reads`) cannot reconcile container vs. audio clocks:
ingest refuses them and reads raise `invalid_audio` (re-encode and re-add as a new track;
`podcast edit list-clips` still opens legacy projects).

### Audio extent admission

`AudioProbe.require_duration_sec()` rejects uncertain, `<= 0`, non-finite, missing-audio, or
`> 7 days` (`MAX_PROBED_AUDIO_EXTENT_SEC`) extents with `invalid_audio` without mutating
state. Hosts without media tools reject uploads with `media_tools_unavailable`. Cuts hitting
a saved late-start MPEG stay unapplied with `cut_scope_changed`
([`edits/source_removals.py`](../src/podcast_mcp/edits/source_removals.py)).

## Not yet implemented

- Silero VAD signal inside [`edits/tighten/`](../src/podcast_mcp/edits/tighten/) pause/filler
  logic (breath detection has it).
- Recording MOS / non-intrusive quality scoring in `engines/audio_audit.py`.

## Retained bleed during overlapping speech

### Decision: Pre-compression hybrid de-bleed replaces transcript-coupled acoustic bleed gates

<!-- decision
id: D-precompression-hybrid-debleed
status: accepted
date: 2026-12-07
decided-by: calebn
evidence:
- #5631 owner Round 3 blind listening bake-off: r3_hybrid_deep won 4/6 clips outright with 2 virtual ties and 0 Raw wins across same-room, remote high-lag, and overlap passages
- #5631 AMI + lab bleed fixtures: >25 dB peer-only reduction on room/Zoom bleed, <0.15 post-debleed NCC, zero digital-silence dropouts, and >=0.92 own-speech preservation under simultaneous overlap
- #5631 J1 gain invariance: <=-90 dB relative error under -12 dB and -24 dB single-mic gain shifts
- #5695 owner blind listening evaluation across 6 real human-speech recordings (4 studio/aligned multitrack fixtures and 2 real remote/combined call recordings): promoted V2 (refined V1 DSP defaults + post-ASR off-speaker room-tone replacement) won 4/6 outright, V1 won 1/6, prior V0 baseline won 1/6, and Raw won 0/6
enforced-by:
- tests/test_debleed_candidates.py::test_lag_expander_reduces_remote_high_lag_bleed_without_transcripts
- tests/test_debleed_candidates.py::test_spectral_debleed_cancels_simultaneous_crosstalk_and_protects_two_way_own_speech
- tests/test_debleed_candidates.py::test_hybrid_debleed_combines_overlap_cancellation_with_residual_cleanup
- tests/test_debleed_candidates.py::test_all_debleed_candidates_are_j1_gain_invariant
- tests/test_debleed_candidates.py::test_committed_ami_bleed_60s_and_lab_bleed_fixtures_improve_cleanly
- tests/test_debleed_pipeline.py::test_debleed_tracks_step_runs_pre_compression_after_align
- tests/test_debleed_pipeline.py::test_debleed_pipeline_runs_v2_post_reconcile_room_tone_replacement
- tests/test_debleed_pipeline.py::test_debleed_pipeline_caches_and_supports_undo_redo_and_track_bypass
- tests/test_debleed_pipeline.py::test_clip_bleed_restore_blends_raw_back_over_debleed_span
- tests/test_debleed_refinements.py::test_post_asr_room_tone_replacement_safety_fills_and_j1_invariance
- docs-sync: decision-bleed
supersedes: D-bleed-own-speaker-only
-->

`debleed_tracks` runs in two passes: **Pass 1** after `require_align_accept` and strictly
before `extract_room_tone_beds`, `fill_gate_holes`, `render_dialogue_stems`, and
`reconcile_transcript` (#5631) on aligned waveforms alone; **Pass 2** after transcript
reconciliation/refinement and before `clean_audio`, `compress_tracks`, and `balance_tracks`
for post-ASR off-speaker room-tone replacement (#5695):

1. **Stage 1 (coherent spectral cancellation)**: multi-tap STFT Wiener/NLMS subtraction
   (`±500 ms` lag) + 2D-smoothed Ephraim-Malah postfilter (`postfilter_beta=0.85`, capped at
   `16.0` dB) + power-domain diffuse cancellation (`power_max_attenuation_db=32.0`) with
   asymmetric AGC (`alpha_sq` up to `[0.12, 8.0]`).
2. **Stage 2 (RAW-sidechain lag-compensated expander)**: `LevelProfile`-normalized
   sidechains (`±500 ms` lag, two-timescale 60/200 ms similarity, `max_attenuation_db=42.0`,
   `attack_ms=8.0`, `release_ms=200.0`, `open_lookahead_ms=15.0`, `peer_hold_ms=150.0` /
   `160.0`, `own_protect_margin_db=6.5`, `soft_knee_db=4.5`).
   - **Run-level double-talk protection** (`engines/debleed_doubletalk.py`): combines
     similarity `own_speech_prob` with Stage 1 retention (activated on pairs Stage 1 cut by
     `>= 3.0` dB when 20th-percentile retention `<= -4.5` dB; `retention_mid_gain_db=-3.5`,
     `retention_span_db=1.5`). Runs require `>= 120 ms`, open `100 ms` early, hold `400 ms`,
     and cap Stage 2 attenuation at `1.5` dB post-smoothing (`floor_attack_ms=10.0`,
     `floor_release_ms=120.0`).
   - **Pair coupling** (`engines/debleed_similarity.py`): shared block raw analysis
     (`resolve_block_evidence`); signed envelope coupling measured over peer-only frames,
     preferring nearer-zero lag within `30 ms` when adjacent lags score within `1%`.
3. **Stage 3 (post-ASR off-speaker room-tone replacement, `engines/debleed_roomtone.py`)**:
   replaces confirmed `>= 2.0 s` spans where a peer speaks uninterruptedly, victim has zero
   non-suppressed words (padded), and uncorrelated acoustic energy is low, crossfading
   (`40 ms` raised cosine) into the verified `room_tone` bed (or clean stretch; silence for
   digitally gated tracks) under J1 gain invariance.

**Prepare and apply.** Stages cache under `artifacts/debleed/` without the project lock;
apply sets `Track.debleed` and fails with `debleed_stale` if inputs drifted. Matching
unreconciled runs store Stage 1+2 output (`hybrid_stage.f32`, `engines/debleed_stage.py`)
when disk permits. Overrides: `Track.debleed_disabled` (`set_track_debleed_tool`,
`podcast edit set-debleed`) and `Clip.bleed_restore` (`inspect_clip_bleed_tool`,
`restore_clip_bleed_tool`).

### Superseded decision: Each track keeps only its own speaker

<!-- decision
id: D-bleed-own-speaker-only
status: superseded
date: 2026-10-06
decided-by: calebn
evidence:
- #945 owner: "Each track keeps only its own speaker." and "Bleed is never the source for another speaker's audio."
- #1053–#2110: legacy transcript-coupled acoustic gate iterations prior to #5631
supersedes: D-bleed-keep-onset-copies
superseded-by: D-precompression-hybrid-debleed
-->

Superseded by `D-precompression-hybrid-debleed` (#5631). The legacy transcript-coupled
acoustic bleed gate (`bleed_gate`, `off_speaker_mute`, `transcript_bleed_mute`,
`retained_bleed_alignment`) was removed; `apply_bleed_suppression_tool` /
`podcast edit suppress-bleed` handle transcript suppression only.

### Superseded decision: Keep bleed that carries a late-gated onset

<!-- decision
id: D-bleed-keep-onset-copies
status: superseded
date: 2026-10-06
decided-by: calebn
evidence:
- #945: the first default kept bleed carrying a speaker's onset where their direct track was still gated
superseded-by: D-bleed-own-speaker-only
-->

Superseded the same day by `D-bleed-own-speaker-only` (and later
`D-precompression-hybrid-debleed`): late-gated onsets are not preserved via peer bleed.

### Decision: Single pre-compression de-bleed engine with no legacy runtime fallback

<!-- decision
id: D-precompression-debleed-no-fallback
status: accepted
date: 2026-12-07
decided-by: calebn
evidence:
- #5631 owner Round 3 blind listening sign-off: cut over cleanly to the winning hybrid pre-compression engine and delete legacy transcript-coupled acoustic bleed gates without keeping runtime fallback modes
enforced-by:
- tests/test_debleed_pipeline.py::test_debleed_pipeline_caches_and_supports_undo_redo_and_track_bypass
- tests/test_debleed_pipeline.py::test_v2_12_to_v2_13_migration_strips_legacy_bleed_fields_on_load
- docs-sync: decision-bleed
supersedes: D-bleed-auto-mode
-->

`debleed_tracks` (configured under `debleed:` in `pipeline.yaml`) replaces
`analysis.heuristics.bleed_handling` and `bleed_attenuation_db` with no runtime fallback.
Projects `<= 2.12` upgrade in memory on load (`2.12 -> 2.13`) by stripping retired bleed
fields.

**Memory and disk.** Audio stays in unnamed scratch files under `artifacts/debleed/`
(`engines/debleed_samples.py`, guarded by `tests/test_debleed_memory_flat.py`); disk check
requires ~`1.5` GB scratch + `0.35` GB output WAV per 48 kHz track-hour (`+0.7` GB if saving
stored stage) before decoding, refusing with needed vs. free space rather than spilling to
RAM (`ENOSPC` if duration unknown).

#### Decision: Bleed is detected on raw levels

<!-- decision
id: D-bleed-detect-raw-levels
status: accepted
date: 2026-10-14
decided-by: calebn
evidence:
- #1495 owner, asked whether to compare levels as heard or raw: "Definitely RAW"
enforced-by:
- tests/test_debleed_pipeline.py::test_run_project_debleed_v2_is_j1_gain_invariant
-->

Bleed detection compares raw recordings, never levels after balance gain, compression, or
normalization.

### De-bleed child processes

Stages 1 and 2 process `block_sec` (default `24.0` s) blocks across up to `MAX_WORKERS = 4`
child processes (`engines/debleed_workers.py`), scaled down by CPU budget, free RAM, or hosts
without process spawn (`performance.max_workers` does not control this pool). Cancels kill
children; a crashed child falls back to the parent process. Full-track pair analysis, echo
scans, and room-tone planning use up to 4 RAM-bounded threads.

### Superseded decision: Bleed handling defaults to auto

<!-- decision
id: D-bleed-auto-mode
status: superseded
date: 2026-10-06
decided-by: calebn
evidence:
- #1053 owner listening: legacy transcript-gate auto/mute/attenuate mode replaced by pre-compression hybrid de-bleed (#5631)
supersedes: D-bleed-attenuate-everywhere
superseded-by: D-precompression-debleed-no-fallback
-->

Superseded by `D-precompression-debleed-no-fallback` (`debleed_tracks` replaces the
`auto` / `mute` / `attenuate` transcript-gate modes).

### Superseded decision: Turn bleed down 20 dB on every lane

<!-- decision
id: D-bleed-attenuate-everywhere
status: superseded
date: 2026-10-06
decided-by: calebn
evidence:
- #945: "Attenuate, don't gate" by about 20 dB, because full removal risks gating artifacts
superseded-by: D-bleed-auto-mode
-->

Superseded by `D-bleed-auto-mode` (and later `D-precompression-debleed-no-fallback`).

### Decision: Restore original audio only in the selected clip

<!-- decision
id: D-bleed-restore-selected-occurrence
status: accepted
date: 2026-10-18
decided-by: calebn
evidence:
- #1737 owner decision: https://github.com/calebn/sharecut-studio/issues/1737#issuecomment-6253281842
enforced-by:
- tests/test_bleed_restore_core.py::test_restore_roundtrip_canonical_intervals_and_independent_lifecycle
- tests/test_bleed_restore_core.py::test_history_snapshot_roundtrip_restores_clip_choice
- tests/test_bleed_restore_inspection.py::test_artifact_freshness_is_independent_from_plan_and_saved_choice
-->

In the clip Inspector (**Show regions** → **Keep**), restoring original audio modifies only
that region in that clip, survives re-running de-bleed on the same recording, and reverses
with one **Undo Restore**.

### Occurrence Restore rendering

`Clip.bleed_restore` blends raw source back over de-bled audio with cosine ramps into a
cached WAV under `artifacts/debleed/restored/` (primary tracks only; secondary recordings
are not de-bled; changed source media deactivates saved choices). Mutes, ignored words, room
tone, gate fill, and FX apply downstream. Guarded inspection and save live in
[`services/document/bleed_inspection.py`](../src/podcast_mcp/services/document/bleed_inspection.py)
(`inspect_clip_bleed_tool`, `restore_clip_bleed_tool`).

#### Source proxy PCM

Guest source proxies render each legacy track, restored occurrence, and secondary recording
from one sealed project snapshot through the same effective source and FX chain as render
([`engines/source_proxy_audio.py`](../src/podcast_mcp/engines/source_proxy_audio.py)).

### Known limitations of acoustic de-bleed

Owner-accepted limitations (2026-10-12): audition shared-music or unison passages with
`play --compare` or `diagnose_bleed_tool`, and use `restore_clip_bleed_tool` or
`set_track_debleed_tool` (`enabled=False`) if own voice is attenuated.

#### Decision: Accept that a music bed shared by two mics can turn down own voice

<!-- decision
id: D-bleed-shared-program-limit
status: accepted
date: 2026-10-12
decided-by: calebn
evidence:
- #1187: the same music, stinger or soundboard audio on two lanes reads as a copy path at a consistent lag, so the lane's own speech under it can count as the peer's copy
- #1187 after #1166's co-timed own-sound fix: the check's pass rate on this case fell from about 45 to 10 per 100 trials at 25 s and from 40 to 9 at 60 s, but several seconds of own voice per few excerpts still end up turned down
- #1187 blocked-owner experiments on main 6033d77a: eight of eight synthetic voiced-sound trials with a shared random-note program falsely confirm a copy at lag zero; both gated lanes render zero RMS in the 10 to 11 s cue while the ungated inputs are nonzero
- #1187 rejected: fixed or global transfer fits, scalar subtraction or projection, and broad cepstral statistics either lose the shared program's source or lose true copies; shared program alone gives strong common-path evidence, and some residual statistics rank quiet independent speech below genuine noisy copies
- #1187 untested: richer adaptive or time-varying transfer, independent source-support combinations, harmonic or speech extractors, separators, speaker-conditioned models, and held-out evaluation on intelligible recorded speech
manual-review: owner, on a user report: no test pins this limitation because no fix is known. The owner reopens #1187 on a user report of own voice turned down under shared music, or when a candidate such as source separation exists and can show, on a lab episode, that it keeps quiet and later own sound after a genuine copy while keeping colored, lagged, noisy, dense, sparse and mixed-program copies
-->

Shared program audio (music bed, stinger, soundboard) recorded on two mics creates
common-path coherence that can attenuate speech over it. Record shared music on its own
lane; restore affected spans (`restore_clip_bleed_tool`) or bypass track de-bleed
(`set_track_debleed_tool`). Reopen #1187 only on user report or a validated separator.

#### Decision: Accept that own sound following the peer's pitch can read as a copy

<!-- decision
id: D-bleed-pitch-following-limit
status: accepted
date: 2026-10-12
decided-by: calebn
evidence:
- #1190: the timbre check compares the lane with the peer's fine spectrum at the copy lag against the peer's speech 1 to 2 s away. Own sound at its own pitch fails that check, as intended. Own sound whose pitch follows the peer's matches at the lag and nowhere else, exactly as a copy does
- #1190 synthetic trials through the gate's real copy check, 100 per cell, untranscribed own sound co-timed with the peer: singing the peer's melody in unison passes 96 to 100 of 100 from 20 s (main: from 30 s); the same an octave up 68 to 82; own words at the peer's pitch within 0.3 semitone 96 to 100; with a sparse peer 92 to 100; own sound at its own pitch, 17 kinds, 0
- #1190 the same blind spot loses true copies of a near-monotone peer (25 to 34 of 100 pass, main passes all from 30 s), of a peer with 0.5 semitone variance, and of a sung melody; the bleed is kept, which errs toward leaving audio alone
- #1190 comment from the #1166 verification: against a sparse guest, a repeated host phrase with one syllable within about 0.6 semitone of the guest's pitch by chance passes as a copy in 1 to 3 of 100 trials
- #1190 blocked-owner experiments: loose nulls falsely confirm independent followers; strict pitch-conditioned phase keeps the lab pair and repeated-pitch controls but refuses genuine changing-pitch copies when comparable peer events are missing; magnitude transfer has false positives and misses
- PR #1166 round 2: unison singing and speech along at the peer's pitch within 0.3 semitone pass 96 to 100 of 100 from 20 s
manual-review: owner, on a user report: no test pins this limitation because no fix is known. The owner reopens #1190 on a user report of own sound turned down while following the peer's pitch, or of a copy kept at full level against a near-monotone peer, or when a source-identity cue that passes both false-copy and lost-copy trials exists, such as source separation
-->

Untranscribed unison singing, chanting, or pitch-matching speech (`>= 20 s`) can read as a
copy and be attenuated; conversely, bleed from a near-monotone peer can pass unchecked. Use
`restore_clip_bleed_tool` / `set_track_debleed_tool` for false attenuation or
`propose_range_mute_tool` for residual bleed. Reopen #1190 on user report or validated
separator.

## Acoustic bleed diagnostic

`diagnose_bleed_tool` (host-only; `podcast bleed diagnose <project> [--start] [--end] [--victim] [--peer] [--json]`)
scores before/after bleed without full-episode stems over `±500 ms` lag
([`engines/bleed_diagnose.py`](../src/podcast_mcp/engines/bleed_diagnose.py)): classifies
pairs as `comb_filter_risk` (`<= 30 ms`), `echo_risk` (`> 30 ms`), or `clean`, scores
room-floor continuity and own-speech preservation using `LevelProfile`-relative thresholds,
and attaches cause tokens (`ALL_BLEED_CAUSES`) per residual window. `include_audio=true`
returns a raw/processed A/B pair.

## Occurrence proxy publication

[`services/media/proxy_variants.py`](../src/podcast_mcp/services/media/proxy_variants.py)
publishes complete source-proxy manifests under the render lock, retaining current + one
prior generation. Generation acceptance re-checks inputs (audible edits reject; comments do
not), never overwrites accepted URLs, and denies read access to unaccepted directories.

Host playback pauses until a matching snapshot arrives. Live guests reschedule layout-only
edits in place and cross-swap audio at the playhead once the new manifest lands (stopping
only on fetch failure or `> 10 s` mismatch). If an Editor or live Viewer/Commenter manifest
reports `proxy_artifact_damaged` without a fresh cached manifest, the guest UI prompts a
retry / host link check. Newly pinned Viewer/Commenter links play the published MP3; **Refresh
mix** leaves accepted proxy artifacts untouched.
