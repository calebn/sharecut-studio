# Audio engineering diagnostics

Objective, evidence-based tools for judging recording and mix quality. An agent uses them
before it recommends cleanup or mastering. All of this runs on FFmpeg filters
and `numpy`; only RNNoise needs a one-time model fetch. This page covers what the readings
mean, why the thresholds are what they are and what was measured; the code is in
[`engines/`](../src/podcast_mcp/engines/) and [`edits/`](../src/podcast_mcp/edits/).

## Tools

| Tool | What it shows |
|------|----------------|
| `audio_diagnostics_tool` / `podcast edit audio-diagnostics --project <path> --track <id> [--start --end]` | Spectrogram PNG, waveform PNG, `astats` health and a hum flag for one track or window (with only one end given, up to that end of the track). For a whole track, `measured` says what the numbers are of: `track` (as it plays), `old_render` (edited since) or `recording` (nothing rendered yet, so it still holds what was cut) |
| `analyze_cleanup_tool` / `podcast edit analyze-cleanup --project <path>` | Per-track `health` block (astats and hum, on a track with a processed stem) beside the gate, bleed and fade findings |

When `--start` / `--end` (MCP `start_sec` / `end_sec`) are set, `astats` and `hum` are
measured on **that extracted window**, not the whole stem. Do not treat full-file
diagnostics as evidence about a line in the middle of the episode.

## Reading a spectrogram

