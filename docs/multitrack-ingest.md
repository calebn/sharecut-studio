# Multitrack ingest and alignment

Raw recordings often arrive as **several files** in one folder. The episode workspace should end up with **one dialogue track per speaker** (typically two tracks total).

CLI and MCP ingest commands call `IngestService` through `podcast_mcp.services.media` (implemented in `services/media/ingest.py`; recorder-folder scanning lives in `ingest/`).

**Remote recordings:** each file has its own **start/stop** and **duration**. Ingest maps them to one **session timeline** — not the same file timestamp on every recorder.

**Two clocks:** transcript word times stay in each track's **source-media seconds**; the edited/deliverable audio runs on **timeline seconds**. `timeline.clips` bridge the two and `engines/session_timeline.py` (`SessionTimeline`) is the only place that maps between them. See [episode-format-v2.md § Timebase invariant](episode-format-v2.md#timebase-invariant).

**Agent workflow:** `.agents/skills/podcast-align-audio/SKILL.md` (pipeline `align_tracks` + gate, or pre-pipeline suggest → verify → listen). Session-clock background: `.agents/skills/podcast-ingest-align/SKILL.md`.

Alignment windows and consolidated WAVs read the **first audio stream** of a source file, the stream the render plays (#2110); re-run ingest and align on a project made before that with a multi-stream source.

`ingest consolidate` extracts **one WAV per listed source file** under each speaker (extras are kept as whole-file clips with `source_id`, not ignored). It does not mix multiple mics into one stem.

## Pipeline conversation align

After `transcribe_tracks`, the default-on **`align_tracks`** step places dialogue clips on one session clock (bleed phrase Δt, else own-speech/VAD gaps; N speakers). **`require_align_accept`** gates later steps until listen/`podcast align done` (or unattended waive; never for moves above `align.large_move_sec`). Equal-length and manifest-pinned stems are locked (`hold`/`manual`) unless `align.realign`. Uncheck Align in the Pipeline pane when files are not one conversation. The accept sign-off (`setup.sign_offs.align`) uses `ALIGN_GATE` (`edits/align_accept_status.py`, backed by `edits/review_gate.ReviewGate`). See [pipeline.md](pipeline.md) and skill **podcast-align-audio**.

When an existing timing map keeps an estimated move from being applied, the step lists the clip as kept. The alignment artifact records the plan's offset and the clip's resulting relative drift for review and export checks.

### Decision: Ingest does not guess the session start

<!-- decision
id: D-no-onset-start-guess
status: accepted
date: 2026-10-14
decided-by: calebn
evidence:
- Owner chose to remove the guess
- #1533
enforced-by:
- tests/test_ingest_recorder_import_e2e.py::test_recorder_folder_import_places_tracks_on_session_clock
-->

Ingest does not guess when the session started from speech onsets. The start comes from the manifest.

### A recording that arrives after the episode was cut

A dialogue track added after ripple cuts plays its whole file as one clip, so a single offset cannot track every post-cut segment. Before placing clips, `align_tracks` (`edits/late_recording.py`) measures the new track against the episode as originally recorded and replays the edit log's cuts and inserted gaps onto it. Removed words leave the Script and the track is appended to each cut's log record so Restore returns its audio alongside the others; gaps leave silence with no room tone.

Tracks whose placement is pinned or unsure, or where reference coverage cannot distinguish inserted time from a dragged clip, stay whole. After a speaker split, all lanes of a file receive the cuts together or none do.

Restore matches cuts by adjacent source seconds, so `edits/align_settle.py` leaves cut-held lanes unchanged when word/pause scoring places them within `0.1 s` (`_WORTH_MOVING_SEC`) or is unsure; bleed latency and `align.realign` can still refine them.

### Recorder latency from bleed

#### Decision: Shift a lane only when its direct track trails its own bleed

<!-- decision
id: D-align-from-bleed-lag
status: accepted
date: 2026-10-06
decided-by: calebn
evidence:
- #1037 owner: "Align tracks whose measured lag against their own bleed is consistent; it should remove the echo at its source."
- #1037 owner: "Solve for one offset per track ... flag a track whose pairs conflict instead of guessing."
- #1060 review: a loudspeaker loop shifted an on-time track in 40 of 40 trials, which gave the direction rule
- #1060 lab: Audra to Caleb +142.5 ms, MAD 7.5 ms; zero-lag correlation 0.387 to 0.586
- #1060 owner listening: "sounds much better for all clips"
enforced-by:
- tests/test_bleed_latency.py::test_loudspeaker_loop_on_one_pair_is_proposed_never_applied
- tests/test_bleed_latency.py::test_conflicting_pairs_flag_the_track_instead_of_shifting_it
- tests/test_bleed_latency.py::test_align_tracks_shifts_a_held_late_track_and_undo_restores
- tests/test_bleed_lag_segments.py::test_a_long_step_is_stepped_not_read_as_drift_or_scatter
- docs-sync: decision-alignment
-->

Equal-length files share one container clock, not one capture/network latency. The bleed-latency stage in `align_tracks` (`engines/bleed_latency.py`, `edits/align_latency_stage.py`) solves one latency per lane across all ordered pairs:

- **Direction rule:** A lane shifts (`bleed_lag`) only when its direct track trails its own bleed on other mics and its pairs agree within `align.bleed_lag_tolerance_sec` (40 ms). A copy arriving *after* the direct sound can be a loudspeaker loop or monitoring and is only proposed, never auto-applied (even with `--realign`).
- **Drift vs. steps:** Erratic drift or rates past realistic crystal-oscillator bounds (`> 300 ppm`, `MAX_LINEAR_DRIFT_RATE` in `engines/bleed_lag_levels.py`) are flagged and left in place. Clean linear drift (`<= 300 ppm`) is solved in least squares and stored on the clip's timing map as `drift_ppm` (#5589, #5629; see [pipeline.md](pipeline.md)). Sustained latency jumps between stretches are stepped at silences instead (`D-align-piecewise-at-silences`).
- **Locks and no-op deadband:** A manifest-pinned lane stays in place and receives a proposed `candidate_offset_sec` (or no proposal if pairs conflict). Lanes already within `align.bleed_lag_deadband_sec` (20 ms) of their solved placement do not move, keeping re-runs idempotent.

#### Decision: Step a lane at its silences with a timing map

<!-- decision
id: D-align-piecewise-at-silences
status: accepted
date: 2026-10-06
decided-by: calebn
evidence:
- #1060 owner listening: clip 7 "doesn't sound perfectly aligned"
- #1071 lab: at 646 to 658 s the lag is about 285 ms (r=0.986) against 0.59 at the constant 142.5 ms
- #1088 owner: "ship the 37 silence-bounded pieces now. The timing map comes later (#1089)."
- #1088 owner listening: the pieces "all sound pretty good… much better" than the constant shift
- #1090 owner: "Pick the threshold by cross-validation per recording, not as a constant."
- #1090 owner: "A rerun with no change should write no history entry." and "Add an explicit peak bound."
- #1090 owner: steps use only the reference mic; "use every pair when available"
- #1090 lab: 31 steps (36 before), 15 s windows over the deadband 3 of 82 (7), none more than 10 ms worse, loudest skipped or repeated sample -58.4 dBFS (-50.3)
enforced-by:
- tests/test_bleed_lag_segments.py::test_align_tracks_steps_the_lane_in_the_silence_and_undo_restores
- tests/test_bleed_lag_segments.py::test_drifting_lane_is_flagged_and_not_stepped
- tests/test_bleed_lag_segments.py::test_manifest_pin_proposes_one_shift_and_keeps_the_clip_whole
- tests/test_bleed_lag_segments.py::test_a_step_is_judged_against_its_merged_neighbours
- tests/test_bleed_lag_segments.py::test_a_short_clear_stretch_keeps_its_own_lag
- tests/test_bleed_lag_segments.py::test_a_lone_phrase_after_a_pause_keeps_the_lag_its_own_speech_shows
- tests/test_bleed_lag_segments.py::test_a_noisy_lone_phrase_between_long_pauses_keeps_its_own_lag
- tests/test_bleed_lag_segments.py::test_a_blip_is_noise_and_an_easing_is_a_step
- tests/test_bleed_lag_segments.py::test_steps_use_a_mic_other_than_the_reference
- tests/test_bleed_lag_segments.py::test_steps_show_through_the_other_voice_on_the_lane_mic
- tests/test_bleed_lag_segments.py::test_rerun_keeps_the_pieces_where_they_are
- tests/test_bleed_lag_segments.py::test_rerun_finds_the_same_pieces_wherever_the_first_piece_sits
- tests/test_bleed_lag_segments.py::test_a_step_never_skips_a_peak_the_rms_gate_misses
- tests/test_bleed_lag_segments.py::test_the_step_cost_is_chosen_per_recording
- docs-sync: decision-alignment
-->

When a jitter buffer shifts a track's latency after pauses, `align_tracks` stores steps inside the lane's silences on `Clip.timing` (`edits/align_timing.py`, `engines/bleed_lag_segments.py`, #2858/#2860) rather than splitting the clip, keeping one undoable history entry and preserving `meta.ingest_alignment` on re-runs. Thresholds and artifact fields are in [pipeline.md § Conversation align](pipeline.md#conversation-align-align_tracks--gate).

- **Step behavior:** Negative steps skip silence; positive steps leave a gap filled with the track's room tone (recorded bed, else pooled quiet sample, else digital silence). Bleed is timing evidence only and is never used as audio for another speaker.
- **Guards:** Step placement requires full-band silence ([audio-engineering.md § Detection levels](audio-engineering.md#detection-levels)). Manifest-pinned, `copy_later`, and conflicting lanes get no steps. The aligner declines a timing map for clips carrying Bleed Restore regions or needing more than `MAX_TIMING_STEPS` (`200`, `timing_map_too_many_steps`).

#### Word starts missing from their own track

After placing clips, `align_tracks` (`edits/clipped_onsets.py`) checks every track opening whose sound reached another mic first (#1059) and distinguishes two cases:

- **Clipped start:** A call app's gate opened mid-word, so the start reached only another mic and is missing from the mix (bleed is never used as audio for another speaker).
- **Late track:** The word is whole on its own track (with its own attack) but plays late behind its bleed; fixing this belongs to alignment, not word snapping.

#### Decision: Flag a missing start only where the track opens mid-word

<!-- decision
id: D-missing-start-mid-word
status: accepted
date: 2026-10-07
decided-by: calebn
evidence:
- #1059 owner: "Snap the word's start to where the speaker's own track actually opens, consistent with #979."
- PR #1170 owner listening: all 7 lab flags were false positives; "the flagged word is clearly present on the speaker's own track"
- PR #1170 lab: at every flagged opening the own track rose from its noise floor in a normal attack (about -93, -49, -24 dBFS over 30 ms)
- PR #1170 lab: 4 of 8 openings matched the other mic shifted back by about the lead (r 0.79 to 0.90, about -0.1 at zero shift)
- PR #1170 owner: "Flag only when the own track opens mid-word" and "Route late-track cases to alignment instead."
- PR #1170 verification: across about 270 adversarial synthetic recordings no flag was wrong and no late turn was flagged
- PR #1170 verification: a per-lane late-start report sized most lab entries wrongly (its 400 ms envelope match locks onto syllable rhythm), so it was removed
- Revised: round 3 flagged every copy lead past the tolerance and moved each word onto its opening
enforced-by:
- tests/test_clipped_onsets.py::test_a_gate_that_cuts_off_a_word_s_start_flags_it_and_snaps_its_start
- tests/test_clipped_onsets.py::test_a_word_whole_but_late_on_its_own_track_is_not_flagged
- tests/test_clipped_onsets.py::test_word_whose_track_opens_with_its_voice_is_not_flagged
- tests/test_clipped_onsets.py::test_a_lane_left_late_flags_nothing_and_moves_no_word
- docs-sync: decision-alignment
-->

Only clipped starts are flagged and snapped; late tracks are neither flagged nor reported.

- **Word & comment updates:** `edits/clipped_onsets.py` moves the word's start to the track opening (preserving the prior start in `snapped_from`) and creates an `Align tracks` timeline comment ([timeline-comments.md § Comments from Align tracks](timeline-comments.md#comments-from-align-tracks)). Manually re-timed words (`timing_edited`) take precedence, clear `snapped_from`, and withdraw their open comment on the next run.
- **Idempotency & re-runs:** Each run resets `snapped_from` before judging words against current lane positions, updates or withdraws obsolete open comments, and preserves resolved/answered/ticked comments.
- **Fail-silent precision limits:** Detection requires a copy pair with a solved bleed lag, at least 20 whole starts on the lane for its attack baseline, a copy at least ~30 dB above the mic's noise floor, and a cut under a full syllable (cuts removing the entire first syllable open on a natural syllable attack and are missed).

#### Acoustic confirmation windows

Waveform windows confirm a lag only when the peak clears both the raw floor (`align.acoustic_min_peak`, `align.large_move_min_peak`) and `ROBUST_CLIP_SIGMA`-clipped z-score confirmation (`edits/align_acoustic.py`). Small unconfirmed bleed lags are held at `0`.

#### Accepting the alignment

An accept covers the current alignment plan as well as clip placement. A new plan, including a held acoustic candidate, needs a fresh review even when clip geometry is unchanged. If every acoustic confirmation window fails to decode, the large move remains an unconfirmed candidate held at identity for review.

## Record-session landing drift

After a live record session, `RecordLandingService` compares each recorded keeper's sample count to that segment's recording-clock span (`drift_ms`, or `null` when unverified). `|drift_ms| > 50 ms` (`ALIGN_DRIFT_MS` in `services/record/landing_math.py`) or a missing `session_start` sets `align_fallback` as a hint to run pipeline `align_tracks` after transcription (land does not invoke it because transcripts do not exist yet). `engines.align.gcc_phat_result` is the shared-source TDOA helper; single-participant takes skip the check. See [recording-session.md § Clock and landing](recording-session.md#clock-and-landing-on-the-timeline).

## Import a recorder export folder

Generic importer for a folder of per-speaker files (Zoom / Riverside / Zencastr / SquadCast exports you already have locally). It writes `ingest.yaml` and does **not** copy audio, create tracks, or mint `record` URLs. Vendor-specific folder layouts stay v1.

- **Videos** (MP4, MOV, MKV, WebM, M4V): in a folder with no audio files, each video becomes a speaker via its main audio track. Beside audio files, videos are treated as cameras and skipped with a warning unless named with `--speaker "Ben.mp4=Ben"`. Missing-length headers are probed by decoding; `consolidate` extracts sound into `raw/` once and cleans up created files on failure. To import picture as well, add cameras in Video → Cameras as **New person** ([video editing](video-editing.md#a-new-person-from-a-camera-file)).
- **Scan rules & bounds** (`ingest/import_folder.py`): scans top-level files only (no subfolders); skips `mix`/`combined` filename tokens unless they are the only audio; refuses child symlinks resolving outside the folder. Defaults: `DEFAULT_MAX_FILES` (`32`), `DEFAULT_MAX_TOTAL_DURATION_SEC` (`12 h`). Warnings cover duplicate labels, short files (`< 0.5` ratio), sample-rate/channel-count mismatches, and `> 8` files.
- **Label derivation:** strips extensions, vendor/noise tokens (`audio`, `track`, `recording`, `raw`, format extensions, `YYYY-MM-DD`, 8+ digit runs, GUIDs, vendor names), splits on `_`, `-`, `.`, and camelCase, and title-cases the remainder (`host`/`guest` are kept; empty becomes `speaker_{n}`). Explicit `--speaker` overrides that share a label merge into one speaker's `sources` list in file order; derived collisions get numeric suffixes (`Host`, `Host 2`).
- **Home / single-track import:** Home drop/Import (`ingestIntoNewProject` in `gui/web/src/ingest/ingestFiles.ts`) stages files off-lock and commits one atomic `ImportMediaBatch` command. `podcast episode add-track`, MCP `track_add`, and `track_set_media_tool` also accept video files for their main audio (`services/media/video_sound_file.py`). For stereo inputs from a balanced mic with inverted polarity (`engines/opposite_sides.py`), import keeps the louder channel in `raw/`. Track labels and speaker names that cannot save as UTF-8 (lone surrogates) are refused before copying audio (`invalid_request`).

```bash
podcast ingest import "/path/to/export" --out ingest.yaml
# optional: --speaker audioJohnSmith….m4a="John Smith" --dry-run --json
# multi-take mic: --speaker take1.wav="Vicky" --speaker take2.wav="Vicky"
```

MCP: `ingest_import_folder_tool`. Then continue with suggest → consolidate → verify (or pipeline `align_tracks`).

## Workflow

1. Put raw files in a folder (e.g. `Audio Files/`), or run **`podcast ingest import DIR`** to draft `ingest.yaml` from filenames.
2. Review speaker labels and `session.reference_speaker` (must name one speaker); override with `--speaker file=Name` if needed.
3. **`podcast ingest suggest`** — VAD sweep for `session_start_in_file_sec` (+ optional waveform PNGs). JSON goes to stdout and `yaml_snippet` to stderr (or JSON to `--out FILE` and snippet to stdout).
4. Merge suggested offsets into `ingest.yaml`.
5. **`podcast ingest consolidate`** — extracts `raw/{speaker}.wav` (`{speaker}_2.wav` etc. instead of overwriting existing or prior-consolidate files so Undo/snapshots keep earlier audio), replaces episode tracks (warning on removed non-speaker tracks), and places whole-file primary clips on the session clock. `--extract-start` / `--extract-duration` trim extracts instead of placing whole files (mapping past EOF fails naming speaker and duration). Failed runs remove newly written files.
6. **`podcast ingest verify`** — VAD overlap audit on consolidated tracks in timeline seconds.
7. **`podcast play --compare`** — hear each dialogue track then premix on the same window.
8. Or run the **pipeline** (`transcribe_tracks` → `align_tracks` → …) and clear the align gate.

## ingest.yaml example

```yaml
session:
  reference_speaker: Host

speakers:
  - name: Host
    sources:
      - "host.wav"
    session_start_in_file_sec: 0
  - name: Guest
    sources:
      - "guest.wav"
    # session_start_in_file_sec from suggest, or manual

align_anchors:
  - reference_speaker: Host
    reference_contains: how are you
    source_speaker: Guest
    source_contains: doing well
    align_to: after_reference
    gap_sec: 0.5
```

`align_to` is `after_reference` (default) or `start`. Anchors need `--transcript` JSON at consolidate time.

## Commands

```bash
# Draft ingest.yaml from a recorder export folder
podcast ingest import "/path/to/Audio Files" --out ingest.yaml

# Pre-consolidate offset suggestion (VAD + optional waveforms)
podcast ingest suggest \
  --audio-dir "/path/to/Audio Files" \
  --manifest ingest.yaml \
  --analysis-start 0 \
  --analysis-duration 90 \
  --sweep-min 0 --sweep-max 240 --sweep-step 5 \
  --waveform-top 3

# Legacy cross-correlation report
podcast ingest report \
  --audio-dir "/path/to/Audio Files" \
  --manifest ingest.yaml

# Post-consolidate VAD verify
podcast ingest verify \
  --project ./my_episode/episode.sharecut \
  --window 0:90 \
  --fail-on-warn

# Build one WAV per speaker
podcast episode init --dir "$PWD/my_episode" --name "Episode"
podcast ingest consolidate \
  --audio-dir "/path/to/Audio Files" \
  --manifest ingest.yaml \
  --project ./my_episode/episode.sharecut \
  --extract-start 0 \
  --extract-duration 300

# Listen: each dialogue track, then premix
podcast play --project ./my_episode/episode.sharecut \
  --compare --start 0 --end 90
```

### Suggest flags

| Flag | Default | Meaning |
|------|---------|---------|
| `--analysis-start` | `0` | Session window start for sweep |
| `--analysis-duration` | `90` | Window length (sec) |
| `--sweep-min` / `--sweep-max` / `--sweep-step` | `0` / `240` / `5` | Guest `session_start_in_file_sec` candidates |
| `--waveform-top` | `3` | PNG stacks for top N candidates |
| `--diag-dir` | workspace `artifacts/alignment` | Output directory for PNGs (coding agents must pass a new or empty dir here, in `ingest verify`, and in MCP `diag_dir`) |

Suggest sweeps each non-reference guest independently (`O(guests × sweep)`).

### Verify flags

| Flag | Default | Meaning |
|------|---------|---------|
| `--window` | `0:90` | Timeline range `START:END` |
| `--fail-on-warn` | off | Exit 1 on `warn` or `fail` |
| `--waveforms` | on | Write `alignment_stack.png` |

## How alignment works (v1)

**One global offset per non-reference speaker.**

| Layer | Field | Method |
|-------|-------|--------|
| Session clock | `session_start_in_file_sec` | Manifest value, else `0`; `ingest suggest` sweeps candidates (`D-no-onset-start-guess`) |
| Content fine-tune | `content_align_sec` / `session_offset_sec` | Cross-speaker correlation vs `session.reference_speaker`; optional transcript anchors |
| Trim | — | `file_trim = session_start + extract_start - content_align` |
| Placement | clip `source_start` / `timeline_start` | Untrimmed `consolidate` places primary clips via `edits/ingest_placement.place_ingest_sources` (`content_align - session_start`) so session `t=0` aligns to timeline `0`; extra sources follow sequentially |

- **Sign convention:** `cross_speaker_offsets_sec` printed by `ingest consolidate` is raw estimator lag (positive = guest content is later in its source file); `content_align_sec` negates it to session-clock sign. Manifest and transcript offsets already use session-clock sign.
- **Cross-speaker correlation guards (`engines/align.py`, `ingest/consolidate.py`):** Searches lags up to `±180 s` (`CROSS_SPEAKER_MAX_LAG_SEC`) clipped at `ROBUST_CLIP_SIGMA` (2.0), requiring `CROSS_SPEAKER_MIN_PEAK_Z` (10.0) and `CROSS_SPEAKER_MIN_LIVE_SEC` (60 s live non-zero audio) — or two agreeing follow-up windows within `CROSS_SPEAKER_AGREE_SEC` (20 ms) across up to `CROSS_SPEAKER_EXTRA_WINDOWS` (8) extra windows — otherwise holding the speaker at `0` (`align_method: audio_rejected`). Gated tracks with sparse speech need a longer `--analysis-duration` to accumulate 60 s live audio. Lags below `CLEAR_AUDIO_PEAK_Z` (12.0) report at medium confidence at best.
- **No-audio refusals:** Empty or sub-frame WAV first sources report `no_audio` in `ingest report`, cause `ingest suggest` to fail with `ingest_source_has_no_audio`, and cut-off compressed files fail as `invalid_audio`.
- **Audit:** Primary verify score is `simultaneous_speech_sec` (VAD overlap); secondary signals are correlation peak, anchor match, and `drift_warning`. **Do not** use transcript word overlap alone to confirm sync on bleed-heavy tracks. Waveform PNGs under `artifacts/alignment/` (`alignment_stack.png`) show vertical peak alignment.
- **Re-alignment rules (`align_tracks`):** Re-bases guest offsets onto the reference clip's placement; preserves `manual` clips and established `hold` placements (first-time identity `hold` rebases once); slips clip source ranges in place for trimmed/split/rippled tracks (skipping with `skipped_reason` if a slip empties a clip or overlaps same-source clips). See [pipeline.md § Conversation align](pipeline.md#conversation-align-align_tracks--gate).

## v2 project fields written by consolidate

- **`sources`** — the raw files per speaker (normally one; several takes of one mic are allowed)
- **`timeline.tracks`** / **`timeline.clips`** — one dialogue track per speaker; untrimmed clips carry the session placement (`source_start`, `timeline_start`)
- **`meta.ingest_alignment`** — keyed per speaker (or `track_id:clip_id` via `ingest_alignment_meta_key` when a speaker has multiple whole-file clips or shares a label): `session_start_in_file_sec`, `content_align_sec`, `align_method`; placement shift is `content_align_sec - session_start_in_file_sec` (`SpeakerIngestAlignment.source_to_timeline_shift_sec`).

## Ingest MCP tools

| Tool | Purpose |
|------|---------|
| `ingest_import_folder_tool` | Draft `ingest.yaml` from a recorder folder |
| `ingest_suggest_alignment_tool` | Pre-consolidate suggest |
| `ingest_verify_alignment_tool` | Post-consolidate verify |
| `play_compare_tool` | Sequential compare audition |
| `play_audio_tool` (`compare=true`) | Compare via play |

## Limitations (v1)

- Single global offset per **file** (split pieces share it; no piecewise drift during ingest).
- `ingest suggest` sweeps every non-reference speaker and writes each `session_start_in_file_sec` into `yaml_snippet` / `recommended_session_starts`, while candidate list / drift / default waveforms highlight only the first non-reference guest.
- Weak correlation / missing anchors: rely on VAD + listening.
- Pipeline `align_tracks` locks equal-duration stems and manifest-pinned offsets (`hold` / `manual`) unless `align.realign` (`pipeline run --realign`) is enabled.

## Track topology (combined call recordings)

`engines/track_topology.py` (`classify_pair_topology`) classifies pairs from level envelopes (so phase-scrambled codec copies still match; every threshold is relative to each track's own voice and room floor):

| Kind | What it is | Handling |
| --- | --- | --- |
| `independent` | No steady copy of the peer found: isolated mics, or bleed too faint or smeared to follow | No topology action; de-bleed still runs its own detection |
| `bleed` | The peer leaks in well under the track's own voice | De-bleed removes it automatically |
| `contains_peer` | The track carries every word of the peer about as loud as its own voice, as a call's combined recording does beside a clean local mic | Not bleed: swap in the solo file, or extract with the peer track |
| `duplicate` | Each track contains the other: an accidental mixdown copy, or a combined recording whose own speaker never talks | Keep one |

Known limits: automatic level control drifting `>= 5 dB`, a peer louder than ~`+8 dB` over the owner, mutual loud bleed (`> -10 dB` both ways), or combined tracks beside ~`-10 dB` bleed can misclassify or read `unknown`; faint (`<= -24 dB`) or short reverberant bleed often reads `independent`.

### Topology report (`track_topology_tool`, `podcast bleed topology`)

`TrackTopologyService` (`track_topology.v1`) evaluates raw timeline audio over all dialogue track pairs (defaulting to the first 30 minutes if `end` is omitted, setting `window.truncated`). Clean mics and bleed stop at the pair list; `contains_peer` and `duplicate` become actionable findings with 10 s (or fallback 5 s) listen previews (`engines/topology_preview.py`):

| Finding | Actions |
| --- | --- |
| `combined_call_recording` | **Replace with solo file** (`track_set_media_tool`, host only), or **Extract automatically using** the peer (`debleed_tracks_tool`) |
| `duplicate` | **Replace with solo files**, or **Mute** one copy (`track_set_mute_tool`) |

Prepare (`gui/web/src/stages/prepare/TopologyCard.tsx`) surfaces cards for `combined_call_recording`, `duplicate`, and loud `bleed` (`peer_level_db >= -15`). Case 4 (a multi-speaker track with no reference peer) remains open.

## Assigning speakers

The tool does not guess speaker names. List **one speaker per person** in `ingest.yaml`: normally one file, or several takes of one mic as that speaker's `sources`. Omit intro/outro/SFX from `speakers`.

## Split one recording by speaker

### Decision: No blind automatic multi-speaker-count detection; Speaker Split stays user-initiated

<!-- decision
id: D-no-blind-multi-speaker-count
status: accepted
date: 2026-12-12
decided-by: calebn
evidence:
- #5693 (closed NOT_PLANNED, 2026-12-12): four empirical rounds across three corpora (AMI meetings, four Zoom sets, and the shipped split engine) showed blind speaker counting (0.19 to 0.80 exact) and count verification (0% to 24% undercount catch, 14% to 35% false warnings) fail reliability bars
- #5839: cross-track topology (`contains_peer`, `duplicate`, and loud `bleed`) runs only where peer tracks supply acoustic evidence, with a 10 s listen preview
- #5840: Split Speakers remains user-initiated where the user provides the speaker count
enforced-by:
- tests/test_track_topology.py::test_each_topology_is_recognised
- tests/test_speaker_split.py::test_a_split_needs_two_or_more_speakers
- gui/web/src/stages/prepare/TopologyCard.test.tsx::plays and stops preview audio with solo restore and dispatches Replace / Extract / Mute actions cleanly
- docs-sync: decision-alignment
-->

ShareCut does not guess how many speakers sit on an unreferenced single track (`#5693`). Cross-track topology (`TrackTopologyService`) flags combined or duplicate tracks only when peer tracks provide acoustic evidence (`#5839`), while splitting a single recording into per-speaker lanes stays user-initiated with an explicit speaker count (`#5840`).

`podcast speaker split` (`SpeakerService.split_speakers`, MCP `speaker_split_tool`, and Studio's **Split speakers** panel / `POST /api/speaker/split`) splits a single multi-speaker recording into one lane per speaker so each voice can be levelled, EQ'd, and cut independently (#1095).

```bash
podcast speaker split --project P --track room --speakers 3 --dry-run
podcast speaker split --project P --track room \
  --enroll "Caleb=37.6:47.6" --enroll "Audra=428.5:434.1" --enroll "Lana=270.7:278.3" --apply
podcast speaker split --project P --track room --speakers 2 --crosstalk lane --apply
```

- **Agent approval & plan caching:** `speaker_split_tool` apply submits `SplitSpeakers`, which waits for host approval (`pending_host_approval`) unless agent review is `off`. Dry runs return a `plan_token` (or `null` if read-only) and cache what was heard for `PLAN_GRACE_SEC` (24 hours in `edits/speaker_plans.split_plan_heard`); passing `plan_token` back applies with the exact previewed voices and refuses if the track's recording changed.
- **Inputs & error codes:** Speaker count is required (`--speakers` / `speaker_count`, or host-set `set-speaker-count` — never inferred, never taken from an agent-set count in `speaker_split_tool`). Studio accepts 2–8; CLI `set-speaker-count` accepts 1–64. Optional `--enroll NAME=START:END` (source seconds) seeds named clusters while un-enrolled voices cluster and receive remaining `--name` values (or `Speaker N`) in first-speech order; explicit `--name` must include every enrolled name. Enrollment windows cut to `< 50 ms` at EOF are dropped; invalid spans raise `enrollment_span_invalid`, empty enrollment raises `enrollment_empty`, and all-past-EOF spans raise `enrollment_past_end`. Requires the ECAPA ONNX model (`model_needed` when absent; `speaker_backend_unavailable` when unavailable or on the CI mock backend).
- **Storage & non-destructive lane model:** Decodes temporarily to 16 kHz mono (`SampleScratch`, ~230 MB/hr, cleaned on exit; full disk stops before mutating). `edits/speaker_split.py` mutates in one undoable `ProjectWorkspace.mutate()` entry: all lanes reference the original `media.path` with `mute_regions` (20 ms centered cross-fades so lanes sum back cleanly), words/comments/cuts/pending suggestions migrate by midpoint ownership, and `editorial.speaker_splits[]` records turns ([episode-format-v2.md](episode-format-v2.md#timeline-and-render)).
- **Crosstalk & room tone:** Default `--crosstalk owner` keeps flagged crosstalk on the likeliest speaker's lane (no double playback); `--crosstalk both` opens every talking speaker's lane (+6 dB mix); `--crosstalk lane` routes crosstalk to a shared `Crosstalk` lane. `--room-tone-fill` is off by default so open lanes do not double the room bed.
- **Post-split & lane edits:** `Transcribe` (`edits/split_transcribe.py`) transcribes once and distributes words by turn; `Balance` levels each lane only where it plays; `Align` (`edits/split_align.py`) moves split lanes together unless one was nudged/trimmed/replaced (`<track_id>~left` leaves the split). Moving a span (`podcast speaker move-lane-span` / `speaker_move_lane_span_tool`) transfers turns, words, mutes, volume points, and comments in one undo step (`edits/lane_pieces.py`); merging two lanes (`podcast speaker merge-lane` / `speaker_merge_lane_tool`) keeps all post-split edits and drops the split record if one lane remains. Whole-word ignores/mutes span all lanes containing parts of that word (`edits/word_mutes.py`).

### Known limitations

#### Decision: Accept that a short reply can land on the wrong speaker's lane

<!-- decision
id: D-split-short-reply-limit
status: accepted
date: 2026-10-12
decided-by: calebn
evidence:
- #1204: in the shortened enrolled ECAPA fixture `CONTROL-short-reply.wav` (16 kHz mono, 22.8 s, 10.8 s of enrollment before a 12 s excerpt), Lana's reply at source 492.16 to 492.72 s is saved inside an Audra turn and plays on Audra's lane. The result is identical before and after #1200, whose changes preserve quiet turns but leave clustering, scoring and Viterbi alone
- #1204 diagnosis on main 6033d77a: the first error is the embedding, before temporal decoding. The detected reply (input 13.96 to 14.56 s) scores Caleb 0.1611, Audra 0.2075, Lana 0.0945 against the enrolled prototypes; the contextual scores and the Viterbi pass also choose Audra. The original channels and enrollment support Lana as the primary speaker, but do not rule out simultaneous Audra speech
- #1204 rejected: duration-matched enrollment means and fixed cohort calibration (select Caleb); whole declared three-second enrollment spans (select Audra at every boundary variant); symmetric pretrained embedding centering (Audra), where the backend already matches SpeechBrain's default verification; the cached alternate representation (Audra with current, whole-span and actual-duration enrollment; uniform one-frame boundary variants fail to establish recovery); temporal settlement and a switch-cost-only change, which add no missing identity evidence
- #1204 untested: a candidate that passes the actual detected reply and then independent short-utterance validation on the existing source material, plus speaker and boundary controls
- #1095 failure modes: 83% of the attribution errors on the lab tape sit within 0.5 s of a speaker change and 73% inside talk spurts under 1 s, which a 1 s embedding window cannot name
manual-review: owner, on a user report: no test pins this limitation because no fix is known, and the lab fixture is private. The owner reopens #1204 on a user report of a short reply on the wrong lane, or when a method that identifies short utterances exists and passes the actual-run gate, such as a short-utterance embedding or source separation, then the controls listed in the issue and candidate listening approval
-->

When it happens: a very short turn (under ~1 s, e.g. "yes" or "uh-huh") scores closer to a neighbour's enrollment than to the replier's own. The lanes still sum cleanly in the mix, so the error is heard when soloing, processing lanes separately, or cutting by speaker.

What to do:

- Listen at hand-overs after `--apply` (per [podcast-speaker-attribution SKILL.md](../.agents/skills/podcast-speaker-attribution/SKILL.md)) and inspect `low_confidence_sec` (`confidence < LOW_CONFIDENCE`, `0.5`) in `--dry-run`.
- To re-try with enrollment, have the host undo the split and re-run `speaker_split_tool` with clean per-speaker `enrollment` spans (note #1204 found whole spans can still miss very short replies).
- To fix an isolated span, select it and run **Move to {speaker}** (`podcast speaker move-lane-span` / `speaker_move_lane_span_tool`, one undo step; range mute alone only silences the wrong lane).
- If blind clustering split one person into two lanes (nothing flags an over-high count yet, #1340), use **Merge {speaker} into {speaker}** (`podcast speaker merge-lane` / `speaker_merge_lane_tool`).

Additional attribution failure modes (`engines/speaker_split.py`, `engines/speaker_hand_overs.py`):

- **Crosstalk with learned embeddings:** Two simultaneous voices embed between speakers rather than matching both (`SpectralBackend` in `tests/test_speaker_split.py` adds amplitudes unlike learned ECAPA embeddings), so embedding-based crosstalk flags have low precision/recall and default to `owner` rather than `both`.
- **Latched speech:** Hand-overs inside a continuous voiced run with no nearby pause stay at the Viterbi boundary and are flagged (`±0.25 s` crosstalk) rather than cutting mid-word arbitrarily.
- **No-contrast tracks:** Tracks lacking at least `6 dB` (`MIN_RANGE_DB`) between floor and speech (such as gated constant-level speech) cause hand-over settlement to abstain and preserve provisional Viterbi labels.
