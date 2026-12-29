# Audio engineering diagnostics

Objective, evidence-based tools for judging recording/mix quality — the "eyes and ears"
an agent uses before making cleanup or mastering recommendations. All of this runs on
FFmpeg filters and `numpy` — no extra installs required.

## Tools

| Tool | What it shows | Where |
|------|----------------|-------|
| `podcast edit audio-diagnostics --track <id> [--start --end]` | Spectrogram PNG + waveform PNG + `astats` health + hum flag, bundled for one track (or window; with only one end given, up to that end of the track). For a whole track, `measured` says what the numbers are of: `track` (as it plays), `old_render` (edited since) or `recording` (nothing rendered yet, so it still holds what was cut) | `audio_diagnostics_tool` MCP / CLI |
| `podcast edit analyze-cleanup` | Per-track `health` block (astats + hum) alongside existing gate/bleed/fade findings | `analyze_cleanup_tool` MCP / CLI |
| `artifacts/mastered.hash` | Fingerprint of the premix and the audio `master.*` settings (`integrated_lufs`, `true_peak_db`, `lra`) the master was built from, then on a second line the settings it was mastered at; a mismatch re-masters on export (see [Mastering cache](#mastering-cache)) | written by the `master_loudness` pipeline step after `mastered.wav` is swapped in whole; cleared (with `master_qc.json`) when a master starts |
| `artifacts/master_qc.json` | Post-master loudness verification (the configured target and ceiling, measured vs. target, pass/fail), the premix input stats, the mastering plan, and the limiter gain reduction | written by the `master_loudness` pipeline step; the pass/fail verdict is re-derived when only the QC tolerances change |

When `--start` / `--end` (or MCP `start_sec` / `end_sec`) are set, `astats` and
`hum` are measured on **that extracted window**, not the whole stem. Do not treat
full-file diagnostics as evidence about a line in the middle of the episode.

A rendered stem is the timeline as it was rendered, so after an edit moves the timeline it
holds other audio at the same seconds. The audit reads a stem's audio only while
`stem_is_fresh` says it is fresh (`_fresh_stem_path`), including when it decodes each track
once for a long cut's speech guard (`build_track_rms_caches`, with `unprocessed=True` when
a track has an effects chain, same as reconcile); otherwise it reads the
recordings through each track's clips (`engines/lane_window.lane_window`, on the same native sample grid as the raw projection: `engines/sample_grid.py`).

## Pending cut edge evidence

Host audition context derives nearby quiet spans from its existing bounded 32 ms
stem frames. For each affected lane it uses the established voice-floor estimator
when the measured levels have enough contrast. A detector frame marked as speech
cannot be quiet. When the levels lack contrast, only digital silence qualifies as
quiet, detected speech counts as measured, and other frames have unknown quiet
evidence. A gap must last at least the handoff quiet-island minimum across all
affected lanes. The report clips a gap at the edge when it crosses that edge and
searches only within contiguous measured coverage. An edge at the exclusive end
of a stem's measured frames has no coverage on that stem. This pass reuses the
window readings without rendering or scanning whole stems. Use the handoff and
approval tools for cut placement and safety checks.

## Reading a spectrogram

`render_spectrogram` (`showspectrumpic`, log-scaled) plots frequency
(vertical axis) against time (horizontal axis), with color intensity showing energy.
Full-file diagnostics keep the Hz legend (`legend=1`). The windowed plots from
`audition_context` `detail=visual` use the full image width for linear timeline
seconds. JSON `visuals[].events[].x` (0–1) lines up with the same pixels. Visual
rendering bounds FFmpeg decoder and filter work to one thread per render, so
concurrent tracks and test workers cannot multiply image-render resources.
`visuals[].word_boundaries` gives the saved word spans that fall within actual
placements on the same plot axis. Their classification comes from the
transcript. Use `tracks[].speech_activity` for measured audio evidence.
What to look for:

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

The host visual `combined_waveform` stacks up to four full-window dialogue
waveforms on that same timeline axis. Composition reuses the already extracted
waveforms. The lane header distinguishes a fresh stem, a window render, raw
source, and unavailable full-window audio. Purple shading tracks the saved
off-speaker mute envelope on its rendered placement, outside saved Bleed Restore choices.
The saved envelope can include fades and overlap other audio. Use clip bleed
inspection to review late transcript-gate reductions separately.
The combined plot is named by its PNG content hash, so later requests preserve
the evidence named by earlier reports.

Host audition can also render the current or Suggested window on demand.
Both render dialogue lanes through the same timeline window renderer as pending
preview, with adaptive lead and tail context where needed. The render records its
sample origin and frame count. It measures activity, integrated LUFS and sample
peak from the same per-lane audio shown in the plots, before the mix and mastering
stages. Peak remains available for short windows with a finite reading.
Integrated loudness is null below the 400 ms gate window or without a signal
above its floor. Cached-stem freshness is reported separately. See
[NL editing](nl-editing.md#editing-mcp-tools) for the input and comparison bounds.

## Objective health stats (`FFmpegEngine.astats`)

Parses FFmpeg's `astats` filter on the file's first audio stream (`-map 0:a:0`), the one the render plays (#2131). Each field uses the last exact label across channel and `Overall` output. This retains fields FFmpeg prints only in a channel section, such as `Crest factor`.

- `dc_offset` — should be near 0; a persistent nonzero offset points at interface/driver
  issues and eats into available headroom.
- `peak_level_db` / `rms_level_db` — absolute levels; compare across tracks for gain
  staging problems the ear might not catch instantly.
- `crest_factor` — peak-to-RMS ratio. Very low crest factor on a dialogue track usually
  means over-compression/over-limiting already baked into the source.
- `flat_factor` — consecutive samples at the crest. Treat it as clipping only together
  with `peak_level_db` near 0 dBFS; quantized quiet tones can look "flat" without
  hitting digital max. `clipping_indicated` therefore ignores `flat_factor` when the
  peak is under `CLIPPING_MIN_PEAK_DB` (-20 dBFS): a gated Zoom track peaking at
  -68.7 dBFS reported `flat_factor` 6.0 and is not clipped (#775). `peak_count` is how
  many times the file hit *its own* peak, not 0 dBFS. It reads the exact
  `Peak count` field, never `Abs Peak count` (#2154).
- `noise_floor_db` / `dynamic_range_db` — how much room is between noise and peaks.
  Analyze reads the health row's `voice_db` (the processed stem's voice level, below)
  too, and warns about an elevated noise floor when `noise_floor_db` sits within
  `NOISE_FLOOR_UNDER_VOICE_DB` (35 dB) of it, so a quieter recording of the same room
  gets the same warning.

Only lines the `astats` filter itself printed are read, never the file's metadata tags (#2143). A file with no audio stream, or a run FFmpeg fails, gives every field `null`.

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

The decoded audio those levels are read from lives in `engines/pcm_cache.py`.
`TrackRmsCache` holds one track's mono samples at one sample rate (`RMS_SAMPLE_RATE`, 8 kHz,
unless a caller names another) and answers window reads (`window`, `rms_db`, `speech_rms_db`).
`TrackRmsCacheSet` holds one cache per track and measures what two tracks share: `echo_pairs`,
`bleed_paths` and `leak_paths` (dropping a path whose reverse path rests on `ONE_WAY_RATIO`
times more consistent frames), `copy_path` and `copy_match`. `CopyPath` is the lag and likeness
of one such path. `engines/audio_audit.py` builds the caches (`build_track_rms_caches`,
`build_reconciliation_caches`); callers import the classes from `pcm_cache`.

A recording's gain moves every dBFS level in it, so no detector compares a level with a
fixed dBFS value. Each track has one `LevelProfile` (`engines/level_profile.py`, with pure
SNR-adaptive helpers in `engines/snr_adaptive.py`, #5587): its room (`room_db`, excluding
digital silence and detected lossy/dithered gate plateaus on gated tracks (`>= 10%` closed
frames) when genuine sustained (`>= 100 ms`, `>= 5%` of track, `>= 15 dB` below speech) live
non-speech room air exists, and using a 2-mode Otsu speech/room split on ungated tracks with
at least 0.50 s of quiet room so >90%-speech tracks do not pull `room_db` into active speech),
its speech level (the 90th percentile of the live frames), its loud level (the 99th), and
optional speaker dynamic range (`dynamic_range_db`, measured over interior 400 ms
active-speech blocks). `file_level_profile` measures it once per audio file revision and
sample rate (`_RECORD_REV = 3`), and every stage that reads the file at that rate
reads that one profile (`TrackRmsCache.profile`, `TrackAudioCache.profile`, the ASR
evidence gate's `TrackEnergy.profile`). Inside an approval batch, `TrackRmsCache.profile` of the
timeline caches is the track's profile before the batch's removes (carried sets and windowed
caches are given it as `recording_profile`), not the profile of the track after the batch's
earlier cuts. A floor is read at the rate of the frames it is
compared with, because band-limiting lowers white room tone more than voice (about
3.5 dB lower at 8 kHz than at 16 kHz): the ASR silence filter, reconcile's 8 kHz caches
and `TrackEnergy` read an 8 kHz profile; tighten's waveform cache and
`recording_profile` read 16 kHz. Every threshold is an offset from it:

- The voice floor, `max(S - depth, R + 6 dB)`, where `depth` defaults to 27 dB and scales
  smoothly with `dynamic_range_db` in `[18, 36]` dB around nominal 11.5 LU (widening for
  expressive/wide-LRA speakers so whispered words stay audible, and tightening for heavily
  compressed AGC call tracks), and the audibility floor and voice reach
  read from it. Tighten, reconcile, the ASR silence filter and its aligner evidence gate,
  word spans, joins, prosody segments and strip-silence all read these. Strip silence
  compares the 16 kHz 10 ms frame levels the floor was read from (`frame_levels_db`), not
  ffmpeg `silencedetect`'s sample peaks (`engines/silence.quiet_intervals`). Prosody's
  word-less segmentation reads the profile of its own energy pass, so it adds no decode.
- The voice level, `max(S, L - 6 dB)`: the speech level, or for a speaker who talks under
  a tenth of the time (whose speech level is room tone) 6 dB under the loud level. A
  speaker's loudest frames sit 5.3 to 6.3 dB over their speech level on the lab tape.
  The bleed path (reconcile's echo pairs and copy lag, the bleed gate, bleed-latency
  alignment and clipped onsets) reads every track through `LevelProfile.voice_gain`, so its
  open and floor levels are dB re that track's own voice. A track whose loudest frames show
  no voice over its room (a lane that talks for a second in four minutes) is read as
  recorded. The bleed gate and alignment read the voice level of the lane audio they decode.
  Comparisons between two tracks (which side of a pair is louder, a copy's level against its
  source) add back the difference of the two references (`LevelProfile.path_reference_db`),
  so they compare the tracks as recorded, as before: a track that holds only bleed (a muted
  guest) reads its bleed as its own voice, so only the as-recorded comparison can find it.
  Reported copy level (`level_db`) and word-level loudness add back that same difference.
  Pair discovery does not: it selects frames from per-track voice floors, and a
  voice-normalized dominance mask when enough co-open frames pass it.
  Reconcile's evidence is each track before its effects chain
  (`build_reconciliation_caches(..., unprocessed=True)`): a compressor's threshold is an
  absolute level, so a processed stem moves less than the recording's gain does (#1495).
  A track with no volume envelope, gate, mute, or Bleed Restore gets that evidence by
  evaluating its `Audio` tree in memory (`engines/audio_eval.py`): the tree compiles to pieces
  that read any sample range, sources are decoded once to a temp file at their own rate
  (`engines/decoded_source.py`), and the result streams through `FFmpegEngine.resample_streams` to 8 kHz, as
  decoding the render's wav does. A cut between 8 kHz samples therefore lands where the render
  puts it (equal samples to 1e-3, same length, at 48 kHz and 44.1 kHz), and a 50-minute track
  costs about 100 MB beyond its 87 MB result. A track whose sources differ in rate or channel
  count, or any other track, keeps the ffmpeg render (#1943).
  Its levels are compared on a voice scale: each live track's levels and floors lose one fixed
  offset, its own live reference (`LevelProfile.live_reference_db`, which matches
  `path_reference_db` on contrast tracks and keeps `voice_db` on low-contrast live tracks
  instead of collapsing to `0.0` dBFS; genuinely sparse speakers (< 1% own-dominant speech)
  whose spoken words clear `loud_db + 6 dB` elevate to their 90th-percentile spoken-word
  level, #5629), so every
  mic's own speaker sits at 0 dB. Raw levels cannot be compared across mics (a call recording
  can carry a speaker 12 dB hotter than that speaker's own quiet mic), and a balance gain
  (`Track.gain_db`) is a listening choice (excluded on both normal and short-word reads).
  The offset is a constant of the recording, not a gain on the audio, and it moves with the
  file's gain. `EchoConfig.max_lag_sec` defaults to `0.30` s (±300 ms) with exact
  overlap-normalized FFT NCC (`engines/bleed_echo.py`).
  Level cannot say who is speaking where two mics hear one sound at a fixed ratio (a call
  recording and the host's room mic on the same pair), so a mic is a bleed source for a
  track's words only on its leak direction: when the reverse path rests on at least
  `ONE_WAY_RATIO` (50) times its consistent frames (frames count talk time as well as leak strength, so the ratio is set above any plausible split of the talking) (`TrackRmsCacheSet.leak_paths`), the
  quiet side's path is only the echo of the same moments and judges no word.
- Digital silence (`util.dsp.DIGITAL_SILENCE_DB`) reads the same at any gain.

The bleed path's offsets were dBFS levels set on the lab tape, whose tracks' median voice
level is -15.3 dBFS. Each offset is that level's distance under it, to the dB, so the lab
tape reads as before:

| Level | Was (dBFS) | Now (dB under the track's voice) |
| --- | --- | --- |
| Envelope floor (`envelope_lag.LEVEL_FLOOR_DB`) | -90 | 75 |
| Track open (`PEER_OPEN_DB`, was also `bleed_latency.OPEN_DB`) | -60 | 45 |
| Echo source speaking (`EchoConfig.source_under_voice_db`) | -40 | 25 |
| Echo mic open (`EchoConfig.open_under_voice_db`) | -60 | 45 |
| Gate overreach, word judged / lost | -60 / -80 | 45 / 65 |
| Analyze noise floor warning | -50 | 35 |
| Join onset collision (`join_continuity._ONSET_UNDER_VOICE_DB`), ramp from 5 dB over it | -50 | 35 |

`scripts/check_level_literals.py` (run by `make lint-py` and `tests/test_level_literals.py`)
fails on two kinds of absolute level in `edits/` or `engines/`: a negative dB literal, and a
linear amplitude between `1e-6` and `1` that is compared or bound to a level name (an
`rms_threshold`, a `min_rms`). A name that says what the level is relative
to (`*_over_floor_db`, `*_under_voice_db`, `*_power_ratio`) passes, and that is by design:
the lint reads names, so a relative name over an absolute number is a review matter. The
allowlist holds physical constants only: the clipping ceiling (`CLIPPING_PEAK_LEVEL_DB`,
`CLIPPING_MIN_PEAK_DB`). "Is this silent" guards read `DIGITAL_SILENCE_RMS` (`util/dsp.py`), the level below which a
signal holds no audio at all. Long-delay bleed evidence compares a peer stretch to the window
it is matched to (`LongDelayConfig.min_power_ratio`). The ingest gates (`vad_speech_intervals`, the
acoustic-window `min_rms`) keep fixed thresholds on purpose and are listed in `ALLOWED`. On Daniela's quiet track no
gate relative to the file's level (voice reach, or speech minus 3 to 21 dB) kept her words
without admitting up to 40 s of audio with no word under it, and the offsets that held the Zoom
lab tracks within 1.3% of the fixed gate did not help her; a level gate cannot tell a quiet
mic's voice from another speaker's leakage. The replacement is to drop the other speaker's
copy before gating (the leak paths of #1548), not a better level (sweep: #1533, window 60-150 s on Daniela's tracks and the lab Zoom tracks).
Ingest no longer estimates the session start from speech onsets (#1533): two speakers'
first words are not one event, and a level that follows the audio read a later speaker as a
late recorder (+36 to +48 s on aligned lab tracks).
The ffmpeg filter graph and the delivery loudness targets set render levels, not detection thresholds, and are not scanned.
`tests/test_tighten_gain_invariance.py` is the one contract: tighten, reconcile, the bleed
gate, Analyze, the ASR silence filter, the speaker split and long-delay bleed evidence each decide the same at 0, -12 and -24 dB, and
(for the project-level detectors) with one track alone 24 dB down. Tighten proposal clocks and skip counts must also match when one dialogue track alone is 12 dB quieter (#1529); the speech-energy guard keeps each contrast mic on ``path_reference_db`` when it sits within the residue band plus 12 dB headroom, instead of treating that quieter dialogue recording as bleed residue. Tracks far below that band stay residue (read as recorded).

Known limits:

- Comparisons between two tracks still add back `path_reference_db` for reported copy
  level (`level_db`) and word-level loudness. Pair discovery does not: `echo_risk_pairs`
  selects frames from per-track voice floors, and a voice-normalized dominance mask when
  enough co-open frames pass it. After the null test it drops a co-open fallback reverse
  when the other direction holds; the quieter-source fallback stays when it is the only
  risk; both-ways voice-dom and both-ways fallback stay. Unequal per-track gain no longer
  inverts the true pair (#1376). `audition_context_tool` (`echo_profiles`) does not apply
  that drop.

- A 16-bit recording made quieter loses the frames under one quantization step to digital
  silence, so its room reads differently and pause trims that cut only air can move. That
  is the recording, not the levels: the same audio scaled in floating point decides the
  same.

Voice edges are read where the question is, not on a file-wide grid (#1449). `TrackRmsCache.frame_levels` gives the RMS of 20 ms windows that start every 1 ms from an anchor sample the caller names (a word's start or end, a filler's end, the first sample asked for), from one running sum of squares over the span asked for, so the same sound gives the same levels in a file that starts later. The level profile, the voice floor and the room model still read the whole track on the 10 ms grid anchored at file time 0; see `docs/filler-cut-quality.md` § Voice edges do not move with the file start. Pause sounds are read the same way (`edits/sound_window.py`): levels every millisecond, on a grid counted from one sample of the recording (its first loud sample, the first to reach a tenth of the recording's own peak, `DenseLevels.anchor`, which only the audio decides: a lead of room tone moves it by the lead, a click or clap in the lead, or a DC offset above a tenth of the peak, puts it elsewhere), so every query of that recording reads the same grid whatever its window (read from one level per millisecond of that grid, kept in 4 s blocks of 4000 16-bit levels at 0.01 dB steps, a sixteenth of the samples at 16 kHz, under a 96 MB budget per process, least recently read dropped first; a 30-minute two-track project holds about 14 MB). The room's local line is the 5th percentile of the levels a quarter second either side, drawn every 50 ms on that grid and interpolated; dips are bridged in 10 ms steps; a sound's edge is the line's crossing rounded to the millisecond. A sound's edges therefore are at millisecond resolution and, in the cases measured, do not follow the recording's start or depend on which query read them. The room, speech level, one-sound verdict and per-band spread stay whole-recording statistics.

## High-bleed warning

The full cleanup report shares decoded processed-stem RMS caches across its
audibility, gate, and boundary analyses; each standalone analysis can still
build its own cache.

The audibility and low-audibility scans judge a word against its own track's voice floor (`LevelProfile.voice_floor_db`, the figure tighten reads; [§ Detection levels](#detection-levels)), so a quieter copy of a recording gets the same verdicts; the report's `threshold_db` is that track's floor ([transcript-reconcile.md](transcript-reconcile.md), #1324). Reconcile's **`inaudible`** verdict alone compares speech-band level to a speech-band floor (`SPEECH_BAND`, same high-pass as pause trims) so low-band HVAC and rumble do not raise the broadband room and call whispered speech inaudible (#1377). Bleed dominance and reported `track_rms_db` stay full-band.

`analyze_cleanup` computes `bleed_ratio` (bleed word count / total words) per track. When
it meets or exceeds `analysis.heuristics.bleed_ratio_warn_threshold` (default `0.2`, i.e.
20%), the track gets a `high_bleed_warning` message and the summary line reads `HIGH
BLEED (N% of words)`. This is a strong, evidence-based signal that a session has genuine
multi-mic bleed rather than isolated crosstalk — transcript suppression (`reconcile`)
only fixes text attribution, the wrong-mic audio is still audible in the mix. See
[podcast-mute-bleed](../.agents/skills/podcast-mute-bleed/SKILL.md) to gate it out
acoustically. If flagged bleed words are *louder* on the off-mic track than the direct
mic (compare the as-recorded levels of the two tracks; `audibility_map_tool` rows are on the voice scale, so `own_rms_db` and `track_rms_db` read dB over each track's own voice level, not dBFS),
that also points at a mic gain-staging or placement problem worth flagging for future
recordings — no amount of post-processing removes that at the source.

## Mains hum detector (`detect_mains_hum`)

Quiet-frame Welch PSD tonal prominence detector at 50 Hz / 60 Hz plus harmonics
(`k = 1..4`, default `harmonics = 4`). Uses `LevelProfile` 10 ms frame levels to
isolate contiguous quiet live pauses (`>= 0.5 s` each, `>= 1.5 s` total, trimming
30 ms next to speech frames) so dialogue energy does not drown out room hum, falling
back to live frames on short or continuous-speech clips. Computes a high-resolution
one-sided Welch PSD (`nfft >= 16384`, `df <= 0.5 Hz` at 8 kHz) and measures each
harmonic's narrowband peak (`±0.35 Hz`) against adjacent sidebands (`±[2, 5] Hz`,
widened automatically on sub-1.25 s pauses). Flags hum when the fundamental (`k = 1`)
is prominent (`>= +12 dB`, preventing false positives on 100/120 Hz baritone voice
harmonics), either `>= 2` harmonics clear `+12 dB` or a pure fundamental clears
`+20 dB`, and the integrated excess narrowband hum RMS (`hum_db`) is perceptually
audible relative to the track's voice level (`hum_db >= voice_db - 45 dB`). Returns
`hum_detected`, `dominant_frequency`, `energy_ratios`, `threshold_ratio`, `hum_db`,
`prominence_db`, `harmonics_detected`, and a plain-language `recommendation`.

The file is read twice as a stream (`mono_chunks`), once for the levels and once for the
quiet-run windows, so a three-hour episode is never held in memory.

## Premix gain staging and headroom

Before summing tracks into the premix, `mix_with_music` (`engines/music_mix.py`) stages each
music, intro, and outro track's `gain_db` from its un-enveloped source loudness (`ebur128`)
relative to the combined effective loudness of audible dialogue stems. The lanes of saved
segments don't count for it, since one can hold the music under a voice. It leaves `fader_db`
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
`dialogue_lufs + depth_db` without double-attenuating. Active speech spans come from transcript
words first and fall back to track-relative `LevelProfile` acoustic detection on dialogue stems
where a recording has no transcript, such as a saved sponsor read or a guest who is not
transcribed yet, and everywhere when no transcript has words.

The premix (`mix_with_music`) sums tracks at **unity** (`amix normalize=0`, the same as
`timeline_render`'s overlaps), not the 1/N of amix's default. With two dialogue tracks
staged to -20 LUFS the sum lands near -17 LUFS, where the old 1/N mix sat near -23. That
1/N sum put the #518 lab premix at about -31 LUFS and made the master add about 16 dB
into the limiter.

`FFmpegEngine.mix_tracks(..., peak_ceiling_db=...)` measures the unity sum's true peak on
the float amix graph (`ebur128=peak=true` into a null output, no temp file), then renders
once with the whole mix trimmed down (never up) so it peaks at or below
`mix.premix_peak_ceiling_db` (default -1.0 dBTP). `bounce` shares the ceiling. When true-peak
inspection fails (`mix_peak_db` returns `None`), `logged_headroom_trim_db` logs a warning and
`mix_tracks` / `mix_with_music` apply a 4x-oversampled safety `alimiter` (`safety_limiter_af`)
at the peak ceiling right before encoding `pcm_s16le` so unmeasured hot sums cannot hard-clip
at 0 dBFS; `premix.hash` still records `trim_db=None` so an unmeasured premix is not reused.
The trim uses the last emitted true-peak summary, which describes the completed graph.
FFmpeg can emit an initial empty summary before it processes the audio.
A mix longer than two minutes is measured in up to eight spans in parallel
(`engines/mix_spans.quiet_spans`). The meter's resampler starts and ends each span without the
audio on the other side, so neighbouring spans share one 100 ms block at least 24 dB under the
ceiling, found within 5 s of an even split. Every sample is measured with its real neighbours in
some span, and the cut edges are too quiet to set the peak, so the loudest span equals the
single-pass peak. With no such block near a split, that split is dropped; a mix with no pauses
is measured in one pass.
`play_compose` uses the same ceiling on its own window, so a hot window is trimmed rather
than clipped; a window that peaks under the ceiling plays at unity, the same as the premix
before its whole-mix trim. `tests/audition_eval.py::inject_hum_span` sums at unity on purpose (see
its docstring).

`MIX_SEMANTICS_REV` is part of `mix_render_hash` and composed-play cache keys.
The completed-summary fix advanced it to revision 3. Revision 4 re-mixes premixes cached
with trim 0.0 from an unmeasured peak; earlier revisions' premixes and composed playback
rebuild. Per-track stems remain reusable. Revision 5 mixes tracks of different formats at the
highest sample rate among them, 48 kHz at most, in stereo when one of them is
(`_shared_format`). FFmpeg takes
the first input's format instead, so a mono voice first in the list made a show with stereo
music mono. A mono track plays at its own level on both sides, as in the preview. Revision 6
mixes at 48 kHz too when every track comes above 96 kHz, the rate that `loudnorm` puts out.

A bounce of some tracks uses the trim that the episode's mix gets (`PlayService.mix_trim_db`;
lower only where it would clip), so tracks bounced one at a time add up to the mix.

`afftdn` and `arnndn` put their sound out 25 ms and 10 ms late. The chain drops that delay
(`effect_filters._in_time`): beside another microphone that hears the same voice, it is an echo.

The ceiling is part of the hash too, so a pipeline run with a different `mix.premix_peak_ceiling_db` re-mixes. `premix.hash` also records the ceiling on its own line, then the trim the whole mix got. A window mixed from segments measures only its own peak, so both pending preview sides mix at the trim the whole mix gets (`PlayService.mix_trim_db`): the recorded one while the premix is fresh, otherwise one measured from the current stems with the same `peak_trim_db`. A fader or mute change re-measures the peak; it never re-mixes the premix. Render status and review publish have no run config, so they compare the premix against the ceiling it was mixed under. A volume, mute, or mix-rule change makes that hash stale. A changed stem for any included track also makes the premix stale, including music, intro, outro, and sound effects. A muted track is excluded until it is unmuted.

`check_loudness_tool` measures the existing exported WAV, or `premix.wav` when no exported WAV exists. Its `pass` field judges measured loudness. Its separate `stale` and `stale_reason` fields report known render age without rendering. For a premix, the check uses its hash and included stems. For an exported WAV, it also checks the current master hash and whether the export predates the master. Missing or unverified upstream artifacts report stale. An explicit unrelated audio path has `stale: null` and `stale_reason: "untracked_audio"`. The measured stream is the file's first audio stream (#2131). Only ebur128's own summary is read, never the file's metadata tags (#2143), so a file with no audio stream or zero decoded audio frames measures `null` and fails `pass`. `stale: false` means these checks found no known mismatch; timestamps cannot prove the export's content came from the current master. The check does not refresh audio or alter the loudness verdict.

## Clip fade curves

`Clip.fade_in_curve` and `Clip.fade_out_curve` (`linear` default, `equal_power`, `s`) shape a
clip's own start and end fades. The render names ffmpeg's `afade` curve only when an edge is not
linear (`linear` = `tri`, the filter string the render always produced; `equal_power` = `qsin`;
`s` = `hsin`), so a project with no curve renders and hashes exactly as before. A fade-in follows
`g(x)`: `x`, `sin(pi x / 2)` or `(1 - cos(pi x)) / 2`. The fade-out is its mirror, `g(1 - x)`,
which `audio_eval._edge_fades` reproduces and `tests/fixtures/gain_curve/fade_curve_cases.json`
pins at `x = 0, 0.25, 0.5, 0.75, 1`. Equal power is a property of a pair, so a single `qsin` edge
only fades from or to silence along a quarter sine. A fade at a cut join, a blended join (which
uses `render.crossfade_curve`), the micro-fades a timing map puts on its inner pieces, and room-tone
tiles stay linear. A non-linear curve enters the stem render hash, the reconciliation fingerprint
and the verdict cache key; occurrence source proxies read raw audio and ignore it. The browser proxy preview (`gainCurve.ts` `fadeGainAt`) reads the same fixture and plays the curve live on live share links (unpinned links and live Editor links); pinned Viewer and Commenter links play the rendered published review mix, and host playback follows the rebuilt stems and premix.

## Per-clip gain

`Clip.gain_db` (`-60..+12` dB, default `0`) is the first level in the signal order: clip gain
-> track chain and FX -> staging `gain_db` -> fader. It is applied as a `volume` stage on the
clip's leaf after the edge fades and mute regions (mirrored in
`audio_eval._source`), and also on room tone tiled under that clip's mutes so a filled mute
stays level-matched. It is part of the stem
render hash and the reconciliation fingerprint only while nonzero, so a project with no clip
gain keeps its hashes. Occurrence source proxies read raw source audio and ignore it; their
input identity does not move with clip gain. The bleed gate analysis reads the clip rows, so it
may be recomputed after a gain edit, but its plan does not depend on the level. Timing holes
inside a clip take its gain; gaps between clips take none. `strip_silence` keeps
each clip's gain. A saved segment bakes the gain into its audio; inserting it creates clips at unity.
`balance_tracks` measures the track media through its chain, not the stems, so it ignores clip
gain and does not compensate for it. Only live guest (share-link) proxy playback (unpinned links and live Editor links) applies clip gain live (the
proxy engine multiplies each clip's `10 ** (gain_db / 20)` into its envelope); pinned Viewer and Commenter links play the rendered published review mix (with clip gain already baked in), and host playback uses
the rebuilt stems and premix, so it hears the gain once the mix rebuilds.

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
own processing chain (`measure_loudness_blocks`: one ffmpeg pass with `ebur128=framelog=info`,
which prints the 400 ms momentary loudness every 100 ms; those are the BS.1770 gating
blocks). [`util/loudness.py`](../src/podcast_mcp/util/loudness.py) keeps the blocks whose
window centre falls inside the track's own non-suppressed transcript words that its clips
keep on the timeline (words in material focus/tighten cut don't count), then applies the
-70 LUFS absolute and -10 LU relative gates. A speaker's takes and pickups, each its own file,
are measured one by one and gated together, because one gain plays them all: a quiet first take
doesn't raise the ones after it. Room tone, a saved segment and a clip dragged from another
speaker's lane don't count. Bleed and silence therefore don't count. With no
transcript it falls back to ungated BS.1770 and reports `ungated`. Under 3 s of speech it takes
the louder of that and the speech itself, so the bleed in a long recording isn't raised to the
level of a voice.
`gain_db = target - measured`; `gain_db` is applied only in the mix, never baked into stems.
A track whose loudness can't be measured (ffmpeg error, no momentary blocks), whose transcript has none of its speaker's words, or whose clips keep none of them, keeps its
`gain_db` and is listed as `not measured, gain kept` in the summary. A track that Balance had
raised while nobody speaks on it goes back to 0 dB. Gains are applied only
after every track is measured, so a cancel changes nothing. `gain_db` reflects the FX chain
at measurement time. The track stores a `balance_basis` record with the measured LUFS,
whether speech gated, and a digest of the media file revision (device, inode, size, mtime
and ctime, so a same-size rewrite that restores the mtime still moves it), the rendered
filter graph of the chain (bypassed effects and unknown effect names drop out), the stamp
(size, mtime, ctime) of each active `arnndn` model file, resolved as the formatter resolves
it, exact kept speech intervals, the file revision and kept speech of each other take, the gating constants of `util/loudness.py`, the FFmpeg
build (version and the binary's size, mtime and ctime, not its path), and the measurement
semantics revision. A chain that cannot render (`arnndn` without its model, an effect whose
parameters fail validation) gives the digest `unrenderable-chain`: readers report the track
stale instead of raising, and `balance_tracks` raises for that track as it did before. For media with several
audio streams the digest also carries a first-audio-stream term (#2110), so a gain measured
on the default stream reads as stale; single-stream digests are unchanged. Render status reports the
flag as unknown before the first successful measurement, false when the basis still matches,
and true when it differs. Re-run `balance_tracks` after changing those inputs. A run reuses the stored
`measured_lufs` and `speech_gated` of a track whose digest still matches and whose stored
loudness is finite, without re-running the loudness measurement (the digest still probes the stream count), and recomputes `gain_db` from the current target;
only tracks whose digest moved are measured again, and the summary is the same as a full run's.
The first run after the digest gained the filter graph, gating constants and FFmpeg build
re-measures every track once, and existing bases read as stale until then. A byte-identical
copy of the workspace re-measures once too (the media revision includes the device and inode).
The flag does
not compare the requested LUFS target because a target supplied only for one run is not
persisted. `check_loudness_tool` includes the same per-dialogue-track state in its `balance`
map when it measures tracked project audio, so an agent can spot a stale balance while
checking a premix or export.

## Mastering plan + mastering QC

Full loudness measurement excludes video and returns no measurement when its FFmpeg
process fails, the input has no audio, or no audio frames decode. An empty decode
cannot supply a measurement from FFmpeg's synthetic summary. Decoded silence still
measures at the -70 LUFS gating floor. This applies to pass-1 planning, limiter
retry measurements, and post-master QC, including progress callbacks. Metadata
Summary tag keys cannot supply a measurement on a failed run. Successful audio
measurements retain their values and automatic audio stream selection. Selecting
the first audio stream consistently across measurement and mastering render remains
a separate follow-up that needs listening proof if rendered audio changes.

`FFmpegEngine.master_loudness` measures the premix once, picks a plan from that
measurement, and renders the plan:

1. **Pass 1** (`loudnorm_input_stats`) is one `ebur128` pass that reads the premix's
   integrated loudness, true peak, loudness range and gate threshold. It replaces a
   loudnorm measure pass, which resamples to 192 kHz and dominated the step's wall time.
   `target_offset` is passed as 0: loudnorm only uses it in dynamic mode.
2. **Plan** (`engines/mastering.py::plan_master`). Reaching the target takes a static gain
   of `master.integrated_lufs - input_i`. When `input_tp` plus that gain stays at or under
   `master.true_peak_db`, the plan is **loudnorm**. Otherwise it is **limit**: linear
   loudnorm cannot reach the target under the ceiling, and its dynamic fallback
   under-shoots on peaky premixes (the demo premix, −21.1 LUFS / −1.0 dBTP, mastered to
   −17.2 LUFS that way). The plan is decided from the measured stats before any render.
   Unusable stats keep single-pass loudnorm (`LoudnormPlan(two_pass=False)`, no
   `measured_*` values): missing stats, an integrated loudness at the −70 LUFS gating
   floor, or a premix shorter than the 400 ms gate (`LOUDNESS_GATE_SEC`). Those would plan
   a gain of tens of dB.
3. **Loudnorm plan.** `loudnorm` with `linear=true` and the pass-1 values fed back in
   (`measured_I`, `measured_TP`, `measured_LRA`, `measured_thresh`, `offset`) and
   `print_format=json`. To prevent silent dynamic-mode pumping on natural multi-guest
   conversations whose loudness range sits between 11 and 20 LU, two-pass linear loudnorm
   raises its `LRA` target via `effective_loudnorm_lra(configured_lra, input_lra)` up to
   `max(configured_lra, MAX_LOUDNORM_LRA)` (`MAX_LOUDNORM_LRA = 20.0` LU, matching
   `master.lra`'s upper bound; single-pass fallback keeps raw `master.lra`). loudnorm still
   falls back to **dynamic** mode when the premix LRA exceeds that ceiling (or the measured
   LRA is 0); when two-pass linear falls back to `"dynamic"`, `master_loudness` logs a
   warning and `master_qc_issues` flags `"Loudnorm fell back to dynamic mode instead of linear gain"`.
   Otherwise linear mode produces a static (non-pumping) gain instead of single-pass
   `loudnorm`'s frame-by-frame correction, and lands within a few tenths of a LU of the target.
4. **Limit plan.** The planned gain, then `alimiter` at `true_peak_db - 0.5` dB
   (`LIMITER_MARGIN_DB`), then a gain trim onto the target:
   - `alimiter` limits sample peaks, so it runs on 4x-oversampled audio (`aresample` up,
     limit, back down), where sample peaks track `ebur128`'s true peak. `level=disabled`
     stops it normalizing back up to 0 dBFS; `latency=1` removes its lookahead delay so
     the master stays sample-aligned with the premix. Attack is 5 ms, release 150 ms
     (`LIMITER_RELEASE_MS = 150.0`, broadcast-standard speech release minimizing low-frequency
     vocal intermodulation while holding true peaks at or under the ceiling). `SCREEN_PEAK_SLACK_DB`
     is `0.05` dB so near-ceiling limiter iterations verify with exact oversampled true peak.
   - Limiting lowers the integrated loudness. `ebur128` measures the limited render. The
     trim can make up the shortfall only within the true-peak headroom left under the
     ceiling (at most the 0.5 dB margin). A larger shortfall is added to the gain into
     the limiter and the limiter runs again, at most three renders
     (`LIMITER_MAX_RENDERS`). Then the trim is applied: the measured shortfall, capped at
     the measured headroom, so the final true peak stays under the ceiling. `ebur128`
     prints the true peak to one decimal, so the headroom is cut by half that
     (`TRUE_PEAK_PRINT_ROUNDING_DB`, 0.05 dB); a 192 kHz re-measure then stays at or under
     the ceiling.
   - If the third render still leaves a shortfall the headroom cannot cover, `converged`
     is `false` and the QC issue says the limiter did not converge (dense clicks every
     ~10 ms are the pathological case: each re-drive only limits harder).
   - The demo premix took two renders: +5.9 dB into the limiter, 6.9 dB of peak gain
     reduction, 1.1 LU of loudness reduction, +0.3 dB trim, and mastered to −16.0 LUFS /
     −1.7 dBTP. The lab recording (−20.0 LUFS / −1.0 dBTP) took one render: +4.0 dB,
     5.0 dB of peak reduction, no loudness reduction, −16.0 LUFS / −2.0 dBTP.
5. **Delivery rate.** FFmpeg's loudnorm upsamples to 192 kHz for true-peak work, and the
   limiter oversamples. Both plans write `-ar`/`-ac` matching the premix (or an explicit
   override), so mastered and export WAVs stay at podcast rates (e.g. 44.1/48 kHz).

Pass 1 and the renders run with `-progress pipe:1` and share one `master_loudnorm` child
bar in media seconds: pass 1 fills the first half and the first render the second; a
re-drive or trim render holds the bar full. Both use the one input probe for their
length. The post-master QC measure reports on a `master_qc_measure` child.

Loosen `master.true_peak_db` (e.g. `-1.0`) only when you intentionally accept hotter
peaks. Two-pass linear loudnorm automatically raises `LRA` up to `20.0` LU (`MAX_LOUDNORM_LRA`)
to cover natural multi-guest range without dynamic fallback. If `premix_input.input_lra`
still exceeds that ceiling and loudnorm reports `normalization_type: "dynamic"`, QC flags
`"Loudnorm fell back to dynamic mode instead of linear gain"`; compress or level-stage the
tracks before re-mastering.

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

`mastered.wav` is reused on export while its uncompressed RIFF/RF64 WAV has a complete, nonempty declared payload and `mastered.hash` still matches
`play_audit.master_fingerprint(project, MasterTarget)`: the premix (`master_source_hash`)
plus the settings that change the audio, `master.integrated_lufs`, `master.true_peak_db`
and `master.lra` (`engines/mastering.py::MasterTarget`), plus `MASTER_SEMANTICS_REV`, bumped when the mastering rules change so older masters are mastered again. Changing any of them re-masters
on the next export; leaving them alone reuses the file (no re-render). The QC tolerances
only judge the result, so they stay out of the fingerprint: when they change,
`ensure_current_master` re-derives `issues` / `within_tolerance` from the stored
measurement and rewrites `master_qc.json` without mastering again.

An export reads `master.*` from the same config a pipeline run would: the Pipeline tab's
staged working set when one was staged (see [pipeline.md § Configurable
run](pipeline.md#configurable-run-gui--mcp)), else the shipped defaults. The hash records
the settings the master was made at, so callers with no run config (review publish)
judge only the premix.

The host Studio one-off variant export uses fixed integrated targets of -23 LUFS
(`broadcast`), -16 LUFS (`podcast`) and -14 LUFS (`streaming`). It keeps the configured
true-peak ceiling and LRA behavior, applies the existing `master_qc_issues` verdict to
the measured variant master, and refuses unmeasured or out-of-tolerance output before
encoding. It writes a separate immutable bundle and leaves `mastered.wav` and
`master_qc.json` untouched. These targets are backend choices; they do not imply that
every source can meet them or that the output has been auditioned. Completed bundles
are admitted through the same typed receipt boundary for publication, cache reuse and
inventory. Admission reconstructs the source certificate digest, checks canonical
format records and registered file integrity, and recomputes the existing QC verdict.
A consistent failed QC verdict is still refused. Unknown ambient files are ignored
and never served.

`export_deliverables` goes one step further and writes `artifacts/export_qc.json`,
rolling up `master_qc.json`'s issues **plus** transcript reconciliation staleness
(`engines/reconciliation_state.py::reconciliation_status`) into one `ok`/`issues` gate. Its
`warnings` name a de-bleed or gate-fill file that a voice track should play but that is gone
(`util/tracks.py::missing_cleaned_files`), as a note in the track inspector does —
see [podcast-master-export](../.agents/skills/podcast-master-export/SKILL.md#final-ship-gate-export_qcjson)
for the exact shape and what to do when `ok` is `false`.

## Gate fill (`fill_gate_holes`)

Zoom records each participant through a noise gate, and so do many other conferencing
recorders. Between words the gate drops the track to exact digital zero. Where every
track is gated at once the mix falls to dead air. Where one gate dips mid-phrase, the
voice seems to cut in and out. Editors fill those holes with matched room tone so the
noise floor stays continuous. The `fill_gate_holes` pipeline step does that
(`engines/gate_fill.py`, #1111).

**First audio stream (#2110).** Holes and noise are read from the first audio stream, the
one the render plays. A fill records `audio_stream: 0` when its media has several audio
streams. Render and the stem hash ignore a fill whose `audio_stream` is not 0 on such
media, so a fill measured on the default stream is not heard; the next `fill_gate_holes` run replaces it.
On single-stream media the field stays unset and the fill stays in force.

**Holes come from the media, not from our edits.** A hole is either:
- an exact digital-silence run on every channel of samples below half a 16-bit step (−96 dBFS),
  at least 20 ms long, with at least one frame exactly zero on every channel and live audio on
  both sides; or
- a lossy/dithered near-floor gate plateau (`engines/snr_adaptive.py`, #5587): either at least
  40 ms long with flat local variance and abrupt entry/exit step drops sitting below both
  speech-bearing open-gate room air (`>= 15 dB` below, sustained `>= 100 ms` steady runs) and
  speech (`>= 45 dB` below), or at least 100 ms at an ultra-flat deep codec floor (`>= 65 dB`
  below voice, IQR `<= 0.20 dB`, `p90 - p10 <= 0.5 dB`, edge step `>= 6 dB`), so AAC/Opus/MP3
  transcodes and 24-bit TPDF-dithered gated tracks with zero exact `0.0` samples are detected
  and filled while ungated rooms (including tracks with intermittent peer bleed) stay untouched.

Silence before the track's first sound or after its last is a late joiner or padding, not a
gate closing between words, so it is never filled. Our own mutes, cuts and pads are not in the
media, so they are never holes.

**Fill sources**, tried in order:

1. the track's recorded room-tone bed (`track.room_tone`, registered, audible and clean: a bed with speech throughout fails the same level and voice rows as an own-audio sample, against its own floor, and the fill moves on to comfort noise, #1216; one cough or word costs only the windows it touches and the pad uses the bed's longest quiet stretch, #2699), tiled;
2. comfort noise matched to the track's own noise under its speech;
3. never another track. Bleed is never the main audio (#945). No source reads a peer.

A track whose noise is not a floor stays silent. That means a measured noise less than
15 dB under its own speech level (`MIN_BELOW_SPEECH_DB = 15.0`, #5587, allowing untreated
bedrooms and offices with 15–28 dB SNR to fill cleanly while peer-envelope correlation and
speech-band periodicity reject foreign bleed and voice separately), or nothing to measure:
no pauses of its own and no steady hold before its gate closes.

**Comfort noise** follows telephony comfort-noise generation (CNG). The step measures
the noise the track carries under its own speech, then synthesises Gaussian noise with
that power spectrum. It reads that noise from one of two places, in order:

1. **The gate's hold.** The step reads what the gate holds open before each closure,
   after the voice fell below its threshold. A telephony encoder sends its SID frames from
   the same hangover. Closures within half a second of the voice are read whether or not
   the track has pauses of its own.
2. **The track's own room**, when no hold is measured. Some gates stay open through
   whole pauses and close long after the voice, so no closure has the voice within reach.
   The step then uses the quiet runs the room-tone sampler finds (`engines/room_tone_floor.py`,
   #1054): stretches within 10 dB of the track's floor, trimmed 150 ms from speech and
   digital silence. It needs at least 1 s of them.

**DC is never room.** A decoder can leave the open gate's audio off zero while the closed
gate is exact zero. Zoom's decoded tracks sit 6 to 8 LSB under zero (−72 to −74 dBFS), and
the offset falls toward half an LSB as the gate releases. Counted as noise, that offset
put the third draft's fill 6 to 9 dB over each lab track's room, and synthesised as noise
it became rumble under 100 Hz. So every frame and every block is measured with its own mean
removed, per channel, and the fill carries nothing under 20 Hz.

**Digital residue is never room.** A closed gate rounds a near-zero signal to ±1 LSB
before its exact zero. Zoom's does this for 20 to 37 ms before every closure, and its gate
also dips to that residue while open. A sample within 2 steps of the media's
quantization is residue. The step reads that step as the smallest nonzero sample in the
media. Each closure starts at the last sample above the residue, and a frame or block of
nothing but residue is skipped. A closure with less than one complete 5 ms block
above the residue contributes no measurement. Other measurable closures still
contribute, and an unmeasurable hold falls through to the track's own room or the
existing "no noise measured under its speech" reason. Float and lossy media have
no such step, so nothing in them counts as residue.

The hold is measured per track, never assumed. The step takes the median level of each
5 ms block going back from every closure (up to 0.5 s, and only as far as 8 closures
reach), each block's DC removed. While the gate holds open on the floor that level stays
put. Where the voice's tail begins it rises. The hold is the longest *steady run* in that
profile:

- every block within 3 dB of the quietest block so far;
- rising at most 40 dB/s (least-squares) across it. A reverberant tail decays 60 dB per
  RT60, so in a room under 1.5 s it rises faster;
- at least 15 ms long, because fewer blocks give no slope to judge;
- the voice back at least 10 dB above it further from the closure.

The blocks between the run and the closure are the gate's release: a ramp, or a codec's
quieter last frame (AAC leaves a shelf about 20 dB under the floor). They must all sit
under the run, and the release must be no longer than the run. A gate that closes on a
decaying tail with no hold has no steady run, so its holes stay silent rather than being
filled from the tail.

Both sources are read as Hann periodograms of every channel, averaged across channels.
Each pause or hold uses frames of about 20 ms, or one shorter frame zero-padded when a
hold is shorter. The fill is written to each channel at the level measured. A mono
downmix of Zoom's identical channels reads 3 dB over either, so the step never measures
one. The step keeps the periodograms within 3 dB of the median and averages them per
frequency bin. A word, a breath or a peer's bleed that a pause or a hold still carries
sits over that line, and a steady floor sits within it. The noise is synthesised once as
a seamless loop of at least 20 s (random phases, one inverse FFT), with nothing under
20 Hz. Each hole reads the loop at its own position on the media's clock, so no two holes
start on the same noise and the texture never repeats on a short cycle. The fill's level,
`gate_fill.level_db`, is the loop's level.
The noise is seeded from the lane, the fill source and the rate, never from the measured
spectrum, so a last-bit difference in the measurement does not change the noise sequence.
The spectrum still shapes the amplitude, so the level can move by a tiny fraction.

**Own audio is never touched.** The step writes one FLAC per track on the media's clock,
`artifacts/gate_fill/{track}_{digest}.flac`. It holds the fill inside each hole and
digital silence everywhere else. Inside each hole the fill fades in over its first
`gate_fill.fade_ms` (10 ms, raised cosine) and out over its last. Render sums the file
under each segment of the track's own media, before the segment's fades and mute
regions, then converts back to the media decoder's sample format. Wherever the fill is
silent, every later filter sees the samples it would see without it. Stems, play
segments and guest proxies are byte-identical outside the holes. Our mutes and
ignored-word regions silence the fill as they silence the media. Cuts drop it, and pads
have no media to fill. The fill applies only while the media keeps the size and mtime it
was measured at. A replaced recording renders without it until the step runs again.

**Undo and visibility.** The step sets `timeline.tracks[].gate_fill` (source, file, holes,
seconds filled, fill level, the measured noise under speech, fade). Undo of
`after fill_gate_holes` restores the previous fill, and the render hash follows it. The
step summary reports each track: holes, seconds filled, source and level, and the
pauses or gate holds the noise was read from, or why it was left silent.
`gate_fill.mode: off` clears every fill.

### Extracted room-tone bed

A track with no recorded bed has its fills picked from its own audio on every edit. `engines/room_tone_extract.py` (#1216) makes one such pick durable: `plan_extracted_bed` takes the longest clean stretch of the track's own original media, up to 8 s and at least 3 s, with the sampler's own checks (`CHECKS`, `_pick_sample`, every other speaker at their floor), and writes it at the media's rate to `raw/room-tone-extracted/{track}-{key}.wav`. The key hashes the track, workspace-relative source path, source SHA-256, range and `EXTRACTOR_REV`. Unchanged source audio gives the same file. Planning compares any existing file with a fresh excerpt without overwriting it. The extraction floor cache includes the source digest and bypasses held decodes, so a same-size rewrite with a preserved modification time is measured again. The file is read back with the registered-bed verdict (`_bed_verdict`) and is never registered unless it is usable. No bed is cut when the voice detector is missing, because the `voiced` row would pass silently. Processed stems, generated padding, synthetic noise and other tracks are never a source.

`RoomToneBedService.extract_room_tone_bed` registers the result with `place_extracted_room_tone` (`track.room_tone`, the `room-tone-{track}` source and `track.room_tone_origin`) in one history step, and only on a track whose bed is absent or was itself extracted from audio that has since changed. A recorded or assigned bed is never replaced (`has_bed`). An explicit Extract first fetches back every original freed to the bucket, so a freed track does not read as having no media.

Extract rejects an unknown track ID during track selection. The lower-level
planner and registration step can report `missing_track` if the track is absent
there. Extract can also report `not_dialogue_track` for a track outside dialogue
or `missing_media` when the track has no media or its file is missing. `already_extracted` keeps the existing
bed when the source and extractor still match. `source_changed` means the source
no longer matches the extraction plan at registration, so the new bed is not
registered.

A track with no clean stretch stays without a bed and the reply carries the reason (`no_quiet_run`, `too_short`, `rejected`, `gated_live`, `digital_silence`, `unreadable_file`, `voice_detector_missing`, `unsafe_path`, `access_denied`, `disk_full`). A write that fails is told apart by cause (#1216): `unsafe_path` when the bed's folder resolves outside the project (a symlinked `raw/`), `access_denied` when the operating system or ffmpeg refuses the write (`EACCES`, "Permission denied"), `disk_full` when the disk or quota is full (`ENOSPC`, `EDQUOT`, "No space left on device"), and `unreadable_file` for anything else. The split is made by `failure_cause` in `engines/room_tone_extract.py`; the reasons are never saved in the project. On a bleed-gated track the bed is part of the track render hash, so the Applied delta uses the `MIX` projection and a guest's displayed hash follows it. Source path, content digest and metadata are rechecked before registration. The stored bed digest is checked before reuse and registration. Changed bed bytes are reported as `bed_changed` without replacing or adopting them. Publishing a new canonical bed requires filesystem hard-link support; unsupported publication returns `access_denied` when the filesystem refuses the link with `EPERM` and `unreadable_file` otherwise, and leaves the project unchanged. Old extracted files stay on disk, since history refers to them. The pipeline reaches it through the `extract_room_tone_beds` step, which shares `edits/extracted_bed.register_extracted_bed` with the service and runs unless `room_tone.extract_bed` is turned off ([pipeline.md § Room-tone extraction](pipeline.md#room-tone-extraction)); the step registers on the run's private copy, so its beds land in the run's `after extract_room_tone_beds` history entry, and a registered bed wins over the pad pool in `room_tone_span`, gate fill and bleed fill. The same edit is a first-class timeline command outside the pipeline: `ExtractRoomToneBed{track_id}` and its pair `ClearExtractedRoomToneBed{track_id}` (not guest commands; by default an agent's call is held for the host), reached from the track inspector's **Room tone** row (Extract room tone / Remove extracted room tone, with a toast Undo), `extract_room_tone_bed_tool` / `clear_extracted_room_tone_bed_tool`, and `podcast track room-tone extract|clear --project P --track T`. Extract is `RoomToneBedService.extract_room_tone_bed`; Clear takes off `track.room_tone` and `room_tone_origin` only when the origin is set, so a recorded or assigned bed is never removed (`recorded_bed`; `no_bed` on a bedless track). Clear keeps the `room-tone-{track}` source entry, so a later Extract can reuse it. Fills baked into mutes keep their own copy of the bed; fills under timing holes read the track's bed live and fall back once it is gone. Each command is one History step: Undo of a Clear brings the extracted bed back, Undo of an Extract that replaced a stale bed brings that earlier bed back. A successful explicit Clear saves `track.room_tone_auto_extract_disabled`; automatic preparation skips the track until a successful explicit Extract. A failed Extract leaves that intent intact. Undo and Redo restore the bed and intent together; restoring an automatic extraction is not an explicit Clear. See [Room-tone extraction](pipeline.md#room-tone-extraction) for how to skip automatic extraction for the whole run. The track view carries `room_tone_kind` (`none`, `recorded`, `extracted`) for the inspector. The pending-preview cache key carries `render_rev` 7 for this.

A recorded bed replaces an extracted one when it lands, and a recorded or assigned bed changes only when the host asks (a later session's bed is held and the host is asked; `KeepRoomToneBed` keeps the current one, see [Recording session](recording-session.md#decision-a-recorded-room-tone-is-kept-a-new-session-asks-the-host-first)): `ReplaceRoomToneBed` (`RoomToneBedService.replace_room_tone_bed`, see [Recording session](recording-session.md#use-a-sessions-room-tone-on-request)) gives a track the bed a record session kept, in one undo step. Its refusals are `no_bed`, `bed_missing`, `bed_changed`, `already_current`, `no_track`, `missing_track` and `not_dialogue_track`; the bed is copied to a new `raw/room-tone/{session}/{participant}-{sha12}.wav` and hashed, and Undo restores the earlier bed with its bytes.

**Not covered.** A tighten mute whose `filler_pad_mode: room_tone` finds no room tone
still renders digital silence. It is our own edit, and its fill is decided by its own
setting. Pre-compression acoustic de-bleed preserves the victim track's natural room floor natively rather than inserting hard-mute fills ([§ Pre-compression hybrid acoustic de-bleed](#decision-pre-compression-hybrid-de-bleed-replaces-transcript-coupled-acoustic-bleed-gates)). A hold under 15 ms is
unmeasured, so those holes stay silent, as do AAC holds shorter than about one codec frame.
A 20 ms hold sits at the profile's resolution. Over few closures its three or four blocks
scatter as much as a slow tail rises, so the steady-run rule rejects it on some tracks
and its holes stay silent: 12 to 18 of 21 seeds measure it with 9 closures, and 19 to 20
of 21 with 39. A 30 ms hold is measured on every seed. A peer's bleed that fills most of
every hold raises the median the holds are judged against, so it is read as part of the
room. The credibility rule compares the noise with the room-tone sampler's speech level,
which is read on a mono downmix, so on identical channels the rule's margin is 27 dB
rather than 30. The sampler also picks the quiet runs the fallback reads on its own
levels, which keep the DC offset; the fill reads their spectrum with DC removed. The
render reads the fill through the same `MediaSeek` as its media (#1141), so on AAC
(`.m4a`) media too the fill lands on the samples of the exact decode it was placed on;
`test_fill_never_overlaps_speech_in_a_multi_source_render[m4a]` pins it.

### Bleed room-floor preservation

The legacy hard-mute `BleedGatePlan.fill` (`engines/bleed_fill.py`) was removed in `#5631`. The pre-compression RAW-sidechain hybrid expander (`engines/debleed_expander.py`) preserves the victim mic's natural room floor natively via `preserve_room_floor=True` so attenuated passages avoid digital-silence dropouts without synthesized fill loops.

### Evidence: comfort-noise estimators

These are one-off measurements from the first draft, on the private lab tape (three Zoom
tracks, rev 3b414c4c) and a synthetic set, not asserted by CI. They kept the decoder's DC
offset (see § Evidence: scoring harness). The prototype is under the session scratchpad.
Two kinds of truth were used:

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
short, because reverb and word tails fill its frames. The 30 dB credibility rule is the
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

`tests/test_gate_fill.py` pins the clean, residue, short-hold (30 ms), bleed (−82 dBFS),
ringing, 250 ms and AAC cases within 2 dB from 20 Hz up and 3 dB per band, with no DC. It
also pins a −8 LSB DC offset under a 150 ms hold, a residue tail and a short hold, a
dual-mono track and a track with pauses of its own. It pins the no-hold ringing case as
silent.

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

`analyze_gate_overreach` inspects `agate` effects (and compares retained words' onset, body, and tail windows in the processed stem against selected raw media on the edited timeline). It reports added onset or tail loss and wholly missing words. Missing stems or raw evidence produce `risk: unknown`; an enabled gate or de-bleed step is not evidence of safety. These measurements detect excessive attenuation, but do not prove speaker ownership or complete speech preservation when ASR omitted a word.

Reconciliation reads stems rendered from the active pre-compression de-bleed source (`artifacts/debleed/<track_id>_<hash>.wav`, or raw media when `debleed_disabled` is true or stems are absent). Timeline edits and other effects remain active.

Follow-transcript playback uses the same effective clip source path as stem rendering, so an audition window starting inside a word stays aligned with the rendered stem. Its returned transcript intervals identify caption evidence, not all audio that survives processing.

## Effect presets (source of truth)

`src/podcast_mcp/effects/presets.py::_BUILTIN_PRESETS` is the single source of
truth for effect preset definitions (`noise_reduction`, `noise_reduction_heavy`,
`noise_reduction_rnnoise`, `deess`, `gate`, `eq_presence`, `eq_clarity`,
`eq_warm`, `podcast_standard`). `get_preset` / `list_presets` /
`resolve_presets` read from there.

The `effects:` block in a pipeline defaults YAML is a **by-name overlay** on
top of the builtins, not a second place to define presets: it can add new
preset names, or override a builtin's definition, but only in a custom
`PODCAST_MCP_PIPELINE_DEFAULTS` file. Repo-tracked YAMLs
(any git-tracked YAML under `.agents/`, `config/`, `deploy/`, or `tests/fixtures/`,
listed recursively with `git ls-files`) must not redefine a builtin preset name —
`tests/test_effects_presets.py` has a parity test that enforces this and
fails CI if one drifts. The test explicitly classifies the three pipeline
defaults files (`.agents/defaults/pipeline.yaml` and the two `*_pipeline.yaml`
fixtures). A new tracked YAML with a top-level `effects:` block fails the test
until its path is classified as pipeline defaults or unrelated effects YAML;
an unrelated file is not mistaken for pipeline defaults.

`suggest_pipeline_tuning` (Analyze) resolves presets once per call
(`resolve_presets(defaults)`) and seeds its `noise_reduction` and `gate`
suggestions from them, not from reading `defaults["effects"]` directly, so its
proposed config reflects the same presets `apply_preset_to_chain` would apply.
On an `agate` gate-overreach finding it proposes `effects.gate` with the
threshold lowered by 6 dB, once per Analyze call however many tracks report
overreach (the gate chain is global): from the working set's own `effects.gate` if
present, otherwise from the resolved `gate` preset. This happens even when the
base config's `effects` has no `gate` key, which is now the default because the
repo `effects:` overlay is empty. The proposed config is a per-project working
set, not a repo-tracked defaults YAML, so carrying a `gate` entry there does
not violate the no-redefine rule above.
Transcript-gate findings instead recommend reviewing the acoustic plan and speech
boundaries. They do not introduce or adjust a noise-gate threshold. A report with
both kinds still adjusts the noise gate once for its own findings.

Analyze's `digital_silence` check streams `engines.asr_silence.peak_envelope`, a per-10 ms
peak envelope, and flags a dialogue track whose source audio is mostly digital silence
(`DIGITAL_SILENCE_VAD_FRACTION`, half) as a likely gated stem worth transcribing with VAD on.
A block is digital silence when its peak is within `DIGITAL_SILENCE_LSB` (2) quantization
steps of zero at the file's own bit depth (`digital_silence_peak`): an integer-PCM WAV's
sample width, else 24-bit, so only a gate's zeros (and a step of dither) count outside a WAV.
The threshold belongs to the file, not to a level, so the same recording at +12 to -36 dB
gives the same fraction and the same VAD decision (#1381), and a quiet ungated room never
reads as a gate. A 16-bit file whose room is itself a step or two wide (below about -90 dBFS)
is quantized to near zero, and reads as silent for that reason. The fraction needs no noise
floor, so it does not use `TrackRmsCache`; the silence filter's floor is a separate question
([transcript reconcile](transcript-reconcile.md)).

Lab evidence (2026-10-13, ingested 16-bit tracks, the same recording at five gains): the
old fixed -60 dBFS peak read Caleb (ungated) at 0.22 at +12 dB and 0.64 at -36 dB, and the
gated Audra and Lana at 0.81-0.89. The file-derived threshold reads each track at one value
at every gain: Caleb 0.11, Audra 0.73, Lana 0.73 (24-bit copies; the 16-bit originals read
0.15, 0.78 and 0.77). The stricter definition moves a gated track below the old 0.8 line, so
the VAD fraction is half.

## Automatic cleanup bypass

For fresh dialogue tracks with no effects, the default Prepare cleanup
(`clean_audio` and `compress_tracks`) leaves an objectively low-noise recording
unfiltered and uncompressed. The summary names the tracks left unchanged;
`balance_tracks` still measures their loudness and applies its separate scalar.
A track whose source is uncertain continues through normal cleanup. This is
conservative source evidence, not a declaration that every possible audible
defect is absent.

- Both stages use the same source decision: each contiguous diagnostic window
  must show actual room and voice above digital silence, with room at least 35 dB
  under its local voice. This is the existing Analyze noise-floor offset, with
  the 10 ms level-profile statistics and the same mains-hum ratio detector.
  Windows are two seconds (the existing hum detector's minimum). A shorter
  final tail must also independently show enough room/voice evidence (the existing
  level profile requires at least half a second of live frames); it joins the
  preceding window only for the hum check. Sources shorter than two seconds or
  with insufficient tail evidence cannot prove clean.
- Digital silence (at the source bit depth), no live contrast, nonfinite PCM,
  an elevated local noise floor, or detected hum disqualifies the bypass. For
  candidates that pass every window, FFmpeg astats must also show a source noise
  floor at least 35 dB below the measured source voice, and no clipping by the
  existing peak and flat-crest checks. Missing statistics count as uncertainty.
- The evidence is from a single raw mono recording. Stereo, additional audio
  streams, missing or unreadable media, a different clip source, a transcript
  gate or an active source-gate fill with measured holes do not qualify. An empty
  or stale fill record alone does not establish a gate on the current media. Existing nonempty processing chains (including bypassed
  effects and explicit presets) and non-default compression settings retain the
  established pipeline behavior; the automatic decision never removes earlier
  filters. The steps still use their existing compressor replacement semantics;
  use a custom setting, explicit effect, or skip the appropriate step to take
  control. No new persisted setting or clean-source marker is written.
- PCM is streamed in bounded chunks with a window lookahead; only compact 10 ms
  level statistics are retained for the source profile. A process-local bounded
  file-revision cache shares positive evidence between the two steps. Changed
  media requires a new scan. Both steps report source quality progress and check
  for cancellation between tracks and diagnostic windows.

The relative criteria preserve a pure gain-only change at adequate recording
precision. Quantized recoding can change the measured floor or hide it entirely;
a borderline source then retains cleanup rather than assuming cleanliness.
The bypass does not change explicit denoising or gate presets, gate-hole fill,
bleed handling, mastering or mix headroom protection.

## Dynamics and cleanup calibration (`engines/dynamics_calibration.py`)

Cleanup and dynamics parameters are calibrated to each track's `LevelProfile` and
speaker pitch (`f0_p10_hz`) rather than fixed dBFS/Hz constants, with bounds read
from `engines/effect_filters.py`:

- **`acompressor` `makeup_db`** (`engines/effect_filters.py`): validated in
  `[0, 36]` dB and converted to FFmpeg's linear gain parameter
  `min(64.0, max(1.0, 10 ** (makeup_db / 20)))` (`:makeup=` omitted when `0`).
- **Level-invariant compression** (`calibrated_compressor_params`): when
  `compress_tracks` runs with the shipped default `compression.threshold_db`,
  the threshold is set relative to `LevelProfile.loud_db`
  (`loud_db - min(12, 3.0 / (1 - 1/ratio))`, clamped to `[-60, 0]` dB) so quiet
  dynamic mics (`-30 LUFS`) and hot condensers (`-12 LUFS`) receive matching
  `3–6 dB` peak gain reduction and crest factor. Explicit `compression.threshold_db`
  overrides are honored verbatim.
- **F0-adaptive highpass** (`calibrated_highpass_hz`): `clean_audio` sets HPF to
  `round(clamp(0.78 * f0_p10_hz, 58, 110))` Hz (80 Hz fallback when unvoiced or
  unavailable), reading cached `ProsodyProfile` `f0.p10_hz` first with a streamed
  pure-numpy YIN fallback (`edits.prosody_profile.track_f0_p10_hz`). This keeps a
  75 Hz baritone fundamental under 1.5 dB attenuation while attenuating 60 Hz
  rumble under higher voices by >10 dB.
- **Level-calibrated gate and clean-room NR guard** (`calibrated_gate_params`,
  `calibrated_denoise_params`): `agate` sits 6 dB above `room_db` and stays at
  least 12 dB under `voice_db` (omitted when contrast is insufficient so quiet
  words are never chopped). `afftdn` sets `nf` to `room_db` clamped to `[-80, -20]`
  and is skipped completely when `voice_db - room_db > 35 dB` (`NOISE_FLOOR_UNDER_VOICE_DB`)
  to avoid spectral artifacts on clean rooms. A built-in preset that is added to a track
  (`EffectsService.add_effect`) gets the same levels through
  `effects.presets.calibrate_preset_specs`, and is refused with the reason when it would
  only harm (`effect_would_harm`). As in Prepare, a level that somebody changed stays, in a
  preset from the `effects:` config too. After a `loudnorm` the preset keeps its own levels,
  which are made for that loudness.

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
multitrack bleed gate, gate-hole fill, mastering or transcript-guided edits.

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
denoiser), often a real upgrade for room noise/HVAC hiss/fan noise that `afftdn`'s
spectral-subtraction approach handles less gracefully. The effect resamples its input to
48 kHz in float (`aformat=sample_fmts=fltp:sample_rates=48000`, so filters before it stay
float and are not moved to integer) and then pads it to whole 480-sample frames with
silence, so repeated renders are identical; the model's response to that padded block is a silent or near-silent tail
(about -66 dBFS on some builds), never a burst.

A full timeline stem can keep the padded tail. The stem freshness check tolerates
that extra time, and a timeline window is cropped to its requested length on the
render grid. The guest source-proxy manifest measures the rendered duration
before setting the chunk count and the final chunk's extent.
Needs a one-time model fetch:

```bash
podcast bootstrap --component rnnoise   # downloads GregorR/rnnoise-models' somnolent-hogwash.rnnn
podcast edit apply-preset --project ... --track host --preset noise_reduction_rnnoise
```

`podcast doctor` reports whether the model is already bootstrapped. Override the
model path with `PODCAST_MCP_RNNOISE_MODEL`, or pass `{"model": "/path/to/x.rnnn"}`
as the effect params to use a different one of `GregorR/rnnoise-models`'s presets
(general/voice/speech × general/recording noise).

## Silero-VAD breath detection (opt-in)

`edits/breath_detect.py` defaults to a level-band heuristic to locate breath sounds
adjacent to a cut: 10 ms frames that sit at least 9.5 dB above the track's room tone
and 7–40 dB below its speech level, both read as the 10th and 90th percentiles of the
live frames in 5 s of kept audio on each side of the cut (`level_profile`,
`breath_level_band`). Nothing about the band is absolute, so a quiet −48 dBFS breath
over a −70 dBFS floor and a −26 dBFS breath under −15 dBFS speech are both in band,
while a noise-gated track with no live audio near the cut yields no band and no
breath. Setting `tighten.breath_handling.vad_backend: silero` in
[`.agents/defaults/pipeline.yaml`](../.agents/defaults/pipeline.yaml) switches to
[`engines/vad_silero.py`](../src/podcast_mcp/engines/vad_silero.py), which looks for
a breath as a *dip* in Silero VAD speech-probability (breaths are voiced-adjacent
noise: low-but-nonzero probability, distinguishable from true silence near 0 and full
speech near 1).

This has **zero extra install cost**: the ONNX model and `onnxruntime` are already
bundled inside `faster-whisper` (a core dependency, used for its own `vad_filter`
option), so there's nothing to download or declare as an optional dependency —
`podcast doctor` reports whether it is available. Falls back to
the heuristic automatically if `onnxruntime`/the model are unavailable, or if
detection is requested at a sample rate other than 16kHz (Silero's fixed contract).

The probability band (`0.05`–`0.5` in `_find_breath_in_window_silero`) is a starting
point, not a tuned constant — like the other thresholds in
[podcast-tighten-dialogue](../.agents/skills/podcast-tighten-dialogue/SKILL.md#tuning),
tune it by ear against real recordings before switching the default away from
`heuristic`.

The same sample-window classifiers reject breath-shaped acoustic gap filler
candidates. Configure `tighten.acoustic_gap_filler.vad_backend` separately; its
default remains `heuristic`. Classification is confined to each proposed run.
The level classifier compares a run with short, audible windows inside both
flanking transcript words; it abstains and leaves the run for review when
either speech reference is missing or below the active audibility floor, and
with no room-tone measurement its band is bounded by that speech level alone.
For an acoustic candidate in the heuristic breath band, 60 ms hum-guarded YIN
voicing probes (`util/voicing.py`, 50–500 Hz) every 10 ms also keep clearly
periodic speech-like runs reviewable; weakly periodic broadband breath-like runs
may be rejected.
Silero does not require that level reference. Model lookup happens once per
classification, and model or inference failures fall back to the level heuristic.

With either backend, a run only counts as a breath when the same YIN voicing sweep
finds no probe at or above 0.55 confidence (`1 - cmndf_min`) over the
run and, for adjacent-cut co-removal, over everything between the run and the
cut edge, and when the track-calibrated sibilant classifier (`edits/sibilant.py`,
measuring the `[2.5–8 kHz] / [0.1–2.5 kHz]` band ratio, spectral centroid, and
spectral perplexity calibrated from aligned sibilant words on `TrackAudioCache`
with an uncalibrated fallback) does not classify the run, or separately that gap,
as a sibilant (`/ʃ/`, `/s/`, `/z/`, `/tʃ/`). The
heuristic always probes only frames that reach the band floor, and so does
Silero for adjacent-cut co-removal (#828): on the lab tape room tone 40 dB
under the speech level scores 0.6–0.8 on the same sweep, and it is not speech
to protect (#814). A breath is unvoiced noise, and a level band
or a VAD probability dip alone selects the quieter frames of ordinary speech in
a loud window. This applies to adjacent-cut breath co-removal as well as to
acoustic candidates (#798), so a cut is never extended over a voiced run; the
next quieter run in the window is tried instead. For adjacent-cut co-removal
the kept transcript words are also handed to the classifier as keep-out spans:
a frame inside one is never breath and the stretch between a run and the cut
may not touch one, because the search windows lie inside the neighbouring word
whenever a cut edge abuts it (a word the cut removes at least half of is not
kept). A run that continues a kept word on its far side without the level first
falling to the band floor is that word's decay or onset and is rejected too, so
a low fricative onset or a voiced tail whose probes stay under
0.55 cannot be co-removed; both backends scan the whole 5 s of flanking audio
for that walk through the shared `_breath_run_predicate` (#828, previously
heuristic-only). And no frame between the run and the cut may
exceed the band ceiling (speech level −7 dB): vocal fry has pulses at speech
level below the 50–500 Hz YIN band, so level, not pitch, is what
separates it from a breath. This ceiling and the kept-word walk apply only to
adjacent-cut co-removal, where a cut edge gives the gap and the far side their
meaning; the acoustic-gap-filler candidate path above has neither, and Silero
there still skips the level reference. Tune against real recordings by ear
before changing either default.

## Agent audition context (v2)

Default `audition_context_tool` (`detail=summary`) runs **windowed** astats/hum on
the span (same numbers as `audio_diagnostics_tool` with a window) and emits
`hum_in_window` / `clipping_in_window` in `hypotheses[]` when the window is at most
60s. Longer windows emit `dsp_unavailable` instead of a full-file FFT. It does not
attach PNGs. Windowed extract uses a fresh timeline stem or one continuous
run of a selected recording on the current lane. Gaps, overlaps, recording
switches and source-clock jumps need a fresh stem. Host visual word bounds
require a proven extract covering the whole plot window. Legacy clipless
stems can still supply diagnostics when their word clock is unknown.

Host `full` and `visual` detail also report [speech-activity frames](nl-editing.md#editing-mcp-tools).
They measure mono RMS and Silero detector decisions on the current processed
stem, using complete 32 ms frames within the requested timeline window. When
that stem is missing or stale, the activity report gives its unavailable reason.

Three checks make the context an agent's ears at edit boundaries (#775):

- **`speech_crosses_cut`** — for every splice whose join instant lies in the window
  (`clips_ops.splice_joins`, on every dialogue track), `edits/join_speech.py` reads
  the raw source around each clip edge (1.0 s of removed audio, 0.4 s kept) at 16 kHz,
  frames it (20 ms / 10 ms hop), calls a frame speech when it sits within 25 dB of the
  window's loud frames (95th percentile) and above -50 dBFS, bridges 30 ms dips, and
  requires the run through the edge to be periodic (`util.voicing.yin_frame` over
  50–500 Hz with mains-hum rejection, like the acoustic-gap detector) so a cut breath is not flagged. A clip
  that starts inside such a run for at least 100 ms is a **clipped onset**; a clip
  that ends inside one is a **clipped tail**; runs shorter than 40 ms on the removed
  side are ignored, and a run that dies within 100 ms inside the clip is a remnant,
  not a phrase. Evidence: `voice_edge_source_sec`, `removed_ms`,
  `suggested_source_sec` (60 ms of air before the voice edge), kept/removed levels,
  the transcript words either side of the cut and `asr_disagrees` (no word covers
  the cut although the voice does). This is why the check works from audio energy
  and not word times: Whisper placed the lab's `Um,` 490 ms after the voice onset,
  the forced aligner 850 ms after it. `evidence.session_join` says whether every
  dialogue track has a clip edge at that instant (a ripple) or only this track (a
  punch), and `evidence.fix` is the one command that restores the audio without
  desyncing the episode: `trim_clip_edge_tool(clip_id, edge, source_sec, mode)`, with
  `mode=ripple` at a session join (every track's edge moves with it) and `mode=gap` on a
  track-local edge (only that edge moves). A ripple trim always moves every dialogue
  track, so no trim leaves one track out of step (see `clip_skew`). The other fix is
  `suggest_handoff_cut_tool` to move the cut to a silence. The suggestion is proven
  before it is offered (#1746): `edits/trim_suggestion.py` runs the same audio checks
  that `trim_clip_edge_tool` runs, on the edge as suggested and then with a little more
  air (up to 160 ms) when the check holds it, and `evidence.fix` carries the first edge
  that passes. `evidence.fix_check` says `passes` (with `nudged_ms` when the edge moved),
  `held` (no edge passes; `held` lists the check's reasons, and the meaning text says to
  listen, then apply with `override_audio_checks=true` or move the cut) or `unchecked`
  (the audio could not be read; the suggestion is the unproven voice edge).
- **`echo_risk`** — `engines/bleed_echo.py` profiles every directed pair of dialogue
  mics over up to 600 s of **fresh** timeline stems centred on the window (the audio
  the listener hears, one clock for every track). Each stem is read at its own voice
  level (`LevelProfile.voice_gain`). In 50 ms frames where speaker A is within 25 dB of
  its voice level and mic B is open (within 45 dB of its own; on the lab tape, whose median
  voice level is −15.3 dBFS, about -40 and -60 dBFS), the
  normalised cross-correlation peak over ±40 ms marks B as carrying a copy of A when
  it reaches 0.25. When enough of those co-open frames also have A at least 6 dB louder
  on the voice-normalized levels, only that quieter-bleed subset scores; otherwise every
  co-open frame scores. Observation and each null shift use that same frame population.
  The copies' lags are clustered in half-millisecond bins and the
  copies within ±1.5 ms of the most common lag are the *consistent* ones. Two recorders'
  clocks run apart by 50 to 100 ppm, which spreads one path's lag over 30 to 60 ms in
  600 s, so the lags are also taken back by every drift line up to `max_drift_ppm` (150)
  and clustered the same way; the line that holds the most copies (its slope refitted
  through them) replaces the steady lag when its count is less probable under a null
  searched the same way than the steady count is under the steady null. The profile then
  reports `drift_ppm` (its slope refitted as the median slope across the kept copies, so a
  few chance copies can't lever it), `lag_ms` at `lag_at_sec` (the consistent copies' median
  time; `null` for a steady lag), and reads the level along the line (#5589). Chance
  peaks between independent voices also cluster near 0 ms (full overlap gives the
  normalised correlation its largest variance at small lags), which is where a
  same-room path sits, so every pair is scored against its own **null**: the same
  two mics with B shifted by ±7.3, ±13.1, ±23.3 and ±31.7 s (independent by
  construction), sampled on up to 400 dominated frames per shift and pooled into one
  consistent-copy rate per dominated frame. A pair is `echo_risk` when it has at
  least 20 copy frames, at least 12 consistent ones, its consistent count is
  improbable under the null (one-sided binomial tail `p_value` ≤ `null_p_max`,
  0.001, exact in log space) and its rate is at least `null_margin` (1.5×) the null,
  so a long span cannot flag a small excess. That is the test `audition_context_tool`
  uses (`echo_profiles`). `echo_risk_pairs` (reconcile) then drops a co-open fallback
  reverse when the other direction holds; the quieter-source fallback stays when it is
  the only risk; both-ways voice-dom and both-ways fallback stay.
  Measured on the lab tape: the same-room
  pair audra→caleb has p ≤ 1.4e-6 on every 600 s span of the unedited run (ratios
  2.4 to 5.9) and p = 1.2e-24 on the 220 s agent timeline; the best remote pair with
  the count floors met is caleb→lana at 100–700 s, ratio 1.83, p = 0.035; 16
  time-shifted audra/caleb controls reach at most ratio 1.92, p ≥ 0.039; six
  synthetic cases (independent harmonic voices, an open noise floor, same-pitch
  voices, delayed copies at -15 and -24 dB) all classify correctly. A stationary periodic voice correlates with itself
  at any shift, but at lags spread over its period multiples, so the null rises with
  it and the one-lag cluster is what a real acoustic path adds. Evidence carries the
  pair, `lag_ms` (positive = B lags A), `level_db` (B relative to A), the frame
  counts, `copy_rate` / `consistent_rate`, `null_copy_rate` / `null_consistent_rate`
  and `null_runs`, the thresholds, the analysed span and the strongest `examples`
  (timeline seconds); `suggested_listen` composes the pair at the first example. A
  stale or missing stem skips the pair and adds `echo_check_needs_fresh_stems` to
  `limits` (`stale_render` already says to render first). Profiles are cached
  in-process by stem `file_revision`. One summed correlation function over all
  co-open frames was measured and rejected: on the lab tape it did not separate the
  same-room pair from the remote one. Act on it by listening to the compose entry
  or reading the per-pair evidence, then gate the bleed mic to its own words
  ([podcast-mute-bleed](../.agents/skills/podcast-mute-bleed/SKILL.md)) or fix mic
  placement for the next session; never gate a track on the code alone. Reconcile
  uses that post-filtered set on its own RMS caches (`TrackRmsCacheSet.echo_pairs`, over
  `echo_risk_pairs`) to tag acoustic `bleed` at all and to pick the source mic on a
  flagged pair ([transcript-reconcile.md](transcript-reconcile.md#bleed-pairs-the-source-wins-by-lag-not-by-loudness-774));
  precorrect's cross-track sync judges only pairs it flags.
  `lag_ms` is the acoustic path inside ±40 ms; where the bleed mic's ASR copy lands
  relative to the source's own words is a separate, transcript-side lag, −150 ms on
  the lab tape because the co-host's stream reaches the recording host over the
  network after her voice reached his mic.
- **`clip_skew`** — `clip_skew.pairs[]` has always carried `source_delta_sec` (the
  two tracks' source clocks at the window mid); that alone is not desync, because
  tracks aligned with different offsets differ by design and a track-local punch
  keeps later clips in place. Each track's shift at mid (timeline minus source) is
  now compared with its own first clip's shift (its alignment); a session ripple
  moves every track alike and a punch moves none, so a pair whose shifts moved apart
  by more than `skew_warn_sec` (50 ms) was rippled on one track only. Such a pair is
  `skewed`, with `skew_sec`, a `clip_skew.warnings[]` line and a `clip_skew`
  hypothesis (the host's `history_undo`, or a `trim_clip_edge_tool` ripple trim of the join).

`util.voicing.yin_frame(..., interior=True)` requires the YIN CMNDF dip to be a
strict interior local minimum (replacing raw `util.dsp.autocorr_peak(..., interior=True)`).
Low-frequency room noise lacks an interior dip and mains hum (50/60 + 100/120 Hz) lacks
speech-band harmonics above 250 Hz, so neither reads as a voice; a periodic vocal signal
has a real dip. The peer speech guard uses it (`voiced_runs.carries_speech_pitch`) to tell a
peer's quiet room from a remark when the owner's bleed fills its reference
([filler-cut-quality.md § Peer speech guard](filler-cut-quality.md#peer-speech-guard));
the default stays unchanged for the voiced runs tighten reads.

`clipping_in_window` ignores `flat_factor` below a -20 dBFS peak
(`CLIPPING_MIN_PEAK_DB`), see [Objective health stats](#objective-health-stats-ffmpegengineastats).

The owner golden-ear harness requests this context without track DSP so its
captions and timing cannot be mistaken for measurements of a proposed cut. It
measures the two rendered A/B WAVs directly instead, with owner-only waveform
PNGs and per-side errors in `key.json`; see [filler-cut-quality.md](filler-cut-quality.md#golden-ear-protocol).

The host `detail=visual` PNGs show timeline-second ticks and a key for the
plotted word, comment, pending edit, and hypothesis markers. The key names each
plotted event by its ID when present. The full `events[]` list supplies `t` in
timeline seconds and `x` relative to the plot width. Read the spectrogram for
audio degradation. If FFmpeg lacks XBIN support, the tool keeps the colored
event markers and sets `annotate_error` to `PlotAnnotationUnavailableError`.
If composition fails, it keeps the original plot and reports `annotate_error`.

The payload stays a briefing, not a kitchen sink: no LUFS, join scores, or per-word
bleed maps in the same JSON (call those tools; the two boundary checks above are the
exception because they are what a blind editor cannot infer from captions). No extra MOS. No stacked mix PNG (the
engine already has `render_stacked_showwavespic` for alignment audit). No
hypothetical FX graph without mutating the project. Share guests do not get
host `audition_context_tool` / `play_compose_tool` — see
[host-online-relay.md](host-online-relay.md) (`guest_audition_context` is the
review-window twin on live links; pinned Viewer and Commenter links are refused with `frozen_review_view`).

## Late-start audio (#2175)

Source time 0 is the first audio stream's first sample, the clock
every whole-file decode, ASR window, waveform and transcript already uses. A file whose audio starts
late in its container (video first, or `-itsoffset`) reports that lead as `AudioProbe.audio_start_sec`,
zero at or below `_AUDIO_START_GAP_SEC` (0.02 s) so codec priming never counts. Above the gate the
lead is the first decoded frame's pts (one extra `ffprobe`), because a packet pts includes AAC priming
the decoder drops. The length is measured from the applied lead, so a file at or below the gate keeps
its container-clock extent. ffmpeg's `-ss` and
`atrim` count from the container start, so `MediaSeek.at(start_sec, lead_sec)` adds the lead on the
way in. Every windowed read of a media file passes `FFmpegEngine.audio_start_sec(path)`, which reads
the shared `probe_media` cache. A WAV, a fill or a native decode starts at its audio and passes 0.
`tests/test_timebase_guards.py` and `tests/test_late_start_clock.py` keep a call from omitting it. ffmpeg rebases an audio-only read of MPEG transport and program streams (`mpegts`, `mpeg`) to pts 0 while input `-ss` keeps the container clock, so no lead is right for both. `probe` sets `rebases_audio_reads` (and `duration_estimated`) when such a file's audio starts above the gate. Ingest refuses it, and `audio_start_sec` raises `invalid_audio` so no read of an already-saved source lands on a misplaced clock.

A project saved before this ingest check can still open and list its saved clips
with `podcast edit list-clips`. That listing reads saved geometry. To restore
audio operations for a refused recording, re-encode the original recording and
add the re-encoded file as a track so Studio can measure its audio extent.

### Audio extent admission

When a cut's completed-effect check encounters a late-start MPEG recording already
saved in a project, the cut stays unapplied with `cut_scope_changed`. The host
message says to re-encode the recording and re-add it as a track. The recording
may be anywhere in the checked audio, so the message does not attribute the
failure to each held cut's track. Other unreadable audio keeps the generic
audio-review message. A guest reads one plain sentence per held cut, naming whose cut it is, where, and why it was not applied (`edits/source_removals.py:PLAIN_HOLD_REASONS`), then "Nothing was changed." and one next step the guest can take (`edits/source_removals.py:HOLD_NEXT_STEPS`: try a slightly different range, select it again, try again in a moment (only for a check that could not run), or leave a comment for the host; holds that call for different steps, speaker bleed and another speaker's speech among them, get "Leave a comment for the host."). It carries no path and no engineering term. A range cut with no pending edit, such as the timeline cut or a clip-edge trim, names the selected speakers and start in that sentence. A held row in an Approve reply reads a plain sentence per hold code, and an unmapped code reads "it could not be applied" (`edits/source_removals.py:guest_hold_reason`). The fixed `cut_scope_changed` message ("That edit was not applied. Nothing was changed. Select it again to try another cut, or leave a comment for the host.") stays only as the fallback when the sentence would name a host path.
The diagnostic does not change cut policy or audio-check override eligibility.

`FFmpegEngine.probe` reports the selected first audio stream's length, counted from its first sample, as `duration_sec`, and the lead between the container origin and that first sample as `audio_start_sec` (see [Late-start audio](#late-start-audio-2175)). A late audio start no longer lengthens the extent. `AudioProbe.duration_estimated` describes endpoint uncertainty. Multiple streams alone do not imply uncertainty.

`AudioProbe.require_duration_sec()` rejects uncertain, nonpositive, non-finite, and missing-audio results before source and media duration writes, source edits, or implicit full-span render bounds. Pipeline ingest preflights every track before metadata updates or dialogue clip creation. Strip silence admits the extent of each recording it reads before it changes clips. Full-track and segment renderers admit implicit clip extent before rendering. These boundaries return `invalid_audio` without changing project state or existing output. Upload finalization additionally caps known extents at seven days and removes rejected files. A late-start MPEG-TS, M2TS or MPEG-PS upload is refused with `LATE_MPEG_AUDIO_MESSAGE`, which says to re-encode it, to the host; a guest sees the generic "not a playable audio file" copy. Any other probe failure, including a probe timeout, keeps that generic text. A probe that cannot start because the host has no media tools (`SpawnUnavailableError`, such as iOS before its in-process backend is installed) is not an unplayable file: the upload is removed and refused with `media_tools_unavailable` (`host_platform.MEDIA_UNAVAILABLE`), and the engine sites that degrade on a failed run (loudness, level and alignment audits, overlay diagnostics) log a warning and degrade the same way when their own run is refused (a media probe that fails earlier in the same call still reports `invalid_audio`, as before), while the render-rate and pending-preview sites map it to their existing coded errors.

The initial metadata probe and first decoded frame probe each have a 120-second child-process timeout. Metadata timeout raises `subprocess.TimeoutExpired` before metadata parsing or packet recovery. These limits apply to each child operation, not to the total probe or service call.

Packet recovery scans Ogg, MPEG-TS, and other containers whose declarations cannot establish extent. It reads bounded records under one 120-second deadline, discards stderr, and kills and reaps the child on incomplete scans. Backward or repeated timestamps remain uncertain. A complete scan can verify a bitrate-derived estimate. `audio_duration_sec` remains available for PCM shortfall checks unless bitrate estimation invalidates it. Declaration consumers require exactly one audio stream and known extent.

## Not yet implemented (see `ROADMAP.md`)

- Applying the same Silero VAD signal to the pause-floor logic in
  [`edits/tighten/`](../src/podcast_mcp/edits/tighten/) (breath detection is done;
  filler/pause detection still uses the RMS heuristic only).
- Recording MOS / non-intrusive quality scoring in `engines/audio_audit.py`
  (see `ROADMAP.md`).
- Kitchen-sink audition payload, extra MOS, hypothetical FX A/B without mutate,
  share-host context parity, and stacked mix PNGs in `audition_context` visuals.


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

1. **Stage 1 (coherent spectral cancellation):** Multi-tap frequency-domain Wiener/NLMS subtraction on coherent same-room pairs (`<= 30 ms` lag) cancels simultaneous crosstalk with pure linear subtraction during overlap and gentle 2D-smoothed Ephraim-Malah peer-only post-filtering (`postfilter_beta=0.85`, capped at 16 dB) plus power-domain diffuse cancellation (up to 32 dB) with fast asymmetric AGC gain tracking (`alpha_sq` up to `[0.12, 8.0]`) (#5695).
2. **Stage 2 (RAW-sidechain lag-compensated expander):** Driven by pre-Stage-1 gain-invariant sidechains (`LevelProfile`), adaptive local bleed-to-peer ratio tracking, wideband modulation burst cues, two-timescale (60 ms / 200 ms) similarity with surge protection, and power-domain overlap protection pulls residual same-room or remote high-lag (up to ±500 ms) peer-only tails down toward the victim's natural room floor (`max_attenuation_db=42.0`, `attack_ms=8.0`, `release_ms=200.0`, `open_lookahead_ms=15.0`, `peer_hold_ms=150.0/160.0`, `own_protect_margin_db=6.5`, `soft_knee_db=4.5`, double-talk retention `retention_engage_percentile=20.0`, `retention_mid_gain_db=-3.5`, `retention_span_db=1.5`) with zero digital-silence dropouts.
3. **Stage 3 (post-ASR off-speaker room-tone replacement, `engines/debleed_roomtone.py`):** Once reconciled per-track transcripts exist (in Pass 2 `debleed_tracks` or direct `debleed_tracks_tool` runs after `reconcile_transcript`), confirmed multi-second stretches (`>= 2.0 s`) where a peer speaks uninterruptedly, the victim has zero non-suppressed active words, and uncorrelated acoustic energy is low (preserving victim laughs, breaths, and un-transcribed backchannels) crossfade smoothly (40 ms raised cosine) into the track's verified `room_tone` bed (or clean quiet stretch; silence for digitally-gated tracks) under strict J1 gain invariance.

   Stages 1 and 2 share one analysis of each block's raw audio (`resolve_block_evidence` in `engines/debleed_similarity.py`): every coherent pair of live tracks is compared once, and a pair whose direction does not allow bleed is left untouched by both stages.

   When the victim talks over the peer (double-talk), Stage 2 stands aside for the whole run rather than frame by frame, the way echo suppressors and gain-sharing automixers do (#5695, `engines/debleed_doubletalk.py`). Evidence is the similarity stage's own-speech vote plus how little Stage 1 removed from a frame well above the room floor; runs need 120 ms of it, open 100 ms early for quiet onsets and hold 400 ms through pauses inside a sentence, and inside a run Stage 2 may duck at most 1.5 dB, applied after gain smoothing so the expander's release cannot hold the first word down. On codec bleed 10 dB down the guest's words went from about 6 dB down on average (words 24 dB down) to under 2 dB, with the host's own turn cleaned as before. The Stage 1 vote counts only on pairs Stage 1 reports cutting by 3 dB or more, and only when the bleed-only tail shows it (20th-percentile retention while the peer talks of -4.5 dB or lower; a percentile, not the median, so a guest who talks over most of the host's turn keeps the vote). On a pair Stage 1 skipped every frame keeps its level and would otherwise read as the victim talking. The floor rises over 10 ms instead of in one hop, so it does not step up audibly on the host's bleed just before a word. Known trade: a bleed surge as loud as the host's own mic for over 120 ms reads as double-talk and is left to Stage 1.
   The codec (envelope) coupling search that decides whether a pair has bleed at all is measured only over frames where the peer talks and is not out-shouted by the victim (#5695). Over the whole track the victim's own turns swamped the envelope of a quiet codec copy, so ordinary Zoom bleed 10 to 24 dB under the host was never found; it is now found and cut by 15 to 25 dB with the guest's own turn untouched. A codec copy smears its envelope across neighbouring 10 ms frames, so when two adjacent lags score within 1% the one nearer zero wins: a frame too late cost Stage 2 about 6 dB of cleanup. This tie-break applies only within 30 ms of zero, so remote lags keep their peak. The envelope score keeps its sign: a victim that gets quieter whenever the peer talks (a ducked or gated noise floor) is anti-correlated, which is not bleed. Quiet bleed (17 dB down or more) under long stretches of crosstalk can still go unfound.

Prepare and apply: `prepare_project_debleed` (`engines/debleed_plan.py`) runs the stages with no project lock and fills a cache: WAVs under `artifacts/debleed/`, then `plan_<cfg_hash>.json` last. When a usable plan for the live `cfg_hash` already exists and the run is not forced, it skips the stages. `apply_prepared_debleed` sets `Track.debleed` on every live track from the plan for the live `cfg_hash`, and reports a de-bled track `cached` only when the run is not forced and every live track already carries what the plan says. It refuses with `debleed_stale` when no plan matches, or when a plan entry's WAV is missing or the entry does not name its own WAV and inputs. A recording that changes while the stages run is refused the same way and nothing is written. `run_project_debleed` runs both. Studio's held approval runs them in a `debleed` job, which prepares once more, without `force`, when the commit is stale but what a person set (`authored_digest`) is unchanged, as when only reconcile moved the plan key.

A run made while at least two tracks have matching transcripts that are not yet reconciled writes `artifacts/debleed/hybrid_stage.f32` after its WAVs: the float32 output of Stages 1 and 2 for every live track, with the pair couplings and regime (`engines/debleed_stage.py`). The run after reconcile reads it where it is, without copying it, and skips Stages 1 and 2, with the same output bytes. It is used only when the recordings, their start samples, the settings, the track set, `DEBLEED_ENGINE_REV`, the FFmpeg build and the NumPy version are unchanged and the file is whole; words, suppression and room-tone beds may change. Otherwise, and with `force`, the run is a full one. A prepare deletes the file when no later room-tone run is expected. Without `force`, a file that is damaged, unreadable or made from other inputs is deleted before the full run. A good file survives a run that fails or is cancelled, for the retry, including a reusing run refused by the disk estimate below. A read error after the digest passed ends that run; the file stays, and the next run checks it again. Each track's raw decode is freed once its output WAV is written, and with no stage to keep so is its processed audio. Storing it is optional and happens after the WAVs: the coupling copies are freed first, and the file is written only when the free space then covers what the room-tone run will ask for, the plan file and a rounding margin (and at least one track of the file), so keeping the stage does not by itself leave that run short. A track held in scratch is freed as soon as it is written. A track held in RAM (a timeline of at most 1.25 × `block_sec`, 30 s by default, or `block_sec` 0 or less) frees no disk, so its full size in the file is required on top. With less space, or on a write error, nothing is kept and the run succeeds.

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

**De-bleed memory and disk (#6501).** Full-length audio is never held in memory; memory still grows by about 7 to 13 MB per episode minute (measured before the analysis threads). `run_debleed_dsp` decodes each raw track with `stream_mono_f32` into an unbuffered temporary file (`engines/debleed_samples.SampleScratch`, in `artifacts/debleed`, never a memory map), keeps the processed audio and each track's 8 kHz coupling copy there too, and every kernel reads it through `Samples` slices. The overlap-add, couplings, pair directions, room-tone replacement and WAV writes work in chunks, and the block loop holds one block plus a one-block tail. Output is unchanged. That growth comes from per 5 ms frame scalars and the two 24-band matrices of one pair at a time; the threaded couplings and directions hold up to four pairs at once, and the room-tone plans up to four victims ([analysis threads](#de-bleed-child-processes)). Disk is the cost, on the volume that holds the project: at 48 kHz about 1.5 GB of scratch plus 0.35 GB of output WAV per track-hour, 1.8 GB in all (22 GB for 3 h of 4 tracks). The stored stage takes 0.7 GB per track-hour of timeline (8.3 GB for 3 h of 4 tracks) from the first run until the room-tone run, only when there is room. It is not part of either estimate below. A run that reuses it needs less: only the raw decodes and the output WAVs. When a full run's estimate does not fit, any stored file is deleted and the estimate is checked again; a usable stage is never deleted to make room for the run that reads it. The raw decode and the output WAV are as long as their track. The processed audio and the 8 kHz copy are as long as the whole timeline, for every track. Before any decode the engine compares the estimate for the run it is about to do, from the probed durations and offsets, with the free space and raises `DiskSpaceShortError`, an `OSError` `ENOSPC` ("De-bleed needs about X GB of free disk space; Y GB is free. Free some space, then try again.", need rounded up and free rounded down), with nothing decoded and no track changed. The pipeline job and the GUI and MCP `DebleedTracks` command show that message; other disk-full errors keep their own. It does not fall back to RAM. With no probed duration the check is skipped and a write that runs out of space raises a plain `ENOSPC`. Scratch files have no name on disk, so a crash leaves nothing behind. `tests/test_debleed_memory_flat.py` guards the overlap-add and pair-direction stages, and storing, opening and reading the stage through room tone, against full-length arrays; the other stages have no memory guard. Wall time is about 30 s per episode minute with four child processes and 75 s without, on 4 cores, measured at 16 minutes of 4 tracks before the analysis threads (#6689), which shorten it.

### De-bleed child processes

Stages 1 and 2 run one 24 s block at a time, and the blocks do not depend on each other, so `engines/debleed_workers.py` runs them in child processes (#6590). The samples, the regime, the couplings and the reports are those of the serial run: results come back in block order, and only the calling thread reads the scratch files, blends and writes.

- **How many.** The smallest of 4, the usable cores, the block count, and 70% of the free RAM divided by one child's budget. The budget is 256 MiB plus `600 + 35 x tracks` bytes per sample of one block, so it follows the sample rate, `block_sec` and the track count. It runs serially, in this process, when that is under 2, when free RAM is unknown, on a host that cannot start programs (iOS), or when no child will start. A run of one block (30 s of audio or less) starts none. `performance.max_workers` does not control it.
- **Memory.** Measured child peaks with 4 tracks and 24 s blocks were 0.85 GiB at 48 kHz, 1.5 GiB at 96 kHz and 2.8 GiB at 192 kHz; 8 tracks at 48 kHz took 1.0 GiB, and `block_sec: 60` at 48 kHz 1.8 GiB. The parent holds at most one block more than there are children, so the total does not grow with the episode.
- **Threads.** Each child runs its math libraries on one thread.
- **Cancel.** The parent checks for a cancel every 0.25 s while it waits and kills every child. A serial run stops at the end of its current block.
- **Failures.** A child that dies, runs out of memory or has not started after 60 s is logged as `de-bleed worker ... died` with the end of its stderr, is not replaced, and its block is computed in the parent. With none left the run finishes serially. A block that raises in a child is computed again in the parent, so a real error stops the run with the serial run's message.
- **Exit.** A child exits as soon as its input closes, even mid-block, so killing or quitting the parent leaves none computing. No exit waits for the threads that move bytes to the children.

Not covered: wall time on macOS and Windows, and whether their pooled WAVs match their serial ones. The stages around the block loop (decoding, writing) still run on one core.

**Analysis threads (#6689).** The full-track pair couplings and pair directions before the block loop, the echo scan's directed pairs, and the room-tone stage's victim plans (one victim per thread, each comparing its peers) run on up to four threads (`util/parallel.ram_bounded_workers`: at most the CPU budget, the item count, and what 70% of free RAM holds; one when free RAM is unknown). Results are those of the serial pass, in the same order. Decimation and the lag search stay on the calling thread, for directions and for room tone. Room tone finds all its envelope lags before its threads start. It also makes the envelope of each track's raw detection audio once, before those threads, and each victim's band amplitudes once, however many peers the victim has. The lag search's BLAS dot products slow down beside worker threads, while a different kernel would change their last bits and so the lags. Before it starts more than one thread, the engine holds glibc's mmap threshold at 1 MiB for the rest of the process (`util/heap.return_large_frees_to_os`), so freed buffers go back to the OS; left to grow, it kept enough in the heap and the threads' arenas to get the serial block loop killed under a memory limit. Other C libraries are left alone. Each thread costs memory: on 4 tracks of 4 minutes the parent's peak RSS in a pipeline run rose from about 530 MB to 855 MB with the directions threads, and in the room-tone stage alone the process RSS rose from about 290 MiB to between 675 and 740 MiB with four victim threads (#6689).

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

### Occurrence Restore rendering

The core timeline renderer honors content-bound `Clip.bleed_restore` choices on primary track clips (`None in project.equivalent_source_ids(track.id, clip.source_id)`). When a track has an active pre-compression de-bleed artifact (`artifacts/debleed/<track_id>_<hash>.wav`), `debleed_pipeline.resolve_effective_source_path` checks `Clip.bleed_restore` against the raw source SHA-256 and, when active saved source windows exist, blends raw source audio back over the de-bled audio with cosine crossfade ramps (`write_restored_debleed_wav`) into a content-hashed cached WAV under `artifacts/debleed/restored/`. Zero choices read `artifacts/debleed/<track_id>_<hash>.wav` directly with zero extra work; non-primary secondary recordings bypass track de-bleed.

Changed recording bytes deactivate saved choices cleanly. Ordinary mute regions, ignored words, room tone, gate fill, and downstream FX chains remain independently authored and apply downstream of the effective source WAV.

#### Source proxy PCM

`engines/source_proxy_audio.py` renders source-context proxy variants for legacy tracks, individual restored occurrences, and secondary recordings. `capture_source_proxy_inputs` seals ordered legacy, occurrence, and recording selections from one private project snapshot per nonempty operation, binding the track's `debleed_payload`, `Clip.bleed_restore` active windows, FX recipe, eligible gate fill, and binary/file content digests. `render_source_proxy_inputs` renders through `FFmpegEngine` using `resolve_effective_source_path` and validates project and media dependencies before atomically publishing the proxy output.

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

An overlapped blended crossfade (the right clip starts before the left clip ends) keeps the declared timeline clock: the right clip's borrowed head starts where the timeline puts it and the blend spans both borrows plus the overlap, so the lane renders at its raw placement length. A right clip inside the left clip does not blend, and neither does one whose blend (twice the borrow plus the shared span) would pass 30 s (`_MAX_BLEND_SEC`; FFmpeg's `acrossfade` takes at most 60 s): that pair plays as a cut or fade join. The borrow stops short of the distance between the two clips' starts, so the blend always fits inside the left clip's audio.

Clip-local mute envelopes use nominal 5 ms transitions rounded to source samples for spans at least 10 ms long. Shorter spans use a hard half-open mute, with zero gain from the start sample up to but excluding the end sample. Gain is evaluated on every channel at sample boundaries. Segment renders preserve the original envelope when their window begins inside a mute. Stateful FX and premix normalization can affect output beyond the edited interval; see [reviewed bleed ranges](transcript-reconcile.md#reviewed-bleed-ranges).

## Acoustic bleed diagnostic (#5630)

`diagnose_bleed_tool` (MCP, not a guest tool; CLI `podcast bleed diagnose <project> [--start FLOAT] [--end FLOAT] [--victim TEXT] [--peer TEXT] [--json]`) measures before-vs-after acoustic bleed across dialogue track pairs without requiring pre-existing full-episode stems.

- **Symmetric raw vs processed comparison:** Raw timeline audio comes from `engines/ungated_audio.py` (`raw_timeline_window`); processed timeline audio reads a fresh stem when present or renders the requested local window via `engines/window_render.py` (`render_window_segment`). For full-track RMS audits, `engines/audio_audit.py` also accepts `before_bleed_gates=True` on `build_track_rms_caches` to read raw ungated audio symmetrically.
- **Local ±500 ms overlap-normalized NCC:** `engines/local_ncc.py` provides `overlap_normalized_ncc`, `measure_local_bleed_echo`, and `ncc_at_lag` over `[-0.50 s, +0.50 s]` without 40 ms lag cutoffs or 600 s span washout. Each pair classifies persistent coherent residual bleed as `comb_filter_risk` (`|lag_ms| <= 30 ms`), `echo_risk` (`|lag_ms| > 30 ms`), or `clean`.
- **Gain-invariant metrics (`engines/bleed_diagnose.py`):** Every level threshold is relative to each track's `LevelProfile` (or `DIGITAL_SILENCE_RMS` / `DIGITAL_SILENCE_DB`) so `-12 dB` and `-24 dB` gain scaling keeps `reduction_db`, `residual_above_floor_db`, `lag_ms`, `ncc_before`, `ncc_after`, `room_floor_continuity_score`, and `own_speech_preservation_score` consistent.
- **Continuity and preservation:** `room_floor_continuity_score` (`0..1`) flags gate pumping (`floor_step_max_db >= 6.0 dB`, `pumping_detected`) and digital-silence dropouts (`dropout_fraction >= 0.05`, `dropout_detected`). `own_speech_preservation_score` (`0..1`) tracks RMS delta and onset/tail energy retention on owner-only speech turns.
- **Structured root-cause attribution:** Worst-first `residual_windows[]` attach deterministic cause tokens: `not_enabled_in_pipeline`, `echo_lag_gt_40ms`, `lag_gt_300ms`, `shielded_by_unsuppressed_word`, `shielded_by_untranscribed_span`, `missing_transcript`, `peer_only_lt_20s_abstain`, `attenuate_20db_residual`, `off_speaker_zero_lag_mismatch`, and `clobbered_bleed_restore`.
- **Opt-in A/B `AudioContent`:** Passing host-only `include_audio=true` (and optional `boost_db` in `[-24, +24]` dB) encodes a bounded 16 kHz mono WAV A/B pair (`raw:<victim>` and `processed:<victim>`, `<= 6.0 s` and `<= 256 KiB` each) through `services/document/audio_clip.py` (`encode_bounded_audio_clip`) and returns `[TextContent, AudioContent(raw), AudioContent(processed)]`.

## Bleed inspection and restore internals

`inspect_clip_bleed` (`services/document/bleed_inspection.py`) reports the active pre-compression de-bleed spans (`Track.debleed.spans`), artifact freshness, and saved `Clip.bleed_restore` choices separately for primary track clips (non-primary secondary recordings report `plan_state="disabled"`). It partitions saved restore coverage from remaining actionable SOURCE intervals. Ordinary project projections do not perform this explicit inspection or hash recording bytes.

`services/document/bleed_inspection.py` owns the guarded mutation. Its transaction adopts external changes, checks the opening history, occurrence, selected recording bytes, file revisions, relevant track state, and current candidate, then saves one Undoable choice. The helper does not render audio or reconcile transcripts.

`BleedAttenuationOverlay` is a controlled React leaf and the Inspector sheet sections (`stage/edit/bleedSections.tsx`) read the session directly. They consume targets, eligibility, receipts, and geometry from it. Their timeline and inspector host integration uses the current-occurrence session and shared selection registry described below.

Whole-lane recorder latency is the last stage of pipeline `align_tracks`.
`engines/envelope_lag.py` finds the lag between a voice's direct track and its copy
on another mic from level envelopes, tested against shifted nulls. It abstains
when the best lag sits on the search boundary or is not a strict peak. Reuse it for
any other copy-lag measurement instead of a private estimator.
`engines/bleed_latency.py` measures every ordered lane pair in windows, rejects
scattered or drifting pairs (a window settles when it agrees with the median or a
neighbour, and drift is a trend inside runs between steps, so a long step is not
drift), and solves one latency per lane by weighted least
squares with a residual per pair. Each lane gets one decision from its reason
(`DECISIONS`): `apply` only when pairs a path delay cannot explain (the direct
track trails its copy) connect it to the reference, `propose` when only later
copies do, `flag` on conflict or drift, else `keep`. `edits/align_latency_stage.py`
loads the lane envelopes near their planned placement (`measure_bleed_latency`
reports lags back where each lane sits, where direction is judged), folds the
decisions into the plans (`bleed_lag`, or `candidate_offset_sec` with a `proposal`), and keeps a lane
whose corrected placement is within `align.bleed_lag_deadband_sec` of where it
sits (`bleed_lag_kept`). `engines/bleed_lag_segments.py` then finds where such a
lane's latency steps from every latency-explained pair it shares with a track on the
reference clock (`BleedPair`, each searched around its `steady_lag` measured on the
lane's media), in the lane's source time, with each step in a silence of its
full-band envelope (RMS and sample peak both under their gates) and the step cost
chosen per lane by cross-validation (`LagSteps.step_cost`). `align_lag_steps.py`
(`stepped_lanes`) places lanes on the clock outward from the reference, turns the
segments into per-clip plans with a `ClipTiming`, and `apply_alignment_plans` slips the
clip to its base shift and sets the timing map; a clip already at its recorded
placement keeps its `meta.ingest_alignment` entry, so a re-run changes nothing. `apply_alignment_plans` reads a `bleed_lag_kept` plan, or a `hold` plan
on a clip with no timing map, as `bleed_lag` when the record says `bleed_lag` (never `manual`; no
`skipped_reason`, no candidate), so the locked-method exemption in the unattended gate and export QC
does not hide a move nobody reviewed.
`_plan_digest` hashes the plan rows without `detail` and `proposal`, and `align_tracks` leaves a
person's accept or waiver in place over an unchanged re-run (`steps.align_tracks`).
Once the clips are placed, the
`align_tracks` step calls `edits/clipped_onsets.py`, which measures the copy paths
again where the lanes now sit (`measure_pair`) and checks every opening whose sound
reached another mic first. An opening that jumps straight to the word's level, in step
with the copy (`envelope_lag.shift_correlations` at zero shift), is a clipped start: the
word's start moves (old start in `snapped_from`, restored and judged again on every run)
and gets its own `Align tracks` comment. An opening whose sound matches the copy shifted
back by the lead is a late track, which is alignment's to fix: nothing is flagged or
moved. Comments stay in step through
`edits/comments.py`. A word a person re-timed (`TranscriptWord.retime(..., by_person=True)`, via
`apply_word_timing`) carries `timing_edited` and is never judged. It reads only the project and audio, never the solver's internals.

`set_track_clips` carries manual per-clip ingest metadata onto surviving same-source subclips, so a split or scoped override preserves other placement locks. Replacing explicit placements with an empty list sets `timeline_empty`. Adding placements clears it. Empty-to-empty replacement preserves the flag, including implicit primary-media playback. Project-aware raw timeline readers silence flagged lanes without placements while retaining decoded sample shapes and shared source PCM. Raw source audition remains available.

Transcript bleed reconciliation measures each bleed pair's copy lag (`engines/envelope_lag.py`) and timbre match (`engines/copy_timbre.py`) via `TrackRmsCacheSet.copy_path`, and `compute_word_audibility_map` reads the source mic at that lag, taking a word from its speaker only when its fine spectrum is the copy's ([transcript-reconcile.md](transcript-reconcile.md#words-are-judged-at-the-copy-lag-1052)). Pre-compression acoustic de-bleed (`engines/debleed_pipeline.py`) operates independently on aligned multitrack waveforms without reading transcript word lists.

`engines/media_probe.py` shares successful `AudioProbe` metadata by resolved path
and file revision in a bounded process-local cache. Rendered-media audit uses
`AudioProbe.duration_sec`, the first audio stream's extent. Reviewed bleed discovery requires a known, finite,
unestimated first-audio-stream extent and memoizes unavailable extents within each
receiving-lane discovery call. Declared extent is not proof of decodable PCM or
owner absence.

## Occurrence proxy publication

`capture_source_proxy_inputs` and its scalar occurrence adapter share source,
processing, fill, gate, dependency capture and validation. Each input validates
against the supplied current project after preparation. An occurrence binds
its selected recording before unity, inactive-choice or other shortcut checks.
The legacy selector requires no manufactured clip or replacement track media.

Source proxies preserve an independently rendered legacy baseline `B0`.
Continuous whole-source passes produce `W` with the selected automatic reduction
bypassed and `V` with the joint selected windows removed before the same FX.
The proxy correction is `saturate16(B0 + (1-g0)*h*(W-V))`. It never substitutes
a second approximation for `B0`. The observed native, producer, consumer and
packed-output clocks map saved source bounds, including conversion round trips.
Existing clip fades and output gains apply once in the client after decoding.

`services/media/proxy_variants.py` owns complete manifest publication under the
render lock. `RenderSection.proxy_manifests` retains the current and one previous
complete generation. After each save that commits, the builder deletes the chunk
directories under `artifacts/proxy/<track>/<hash>/` that no retained generation and
no `track.proxy` descriptor references. It skips symlinks, `.proxy-*` private
directories and any directory holding more than `NNNNN.mp3` files. It first renames
each deleted directory to a private `.proxy-evicted-<hash>` name, so a failed delete
never leaves a half-deleted hash directory, and the next save finishes any leftover
`.proxy-evicted-*` directory. Within one build, artifacts that use the same recording
path can share an MP3 encode when their complete rendered WAV bytes, encoder
identity, and chunk settings match. Each fresh artifact stages its own chunk files
and verifies their digests before publication. The builder removes each
temporary WAV as soon as its chunks are encoded or copied. Ordered chunk
digests bind public hashes to actual encoded bytes. Publication uses the shared
`util/atomic_directory.py` no-replace
rename, synchronizes files and the namespace before one derived metadata save,
and revalidates captured inputs before accepting the generation. The revalidation
compares render hashes and clips (not the history head) and the project without
its `review`, `history` and `document_sync` sections, so a comment saved
mid-build, whether through the share path or the host GUI's document command, does
not refuse the generation while an audible edit still does. Each manifest basis read
shares the gate's clip and transcript projections across tracks and checks media
paths and file revisions again at publication. Within the final
validation pass on POSIX, captures share a fresh content digest only for the same
resolved path and full file stamp, including change time. Windows keeps a content
read per capture. Each binding still checks its own sealed files. The build adds
no History step. Existing accepted URLs are never overwritten or purged on refusal.
A complete unaccepted directory alone grants no read authority.

Host `ensure_and_upload_all_proxies` publishes the complete generation after its
independent track ensure and upload attempts, so its basis includes the final
upload metadata History head. Successful preparation lets unchanged guest reads
reuse the accepted generation without saving or rendering. Preparation failures
log a host warning and preserve best-effort sharing. Later edits can require a new
generation. Standalone `ensure_track_proxy` still grants no aggregate authority.

The manifest's project basis records the history head as provenance. A host client
matches on the render hashes and complete clip rows. A live guest matches on the
render hashes alone (the artifact key). `select_manifest` includes
a primary proxy for every dialogue track and for each other track whose primary
media a clip plays. An explicit source ID that resolves to the same media uses
that primary proxy. A distinct source uses a recording proxy, and a restored
clip uses its occurrence proxy. `_ensure` captures the selected artifacts.
`project_basis` combines each track's `proxy_render_hash`, `track_artifact_hash`
(clip media, gate fill, de-bleed and restore state; no placement, fades, gains,
joins or envelope) and the selected artifacts in its `render_hashes` entry. The
selected artifacts name each recording clip with its source, so pointing a clip at
another take, or adding or splitting a clip on a take, changes the entry, while a
trim, move or fade of an ordinary clip does not. A role change preserves
the key when it leaves the inputs and selection the same. An effect on a music
track whose media a clip plays changes the music entry. Suppressed words
enter `proxy_render_hash` only on a gated track, since only the transcript gate reads
them, so suppressing a word on an ungated track leaves its artifacts and the key as
they were.

The client admits one complete playback snapshot. A host whose basis changes
pauses timeline audio until a matching snapshot arrives. A live guest keeps
playing: a layout-only change (cut, move, trim, fade) leaves the artifact key
alone and reschedules in place from the new clip rows, and an artifact change
fetches the new manifest while the old schedule plays, then swaps at the playhead.
A guest stops only when the new audio cannot be fetched or the manifest still
does not match the project after 10 s.

If the manifest for an Editor link or an older live Viewer or Commenter link
reports `proxy_artifact_damaged` and the guest has no fresh saved manifest,
the frame alert asks the guest to have the host check the link. Retry requests
the manifest again and can resume playback once the shared audio is available.
Newly pinned Viewer and Commenter links play the published MP3. The host's
**Refresh mix** rebuilds the mix and leaves accepted proxy artifacts as they are.