The plot shows log-scaled frequency (vertical) against time (horizontal), with color
intensity showing energy. Full-file plots keep the Hz legend; windowed plots from
`audition_context` `detail=visual` use the full image width for timeline seconds.
[NL editing](nl-editing.md#reading-audition-evidence) describes the plot axis, the
combined waveform and fresh renders. What to look for:

- **Thin horizontal bands at 50Hz/60Hz (and evenly spaced multiples above them)** — mains
  hum from ungrounded interfaces, laptop chargers, dimmer switches. Cross-check with the
  `hum` field from `detect_mains_hum` before trusting your eyes on a low-res image.
- **Dense energy concentrated around 4-9kHz** — sibilance/harshness; a candidate for the
  `deess` preset (native ffmpeg `deesser` filter, not the old bandreject notch).
- **A raised, broadband haze near the noise floor across the whole clip** — room tone,
  HVAC rumble, hiss; consider `noise_reduction`/`noise_reduction_heavy` (`afftdn`) or,
  for tougher room noise/HVAC hiss, `noise_reduction_rnnoise` (FFmpeg's `arnndn`, a small
  recurrent-network denoiser) — run `podcast bootstrap --component rnnoise` once to fetch
  its model file.
- **A hard flat ceiling at the very top of the plot for long stretches** — clipping;
  cross-check with `astats.peak_count`/`flat_factor` from the same window.

## Objective health stats (`FFmpegEngine.astats`)

FFmpeg's `astats` filter on the file's first audio stream, the one the render plays.

- `dc_offset`: should be near 0. A persistent nonzero offset points at interface or driver
  issues and eats into available headroom.
- `peak_level_db` / `rms_level_db`: absolute levels. Compare them across tracks for gain
  staging problems the ear might not catch at once.
- `crest_factor`: peak-to-RMS ratio. A very low value on a dialogue track usually means
  over-compression or over-limiting is already baked into the source.
- `flat_factor`: consecutive samples at the crest. Quantized quiet tones can look "flat"
  without hitting digital max, so `clipping_indicated` ignores it when the peak is under
  `CLIPPING_MIN_PEAK_DB` (-20 dBFS): a gated Zoom track peaking at -68.7 dBFS reported
  `flat_factor` 6.0 and is not clipped. A peak at or above `CLIPPING_PEAK_LEVEL_DB`
  (-0.3 dBFS) counts on its own.
- `peak_count`: how many times the file hit *its own* peak, not 0 dBFS.
- `noise_floor_db` / `dynamic_range_db`: how much room is between noise and peaks. Analyze
  compares `noise_floor_db` with the processed stem's voice level and warns when it sits
  within `NOISE_FLOOR_UNDER_VOICE_DB` (35 dB) of it, so a quieter recording of the same room
  gets the same warning.

A file with no audio stream, or a run FFmpeg fails, gives every field `null`.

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

A recording's gain moves every dBFS level in it, so no detector compares a level with a
fixed dBFS value. Each track has one `LevelProfile`
([`engines/level_profile.py`](../src/podcast_mcp/engines/level_profile.py)): its room, speech
and loud levels and, when measured, the speaker's dynamic range. Every detection threshold
is an offset from it (the voice floor, the voice level and the voice reach are properties
there). Digital silence reads the same at any gain.

The bleed path reads every track against its own voice level. Its offsets were set as dBFS
levels on the lab tape, whose median voice level is -15.3 dBFS; each is now that level's
distance under the voice, so the lab tape reads as before. Comparisons between two tracks
(which side of a pair is louder, a copy's level against its source, reported `level_db`) add
the two references back, so they compare the tracks as recorded: a track that holds only
bleed reads its bleed as its own voice. Pair discovery does not add them back.

`scripts/check_level_literals.py` (run by `make lint-py` and `tests/test_level_literals.py`)
keeps absolute levels out of `edits/` and `engines/`. It reads names, so a relative name over
an absolute number is a review matter. Its docstring lists what it flags and `ALLOWED` lists
the exceptions with their reasons, among them the two ingest gates that stay fixed because no
level-relative gate could tell a quiet mic's own voice from another speaker's leakage.
`tests/test_tighten_gain_invariance.py` is the one gain contract: the detectors decide the
same when the recording is made quieter.

Known limits:

- A 16-bit recording made quieter loses the frames under one quantization step to digital
  silence, so its room reads differently and pause trims that cut only air can move. The same
  audio scaled in floating point decides the same.
- Voice edges are read on grids counted from the recording itself, not from file time 0; see
  [filler-cut-quality.md](filler-cut-quality.md) § Voice edges do not move with the file start.

## High-bleed warning

`analyze_cleanup` computes `bleed_ratio` (bleed word count / total words) per track. When it
meets or exceeds `analysis.heuristics.bleed_ratio_warn_threshold` (default `0.2`), the track
gets a `high_bleed_warning` message and the summary line reads `HIGH BLEED (N% of words)`.
That is strong evidence of real multi-mic bleed rather than isolated crosstalk. Transcript
suppression (`reconcile`) only fixes text attribution; the wrong-mic audio is still audible
in the mix. See [podcast-mute-bleed](../.agents/skills/podcast-mute-bleed/SKILL.md) to reduce
it acoustically. If flagged bleed words are *louder* on the off-mic track than on the
direct mic as recorded, that points at a mic gain-staging or placement problem worth
flagging for future recordings; no amount of post-processing removes it at the source.
(`audibility_map_tool` rows are on the voice scale, so `own_rms_db` and `track_rms_db` read
dB over each track's own voice level, not dBFS.) The audibility scans judge each word
against its own track's floor ([transcript-reconcile.md](transcript-reconcile.md)).

## Mains hum detector (`detect_mains_hum`)

Looks for narrow 50 Hz or 60 Hz tones and their harmonics in the quiet pauses, so dialogue
energy does not drown out room hum (short or continuous speech falls back to all live
audio). The fundamental must be prominent, which keeps a baritone voice's 100 or 120 Hz
harmonics from reading as hum, and the hum must be audible against the speaker's voice
level. It reports `hum_detected`, `dominant_frequency`, `hum_db` and a plain-language
`recommendation`. Thresholds are in
[`engines/health_diagnostics.py`](../src/podcast_mcp/engines/health_diagnostics.py).

## Premix gain staging and headroom

Before summing tracks into the premix, `mix_with_music` (`engines/music_mix.py`) stages each
music, intro, and outro track's `gain_db` from its un-enveloped source loudness (`ebur128`)
relative to the combined effective loudness of audible dialogue stems. Lanes of saved
segments don't count, since one can hold the music under a voice. It leaves `fader_db`
untouched for user trim, and skips staging when no dialogue track is present or when source
loudness is unmeasurable such as silence or `< 400 ms` clips. With `mix.music_under_vo_db`
(default `-18.0` dB) and `mix.duck_db` (default `-10.0` dB), speech-overlapped music lands at
`dialogue_lufs + music_under_vo_db` during dialogue and rises by `|duck_db|` in music-only
intro/outro sections; setting `mix.duck_db: 0.0` disables automatic ducking and holds music
steadily at `dialogue_lufs + music_under_vo_db`. Unducked `-duck_db` headroom is applied only
when automatic ducking wrote dips or when no speech overlaps the track (and dialogue is not
continuous uncontrasted speech); if automatic ducking is skipped over active speech (for
example `ducking_too_many_points` envelope point-cap overflow), the track stages flat at
`dialogue_lufs + music_under_vo_db`. When a track carries explicit `ApplyDucking` dips
(`duck:g:` or `duck:b:`), `mix_with_music` stages unducked unity to `dialogue_lufs` regardless
of `mix.duck_db` or run order so default `-18.0` dB explicit dips land at
`dialogue_lufs + music_under_vo_db` and custom `depth_db` dips land at
`dialogue_lufs + depth_db` without double-attenuating. Those dips are laid again when the speech
moved ([envelopes.md § Ducking](envelopes.md#ducking)). Active speech spans come from transcript
words first and fall back to track-relative `LevelProfile` acoustic detection on dialogue stems
where a recording has no transcript, such as a saved sponsor read or a guest who is not
transcribed yet, and everywhere when no transcript has words.

The premix sums tracks at **unity** (`amix normalize=0`, the same as `timeline_render`'s
overlaps), not the 1/N of amix's default. With two dialogue tracks staged to -20 LUFS the sum
lands near -17 LUFS, where the old 1/N mix sat near -23. That 1/N sum put the lab premix at
about -31 LUFS and made the master add about 16 dB into the limiter.

The whole mix is then trimmed down (never up) so its true peak sits at or below
`mix.premix_peak_ceiling_db` (default -1.0 dBTP); `bounce` and composed playback use the same
ceiling, and a bounce of some tracks uses the episode mix's trim, so tracks bounced one at a
time add up to the mix (lower only where it would clip). If the true peak cannot be measured,
a safety limiter at the ceiling guards the sum and the premix is not reused. Changing the
ceiling, a volume, a mute or a mix rule, or a changed stem of any included track (music,
intro, outro and sound effects too), makes the premix stale.

The premix is made at the highest sample rate among its tracks, 48 kHz at most; only tracks
that all share one rate of 96 kHz or less keep that rate.

A track with a `loudnorm` in its chain is rendered at its recording's rate: the filter puts out
192 kHz, and the render brings it back right after the filter. A track, proxy, premix or master WAV of
over 4 GB (3.1 hours of 96 kHz stereo) is written as RF64, which `open_wav` reads.

`check_loudness_tool` measures the existing exported WAV, or `premix.wav` when there is none,
without rendering. `pass` judges the measured loudness (within 1.5 LU of the master target);
`stale` and `stale_reason` report known render age separately. An unrelated audio path has
`stale: null` and `stale_reason: "untracked_audio"`, and audio with nothing to measure fails
`pass`. `stale: false` means no known mismatch; timestamps cannot prove the export came from
the current master.

## Clip fade curves

`Clip.fade_in_curve` and `Clip.fade_out_curve` (`linear` default, `equal_power`, `s`) shape a
clip's own start and end fades. A fade-in follows `x`, `sin(pi x / 2)` or
`(1 - cos(pi x)) / 2`, and a fade-out is its mirror
(`tests/fixtures/gain_curve/fade_curve_cases.json` pins the values for render and browser).
Equal power is a property of a pair, so a single `equal_power` edge only fades from or to
silence along a quarter sine. A fade at a cut join, the micro-fades a timing map puts on its
inner pieces and room-tone tiles stay linear; a blended join uses `render.crossfade_curve`
(default `tri`, linear). Live share links play the curve in the browser; pinned Viewer and
Commenter links play the published review mix, and host playback follows the rebuilt stems
and premix.

## Per-clip gain

`Clip.gain_db` (`-60..+12` dB, default `0`) is the first level in the signal order: clip gain,
track chain and FX, staging `gain_db`, fader. It applies after the edge fades and mute
regions, and to room tone tiled under that clip's mutes so a filled mute stays level-matched.
Timing holes inside a clip take its gain; gaps between clips take none. `strip_silence` keeps
each clip's gain, and a saved segment bakes it into its audio (inserting one creates clips at
unity). `balance_tracks` measures the track media, not the stems, so it ignores clip gain and
does not compensate for it. Live share links apply clip gain in the browser; pinned links and
host playback hear it from the rebuilt mix.

## Channels of a recording

How the channels of a recording come together (`engines/mono_downmix.py`, `track_channels`):

| Recording | On the track | Mono reads (transcript, levels, pauses) |
|---|---|---|
| Mono or stereo | As it is | Channel mean |
| 3 or more channels that name no speakers (a field recorder's microphones) | Mono, the mean of every channel | The same mean |
| Surround sound that names its speakers | As it is, and FFmpeg's own downmix to stereo in the mix (no subwoofer) | FFmpeg's `-ac 1` |

FFmpeg takes any 6 channels for 5.1 sound and leaves the fourth out as the subwoofer, so a recorder's fourth microphone would be silent. A plain WAV never names speakers; a `WAVE_FORMAT_EXTENSIBLE` one does with its channel mask, and other files with `channel_layout`. A FLAC, MOV or AIFF made from a recorder's WAV often names speakers its microphones never had; import the WAV instead.

When recordings of one track differ, mono ones play on both sides at full level (`lane_channels`). FFmpeg on its own would give every recording the first one's channels, 3 dB off or with a side lost.

## Dialogue gain staging (`balance_tracks`)

`balance_tracks` runs after `compress_tracks`. It measures each dialogue track through its
own processing chain and gates the 400 ms blocks on the speaker's own non-suppressed words
that its clips keep, so bleed, silence and cut material don't count
([`util/loudness.py`](../src/podcast_mcp/util/loudness.py)). A speaker's takes and pickups are
measured one by one and gated together, because one gain plays them all: a quiet first take
doesn't raise the ones after it. Room tone, a saved segment and a clip dragged from another
speaker's lane don't count. With no transcript it falls back to ungated BS.1770 and reports
`ungated`. Under 3 s of speech it takes the louder of that and the speech itself, so the bleed
in a long recording isn't raised to the level of a voice.

`gain_db = target - measured`, applied only in the mix, never baked into stems. A track whose
loudness can't be measured, whose transcript has none of its speaker's words, or whose clips
keep none of them, keeps its `gain_db` and is listed as `not measured, gain kept`. A track
that Balance had raised while nobody speaks on it goes back to 0 dB. Gains are applied only
after every track is measured, so a cancel changes nothing.

The track stores a `balance_basis` of what the measurement read
([episode format](episode-format-v2.md)). Render status reports the balance as unknown before
the first successful measurement, current while the basis matches and stale when it differs;
a run re-measures only the tracks whose basis moved. The flag does not compare the requested
LUFS target, because a target supplied for one run is not saved. `check_loudness_tool` reports
the same per-track state in its `balance` map, so an agent can spot a stale balance while
checking a premix or export.

## Mastering plan + mastering QC

`FFmpegEngine.master_loudness` measures the premix once (one `ebur128` pass, which replaced a
loudnorm measure pass that resampled to 192 kHz and dominated the step's wall time), picks a
plan from that measurement and renders it
([`engines/mastering.py`](../src/podcast_mcp/engines/mastering.py)):

- **loudnorm**, when a static gain onto `master.integrated_lufs` keeps the true peak at or
  under `master.true_peak_db`. It is two-pass linear `loudnorm`, a static, non-pumping gain
  instead of single-pass frame-by-frame correction, and lands within a few tenths of a LU.
  Natural multi-guest conversations have a loudness range between 11 and 20 LU, so the LRA
  target rises to cover it (up to 20 LU). Above that, loudnorm falls back to dynamic mode and
  QC flags it; compress or level-stage the tracks and master again.
- **limit**, otherwise: the gain, a true-peak-safe limiter 0.5 dB under the ceiling, then a
  trim onto the target. Linear loudnorm cannot reach the target under the ceiling there, and
  its dynamic fallback under-shoots on peaky premixes (the demo premix, −21.1 LUFS /
  −1.0 dBTP, mastered to −17.2 LUFS that way). If limiting takes more loudness than the trim
  can give back under the ceiling, the limiter runs again, at most three renders; if that
  still falls short, `converged` is `false` (dense clicks every ~10 ms are the pathological
  case).
- The demo premix took two renders: +5.9 dB into the limiter, 6.9 dB of peak gain reduction,
  1.1 LU of loudness reduction, +0.3 dB trim, and mastered to −16.0 LUFS / −1.7 dBTP. The lab
  recording (−20.0 LUFS / −1.0 dBTP) took one render: +4.0 dB, 5.0 dB of peak reduction, no
  loudness reduction, −16.0 LUFS / −2.0 dBTP.

A premix with no usable measurement (at the −70 LUFS gating floor, or shorter than 400 ms)
gets single-pass loudnorm. Both plans write the premix's sample rate and channels, so
mastered and export WAVs stay at podcast rates.

Loosen `master.true_peak_db` (e.g. `-1.0`) only when you accept hotter peaks on purpose.

After mastering, the `master_loudness` pipeline step re-measures the output
(`measure_loudness_full`, via `ebur128`+`astats`) and writes `artifacts/master_qc.json`:

```json
{
  "target_integrated_lufs": -16.0,
  "target_true_peak_db": -1.5,
  "measured": {"integrated_lufs": -16.0, "true_peak_db": -1.7, "lra": 7.9, "integrated_threshold_lufs": -26.9},
  "within_tolerance": true,
  "issues": [],
  "premix_input": {"input_i": -21.1, "input_tp": -1.0, "input_lra": 7.0, "input_thresh": -32.0, "target_offset": 0.0},
  "plan": "limit",
  "normalization_type": null,
  "limiter": {
    "gain_db": 5.1,
    "drive_db": 5.9,
    "limit_db": -2.0,
    "renders": 2,
    "converged": true,
    "trim_db": 0.3,
    "peak_reduction_db": 6.9,
    "loudness_reduction_lu": 1.1
  }
}
```

- `premix_input` is the premix's own pass-1 stats (`null` when ebur128 could not measure
  them and loudnorm ran single-pass).
- `plan` is `loudnorm` or `limit`.
- `normalization_type` is loudnorm's own report for the loudnorm plan: `"dynamic"` means
  loudnorm could not apply one static gain within the effective LRA ceiling (up to 20 LU),
  so it compressed dynamically; `master_qc_issues` surfaces this explicitly as a QC issue
  (`within_tolerance: false`). It is `null` for the limit plan.
- `limiter` is `null` for the loudnorm plan. For the limit plan: `gain_db` is the planned
  gain, `drive_db` the gain into the limiter after re-drives, `limit_db` the limiter
  ceiling, `renders` the limiter renders run, `converged` whether the trim reached the
  target under the ceiling (`false` adds the issue "Limiter did not converge after 3
  renders (-17.7 LUFS, target -16.0)" in place of the generic loudness miss), `trim_db`
  the gain after it. `peak_reduction_db` is the limiter's gain
  reduction on the loudest true peak (`input_tp + drive_db` minus the limited true peak).
  `loudness_reduction_lu` is its average reduction, as the integrated loudness it took
  (`input_i + drive_db` minus the limited loudness).

Tolerances are configurable (`master.qc_lufs_tolerance_lu`, default `0.5` LU;
`master.qc_true_peak_tolerance_db`, default `0.3` dB) in
[`.agents/defaults/pipeline.yaml`](../.agents/defaults/pipeline.yaml). **Always read this
file after mastering** and surface `within_tolerance: false` to the user before export —
don't just trust that mastering ran without checking what it actually achieved.

`target_integrated_lufs` and `target_true_peak_db` are the levels that were configured
(default −16 LUFS, −1.5 dBTP; the Pipeline tab's *Master LUFS* and *True peak*), so a
reader can tell which level a master was made for. `PipelineService.export_audio` returns
them with the written files (`AudioExportResult.master`, the `master` key of the MCP
`export_audio_tool` JSON, the CLI `export-audio` JSON and the Studio export job's
`result`).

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

The host sets the master's integrated loudness and true-peak ceiling on the
Pipeline tab (`master.integrated_lufs`, `master.true_peak_db`). The defaults
are −16 LUFS and −1.5 dBTP. A changed level re-masters on the next export.
A level loudness normalizing cannot reach at all (above −5 LUFS, such as 16 for a
forgotten minus sign, or a true peak above 0 dBTP) is refused before a run starts.

### Mastering cache

`mastered.wav` is reused on export while it is complete and `mastered.hash` matches the premix
plus the settings that change the audio (`master.integrated_lufs`, `master.true_peak_db`,
`master.lra`) and the mastering rules. Changing one re-masters on the next export. The QC
tolerances only judge the result: changing them re-derives `issues` and `within_tolerance` in
`master_qc.json` without mastering again. An export reads `master.*` from the same config a
pipeline run would: the Pipeline tab's staged working set when one was staged (see
[pipeline.md § Configurable run](pipeline.md#configurable-run-gui--mcp)), else the shipped
defaults. Callers with no run config (review publish) judge only the premix.

The host Studio one-off variant export uses fixed integrated targets of -23 LUFS
(`broadcast`), -16 LUFS (`podcast`) and -14 LUFS (`streaming`) with the configured true-peak
ceiling and LRA. It refuses unmeasured or out-of-tolerance output, writes a separate bundle
and leaves `mastered.wav` and `master_qc.json` untouched. These targets are backend choices;
they do not imply that every source can meet them or that the output has been auditioned.

`export_deliverables` also writes `artifacts/export_qc.json`, one `ok` / `issues` gate over
transcript reconciliation staleness, the master QC, timebase checks and alignment drift. Its
`warnings` also name a de-bleed or gate-fill file that a voice track should play but that is
gone. See
[podcast-master-export](../.agents/skills/podcast-master-export/SKILL.md#final-ship-gate-export_qcjson)
for the shape and what to do when `ok` is `false`.

### Decision: Non-final mastering rounds may estimate loudness

<!-- decision
id: D-master-estimate-rounds
status: accepted
date: 2026-10-31
decided-by: calebn
evidence:
- #2891, #2932 owner: "Yes" to the trade-off
enforced-by:
- tests/test_mastering.py::test_a_round_that_cannot_converge_skips_the_exact_true_peak_measure
-->

Mastering may use a cheaper estimate in rounds that are not final, as long as the final result is measured exactly.

## Gate fill (`fill_gate_holes`)

Zoom records each participant through a noise gate, and so do many other conferencing
recorders. Between words the gate drops the track to exact digital zero. Where every track
is gated at once the mix falls to dead air; where one gate dips mid-phrase, the voice seems to
cut in and out. Editors fill those holes with matched room tone so the noise floor stays
continuous. The `fill_gate_holes` pipeline step does that
([`engines/gate_fill.py`](../src/podcast_mcp/engines/gate_fill.py), whose docstring gives the
rules; settings and reruns in [pipeline.md § Gate fill](pipeline.md#gate-fill)).

- **Holes come from the media, not from our edits.** A hole is exact digital silence, or a
  near-floor gate plateau left by a lossy or dithered conferencing track, with live audio on
  both sides. Silence before the first sound or after the last (a late joiner, padding) is
  not filled, and our own mutes, cuts and pads are never holes.
- **Fill sources**, in order: the track's recorded room-tone bed (only when it is clean),
  else comfort noise matched to the track's own noise under its speech. Never another track:
  bleed is never the main audio.
- **A track can stay silent** when its noise is not a floor (within 15 dB of its speech,
  `MIN_BELOW_SPEECH_DB`, chosen so untreated rooms at 15 to 28 dB SNR still fill) or when
  there is nothing to measure.
- **Own audio is never touched.** The fill is a separate file, summed under the track's media
  at render time, with a 10 ms fade inside each hole (`gate_fill.fade_ms`). Our mutes silence
  it like the media. A replaced recording renders without it until the step runs again.
- **Undo** `after fill_gate_holes` restores the previous fill; `gate_fill.mode: off` clears
  every fill. The step summary reports each track's holes, seconds filled, source and level,
  or why it was left silent.

### Extracted room-tone bed

A track with no recorded bed has its fills picked from its own audio on every edit. An
extracted bed makes one such pick durable: a clean stretch of 3 to 8 s from the track's own
original media, taken near the middle of its longest quiet run where possible, written to
`raw/room-tone-extracted/`
([`engines/room_tone_extract.py`](../src/podcast_mcp/engines/room_tone_extract.py)).
Processed stems, generated padding, synthetic noise and other tracks are never a source. No
bed is cut without the voice detector, and a bed that would not render is never registered.
A recorded or assigned bed is never replaced; an extracted one is cut again only when its
source file (path, size, modification time or content) or the extractor changed, or the bed
file is gone.

Use the track inspector's **Room tone** row, `extract_room_tone_bed_tool` /
`clear_extracted_room_tone_bed_tool`, `podcast track room-tone extract|clear --project P
--track T`, or the `extract_room_tone_beds` pipeline step
([pipeline.md § Room-tone extraction](pipeline.md#room-tone-extraction)). By default an
agent's call is held for the host. Each command is one History step, and Undo restores the
earlier bed. Clear removes only an extracted bed; it keeps the track from being cut again
automatically until a successful Extract.

A bedless reply carries a reason: `has_bed`, `already_extracted`, `source_changed`,
`auto_extract_disabled`, `not_dialogue_track`, `missing_track`, `missing_media`,
`missing_file`, `candidate_limit`, `window_unreadable`, `voice_detector_missing`,
`no_quiet_run`, `too_short`, `rejected`, `gated_live`, `digital_silence`, `bed_changed`,
`unreadable_file`, `unsafe_path`, `access_denied` or `disk_full`. Clear can also answer
`recorded_bed` or `no_bed`. Publishing a bed needs filesystem hard links.

A recorded bed replaces an extracted one when it lands. A later session's bed over a recorded
or assigned one is held and the host is asked (see
[Recording session](recording-session.md#decision-a-recorded-room-tone-is-kept-a-new-session-asks-the-host-first)
and [using a session's room tone on request](recording-session.md#use-a-sessions-room-tone-on-request)).

**Not covered.** A tighten mute whose `filler_pad_mode: room_tone` finds no room tone still
renders digital silence; that is our own edit, decided by its own setting. A gate hold under
15 ms is unmeasured, as are AAC holds shorter than about one codec frame, so those holes
stay silent. A 20 ms hold sits at the profile's resolution: the steady-run rule rejects it
on some tracks (12 to 18 of 21 seeds measure it with 9 closures, 19 to 20 with 39), while a
30 ms hold is measured on every seed. A peer's bleed that fills most of every hold raises
the median the holds are judged against, so it is read as part of the room. The room-tone sampler also picks the quiet runs that the comfort-noise
fallback reads, on levels that keep the DC offset; the fill reads their spectrum with DC
removed.

### Bleed room-floor preservation

The de-bleed expander pulls a mic's peer-only audio down toward that mic's own room floor
(`preserve_room_floor`), so attenuated passages do not drop to digital silence, and it
synthesises no fill.

### Evidence: comfort-noise estimators

These are one-off measurements from the first draft, on the private lab tape (three Zoom
tracks, rev 3b414c4c) and a synthetic set, not asserted by CI. They kept the decoder's DC
offset (see § Evidence: scoring harness). Two kinds of truth were used:

- **Lab, real room.** Caleb's track has a real floor. Its quiet runs of at least 0.3 s
  are the truth. The estimators read his audio with those runs zeroed, as if gated.
- **Synthetic.** Harmonic syllables, 14 dB direct-to-reverb, pink noise plus hum, and a
  Zoom-like gate. There are six cases: noise −60 to −80 dBFS, gate 15 to 32 dB over the
  noise, hold 40 to 150 ms.

| Estimator | Lab, real room: mean band error | Synthetic: mean band error over 6 cases | Lab Audra / Lana estimate |
| --- | --- | --- | --- |
| Quietest 10% of open frames | 1.2 dB | 18.7 dB | −84.7 / −81.7 dBFS |
| Minimum statistics (Martin 2001) | 4.3 dB | 11.6 dB | −74.9 / −72.2 dBFS |
| Hangover, median ÷ ln 2 | 6.1 dB | 12.3 dB | −80.3 / −78.7 dBFS |
| Hangover, quieter half of a fixed 120 ms (first draft) | 3.0 dB | 13.8 dB | −86.3 / −86.6 dBFS |
| Per-bin minimum of minimum statistics and quieter-half hangover | 5.2 dB | 10.6 dB | ≈ hangover |

Every estimator runs high when the gate threshold sits far over the noise or the hold is
short, because reverb and word tails fill its frames. The 15 dB credibility rule is the
backstop there. Minimum statistics reads 10 to 14 dB above the hangover on the gated lab
tracks. In the product, with fixed ~0.26 s blocks, it read −56 to −62 dBFS. The per-bin
minimum then always took the hangover (equal to 0.1 dB on all three tracks), so it was
removed. The quietest-tenth estimate only works where pauses make up a tenth of the open
audio, and it reads 17 to 32 dB high when the gate holds briefly. By ear, clip 4 of the
#1111 listening set plays the first-draft fill against minimum statistics on Audra's stem.

### Evidence: scoring harness

Three drafts changed how the hold was found, but their errors came from what they
measured. The second draft read the closed gate's residue. The third counted the decoder's
DC offset as noise. A one-off harness (`scratchpad/p1111r4/harness.py` in the #1111
session, not asserted by CI) scores every estimator against each track's true floor:

- **One analyzer.** Truth and fill are read the same way: DC removed, Hann frames of about
  85 ms, per channel. Bands are 20 to 100 Hz, 100 to 250 Hz, 250 Hz to 1 kHz, 1 to 4 kHz,
  4 to 8 kHz and 8 to 16 kHz, plus everything from 20 Hz up. Each estimate is scored as the
  loop the step would write.
- **Lab truth.** The track's quiet open audio. These are 20 ms frames at least 100 ms from
  a closed gate and 0.3 s from the track's own words, within 3 dB of the quietest quarter
  of such frames, in runs of at least 100 ms. That gives 78.6 s on Caleb, 23.7 s on Audra
  and 32.5 s on Lana.
- **Synthetic truth.** A pink floor at −66 or −82 dBFS under a gated 16-bit track, at 16
  and 48 kHz, with 14 phrases. The cases cover holds of 20 to 250 ms, a −8 LSB DC offset
  (constant, or falling through the hold), 25 ms of residue, and a −60 dBFS peer's bleed
  in the holds. They also cover a ringing room, a gate that stays open through pauses, and
  gates that close on a decaying tail with no hold.
- **Pass.** Within 2 dB from 20 Hz up, and within 3 dB in every band.

Each cell gives the error from 20 Hz up, then the worst band's error, in dB:

| Estimator | Caleb | Audra | Lana | Synthetic fills in tolerance |
| --- | --- | --- | --- | --- |
| First draft: fixed 120 ms, quieter half, mono downmix, DC kept | +1.6 / +3.6 | −1.7 / −3.7 | −2.8 / −4.6 | 11 of 44 |
| First draft over the measured hold, DC removed | −1.9 / −2.9 | −0.8 / +1.9 | −1.9 / −2.8 | 32 of 42 |
| Third draft: own room, else hold; within 10 dB of the median; DC kept | +7.9 / +8.7 | +9.4 / +12.4 | +6.1 / +9.5 | 34 of 46 |
| Third draft, DC removed | +1.5 / +4.9 | +1.9 / +5.3 | +0.5 / +3.5 | 44 of 46 |
| Own room, else hold; within 3 dB of the median; DC removed | −1.4 / −3.3 | −0.0 / +2.8 | −1.0 / −2.1 | 46 of 46 |
| **Shipped:** hold, else own room; within 3 dB of the median; DC removed | −0.9 / −2.3 | −0.1 / +2.8 | −1.1 / −2.2 | 48 of 48 |

The shipped row runs the step's own code on the files. The other rows re-implement each
estimator in memory, which leaves the 48 kHz bleed case over a −66 dBFS floor silent.

- **DC.** Removing it takes the third draft from 6 to 9 dB high to within 2 dB from 20 Hz
  up. Its bands still sit 3.5 to 5.3 dB high above 100 Hz. Keeping everything within
  10 dB of the median lets breaths, word tails and bleed into the average.
- **The quieter half reads low.** The first draft ranked frames by total power. The band
  under 100 Hz carries about 60% of these rooms' power, and a 20 ms frame resolves it in
  two bins, so the quieter half keeps frames whose low band happened to dip. On the
  synthetic set it reads up to 7.7 dB low under 100 Hz on 20 ms holds, and 3.0 to 6.4 dB
  low in one band behind bleed or a ringing room. Keeping frames within 3 dB of the median
  keeps nearly every frame of a steady floor and still drops a word, a breath or bleed.
- **Hold first.** On Caleb, his own room (the room-tone sampler's runs) reads 3.3 dB low
  under 100 Hz and his hold is within 2.3 dB. On a track with pauses but no hold the
  room is the only source, and there it lands within 1.3 dB in every band.
- **What limits it.** The shipped fill sits 1.4 to 2.3 dB low under 100 Hz on all three
  tracks. A 20 ms frame resolves nothing between DC and 47 Hz, so the fill ramps up from
  20 Hz to its first bin while the rooms keep rising toward 20 Hz. Holding the first bin's
  level down to 20 Hz closes only 0.3 to 0.4 dB of that gap. Audra's 100 to 250 Hz band
  sits 2.8 dB over her open room. Her holds probably carry word tails or bleed there (a
  guess, not measured).

On the synthetic set the shipped fill lands within −0.5 to +0.9 dB from 20 Hz up and
within 2.5 dB in every band, in all 48 cases it fills. The other 12 stay silent: 8 gates
that close on a decaying tail with no hold, as they should, and 4 holds of 20 ms with no
residue. On those 4 the room-tone sampler finds no speech level over the floor for the
credibility rule, under every estimator. The fill's loop holds nothing under 20 Hz by
construction.

`tests/test_gate_fill.py` pins the clean, residue, short-hold (30 ms), bleed (−60 dBFS over
a −82 dBFS room), ringing, 250 ms and AAC cases within 2 dB from 20 Hz up and 3 dB per band,
with no DC. It also pins a −8 LSB DC offset under a 150 ms hold, a residue tail and a short
hold, a dual-mono track and a track with pauses of its own. It pins the no-hold ringing case
as silent.

### Evidence: lab tape

The step ran on the whole lab tape in 20 s when its fills were already written, and 26 s
when it wrote them (three 28-minute tracks). The fill FLACs take 12 MB (Caleb) and 80 MB
(Audra, Lana), against 324 MB for each raw WAV.

Zoom's closures, counted on all three tracks (rev 3b414c4c, 16-bit, both channels
identical):

- Every closure leaves 20 to 37 ms (p10 to p90) of residue before its exact zero. 97% of
  those samples are −1 or 0 LSB.
- The open audio sits 8.2 (Caleb), 6.4 (Audra) and 7.3 (Lana) LSB under zero. Over the
  last 200 ms before a closure the median offset falls to about 1 to 5 LSB, and to half an LSB
  in the residue.
- With the offset removed, the median 5 ms block holds steady for 150 ms (Caleb), 215 ms
  (Audra) and 200 ms (Lana) after the residue, before the voice's tail starts.

The second draft read the residue as a 25 ms hold on every track. With the offset kept, the
third draft read holds of 140 ms and 110 ms on Audra and Lana behind 80 and 10 ms of
release.

Each track's fill against its true room, per channel, DC removed, in dBFS:

| Track | Holes (filled) | Read from | | From 20 Hz | 20–100 Hz | 100–250 Hz | 250 Hz–1 kHz | 1–4 kHz | 4–8 kHz | 8–16 kHz |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Caleb | 606 (190 s, 11.2%) | 408 holds of 150 ms | Room | −85.8 | −88.1 | −95.4 | −97.0 | −95.7 | −96.6 | −101.2 |
| | | | Fill | −86.7 | −90.4 | −94.0 | −96.6 | −95.6 | −96.7 | −101.1 |
| Audra | 1142 (1242 s, 73.5%) | 216 holds of 215 ms | Room | −87.1 | −89.1 | −96.9 | −98.7 | −97.8 | −98.3 | −103.0 |
| | | | Fill | −87.2 | −90.5 | −94.1 | −96.6 | −97.2 | −98.4 | −103.2 |
| Lana | 1024 (1238 s, 73.3%) | 234 holds of 200 ms | Room | −86.2 | −88.2 | −94.1 | −96.8 | −98.4 | −100.0 | −102.9 |
| | | | Fill | −87.2 | −90.4 | −93.4 | −96.7 | −98.6 | −100.1 | −102.9 |

Measured the same way, the first draft's fill (which the owner approved by ear) read
−84.2, −88.8 and −89.0 dBFS, and the third draft's −77.9, −77.7 and −80.1 dBFS. The
drafts reported −82.6, −87.7, −87.8 and −75.9, −76.0, −78.1 dBFS, with the DC offset
counted. The shipped fill is 2.5 dB under the first draft on Caleb and 1.6 to 1.8 dB over
it on Audra and Lana.

On the premix, the all-tracks dead air at 1660.29 to 1660.76 now sits at −85.7 dBFS
(−87.8 above 100 Hz), against −86.5 dBFS in the 150 ms before it. At 1499.65 to 1501.63 it
sits at −85.4 dBFS (−87.8 above 100 Hz), against −84.7 dBFS before it. The first draft had
those gaps at −84.1 and −83.8 dBFS. The 150 ms before each pause is mostly the gates
closing. Both A/B windows, rendered through `podcast play` with main's code and this step,
are sample-identical outside every track's holes.

## Gate overreach diagnostics

`analyze_gate_overreach` runs on a track with an unbypassed `agate` effect. For each retained
(not suppressed) transcript word of 80 ms or more, it compares the onset with the middle of the
word on the raw media and, where there is a processed stem, on the stem. It reports
`clipped_onset` (raw media) and `processed_onset_chop` (stem), with risk `none`, `moderate` or
`high`; `unknown` means the track has no transcript words. A `none` risk does not show that the
gate is safe: tails and wholly missing words are not checked, and a word whose raw audio cannot
be read is skipped without an issue. It does not prove speaker ownership.

## Effect presets (source of truth)

[`effects/presets.py`](../src/podcast_mcp/effects/presets.py) is the single source of truth for
preset definitions. The `effects:` block in a pipeline defaults YAML is a **by-name overlay**
on top of it: it can add presets, or override a builtin only in a custom
`PODCAST_MCP_PIPELINE_DEFAULTS` file. Repo-tracked YAML must not redefine a builtin name
(`tests/test_effects_presets.py`).

Analyze (`suggest_pipeline_tuning`) seeds its suggestions from the resolved presets. On an
`agate` gate-overreach finding it proposes `effects.gate` with the threshold lowered by 6
dB, once per run however many tracks report it (the gate chain is global), in the
per-project working set.

Analyze's `digital_silence` check flags a dialogue track whose source is mostly digital
silence (half or more) as a likely gated stem worth transcribing with VAD on. Silence is
judged in quantization steps of the file itself, not as a level, so the same recording at any
gain gets the same decision and a quiet ungated room does not read as a gate. A 16-bit file
whose room is only a step or two wide (below about -90 dBFS) reads as silent for that reason.

Lab evidence (2026-10-13, ingested 16-bit tracks, the same recording at five gains): the old
fixed -60 dBFS peak read Caleb (ungated) at 0.22 at +12 dB and 0.64 at -36 dB, and the gated
Audra and Lana at 0.81-0.89. The file-derived threshold reads each track at one value at every
gain: Caleb 0.11, Audra 0.73, Lana 0.73 (24-bit copies; the 16-bit originals read 0.15, 0.78
and 0.77). The stricter definition moves a gated track below the old 0.8 line, so the VAD
fraction is half.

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

For a fresh dialogue track with no effects, the default Prepare cleanup (`clean_audio` and
`compress_tracks`) leaves an objectively low-noise recording unfiltered and uncompressed. The
summary names the tracks left unchanged; `balance_tracks` still measures and gains them.
Anything uncertain gets normal cleanup: this is conservative source evidence, not a claim that
every audible defect is absent.

A track qualifies only when every short window of its raw mono recording shows room and
voice above digital silence with the room at least 35 dB under the voice, no mains hum, and
the whole file has no clipping and a source noise floor 35 dB or more under the voice
([`engines/cleanup_detection.py`](../src/podcast_mcp/engines/cleanup_detection.py)). Stereo,
several audio streams, a different clip source, an active gate fill with holes, an existing
effects chain (bypassed effects too) and non-default compression all keep the normal
behavior. The bypass never removes earlier filters and saves no clean-source marker. It does
not change explicit denoise or gate presets, gate fill, bleed handling, mastering or mix
headroom. A borderline source that was re-quantized can measure differently and keep cleanup
rather than be assumed clean.

## Dynamics and cleanup calibration (`engines/dynamics_calibration.py`)

Cleanup and dynamics parameters follow each track's `LevelProfile` and speaker pitch
(`f0_p10_hz`), not fixed dBFS or Hz constants:

- **Compression**: with the shipped default `compression.threshold_db`, the threshold sits
  under the track's loud level by enough for about 3 dB of gain reduction, so quiet dynamic
  mics (-30 LUFS) and hot condensers (-12 LUFS) get matching peak reduction. An explicit
  threshold is used as given.
- **Highpass**: `clean_audio` sets it to 0.78 times the speaker's low pitch, between 58 and
  110 Hz (80 Hz when unknown). That keeps a 75 Hz baritone fundamental under 1.5 dB of
  attenuation and cuts 60 Hz rumble by up to about 11 dB under the highest voices (110 Hz
  cutoff).
- **Gate and denoise** presets: `agate` sits 6 dB above the room and stays at least 12 dB
  under the voice, and is omitted when the contrast is too small, so quiet words are never
  chopped. `afftdn` takes the room level as its noise floor and is skipped when the voice is
  more than 35 dB above the room, to avoid artifacts on clean rooms.

A built-in preset added to a track (`EffectsService.add_effect`) gets the same levels through
`effects.presets.calibrate_preset_specs`, leaving out what would only harm, and is refused with
the reason (`effect_would_harm`) when nothing is left. Where the noise can't be measured, the
noise reducer stays in, well under the voice. As in Prepare, a level that somebody changed
stays, in a preset from the `effects:` config too. After a `loudnorm` the preset keeps its own
levels, which are made for that loudness.

## Cleanup quality scorecard (opt-in)

For the proposed cleanup quality bar ([#4456](https://github.com/calebn/sharecut-studio/issues/4456)),
`benchmark_cleanup_scorecard.py` measures a clean-track null and prepares blinded
raw/processed pairs. It is an evidence runner, not a DSP change or an automatic
preset recommendation. The bundled `clean_audio` and `compress_tracks` steps
apply the F0-adaptive highpass (80 Hz fallback) and LevelProfile-calibrated
compressor unless fresh clean-source evidence qualifies for the automatic bypass. `balance_tracks` records a
separate scalar gain. Noise reduction and gating are explicit existing presets,
not part of the shipped default clean chain.

Supply a manifest of short mono 16-bit PCM WAVs with distinct paths and contents.
The manifest names the provenance and the ordered optional cleanup presets for
each noisy clip; clean inputs use `[]` and the shipped defaults. Paths are relative
to the manifest or absolute. For example:

```json
{
  "provenance": "Owner-selected lab and separate holdout clips, recording/version details",
  "clean": [{"id": "clean-1", "path": "clean.wav", "presets": []}],
  "noisy": [{"id": "noisy-1", "path": "noisy.wav", "presets": ["noise_reduction", "gate"]}]
}
```

```bash
uv run python scripts/benchmark_cleanup_scorecard.py build \
  --manifest /path/to/fixture/manifest.json --output /tmp/cleanup-proof --seed 4456
```

The output must be a new directory outside every input audio directory. Each clip
is copied into a temporary single-dialogue project and rendered with the
production dialogue stem renderer, first with an empty FX chain and then after
applying the selected presets and the three pipeline steps. Explicit presets are
`noise_reduction`, `noise_reduction_heavy`, `noise_reduction_rnnoise`, and `gate`;
RNNoise requires its already-installed model and 48 kHz input to preserve the
native sample grid. The runner never downloads models. It refuses silent or
full-scale material, failed measurements, changed empty-chain samples, unequal
rendered sample rates/frame counts or invalid inputs, rather than trimming,
resampling or shifting audio to fit the test. The test does not exercise a
multitrack de-bleed, gate-hole fill, mastering or transcript-guided edits.

`key.json` (owner only) records the input hashes, exact format, FFmpeg version,
resolved effects, saved `gain_db`, measured LUFS, and whether the balance
measurement was speech-gated (these transcript-free clips use its ungated
fallback). The null subtracts the same-clock pre-staging WAVs and reports RMS
and peak in dBFS and RMS relative to the reference. A digital zero is marked
`exact_zero: true` with null numeric dB values. It also simulates applying the
saved scalar gain in float to the processed signal, comparing against the
original raw signal and the raw signal multiplied by the same known scalar. This
last comparison removes only the intended staging gain, not filter, compression,
phase or timing changes. The simulation is not a render of the final mix and its
peak is reported separately. The proposed −60 dB relative-RMS null is shown as
an explicitly proposed bar; a valid measurement can miss it without the runner
failing. No target has been adopted and no gain is fitted to minimize the residual.

Give the listener **only** `listen/`. The noisy pairs have anonymous IDs and
randomized order and sides under the recorded seed. Both sides use the same
native sample rate and length, with PCM rendered before scalar staging; there
is no additional loudness matching, so level differences may influence preference.
The listener fills `answers.csv`: `prefer` is `1`, `2` or `tie`; each side's four
artifact columns (warble, pumping, metallic tone, swallowed onset) must contain
`yes` or `no`. The listener should not see the owner key or build output before
rating. Score the returned answers with:

```bash
uv run python scripts/benchmark_cleanup_scorecard.py score \
  --key /tmp/cleanup-proof/key.json --answers /path/to/returned-answers.csv
```

The score reports preferences, ties, artifact counts for each role, and missing
ratings. Unknown or duplicate IDs, invalid or partially filled rows, missing
ratings, and a listening set other than ten pairs cannot satisfy the proposed
8-of-10 preference and zero processed-artifact counts. The scorer exits nonzero
for invalid/incomplete ratings or the wrong set size; a fully rated ten-pair set
can truthfully miss the proposed counts. Neither automated metric nor the runner
certifies owner acceptance or source provenance. Public development smoke is not
a lab/holdout result. Track the release evidence in the [quality scorecard](quality-scorecard.md).

## RNNoise noise reduction (`noise_reduction_rnnoise`)

An alternate to `afftdn` using FFmpeg's `arnndn` filter (a small recurrent-network
denoiser), often better for room noise, HVAC hiss and fan noise that spectral subtraction
handles less gracefully. It runs at 48 kHz, and its input is padded with silence to whole
480-sample frames so repeated renders are identical. The model's response to that padding is
a silent or near-silent tail (about -66 dBFS on some builds), not a burst. Needs a one-time
model fetch:

```bash
podcast bootstrap --component rnnoise   # downloads GregorR/rnnoise-models' somnolent-hogwash.rnnn
podcast doc submit AddEffect --project <path> \
  --payload '{"track_id": "host", "preset": "noise_reduction_rnnoise"}'
```

`podcast doctor` reports whether the model is there. Override the path with
`PODCAST_MCP_RNNOISE_MODEL`, or pass `{"model": "/path/to/x.rnnn"}` as the effect params to use
a different one of `GregorR/rnnoise-models`'s presets (general/voice/speech by
general/recording noise).

## Silero-VAD breath detection (opt-in)

[`edits/breath_detect.py`](../src/podcast_mcp/edits/breath_detect.py) looks for a breath next to
a cut with a level band by default: louder than the track's room tone and well under its speech
level, both read around the cut, so nothing about it is absolute. Setting
`tighten.breath_handling.vad_backend: silero` in
[`.agents/defaults/pipeline.yaml`](../.agents/defaults/pipeline.yaml) instead looks for a breath
as a *dip* in Silero VAD speech probability: breaths are voiced-adjacent noise, low but not
zero, distinguishable from true silence and from speech. It costs no extra install (the model
and `onnxruntime` ship inside `faster-whisper`; `podcast doctor` reports availability) and falls
back to the heuristic when unavailable.
`tighten.acoustic_gap_filler.vad_backend` is set separately and defaults to `heuristic`.

The Silero probability band (`0.05` to `0.5`) is a starting point, not a tuned constant: like
the other thresholds in
[podcast-tighten-dialogue](../.agents/skills/podcast-tighten-dialogue/SKILL.md#tuning), tune it
by ear against real recordings before switching the default.

With either backend a level or probability dip alone also selects quiet parts of ordinary
speech, so a run counts as a breath only when it is unvoiced and not sibilant, and adjacent-cut
removal never extends a cut over a voiced run or into a kept word.

## Agent audition context (v2)

Default `audition_context_tool` (`detail=summary`) runs **windowed** astats and hum on the
span (the same numbers as `audio_diagnostics_tool` with a window) and reports `hum_in_window` /
`clipping_in_window` in `hypotheses[]` for windows up to 60 s; longer windows report
`dsp_unavailable`. It reads a fresh timeline stem, or one continuous run of a selected
recording; gaps, overlaps, recording switches and source-clock jumps need a fresh stem. Host
`full` and `visual` detail also report speech-activity frames and pending cut edges
([NL editing](nl-editing.md#reading-audition-evidence)). `visual` PNGs key the plotted word, comment,
pending edit and hypothesis markers, with `events[]` giving each one's `t` and `x`; if the
plot cannot be annotated, `annotate_error` says why.

Three checks let an agent judge edit boundaries without hearing them:

- **`speech_crosses_cut`**: voiced audio that continues across a clip edge at a join into
  the removed material, on any dialogue track. It reads the raw source around the edge, not
  word times, because Whisper placed the lab's `Um,` 490 ms after the voice onset and the
  forced aligner 850 ms after it. It is a **clipped onset** or **clipped tail**; runs under
  40 ms on the removed side and remnants that die within 100 ms inside the clip are ignored,
  and a cut breath is not flagged. Evidence gives the voice edge, `removed_ms`,
  `suggested_source_sec` (60 ms of air beyond the voice edge: before an onset, after a
  tail), levels and the words either side. `session_join` says whether every dialogue track
  has an edge there (a ripple) or only this one (a punch), and `fix` is the one
  `trim_clip_edge_tool` call that restores the audio without desyncing the episode. The
  other fix is `suggest_handoff_cut_tool`, to move the cut to a silence. The suggestion is
  checked with the same audio checks the trim runs (with up to 160 ms more air): `fix_check`
  is `passes` (with `nudged_ms` if moved), `held` (listen, then apply with
  `override_audio_checks=true` or move the cut) or `unchecked` (audio unreadable).
- **`echo_risk`**: one mic carries a delayed copy of another speaker at one consistent lag
  far more often than chance. It runs on fresh stems over up to 600 s around the window,
  each read against its own voice level
  ([`engines/bleed_echo.py`](../src/podcast_mcp/engines/bleed_echo.py)). Chance peaks
  between independent voices also cluster near 0 ms, which is where a same-room path sits,
  so every pair is scored against its own **null**, the same two mics with one shifted by
  several seconds. Measured on the lab tape under the earlier ±40 ms lag search: the
  same-room pair audra→caleb has p ≤ 1.4e-6 on every 600 s span of the unedited run (ratios
  2.4 to 5.9) and p = 1.2e-24 on the 220 s agent timeline; the best remote pair with the
  count floors met is caleb→lana at 100–700 s, ratio 1.83, p = 0.035; 16 time-shifted
  audra/caleb controls reach at most ratio 1.92, p ≥ 0.039; six synthetic cases (independent
  harmonic voices, an open noise floor, same-pitch voices, delayed copies at -15 and -24 dB)
  all classify correctly. One summed correlation over all co-open frames was measured and
  rejected: on the lab tape it did not separate the same-room pair from the remote one.
  Evidence carries the pair, `lag_ms` (positive means B lags A), `drift_ppm` when the
  recorders' clocks run apart, `level_db`, the counts and null rates, and examples with a
  `suggested_listen`. A track with neither a fresh stem nor a freshly rendered window is
  skipped, and `limits` then has `echo_check_needs_fresh_stems`. Act on it by listening or
  reading the evidence, then run or check de-bleed on the bleed mic
  ([podcast-mute-bleed](../.agents/skills/podcast-mute-bleed/SKILL.md)) or fix mic placement
  next session; never change a track on the code alone. Reconcile runs the same test to tag
  acoustic bleed and pick the source mic
  ([transcript-reconcile.md](transcript-reconcile.md#bleed-pairs-the-source-wins-by-lag-not-by-loudness-774)),
  and then also drops a co-open fallback reverse when the other direction holds; the
  audition context does so only among pairs it measures from freshly rendered windows, not
  from stems. The lag here is the acoustic path; where the bleed mic's ASR copy lands
  relative to the source's words is a separate transcript-side lag (−150 ms on the lab tape,
  where the co-host's stream reaches the recording host over the network).
- **`clip_skew`**: `pairs[].source_delta_sec` alone is not desync, because tracks aligned with
  different offsets differ by design. A pair is `skewed` when the two tracks' shifts from their
  own first clip's alignment moved apart by more than `skew_warn_sec` (50 ms), which only a
  ripple on one track does. Undo it, or ripple-trim the join.

`clipping_in_window` ignores `flat_factor` below a -20 dBFS peak, see
[Objective health stats](#objective-health-stats-ffmpegengineastats). The payload stays a
briefing: no LUFS, join scores or per-word bleed maps (call those tools), no extra MOS, no
hypothetical FX graph without mutating the project. Share guests do not get host
`audition_context_tool` / `play_compose_tool`; see [host-online-relay.md](host-online-relay.md)
(`guest_audition_context` is the review-window twin on live links). The owner golden-ear
harness measures its rendered A/B files directly instead
([filler-cut-quality.md](filler-cut-quality.md#golden-ear-protocol)).

## Late-start audio (#2175)

Source time 0 is the first audio stream's first sample, the clock every whole-file decode, ASR
window, waveform and transcript uses. A file whose audio starts late in its container (video
first, or `-itsoffset`) reports that lead as `AudioProbe.audio_start_sec` (zero up to 20 ms, so
codec priming never counts), and every windowed read adds it
(`tests/test_timebase_guards.py`, `tests/test_late_start_clock.py`). A late-start MPEG
transport or program stream has no lead that is right for both ffmpeg's clocks, so ingest
refuses it and reads of an already saved one raise `invalid_audio`.

A project saved before that check can still open and list its clips with
`podcast edit list-clips`. To restore audio operations, re-encode the original recording and
add it as a new track so Studio can measure it.

### Audio extent admission

`FFmpegEngine.probe` reports the first audio stream's length as `duration_sec`.
`AudioProbe.require_duration_sec()` rejects uncertain, nonpositive, non-finite and
missing-audio results before durations, source edits or full-span render bounds are written or
used; these return `invalid_audio` without changing project state or output. Upload
finalization also caps extents at seven days. A late-start MPEG upload is refused with a
message to re-encode it (the host's copy; a guest sees "not a playable audio file"), and a host
with no media tools refuses uploads with `media_tools_unavailable`.

A cut that meets a late-start MPEG recording already in the project stays unapplied with
`cut_scope_changed`, and the host message says to re-encode and re-add it. A guest reads one
plain sentence per held cut, naming whose cut it is, where and why, then "Nothing was
changed." and a next step, with no path or engineering term
([`edits/source_removals.py`](../src/podcast_mcp/edits/source_removals.py)).

## Not yet implemented

- The Silero VAD signal in the pause and filler logic of
  [`edits/tighten/`](../src/podcast_mcp/edits/tighten/) (breath detection has it).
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

Acoustic bleed reduction runs in the `debleed_tracks` pipeline step: Pass 1 executes immediately after `require_align_accept` and strictly before `extract_room_tone_beds`, `fill_gate_holes`, `render_dialogue_stems`, and `reconcile_transcript` (#5631) purely on aligned multitrack dialogue waveforms; Pass 2 runs after transcript reconciliation/refinement and immediately before `clean_audio`, `compress_tracks`, and `balance_tracks` to layer post-ASR off-speaker room-tone replacement (#5695) using reconciled words and verified `room_tone` beds:

1. **Stage 1 (coherent spectral cancellation):** Multi-tap frequency-domain Wiener/NLMS subtraction on coherent pairs (up to ±500 ms lag) cancels simultaneous crosstalk with pure linear subtraction during overlap and gentle 2D-smoothed Ephraim-Malah peer-only post-filtering (`postfilter_beta=0.85`, capped at 16 dB) plus power-domain diffuse cancellation (up to 32 dB) with fast asymmetric AGC gain tracking (`alpha_sq` up to `[0.12, 8.0]`) (#5695).
2. **Stage 2 (RAW-sidechain lag-compensated expander):** Driven by pre-Stage-1 gain-invariant sidechains (`LevelProfile`), adaptive local bleed-to-peer ratio tracking, wideband modulation burst cues, two-timescale (60 ms / 200 ms) similarity with surge protection, and power-domain overlap protection pulls residual same-room or remote high-lag (up to ±500 ms) peer-only tails down toward the victim's natural room floor (`max_attenuation_db=42.0`, `attack_ms=8.0`, `release_ms=200.0`, `open_lookahead_ms=15.0`, `peer_hold_ms=150.0/160.0`, `own_protect_margin_db=6.5`, `soft_knee_db=4.5`, double-talk retention `retention_engage_percentile=20.0`, `retention_mid_gain_db=-3.5`, `retention_span_db=1.5`) with zero digital-silence dropouts.
3. **Stage 3 (post-ASR off-speaker room-tone replacement, `engines/debleed_roomtone.py`):** Once reconciled per-track transcripts exist (in Pass 2 `debleed_tracks` or direct `debleed_tracks_tool` runs after `reconcile_transcript`), confirmed multi-second stretches (`>= 2.0 s`) where a peer speaks uninterruptedly, the victim has zero non-suppressed active words, and uncorrelated acoustic energy is low (preserving victim laughs, breaths, and un-transcribed backchannels) crossfade smoothly (40 ms raised cosine) into the track's verified `room_tone` bed (or clean quiet stretch; silence for digitally-gated tracks) under strict J1 gain invariance.

   Stages 1 and 2 share one analysis of each block's raw audio (`resolve_block_evidence` in `engines/debleed_similarity.py`): every coherent pair of live tracks is compared once, and a pair whose direction does not allow bleed is left untouched by both stages.

   When the victim talks over the peer (double-talk), Stage 2 stands aside for the whole run rather than frame by frame, the way echo suppressors and gain-sharing automixers do (#5695, `engines/debleed_doubletalk.py`). Evidence is the similarity stage's own-speech vote plus how little Stage 1 removed from a frame well above the room floor; runs need 120 ms of it, open 100 ms early for quiet onsets and hold 400 ms through pauses inside a sentence, and inside a run Stage 2 may duck at most 1.5 dB, applied after gain smoothing so the expander's release cannot hold the first word down. On codec bleed 10 dB down the guest's words went from about 6 dB down on average (words 24 dB down) to under 2 dB, with the host's own turn cleaned as before. The Stage 1 vote counts only on pairs Stage 1 reports cutting by 3 dB or more, and only when the bleed-only tail shows it (20th-percentile retention while the peer talks of -4.5 dB or lower; a percentile, not the median, so a guest who talks over most of the host's turn keeps the vote). On a pair Stage 1 skipped every frame keeps its level and would otherwise read as the victim talking. The floor rises over 10 ms instead of in one hop, so it does not step up audibly on the host's bleed just before a word. Known trade: a bleed surge as loud as the host's own mic for over 120 ms reads as double-talk and is left to Stage 1.
   The codec (envelope) coupling search that decides whether a pair has bleed at all is measured only over frames where the peer talks and is not out-shouted by the victim (#5695). Over the whole track the victim's own turns swamped the envelope of a quiet codec copy, so ordinary Zoom bleed 10 to 24 dB under the host was never found; it is now found and cut by 15 to 25 dB with the guest's own turn untouched. A codec copy smears its envelope across neighbouring 10 ms frames, so when two adjacent lags score within 1% the one nearer zero wins: a frame too late cost Stage 2 about 6 dB of cleanup. This tie-break applies only within 30 ms of zero, so remote lags keep their peak. The envelope score keeps its sign: a victim that gets quieter whenever the peer talks (a ducked or gated noise floor) is anti-correlated, which is not bleed. Quiet bleed (17 dB down or more) under long stretches of crosstalk can still go unfound.

**Prepare and apply.** The stages run with no project lock and fill a cache under
`artifacts/debleed/`; applying only sets `Track.debleed` and refuses with `debleed_stale` when
the cache no longer matches the audio, settings or transcript. A run made with matching transcripts
that are not yet reconciled keeps the Stage 1 and 2 output when there is disk room, so the room-tone run
does not repeat them ([`engines/debleed_stage.py`](../src/podcast_mcp/engines/debleed_stage.py)).

The legacy transcript-coupled acoustic bleed stack (`bleed_gate`, `bleed_fill`, `off_speaker_mute`, `transcript_bleed_mute`, `retained_bleed_alignment`, `bleed_review`) is deleted with no runtime fallback. Manual user overrides remain simple and non-destructive: per-track bypass (`Track.debleed_disabled`, `set_track_debleed_tool`, `podcast edit set-debleed`) and per-clip selective raw-audio restoration (`Clip.bleed_restore`, `inspect_clip_bleed_tool`, `restore_clip_bleed_tool`).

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

If a dialogue mic contains both its owner and another speaker, removing that bleed can remove the owner too. Wherever the other speaker's own track is talking and the owner is silent, the transcript gate reduces the copy, with a 40/80 ms hold around the owner's speech ([transcript reconcile](transcript-reconcile.md#acoustic-follow-up-pre-compression-hybrid-de-bleed)). The copy is never used as the other speaker's audio, even where their own track's gate opened late. On a stereo or multichannel mic the owner can be on one channel only, so each channel is judged on its own and a copy is reduced only where every channel reads as copy (#1094). Where both talk at once, the owner's speech stays and the fix is alignment ([recorder latency from bleed](multitrack-ingest.md#recorder-latency-from-bleed)), not muting: the default is to preserve uncertain audio and attempt local alignment of the other speaker's complete direct phrase; the transcript-seeded planner skips copies the gate would already reduce. `apply_bleed_suppression_tool` and `podcast edit apply-bleed-mute` include this check. Alignment does not move the uncertain mixed lane, ripple other material, or stretch voiced audio. Before each opening of the other speaker's track, the gate expects their copy only as far ahead as this mic was already sounding, so own laughs and breaths in their pauses stay, at the cost of slightly more of their copy where their call app opens their track late, a trade the owner accepted ([read-ahead per opening](transcript-reconcile.md#read-ahead-per-opening-1131), #1134). On the realigned lab tape 77.3 s of Audra's copy stays at full level on Caleb's mic, 16.4 s of it at her pitch (#1066). Telling that copy from own voice per frame by pitch and voice was tried in three rounds and rejected: it gained little, and the remaining copy looks like own breaths and laughs ([evidence](transcript-reconcile.md#rejected-per-frame-pitch-and-voice-1066)). Better alignment (#1089, #1090) and, later, source separation would help instead. Reconcile now judges word ownership at the copy lag (#1052), with a timbre check so a crosstalk word stays its speaker's ([transcript reconcile](transcript-reconcile.md#words-are-judged-at-the-copy-lag-1052)); on the lab tape that moved Audra's words off Caleb's track but left the 1656.4 s passage as it was.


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

The first #945 default kept a copy that carried a speaker's first syllable
while their own track's gate was still closed. The owner replaced it the same
day with the rule above and accepted the clipped onset. Alignment (#1060) later
moved the lab example, Audra's "And" at 1653.25 s, onto her own track.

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

The single pre-compression hybrid engine (`debleed_tracks`, configured under `debleed:` in `pipeline.yaml`) replaces `analysis.heuristics.bleed_handling` (`auto` / `mute` / `attenuate`) and `bleed_attenuation_db` with no runtime fallback. Older project files (`<= 2.12`) are transparently upgraded in memory on load (`2.12 -> 2.13`) by stripping retired acoustic bleed fields, while manual per-track bypass (`Track.debleed_disabled`) and per-clip raw-audio restoration (`Clip.bleed_restore`) remain supported.

**De-bleed memory and disk.** Full-length audio is never held in memory (`engines/debleed_samples.py`
keeps it in unnamed scratch files under `artifacts/debleed`); memory still grows by about 7 to
13 MB per episode minute (measured before the analysis threads). Disk is the cost, on the
volume that holds the project: at 48 kHz about 1.5 GB of scratch plus 0.35 GB of output WAV per
track-hour, 1.8 GB in all (22 GB for 3 h of 4 tracks), and 0.7 GB per track-hour more for the
stored stage, kept only when there is room. A run that would not fit refuses before decoding,
with the space needed and free, and changes no track; it does not fall back to RAM. With no
probed duration the check is skipped and a full disk fails as a plain `ENOSPC`.
`tests/test_debleed_memory_flat.py` guards the overlap-add, pair-direction and stored-stage
paths against full-length arrays; other stages have no memory guard. Wall time is about 30 s
per episode minute with four child processes and 75 s without, on 4 cores, measured at
16 minutes of 4 tracks before the analysis threads, which shorten it.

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

Bleed detection compares the raw recordings, not levels after balance gain, compression or normalization, which can make bleed louder.

### De-bleed child processes

Stages 1 and 2 run one 24 s block at a time and the blocks are independent, so up to four child
processes run them, fewer when cores or free RAM are short, and none on a host that cannot
start programs; the output is that of the serial run. A cancel kills the children, and a child
that dies has its block computed in the parent
([`engines/debleed_workers.py`](../src/podcast_mcp/engines/debleed_workers.py)).
`performance.max_workers` does not control the count. Measured child peaks with 4 tracks and
24 s blocks were 0.85 GiB at 48 kHz, 1.5 GiB at 96 kHz and 2.8 GiB at 192 kHz; 8 tracks at
48 kHz took 1.0 GiB, and `block_sec: 60` at 48 kHz 1.8 GiB. Not covered: wall time on macOS and
Windows, and whether their pooled WAVs match their serial ones.

The full-track pair analysis, the echo scan and the room-tone plans run on up to four threads,
bounded by free RAM, with the results of the serial pass. Each thread costs memory: on 4 tracks
of 4 minutes the parent's peak RSS rose from about 530 MB to 855 MB with the directions threads,
and in the room-tone stage alone from about 290 MiB to 675 to 740 MiB with four victim threads.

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

`analysis.heuristics.bleed_handling` picks how the gate reduces a copy. `auto` (default) mutes it on a lane gated to digital silence between words and turns it down by `bleed_attenuation_db` (20 dB) on a lane whose room bed stays above the gate's level floor (75 dB under the lane's voice level) once turned down. `bleed_bed_db` is dB relative to the lane's voice level. A hard gate on a lane with a room bed makes the bed vanish, so a `mute` span carries the lane's own room tone ([Bleed mute fill](#bleed-room-floor-preservation), #1734). `mute` and `attenuate` override `auto` for every lane.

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

The first default turned every copy down about 20 dB. On the gated Zoom lanes
the owner still heard the copy as an echo ahead of the speaker, so those lanes
now mute.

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

In the selected clip's Inspector, choose **Show regions**, select a labeled
region of automatic reduction and choose **Keep** to hear the original audio.
Only that region in that clip changes. Other copies stay as they were, even
when clips overlap. The choice survives another run of automatic bleed
reduction on the same recording. **Undo Restore** reverses the change.
Restoring matching regions elsewhere would require a separate explicit action.

### Occurrence Restore rendering

`Clip.bleed_restore` choices apply to primary track clips: the renderer blends the raw source
back over the de-bled audio with cosine ramps inside the saved windows, into a cached WAV under
`artifacts/debleed/restored/`. Secondary recordings are not de-bled. A changed recording
deactivates saved choices. Mutes, ignored words, room tone, gate fill and FX apply downstream
of it. Inspection and the guarded one-step Undoable save are in
[`services/document/bleed_inspection.py`](../src/podcast_mcp/services/document/bleed_inspection.py)
(`inspect_clip_bleed_tool`, `restore_clip_bleed_tool`).

#### Source proxy PCM

Guest source proxies render each legacy track, restored occurrence and secondary recording from
one sealed snapshot of the project, through the same effective source and effects as the render
([`engines/source_proxy_audio.py`](../src/podcast_mcp/engines/source_proxy_audio.py)).

### Known limitations of acoustic de-bleed

Two acoustic edge cases can still confuse cross-track de-bleed. The owner accepted these limitations on 2026-10-12. Before finalizing an episode with shared program audio or unison singing/chanting, audition those passages with `play --compare` or `diagnose_bleed_tool` and use `restore_clip_bleed_tool` or `set_track_debleed_tool` (`enabled=False`) if own voice is attenuated.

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

When it happens: two mics both record the same program audio, such as a music bed from a speaker, a stinger, or a soundboard cue, and a person talks over it on one mic.

What you hear: that person's voice is turned down 20 dB, or muted on a call-app lane that is gated between words, for as long as the shared audio plays under them. A few seconds per excerpt is typical.

What to do:

- Audition passages with shared music or cues in the stem and mix (`play --compare` / `diagnose_bleed_tool`).
- If own voice is attenuated, restore that span with `restore_clip_bleed_tool` or bypass de-bleed on the track with `set_track_debleed_tool` (`enabled=False`).
- Prefer to record shared music on its own lane, not through the mics.

Reopen #1187 on a user report, or when a new method such as source separation can pass the bar listed in the block.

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

When it happens: a person sings the peer's melody, chants a line together with the peer, or speaks along at the peer's pitch, such as an echo exercise, and that sound is not in the transcript. It also happens rarely and by chance when a sparse guest's pitch lines up with a syllable of the host.

What you hear: the along-sound is turned down or muted on its own mic. Own sound that follows the other speaker's pitch is turned down in excerpts of 20 s and longer. Since #1166 this starts at 20 s; before, it started at 30 s.

The reverse also happens: a copy of a near-monotone peer, a sung melody, or a repeated phrase matches the peer's other speech as well as the lag, fails the check, and stays at full level. You hear that as the usual bleed echo.

What to do:

- Audition passages where two people sing, chant or speak in unison.
- Restore attenuated passages with `restore_clip_bleed_tool` or bypass de-bleed on the lane with `set_track_debleed_tool`.
- For residual bleed that stays, use a reviewed mute range (`propose_range_mute_tool`).

Reopen #1190 on a user report, or when a method such as source separation can tell own sound from the peer's copy without losing true copies.

## Acoustic bleed diagnostic

`diagnose_bleed_tool` (not a guest tool; `podcast bleed diagnose <project> [--start] [--end]
[--victim] [--peer] [--json]`) measures acoustic bleed before and after de-bleed for dialogue
track pairs, without needing full-episode stems. Each pair is `comb_filter_risk` (a coherent
residual within 30 ms), `echo_risk` (beyond it) or `clean`, over a ±500 ms lag search. Its
level thresholds follow each track's `LevelProfile`, so gain changes do not move the results.
It also scores room-floor continuity (pumping and digital-silence dropouts) and own-speech
preservation, and gives each worst residual window a cause token. `include_audio=true` adds a
short raw / processed A/B pair. See
[`engines/bleed_diagnose.py`](../src/podcast_mcp/engines/bleed_diagnose.py).

## Occurrence proxy publication

[`services/media/proxy_variants.py`](../src/podcast_mcp/services/media/proxy_variants.py)
publishes a complete manifest of source proxies under the render lock and keeps the current
and one previous generation. A generation is accepted only if its inputs still match after the
build: an audible edit refuses it, a comment saved meanwhile does not. Accepted URLs are never
overwritten, and a complete but unaccepted directory grants no read access. Host sharing
prepares the generation after uploading, so unchanged guest reads reuse it.

The client admits one complete playback snapshot. A host whose project changes pauses timeline
audio until a matching snapshot arrives. A live guest keeps playing: a layout-only change (cut,
move, trim, fade) reschedules in place, and an audio change fetches the new manifest while the
old schedule plays, then swaps at the playhead. A guest stops only when the new audio cannot be
fetched or the manifest still does not match after 10 s.

If the manifest for an Editor link or an older live Viewer or Commenter link
reports `proxy_artifact_damaged` and the guest has no fresh saved manifest,
the frame alert asks the guest to have the host check the link. Retry requests
the manifest again and can resume playback once the shared audio is available.
Newly pinned Viewer and Commenter links play the published MP3. The host's
**Refresh mix** rebuilds the mix and leaves accepted proxy artifacts as they are.
