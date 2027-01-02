# Pipeline

Default step order (see [transcript-workflow.md](transcript-workflow.md) for transcript layers):

1. `ingest_tracks` — Probe audio, validate paths
2. `transcribe_tracks` — faster-whisper per dialogue track and extra source file ([§ `transcribe_tracks`](#transcribe_tracks))
3. `align_tracks` — Conversation-clock placement by bleed phrases or own-speech gaps; default on ([§ Conversation align](#conversation-align-align_tracks--gate))
4. `require_align_accept` — Gate until align is done or waived (`align.accept.mode`); auto-waives with `--unattended` or `PODCAST_BATCH=1` when `waive_unattended`, never above `align.large_move_sec`
5. `debleed_tracks` — Pass 1 pre-compression acoustic de-bleed (`debleed.enabled`, default on) across aligned dialogue tracks before room-tone extraction, gate fill, pass-1 stems, and reconciliation; writes `artifacts/debleed/<track_id>_<hash>.wav` and `timeline.tracks[].debleed` with restore inverse. Bypassed when `debleed_disabled: true`; clean tracks stay `debleed: null` ([audio-engineering.md](audio-engineering.md#de-bleed-child-processes))
6. `extract_room_tone_beds` — Cut a room-tone bed from each bedless dialogue track (**no-op** unless `room_tone.extract_bed`, default on; [§ Room-tone extraction](#room-tone-extraction))
7. `fill_gate_holes` — Room tone under recorder noise-gate silence between words ([§ Gate fill](#gate-fill))
8. `merge_transcript` — Build stored combined source-clock transcript (legacy combined-only text stays intact when no per-source transcripts exist)
9. `render_dialogue_stems` — Pass-1 per-track stems for audibility (queues no waveform pyramids)
10. `reconcile_transcript` — Pass 1 audibility/bleed suppression and aligner-evidence re-flagging ([transcript-workflow.md](transcript-workflow.md)); reuses converged counts when inputs are unchanged (`artifacts/reconcile/reuse.json`; `transcript_mode: off` removes it)
11. `precorrect_transcript` — Glossary, optional speaker attribution, cross-track text sync; reuses converged outputs when inputs are unchanged (`artifacts/precorrect/reuse.json`), while still marking `setup.sign_offs.refine` pending
12. `require_transcript_refine` — Hard agent gate (`refine-done` / waive; auto-waives with `--unattended` / `PODCAST_BATCH=1` under `waive_unattended`, never in an assistant's `pipeline_run`). Stays clear through approved cuts and renders; stales only on word text changes ([transcript-workflow.md § What stales a refine decision](transcript-workflow.md#what-stales-a-refine-decision)). `analysis.unsure_word_confidence` (0.7) is the single unsure-word threshold
13. `analyze_prosody` — Cache per-track prosody profile for `audition_context` (`prosody.enabled`, default on; no-op without `praat-parselmouth`; [§ Prosody profile](#prosody-profile))
14. `analyze_focus_cuts` — Writes `artifacts/focus_outline.md` (agent outline, not a cut list); no-op unless `focus.enabled` ([§ Long raw sessions](#long-raw-sessions-content-cut-before-tighten))
15. `focus_from_transcript` — No-op unless `focus.auto_apply`
16. `analyze_fillers_pauses` — Propose filler and long-pause edits (**no-op** unless `tighten.enabled`). Uses `tighten.edit_mode` (`ripple` or `mute`, which keeps time and never drops a mute for `min_gap_after_filler_sec`), `tighten.intensity` ([§ Intensity presets](filler-cut-quality.md#intensity-presets)), voice-floor safety (`kept_voice`; [filler-cut-quality.md](filler-cut-quality.md)), and binds each padded cut's room tone ([decision](filler-cut-quality.md#decision-a-cut-plays-the-room-tone-it-was-bound-to))
17. `tighten_from_transcript` — Apply filler/pause decisions needing no review (**no-op** unless `tighten.enabled`); pause trims failing filler checks wait for `approve_edits`
18. `apply_sound_actions` — Propose and apply each non-speech sound's suggested action (lower or leave; [§ Non-speech sounds](filler-cut-quality.md#decision-non-speech-sounds-get-a-suggested-action-not-a-cut-or-keep-verdict)) in one undo step. **On by default** (`tighten.apply_non_speech`), independent of `tighten.enabled`: reuses `analyze_fillers_pauses` proposals from the same run or self-scans with `word_probe` off, never applies editorial hits, drops sounds already matching an existing `editorial.sound_actions` record (≥75% overlap on the same track/recording), holds laughs whose peer-speech read fails, lowers laughs under peer speech on their own track, and leaves solo laughs
19. `debleed_tracks` — Pass 2 post-ASR refinement: layers off-speaker room-tone replacement onto the pass-1 artifact using reconciled transcripts before cleanup, compression, leveling, and final stems
20. `clean_audio` — F0-adaptive high-pass (`0.78 * f0_p10_hz` clamped to 58–110 Hz, 80 Hz fallback) on dialogue (skipped on fresh empty chains with positive clean-source evidence; [§ Automatic cleanup bypass](audio-engineering.md#automatic-cleanup-bypass)), plus calibration/pruning of unbypassed default `agate` (> insufficient contrast) and `afftdn` (> 35 dB SNR)
21. `compress_tracks` — Single `acompressor` per dialogue chain (clean-source bypass on fresh empty chains; shipped-default `compression.threshold_db` calibrated for 3–6 dB peak gain reduction; explicit override honored verbatim; `makeup_db` 0–36 dB; overwrites existing compressor from `podcast_standard` / `add_effect` in place and removes extras — skip with `--skip compress_tracks` or `pipeline_run(skip_steps=["compress_tracks"])`)
22. `balance_tracks` — Gain-stage dialogue from post-FX loudness gated to each track's non-suppressed words (ungated without transcript); logs `balance_levels` on `gain_db` or `balance_basis` changes and reuses matching stored basis
23. `assemble_timeline` — Final stems after edits and FX
24. `reconcile_transcript` — Pass 2 post-FX audibility refresh
25. `mix_with_music` — Stage music/intro/outro `gain_db` relative to dialogue (`mix.music_under_vo_db`, -18 dB; `mix.duck_db`, -10 dB, `0.0` disables ducking), fades (`mix.fade_in_sec`, `mix.fade_out_sec`), and ducking while keeping `fader_db` ([audio-engineering.md](audio-engineering.md), [envelopes.md § Mix fades](envelopes.md#mix-fades); explicit dips use `ApplyDucking`). Refreshes stale unmuted segment-lane stems (`N segment lane stems refreshed`; [segments.md § Insert](segments.md#insert)) without re-rendering dialogue stems, assembles any missing stem first (raising `stem_missing` if still absent), and reuses `premix.wav` when inputs are unchanged
26. `master_loudness` — Two-pass linear loudnorm (or gain + limiter under true-peak ceiling; [§ Mastering plan](audio-engineering.md#mastering-plan--mastering-qc)), rebuilding stale/missing premix first; writes `artifacts/master_qc.json` and `artifacts/mastered.hash`, reusing `mastered.wav` when premix and `master.*` match ([§ Mastering cache](audio-engineering.md#mastering-cache))
27. `export_deliverables` — Audio (`export.wav: false` skips WAV; `export.formats` overrides default MP3), SRT, Markdown, and chapters when present; re-masters if `mastered.hash` mismatches and writes `artifacts/export_qc.json` (`ok` gates shipping); reuses unchanged outputs

Cached mix/master WAVs are header-validated (RIFF/RF64 structure, declared payload, frame alignment) without decoding samples; malformed/truncated WAVs or invalid `master_qc.json` trigger regeneration. Transcript quality always runs **before** focus/tighten.

**One recording of several speakers.** `podcast speaker split` / `speaker_split_tool` / Studio **Split speakers…** runs *before* the pipeline: it creates per-speaker lanes sharing the media (muted off-speaker) that flow through per-lane FX, compression, and balance, while equal-length lanes are held by `align_tracks` ([multitrack-ingest.md § Split one recording by speaker](multitrack-ingest.md#split-one-recording-by-speaker)).

## `transcribe_tracks`

**Reuse & overwrite.** Reuses a stored transcript when `audio_sha256` matches (re-hashing only when file size or mtime changed; hashless legacy/seeded transcripts with words are adopted unless ASR caches show other audio). Runs ASR only for missing transcripts, changed audio, a changed explicit `transcribe.language`, or `transcribe.overwrite: true` (`--force` / `force_transcribe`). Replacing a `user_edited` transcript is refused in unattended runs (`TranscriptOverwriteRefused`) unless confirmed (`overwrite_edited`), and blocked in assistant runs while the host reviews agent edits; attended runs overwrite with a warning.

**Language.** Records normalized lowercase primary code on `Transcript.asr_language` and `Transcript.language` (`en` fallback). An explicit differing `transcribe.language` (`en-US`/`EN` match `en`) re-transcribes on the next run; auto (`null`, `""`, `auto`, or non-string — quote YAML `"no"` for Norwegian) never re-transcribes. Legacy transcripts without `asr_language` compare `Transcript.language` (`en` default) without stamping. Language changes never replace `user_edited` tracks without `overwrite_edited`.

**Decode.** Uses faster-whisper Silero VAD (`transcribe.vad`) and `transcribe.decode` (`temperature: [0.0, 0.2, 0.4]` YAML/MCP-only via `transcribe.decode.temperature`, `hallucination_silence_threshold: 2.0`, `condition_on_previous_text: true`; when false, sends vocabulary as `hotwords`). Prompt leads with `transcript_context.DEFAULT_PROMPT_PRIMER` unless `transcribe.initial_prompt: false`. Each file uses a freshly seeded model (`engines/transcribe.py` `DECODE_SEED`) for same-machine determinism (different hardware, model size, or thread count may still vary). VAD/decode options belong to the ASR cache key; reused transcripts keep old words until Re-transcribe. Segment-only decodes cap `confidence` at `0.55` (`0.5` without `avg_logprob`).

**Flags & repetition loops.** Words whose loudest 10 ms frame is below their track's `LevelProfile.audibility_floor_db` or digital silence are flagged `suspect_hallucination` (kept, never deleted; reused transcripts re-flag when audio, filters, spans, gains, placement, or media revisions change; undecodable tracks skip silence filtering and keep aligner-evidence flags). Low punctuation tracks emit `transcript_timing.json` → `punctuation_flags`. Before ASR cache writes and on old-cache reads, squeezed runs (≥12 words, starts ≤62.5 ms apart in a >16 words/s stretch, plus words within 62.5 ms before the run) with own-text zlib ratio ≥2.4 or window `compression_ratio` >2.4 (fixed, independent of `transcribe.decode.compression_ratio_threshold`) are dropped and recorded in `transcript_timing.json` → `asr_loops`. Reused transcripts still holding loops are repaired via `repair_reused_loops` (own-text test only, reopening refine; skipped if `user_edited`, locked/ignored/`timing_edited`, or deliberate text; Undo restores and next run drops again). See [engines/asr_loops.py](../src/podcast_mcp/engines/asr_loops.py).

**Forced alignment & Re-time words.** `transcribe.forced_alignment.enabled` (English only) is a tri-state: `null` (default) = on if `word-aligner` is downloaded (`podcast bootstrap --component word-aligner`), `false` = Whisper times, `true` = require model (fails up front if missing). Streams 16 kHz mono f32 (`SequentialWindowReader`) and writes `alignment_score` (mean CTC posterior); unplaced words (posterior <0.05 or silent) keep Whisper times clamped between neighbors (zero-length clamp → `deferred`). Scores below `transcribe.forced_alignment.min_word_score` (0.01, `0` = off) set `suspect_hallucination` only when the track lacks speech there or another dialogue track is `evidence_bleed_margin_db` (3.0 dB) louder (`reconcile_transcript` checks the cross-track half; extra source files skip the gate). Outcomes write to `transcript_timing.json` → `forced_alignment`. Run-only `retime_words` (`--retime-words`, `pipeline_run(retime_words=true)`) re-aligns reused transcripts from their ASR cache without running Whisper (falls back to unprimed pre-#769 prompt keys; cannot combine with `--force`; `user_edited` tracks require `overwrite_edited`; fails up front if aligner fails to load; `podcast transcribe` re-times only via ASR).

**Word spans, progress & parallelism.** After final timing, dialogue words exceeding `analysis.heuristics.max_short_token_sec` (1.0 s for filler/backchannel/discourse tokens) or `max_word_audibility_sec` (2.0 s otherwise) whose voiced audio fits the cap shrink onto voiced runs near the span end (searching `word_span_end_slack_sec` = 0.3 s past end) or last cap seconds (`trimmed_from` kept); words holding more voice than the cap are marked `overlong` ([transcript-workflow.md § Word-span plausibility](transcript-workflow.md)); `timing_edited`, ignored, and undecodable words stay untouched. Summary begins `"N processed, M reused"` (processed excludes re-timed jobs). Cancel stops between tracks, segments, and alignment passes (`CancelledProgress`). On CPU with ≥2 workers (≥8 usable cores at 4 threads each) and RAM headroom, tracks run concurrently: `min(tracks, usable_cores // 4, 0.7 * free_RAM / (0.8 GB + model_size))` (2.4 GB default/unknown model; Linux `free_RAM` respects cgroup caps); GPUs run serially. Serial CPU uses ≤4 threads (`OMP_NUM_THREADS` honored only serially); cache keys exclude thread count.

### Decision: A changed project language re-transcribes, and the plan says so

<!-- decision
id: D-language-change-retranscribes
status: accepted
date: 2026-11-13
decided-by: calebn
evidence:
- #3511
- owner, 2026-11-13: "Go" to redoing transcripts made in the old language and saying so in the plan
enforced-by:
- tests/test_transcript_language_status.py::test_stale_and_edited_stale_tracks_are_listed_in_track_order
-->

Changing the project language marks the affected transcripts out of date. The next run transcribes them again, and Prepare says so first. Hand-edited transcripts are kept unless the replacement is confirmed.

### Decision: English stays the default transcription language

<!-- decision
id: D-transcription-default-english
status: accepted
date: 2026-11-30
decided-by: calebn
evidence:
- #4712
- PR #4819
- owner, 2026-11-30, passed on by the owner's assistant: keep English as the default and reword the help text
manual-review: calebn reviews any change to the shipped `transcribe.language` default
-->

The default language is English. Auto-detect may be offered later as an option.

## Room-tone extraction

`extract_room_tone_beds` (`depends_on=(require_align_accept,)`, `noop_unless=room_tone.extract_bed`, default on) cuts a bed from each bedless dialogue track's own audio ([audio-engineering.md § Extracted room-tone bed](audio-engineering.md#extracted-room-tone-bed)) before steps that pick or bake fills (`tighten`, `apply_sound_actions`, `fill_gate_holes`).

- **Invariants:** Music/intro/outro tracks never get beds; gated stems (closed-gate frames outnumber quiet live frames) are refused and keep comfort noise (partly gated tracks can still get a bed); recorded/assigned beds are never replaced; extracted beds whose source audio changed are re-cut; turning `extract_bed` off keeps existing beds (undo `after extract_room_tone_beds` or `ClearExtractedRoomToneBed` removes them; `--from` a later step skips extraction).
- **Persistence:** Prepare saves `meta.room_tone_extract_bed` on toggle; `podcast episode set-room-tone-extract --project P --mode on|off` always saves; `pipeline_set_config_tool` / `PUT /api/pipeline/config` save only on change (assistant changes wait for host approval); CLI `--set room_tone.extract_bed=false` is run-only.
- **Errors & logging:** Records `extract_room_tone_beds` in `editorial.edit_log`; per-track failures report `step_error` with reason (`unsafe_path`, `access_denied`, `disk_full`, `unreadable_file`) without stopping the run.

### Decision: Extract room tone only for a track that needs it

<!-- decision
id: D-room-tone-extract-missing-beds
status: accepted
date: 2026-10-09
decided-by: calebn
evidence:
- #1216 owner direction: keep existing beds and reuse only clean audio from the right recording setup
enforced-by:
- tests/test_room_tone_extract.py::test_the_bed_is_cut_from_the_clean_stretch_and_describes_its_source
- tests/test_room_tone_extract.py::test_a_recorded_bed_is_never_replaced
- tests/test_room_tone_extract.py::test_no_clean_audio_leaves_the_track_untouched_and_says_why
- tests/test_record_landing.py::test_missing_acked_room_tone_lands_only_with_registered_bed
-->

Use a clean sample of [3 to 8 seconds](audio-engineering.md#extracted-room-tone-bed) from the track's own recording. A gap in
the transcript alone cannot establish that the audio is clean. If no sample
qualifies, leave the track without a bed and explain why. Report a problem
with a recorded or assigned bed instead of silently replacing it.

For recorded beds, distinguish capture, upload and confirmed registration in
the project. Keep the audio recoverable if registration fails. Include available
beds in the full-quality ZIP and carry referenced audio in portable projects.
Check the session and microphone before [reusing a recorded bed](recording-session.md#decision-a-recorded-room-tone-is-kept-a-new-session-asks-the-host-first).

### Decision: Explicit removal of an extracted room-tone bed persists

<!-- decision
id: D-room-tone-explicit-removal-persists
status: accepted
date: 2026-12-06
decided-by: calebn
evidence:
- https://github.com/calebn/sharecut-studio/issues/3578#issuecomment-7458910842
enforced-by:
- tests/test_room_tone_bed_commands.py::test_remove_sticks_across_real_automatic_runs_and_explicit_extract
- tests/test_room_tone_bed_commands.py::test_clear_and_explicit_extract_restore_intent_with_history
- tests/test_room_tone_bed_commands.py::test_failed_explicit_extract_preserves_opt_out_and_saved_project
- tests/test_room_tone_extract.py::test_explicit_clear_after_automatic_plan_recheck_cannot_publish_bed
- tests/test_room_tone_choice_persists.py::test_switch_off_in_studio_survives_a_restart
- tests/test_room_tone_choice_persists.py::test_a_run_given_other_settings_keeps_the_saved_switch
-->

A per-track Clear (`ClearExtractedRoomToneBed`) removes the current extracted bed and saves that track’s opt-out. Later automatic runs keep it off and report `auto_extract_disabled`. A successful explicit Extract restores the bed and clears the opt-out; a failed Extract leaves it off. Undo and Redo restore the bed and its opt-out together. To prevent automatic extraction on that run, turn off **Cut a room-tone bed from each track's quiet stretch** under **Clean and level** in Prepare’s Advanced settings or pass `--set room_tone.extract_bed=false` in the CLI. Either option skips automatic extraction for every track in the run. Prepare saves the setting with the project (`meta.room_tone_extract_bed`) when you change the switch, even back to the default; a reset clears it. Later Studio, CLI and MCP runs start from it. `podcast episode set-room-tone-extract --project P --mode on|off` saves the mode you give, even when it equals the default. `pipeline_set_config_tool` and `PUT /api/pipeline/config` save it only when you change it: naming the value already in effect saves nothing, and a `reset` call only clears it. An assistant's `pipeline_set_config_tool` change applies in the server process at once, but saving it with the project waits for the host's approval at either agent review setting. The CLI override applies only to the current run. You can still use Extract room tone on an individual track.

| Setting | Default | Meaning |
|---|---|---|
| `room_tone.extract_bed` | `true` | Cut a bed for every eligible dialogue track without one (except explicit opt-outs); never replaces recorded/assigned beds; re-cuts if source audio changed. |

### Decision: Room-tone beds are on by default, and recorded room tone wins

<!-- decision
id: D-room-tone-beds-on-by-default
status: accepted
date: 2026-11-10
decided-by: calebn
evidence:
- #3601
- #3651
- 2026-11-09 owner blind listen chose the extracted bed in all ten pairs
- owner, 2026-11-10: "if we have specially recorded room tone we can use that"
- #2265
- #2680
- owner, 2026-10-29: recorded room tone first, otherwise "create some from the quietest part of the track"
- decided 2026-10-29: pad tone recorded then quietest
enforced-by:
- tests/test_room_tone_extract.py::test_the_default_run_fills_bedless_voices_and_leaves_recorded_and_music_alone
- tests/test_room_tone_extract.py::test_a_recorded_bed_is_never_replaced
- tests/test_room_tone_extract.py::test_a_recorded_bed_still_lands_over_an_extracted_one
- tests/test_room_tone.py::test_recorded_room_tone_bed_is_preferred_over_track_air
- tests/test_room_tone.py::test_unusable_bed_falls_back_to_track_air
-->

By default a project extracts a room-tone bed for each voice track that lacks one. A specially recorded bed always takes precedence over an extracted one. An edit pad is filled from the track's recorded room tone when it has a usable bed; otherwise the tone is taken from a quiet stretch of the track itself.

## Gate fill

`fill_gate_holes` (`depends_on=(ingest_tracks,)`) fills recorder noise-gate digital silence between words (`artifacts/gate_fill/{track}_{digest}.flac`, `timeline.tracks[].gate_fill`, summed under media at render/analysis so raw audio stays byte-identical; `audio_stream: 0` on multi-stream media). Unchanged tracks reuse `artifacts/gate_fill/reuse.json` (`gate_fill.mode: off` removes it); media replaced mid-run is refused; Restore and undo revert changes. See [audio-engineering.md § Gate fill](audio-engineering.md#gate-fill-fill_gate_holes).

| Setting | Default | Meaning |
| --- | --- | --- |
| `gate_fill.mode` | `auto` | `auto`: fill digital-zero / near-floor gate holes using recorded bed first, else speech-matched comfort noise (stays silent if noise is within 15 dB of speech or unmeasurable). `off`: clear all fills. |
| `gate_fill.fade_ms` | `10` | Raised-cosine fade inside each hole (clamped to half the hole when shorter). |

## Long raw sessions: content cut before tighten

Default pipeline makes no content cuts (`focus.enabled: false`, `tighten.enabled: false`). On long raw sessions (pre-show chatter, off-topic runs, meta talk), perform **content cuts before tightening** (timeline seconds, all dialogue tracks):

1. **Content cut first** (read whole transcript via `podcast edit transcript` / `get_transcript`; get explicit sign-off when exceeding the 15% guard; cut from episode end toward start so earlier timestamps remain valid):
   - **Off-topic / meta runs** (latest first): `podcast edit suggest-handoff-cut --keep-left-end <L> --keep-right-start <R>` (`suggest_handoff_cut_tool`, omitting track/speaker so all dialogue lanes must be quiet) → `podcast edit ripple-delete --start <cut_start> --end <cut_end> --no-inaudible-opt` (`ripple_delete_tool(..., use_inaudible_opt=false)`). See [inaudible-cuts.md § Narrative handoffs](inaudible-cuts.md).
   - **Dead start last:** search first kept line (`podcast edit search --query "<first kept line>"` / `search_transcript_tool`) → `podcast edit ripple-delete --start 0 --end <timeline_start − ~0.5>` (`ripple_delete_tool`).
   - Pass `--track <id>` / `track_ids` for every track to cut (speech on unlisted tracks prompts confirmation). Use ripple deletes, not per-track `cut_time_range_tool` / `apply_edit_plan_tool` (peer speech holds those via `speech_energy_guard`).
2. **Then tighten:** approve pending content cuts first so their words leave the transcript, reject any prior tighten proposals (`podcast edit reject --ids …` / `reject_edits_tool`), then run `podcast propose-edits` (`propose_edits`).
3. **`analyze_focus_cuts`** writes an outline (`artifacts/focus_outline.md`), not a cut list; skipped unless `focus.enabled: true`.

Skills: **podcast-pipeline-run**, **podcast-edit-natural-language**, **podcast-tighten-dialogue**, **podcast-focus-episode**. Tools: [nl-editing.md § Long raw sessions](nl-editing.md#long-raw-sessions-content-cut-before-tighten).

## Prosody profile

`analyze_prosody` (`kind=tooling`, `depends_on=(precorrect_transcript,)`, `noop_unless=prosody.enabled`) caches a non-mutating per-track delivery profile (pitch, rate, energy, voice quality, prominent words, phrase boundaries). `audition_context` (`play_context` / `audition_context_tool` / `guest_audition_context`) and `GET /api/project/prosody` read the cache only; no-op without `praat-parselmouth` (`prosody` extra — no torch/openSMILE).

- **Status & access:** `tracks[].prosody.status` is `fresh` (`segments[]` capped at 6 + `truncated`), `missing` / `stale` (host-only `hint`), or `unavailable` (`error` redacted; guests receive `prosody unavailable`). Guest projections receive allowlisted `tracks[].prosody` and `prosody_notes` without hints or exception text.
- **Staleness:** Triggers on word changes (ripple, suppression, refine), audio/gate-fill/algorithm/parselmouth version changes, unreadable media, stream mismatch, or staged `prosody.*` param drift. Standalone `--only analyze_prosody` requires reconcile + precorrect first.
- **Segments & thresholds:** Word gaps ≤ `prosody.segment_gap_sec` (1.0 s), split past `prosody.max_segment_sec` (30 s), or energy runs without a transcript. Computes F0 (`pitch_floor_hz` 75 / `pitch_ceiling_hz` 500), rates, pauses ≥ `pause_min_sec` (0.25 s), energy thirds/`drop_db`/`trend` (±1.5 dB), Praat voice-report flags (jitter >1.04%, shimmer >3.81%, HNR <7 dB; unmeasured = `0.0`/`false`), top `top_prominent_words` (5), and boundaries ≥ `boundary_min_strength` (0.3; segment end always included). No `NaN` emitted.
- **Downstream consumers:** F0 `p10_hz` drives F0-adaptive high-pass; articulation rate and boundary strength scale pause-floor retention and trailing-silence absorption (falling back to `0.18 s / 0.55 s / 0.40 s`).
- **Cache:** `transcripts/prosody/{track_id}_{audio16}_{inputs16}.json` under `{track_id}.lock` (600 s timeout); raises instead of caching if media changes mid-run; cancel checked per track/chunk/segment ([persistence.md](persistence.md), [engines/prosody.py](../src/podcast_mcp/engines/prosody.py)).
- **Not implemented ([ROADMAP.md](../ROADMAP.md)):** Wavelet Prosody Toolkit CWT, AuToBI ToBI labels, openSMILE/eGeMAPS cross-check, desktop sidecar `prosody` extra, stored F0 contour, and direct `chapters` boundary consumption.

## Conversation align (`align_tracks` + gate)

`align_tracks` runs after ASR while bleed phrases remain in the transcript ([edits/conversation_align.py](../src/podcast_mcp/edits/conversation_align.py), [engines/bleed_latency.py](../src/podcast_mcp/engines/bleed_latency.py), [multitrack-ingest.md](multitrack-ingest.md)):

0. **Locks first.** Equal-duration stems (within ~50 ms) get `hold`; a single same-length clip in a mixed set gets `same_length_prior`. Record-room takes/segments and late-added room audio are held at their session-clock positions (`room_offset_sec`); `meta.ingest_alignment` (`align_method: "manual"`) pins keep `manual` across renames/splits; virgin identity holds rebase once onto reference lead-in. Only `align.realign: true` (`--realign`) re-scores locked tracks.
1. **Bleed n-grams.** Weighted-median Δt requiring ≥ `align.min_bleed_matches` (5) clustered n-grams with ≥ `align.bleed_min_share` (0.3; filler/stopword n-grams 0.2x). Δt below `align.bleed_identity_sec` (capped at `align.large_move_sec`) requires waveform xcorr confirmation, else holds at 0. (Older projects trusting 2 matches can set `min_bleed_matches: 2`, `bleed_min_share: 0`.)
2. **Own-speech / VAD gaps.** Coarse-to-fine sweep bounded by longest dialogue file (`align.max_offset_sec: 0` = auto); confident moves >2 s refine to silence midpoints (±2 s, ≤~0.3 s drift).
3. **Late join (`gaps_late`).** Places first speech island after leading silence into host silence when turn-taking beats identity.
4. **Fallback.** Confident smaller gap offsets apply; unconfident offsets hold at 0 (`same_length` or `weak_hold`).
5. **Bleed latency & lane clocks.** 30 ms level envelopes in 30 s windows where source out-levels mic by ≥6 dB (window correlation ≥0.4, ≥0.15 over shifted nulls; ≥5 windows, ≥60% within `align.bleed_lag_tolerance_sec` = 0.04 s). Fits linear drift ≤300 ppm (`bleed_latency.tracks[].decision`):

   | Reason | Decision | Action |
   | --- | --- | --- |
   | `latency` | apply | Placed at `offset - latency` (`bleed_lag`); `manual` lanes get a proposal (`align.realign` applies). |
   | `copy_later` | propose | Only copy-later pairs exist (could be loudspeaker/monitoring); proposed in `candidate_offset_sec`, never auto-moved; nudge with `move_clips_tool` if latency. |
   | `conflict` / `drifting` | flag | Pair residuals exceed tolerance or only drifting pairs exist; left in place. |
   | `aligned` / `reference` / `no_bleed_evidence` | keep | Within deadband (`align.bleed_lag_deadband_sec`, 0.02 s), reference, or no measurable bleed. |

   - **Latency steps (`engines/bleed_lag_segments.py`):** On `latency`/`aligned` single-file lanes, cross-validated step search over silences ≥60 ms stores `Clip.timing` steps inside own silences (`negative` skips silence, `positive` leaves room tone; [decision](multitrack-ingest.md#decision-step-a-lane-at-its-silences-with-a-timing-map)).
   - **Lane clocks (`engines/bleed_lag_path.py`, `bleed_lag_wave.py`, `bleed_lag_session.py`, `edits/align_lane_clock.py`):** Full-file waveform + envelope joint solve for `drift_ppm` (≤300 ppm, ≤150 ppm when stepping) and silence steps; skipped when `conflict`/`copy_later` lacks two-way deadband agreement, multi-file lanes, unreadable media, or mapped reference. Emits `(listen after pauses)` / `Faint bleed` notes on low-evidence/unverified spans or 0:00 clip boundaries.
6. **Missing word starts (`edits/clipped_onsets.py`).** Snaps words whose onset appeared on another mic > tolerance before own-track opening (`snapped_from`, `Align tracks` comment; skips `timing_edited`); also runs when align is skipped ([multitrack-ingest.md § Word starts missing from their own track](multitrack-ingest.md#word-starts-missing-from-their-own-track)).

**Large moves, placement & reuse.** Moves > `align.large_move_sec` (1.0 s) require waveform xcorr (≥3 windows, peak ≥ `align.large_move_min_peak`, ≥10 SD, residual ≤ `align.acoustic_agree_sec`), else stay `unconfirmed_hold` (reported in `conversation_align.json`, gate, and QC). Whole-file clips re-place directly; split/trimmed/rippled tracks slip source ranges in place (leaving `skipped_reason` if empty or same-source stacked); writes `meta.ingest_alignment` and `artifacts/alignment/conversation_align.json`. Unchanged inputs skip planning (`reused alignment`) while re-applying cached onset judgments (`artifacts/alignment/onsets.json`, [edits/align_reuse.py](../src/podcast_mcp/edits/align_reuse.py)).

**Gate & QC.** `require_align_accept` blocks until `podcast align done` / waive (`waive_unattended` auto-waives unattended runs except moves > `align.large_move_sec`; assistant runs never auto-waive; unchecking `align_tracks` disables the gate without disabling `merge_transcript`). `export_qc.json` records:
- `alignment`: stretch-by-stretch relative drift against reference (slivers <1 s ignored; reference holes scored against closer flanking reference clip — known limitation: multi-cut reference holes score against outer flankers), flagging unaccepted/stale drift above threshold, `unconfirmed_hold` moves, and missing/unreadable artifacts (warnings when `align.accept.mode: off`).
- `timebase`: `stacked_clips` (same-media overlap >50 ms unmuted, hard issue; `podcast doctor` also warns), `unmapped_words` (outside clips, hard issue), `inverted_words` (end < start - 20 ms, hard issue), `zero_length_words` (padded to 1 ms via `word_source_span` and `SessionTimeline.map_word_spans`, warning), and post-ripple `max_drift_sec` (warning).

CLI/MCP: `podcast align status|brief|done|waive` / `align_*_tool`. Skill: **podcast-align-audio**.

**Step reporting & errors.** Each step returns a summary stored on `PipelineStepLog.message` (`Completed {step}: {summary}`). `PipelineService.run()` returns `PipelineRunResult` (`last_step`, `steps`, `export_qc`, `export_qc_path`, `ok`). Studio failures list `Finished before it stopped:` with sanitized messages (no tracebacks/host paths); terminal snapshots carry `result.export_qc` + `result.export_qc_path`. Intra-step phases use `resolve_progress()` ([progress.md](progress.md)).

## Configurable run (GUI / MCP)

In-flight job snapshots include `step_progress: { step, unit, current, total, fraction, eta_sec }` when determinate with total >1 (`unit` is `tracks` for `transcribe_tracks`, `balance_tracks`, `extract_room_tone_beds`, `render_dialogue_stems`, else `items`, or `seconds` for `master_loudnorm`/`master_qc_measure`; `eta_sec` requires `seconds`, `fraction >= 0.15`, elapsed ≥8 s, live child; whisper.cpp has no total). Host Transcribe step entries include `reuse: { reused, recomputed }`.

Prepare stages working-set switches in process memory (not persisted except `meta.room_tone_extract_bed`, [saved with the project](#decision-explicit-removal-of-an-extracted-room-tone-bed-persists); [gui-viewer.md](gui-viewer.md)). Studio Prepare and MCP share the working set:

- **Config & working set:** `GET`/`PUT /api/pipeline/config`, `POST /api/pipeline/analyze`, `pipeline_get_config_tool`, `pipeline_set_config_tool`, `pipeline_analyze_tool`, `pipeline_run` (**podcast-pipeline-tune**). `ProjectWorkspace.effective_config()` (and `run_defaults_for(project)` for `PipelineService.export_audio` / `render_final`) resolves one config per request (`EditService.propose_tighten`, Play, proxies, and `edits/` / `engines/` never read YAML directly; `tests/test_effective_config.py` pins this, except `config.shipped_tighten_defaults()` for intensity baselines).
- **Schema contract:** `PARAM_FIELDS` in `pipeline/meta.py` binds `.agents/defaults/pipeline.yaml` defaults/types (`defaults_dir()` finds `podcast_mcp/defaults/pipeline.yaml` in wheels) with `_ParamSpec` specs (`param_specs_prepare.py`, `param_specs_mix.py`). `scripts/export_pipeline_params.py` generates `contracts/pipeline-params.json` (`make generated-check` fails on drift).
- **Target variants:** `POST /api/export/deliverables`, `export_audio_tool(target=...)`, and `podcast pipeline export-audio --target ...` accept `target` (`broadcast` -23 LUFS, `podcast` -16, `streaming` -14) using an immutable verified current premix; no range (`export_range_target_conflict`) or folder support, and isolated generation requires safe dirfd support (`export_variant_storage_invalid` elsewhere).
- **Models:** `whisper_models` reports cached weights (`components.whisper.state`: `installed` only when `transcribe.model` weights exist). Runs fail fast (`model_needed`) if ASR needs missing weights; Studio prompts **Get**. On Intel Mac + ONNX Runtime 1.23.2, `PODCAST_MCP_WORD_ALIGNER_MODEL` overrides raise `model_override_unsupported`.
- **Assistant limits:** Under `agent_review=required`, assistant `pipeline_run` / `transcribe_track` hold until approved (`pending_host_approval`, tracked via `run.item_id` or `list_edit_decisions_tool`) and cannot waive gates, bypass an unclear gate (`align_accept_required` / `transcript_refine_required`), or replace `user_edited` transcripts ([decision](share-tokens.md#decision-host-agent-edits-wait-for-the-host-by-default)). Under `agent_review=off`, runs execute immediately, export only new files (no feed file; taken names wait on MCP or exit 1 in CLI), coerce `waive_unattended` to `require`, block weakening gate modes / `align.large_move_sec`, and refuse `export.formats[].extra_args` on export.
- **CLI & validation:** `podcast pipeline run` supports `--unattended`, `--skip`, `--realign`, `--force` (run-only; persisted equivalent is `transcribe.overwrite`), `--retime-words`, `--set path=value` (run-only; rejects unknown dotted keys and unknown `effects.<preset>`), and `--strict/--no-strict`. `podcast pipeline list|config|analyze [--json]` inspect state without persisting (`config` marks overrides `*`). `ALLOWED_CONFIG_TOP_KEYS` gates top-level keys across MCP/GUI; `merge_pipeline_config` validates `tighten.filler_pad_mode` (`silence` | `room_tone`), `align.accept.mode`, and `analysis.transcript_refine.mode`; `config/setting_kinds.py` and `services/pipeline/run_limits.py` validate scalar/list types, `mix.duck_db` (`-30.0..0.0`), and `export.formats` / `export.captions` before running.
- **Analyze:** `POST /api/pipeline/analyze` (cancellable `kind=analyze`) emits `reasons[]` with `evidence` and `report_summary.tracks[]`; `apply` deep-merges `patches` only (never `enabled_steps`; `pre_aligned` only suggests skipping `align_tracks`, which assistants cannot omit).

### Analyze checks

| code | measured | threshold | patch |
| --- | --- | --- | --- |
| `hum` | mains hum detector | fixed heuristic | seeds `effects.noise_reduction` |
| `noise_floor` | astats noise floor against the stem's voice level | within `NOISE_FLOOR_UNDER_VOICE_DB` = 35 dB of it | none (advisory) |
| `gate_overreach` | gate risk/issues from cleanup | risk in `{high, medium}` or issues present | `effects.gate` threshold -6 dB (once per call) |
| `bleed` | bleed ratio | `AnalysisPolicy.bleed_ratio_warn_threshold` | none (advisory) |
| `clipping` | peak level / flat factor | peak ≥ `CLIPPING_PEAK_LEVEL_DB` (-0.3), or flat factor > 0 with peak ≥ `CLIPPING_MIN_PEAK_DB` (-20) or unmeasured | `compression.makeup_db = 0.0` |
| `pre_aligned` | equal-duration dialogue stems | `DURATION_EPS_SEC` | none; `suggested_skip_steps: ["align_tracks"]` |
| `digital_silence` | blocks within `DIGITAL_SILENCE_LSB` (2) steps of zero at file bit depth (`engines.asr_silence.peak_envelope`) | `DIGITAL_SILENCE_VAD_RATIO` = 0.5 | `transcribe.vad.enabled = true` (only when VAD was off) |

### Decision: The non-speech sound scan stays in the pipeline

<!-- decision
id: D-sound-scan-stays
status: accepted
date: 2026-10-31
decided-by: calebn
evidence:
- #2889
- owner, 2026-10-31: "We want to keep the sound scan."
enforced-by:
- tests/test_apply_sound_actions_step.py::test_the_defaults_apply_sounds_without_turning_tighten_on
-->

The scan for non-speech sounds is kept even though it is slow, and speed is sought without dropping it. It may be unchecked by default, and today it is on by default ([filler-cut-quality.md](filler-cut-quality.md#decision-non-speech-sounds-get-a-suggested-action-not-a-cut-or-keep-verdict)).

## Resume from a step

```bash
podcast pipeline run --project episode.sharecut --from precorrect_transcript
podcast pipeline run --project episode.sharecut --unattended
podcast pipeline run --project episode.sharecut --from tighten_from_transcript
podcast pipeline run --project episode.sharecut --from assemble_timeline
podcast pipeline run --project episode.sharecut --only master_loudness
```

`--from reconcile_transcript` resumes at pass 1; `--from assemble_timeline` includes pass 2 reconcile. Defaults live in `.agents/defaults/pipeline.yaml` (or `PODCAST_MCP_PIPELINE_DEFAULTS`); `effects:` is only a by-name overlay on `effects/presets.py` ([audio-engineering.md](audio-engineering.md#effect-presets-source-of-truth)). See [inaudible-cuts.md](inaudible-cuts.md), [filler-cut-quality.md](filler-cut-quality.md), and [audio-engineering.md](audio-engineering.md).

### CLI result and --strict

`pipeline run` prints `{status} {step}[: {summary}]` per step to stdout (TTY or not), followed when this run completed `export_deliverables` with `ok` by `Export QC: ok|FAILED (N issue[s]), M warning[s] (<path>)` and `Pipeline complete. Last step: {last_step}`. Default `--strict` exits 1 when this run exported and QC is not ok; `--no-strict` exits 0. Runs that do not export never read prior QC files and exit 0.

## Preview edit count

`podcast render-preview` and MCP `render_preview` return `edit_count` equal to current records in `editorial.edit_log` (matching `podcast info`'s `applied_edits`, including archived decisions and direct timeline edits), even with `rerender=false` or no premix. Pending/applied rows in `edit_decisions` do not contribute; undo/redo restore this count.

## Edits during a run

Each step commits progress (`last_completed_step`) and executes on a private copy swapped in atomically after completion, so concurrent reads/playback never see half a step and volume/mute/comment/cut edits survive:

- **Concurrent changes:** Independent undo/redo (comments, social clips, video, or faders during audio-only steps) merges cleanly. Undo/redo touching a running step's dependencies (`pipeline/run_dependencies.py`) halts in-process runs (`invalidated_run`) and fails external runs (`merge_conflict`) without writing step state (already-written media stays and is hash-checked next run). Failed/cancelled steps still publish non-conflicting partial edits.
- **Pre-cut shifting:** Additions made during a cutting step (pinned shots, titles, B-roll, comments, chapters, social clips, volume curves, suggestions, waiting recordings) are shifted by the step's cuts before saving; words falling inside a cut are archived (Restore recovers them) and auto camera shots re-cut ([video-editing.md](video-editing.md)).
- **Hard conflicts (`merge_conflict`):** Steps that cut reject concurrent track additions/removals on cut tracks, clip volume/fade/mute changes on cut clips, track role flips, conflicting transcript edits, or rejected suggestions that the step cut (logged as `error`, never `ok`).

## Tighten params

Pipeline auto-tighten stays **off** (`tighten.enabled: false`) until the golden-ear bar in [filler-cut-quality.md](filler-cut-quality.md) (`StepMeta.noop_unless` / `pipeline.meta.step_noop_reason`). Manual `propose-edits` / `apply-edits` still read these keys:

| Key | Default | Role |
|-----|---------|------|
| `tighten.enabled` | `false` | Run `analyze_fillers_pauses` / `tighten_from_transcript` |
| `tighten.apply_non_speech` | `true` | Run `apply_sound_actions` independently of `tighten.enabled` (`false` leaves sounds pending) |
| `tighten.intensity` | `medium` | `light` / `medium` / `aggressive` preset overlay at propose time |
| `tighten.repetition_candidates` | `true` | Propose review-only `repetition:` / `restart:` hits (`light` disables) |
| `tighten.retake_candidates` | `true` | Propose review-only `restart:retake:` hits (`light` and `repetition_candidates: false` disable; never auto-applied) |
| `tighten.retake_max_gap_sec` | `20.0` | Max gap (s) between Take 1 and Take 2 for separated retakes |
| `tighten.filler_words` | um, uh, erm, ah, like, you know, sort of, kind of | Lexicon (case/punctuation-insensitive match) |
| `tighten.discourse_markers` | like, you know, sort of, kind of | Demoted tokens: candidate only with adjacent disfluency/repeat, pause ≥ `discourse_pause_sec`, or confidence < `discourse_confidence_max` (`[]` disables) |
| `tighten.backchannels` | uh huh, uh-huh, mm hmm, mm-hmm, mm hm, mm-hm, mhm, uh-uh | Matched before fillers and never proposed (`backchannel:{phrase}` skips; `[]` disables) |
| `tighten.discourse_pause_sec` | `0.35` | Flanking pause qualifying a discourse marker |
| `tighten.discourse_confidence_max` | `0.6` | ASR confidence below this qualifies a discourse marker |
| `tighten.filler_next_word_lead_in_ms` | `80` | Kept before next word's onset when pad replaces filler ending ≥40 ms prior; else `inaudible_cuts.min_word_margin_ms` |
| `tighten.filler_prev_word_lead_out_min_ms` | `40` | Min previous-word release kept |
| `tighten.filler_prev_word_lead_out_max_ms` | `250` | Max previous-word release kept |
| `tighten.filler_prev_word_look_ahead_ms` | `300` | Release look-ahead window |
| `tighten.filler_post_pad_fade_in_min_ms` | `15` | Min fade-in after pad/mute |
| `tighten.filler_post_pad_fade_in_max_ms` | `120` | Max fade-in after pad/mute |
| `tighten.filler_post_pad_look_ahead_ms` | `120` | Post-cut audio read for sizing fade-in |
| `tighten.filler_post_pad_hot_under_speech_db` | `7` | Edge-under-speech offset hitting max fade-in |
| `inaudible_cuts.max_shift_ms` | `80` | Max word/waveform snap shift (trailing passes may extend end further) |
| `tighten.isolated_filler_candidates` | `true` | Propose lone hard fillers without a cluster (`light` disables) |
| `tighten.min_filler_cluster` | `2` | Min cluster hits required for discourse markers (or hard fillers when isolated off) |
| `tighten.max_pause_sec` | `1.2` | Inter-word gap triggering pause trim |
| `tighten.breath_handling.enabled` | `true` | Co-remove adjacent breaths and keep splice edges in air; pause trims shrink to longest cross-track quiet stretch (`imperceptible` if <10% loss; `:air_edges` if >10 ms off paced span; [filler-cut-quality.md](filler-cut-quality.md#decision-pause-trims-cut-only-air-and-apply-when-they-pass-the-filler-checks)) |
| `tighten.filler_pad_mode` | `room_tone` | Fill for ripple pads and mutes: `room_tone` (recorded bed, else track quiet stretch 0.15 s clear of speech/silence, none on digital-gated tracks; [filler-cut-quality.md](filler-cut-quality.md) § Where room tone comes from) or `silence`; invalid values rejected |
| `tighten.acoustic_gap_filler.enabled` | `true` | Propose review-only non-speech/missed-word acoustic runs in ASR gaps (never auto-cut) |
| `tighten.acoustic_gap_filler.min_gap_sec` | `0.35` | Shortest gap scanned (floor `0.35`) |
| `tighten.acoustic_gap_filler.max_run_sec` | `1.5` | Longest voiced run proposed (ceiling `1.5`) |
| `tighten.acoustic_gap_filler.max_frames` | `600` | 10 ms frames per window (ceiling `600`, ~6 s) |
| `tighten.acoustic_gap_filler.word_probe` | `true` | Differential ±1.5 s Whisper check (`:possible_word`, `word_probe:unavailable|failed|language_unsupported`; forced off in `apply_sound_actions` self-scan) |
| `tighten.acoustic_gap_filler.vad_backend` | `heuristic` | Breath rejection backend (`heuristic` or `silero` with heuristic fallback) |

Ordinary source-remove proposals require continuous unique playback geometry (`source_geometry` skip across prior holes), start pending, coalesce only generator-owned IDs, validate `operation_scope` on canonical ripple lanes, and recheck survivors from the stable post-MUTE state on auto-apply (`imperceptible`, `discourse:*`, `acoustic:*`, `word_probe:*` counts reported in summaries; see [filler-cut-quality.md](filler-cut-quality.md)).

## Export formats

```yaml
export:
  wav: true
  formats:
    - ext: mp3
      codec: libmp3lame
      bitrate_kbps: 128
  # Add flac, opus, m4a, etc.; omit `formats` for legacy single MP3 (`mp3_bitrate_kbps`)
```

### Decision: Studio offers a short list of tested audio presets

<!-- decision
id: D-studio-audio-presets
status: accepted
date: 2026-12-06
decided-by: calebn
evidence:
- #2260 owner answer (comment 7462212031) settled the Deliver and range export lists, including AAC in M4A and preserving configured variants.
enforced-by:
- tests/test_studio_export_presets.py::test_catalogue_uses_exact_existing_recipes_and_reports_independent_availability
- tests/test_studio_export_presets.py::test_legacy_configured_recipes_do_not_pick_up_ordinary_preset_defaults
-->

The server supplies the ordinary Studio format choices: MP3 (128 kbps), WAV, FLAC and **M4A (AAC)** in Deliver; WAV (default), MP3 (192 kbps) and M4A in Edit's range Export options. Select one or more available formats. Deliver continues to write WAV automatically when the project enables it; existing configured recipes are retained without substituting another codec. Unavailable presets show why. M4A is offered beside MP3 and FLAC. It is one tested codec and container pair: AAC-LC from FFmpeg's `aac` encoder in an `ipod` (M4A) container at 128 kbps (a low-rate source such as 8 kHz mono comes out lower, because the encoder caps its rate), keeping the source's channel count and tagging title and album (`M4A_AAC`, pinned to the Deliver export settings by `contracts/export-presets.json`). A bare `{ext: m4a}` entry in `export.formats` or `export-audio --formats`, or `m4a` in a bounce's `formats`, gives it; an `m4a` entry that sets other keys is encoded as written, and still needs its codec and the `ipod` muxer in the build. Hosts differ: Apple Podcasts' RSS feed and Spotify for Creators accept M4A/AAC, while Apple's subscriber upload takes WAV, FLAC or MP3. A raw `.aac` stream is not offered. A build without the encoder or the `ipod` muxer, or one whose encoder listing cannot be read, refuses an `m4a` export by name before it encodes. Opus, Vorbis and AIFF are not ordinary picker presets; existing configured recipes remain available.

Each `formats` entry passes `-codec:a`, `-b:a`, optional `-f`, `sample_rate`, `channels` (`1` averages channels), and `extra_args` (assistants cannot set or export with `extra_args`; [decision](share-tokens.md#decision-host-agent-edits-wait-for-the-host-by-default)).

```bash
podcast pipeline export-audio --project episode.sharecut
podcast pipeline export-audio --project episode.sharecut --formats '[{"ext":"opus","codec":"libopus","bitrate_kbps":96}]'
podcast pipeline export-audio --project episode.sharecut --formats '[{"ext":"m4a"}]'
podcast pipeline export-audio --project episode.sharecut --target streaming
```

- **Shared exporter:** Deliver, CLI `export-audio`, MCP `export_audio_tool` (optional `formats`, `target`), and `export_deliverables` share `export_episode_deliverables` (`{"paths": [...], "master": {...}}`). Refreshes timeline-clock SRT + Markdown (plus existing TXT/VTT) and [Podcasting 2.0 JSON chapters](https://github.com/Podcastindex-org/podcast-namespace/blob/main/docs/examples/chapters/jsonChapters.md) (`export/chapters.py`, v1.2, `startTime` ms-rounded; removes stale `.chapters.json` if empty). Host exports also read [podcast-feed.md](podcast-feed.md) and write `<name>.feed.xml` when the listing has no blocker without failing the export ([podcast-feed.md § Writing the feed file](podcast-feed.md#writing-the-feed-file)).
- **Staging & holds:** Captions and transcripts serialize before encoding; outputs stage to temps before replacing `export/` (not cross-file crash-atomic; Windows held files fail up front with `export_file_held`). Assistants overwriting existing files or taken Part names wait for host approval ([decision](share-tokens.md#decision-host-agent-edits-wait-for-the-host-by-default)).
- **Cancel:** Checked before mastering, before encoding, and mid-encode (mastering itself completes before cancel takes effect); leaves prior `export/` intact. Studio uses Deliver **Cancel** or `cancel_export_tool` (`export_running_elsewhere` if external process holds `artifacts/exporting/`); CLI handles first Ctrl+C (exit 130, second exits immediately, [cli/cancel.py](../src/podcast_mcp/cli/cancel.py)); MCP handles `notifications/cancelled` (`CancelledProgress`).

#### Export a Part of the episode

`export-audio --start S --end E [--name NAME] [--overwrite]`, MCP `export_audio_tool(start_s=, end_s=, name=, overwrite=)`, and host `POST /api/export/deliverables` (`range: {start_s, end_s, name?, overwrite?}`) export `[S, E)` from `premix.wav` (`PipelineService.export_part`, `export/part.py`) without altering `mastered.wav`, episode exports, or the feed.

- **Validation:** Missing pair, finite/≥1 s/in-timeline violations → `export_part_options_need_range` / `export_range_invalid` (400); combining with `target` → `export_range_target_conflict` (400). Masters range on its own target with 10 ms end micro-fades.
- **Naming & overwrite:** Default `<Episode> - Part <N>.<ext>`. Invalid stems → `export_part_name_invalid` (400); existing names → `export_part_name_exists` (409) unless `overwrite`; reserved episode names/symlinks/dirs → `export_part_name_reserved` (409) regardless of `overwrite`; lock-race collision → `export_part_name_taken` (409); OS replace failure → `export_part_replace_failed`; journaled swap recovery failure → `export_part_recovery_failed` ([util/atomic_render.py](../src/podcast_mcp/util/atomic_render.py)).
- **Sidecars & listing:** Transcript words with midpoint in `[S, E)` shift by `-S`; chapters active at `S` start at `0:00` (unless another begins within 0.5 s). Leaves `mastered.wav`, `export_render.json`, episode exports, and the feed untouched. Recorded in `artifacts/export_parts.json` (v2); Parts track edit-head staleness like canonical audio and are hidden from guests and archives.

### Applied export settings

Canonical exports snapshot defaults before the render-lock wait for files and evidence ([gui-integration.md § Export settings evidence](gui-integration.md#export-settings-evidence)). Named exports snapshot under the render lock and recheck under the project lock (head changes with only new comments/retry records pass). A named MP3 bitrate of `0` is invalid; missing/`null` uses `128`.

### Caption cue limits

```yaml
export:
  captions:
    max_duration_sec: 7.0
    max_chars_per_line: 42
    max_lines: 2
    min_duration_sec: 1.0
    merge_max_gap_sec: 1.5
```

Sentences interrupted by another recording (e.g., accepted take) split at the boundary. See [transcript-workflow.md § Captions](transcript-workflow.md#captions-srtvtt).

## Performance

Steps execute sequentially and commit `last_completed_step` synchronously for crash resume ([persistence.md](persistence.md)). Intra-step parallelism uses `performance.max_workers` (`0` = auto `cpu_budget()` capped at 8, `1` = serial; de-bleed child processes size independently by cores and RAM). `tests/benchmark_tighten.py` (`pytest -m slow`) guards tighten budgets (apply 2 s/range, propose 0.5 s/cut).

- **Thread-pool rules:** `cpu_budget()` (`util/hardware.py`) takes min(logical cores, affinity, container quota). Tighten candidate analysis runs threaded when `max_workers >= 2`, or when `0`/unset with enrolled speaker profiles; otherwise serial (without profiles, thread/decode overhead cancels gains). Background workers scale from a 4-core floor (`cpu_budget() * floor // 4`), capped so 70% free RAM fits a 3-hour decode per worker.
- **Accelerator:** `performance.accelerator` (`auto` default, or `cpu`; `PODCAST_ACCELERATOR=cpu` override) enables CUDA 12 (cuBLAS, cuDNN 9) GPU inference for speech-to-text only when model VRAM fits (falls back to CPU once on CUDA error; cache keys omit device). Apple Silicon (no CTranslate2 Metal; Core ML slower/heavier on ONNX) and all other models (aligner, speaker embedding, VAD) run on CPU (`scripts/benchmark_accelerators.py` tests accelerator paths).

### Render lock and publishing

- **Locks:** Stems/mix/master/export/Refresh/de-bleed apply take cross-process re-entrant `artifacts/render.lock` before project locks (never invert order; stem worker threads and readers never take it). Waiters are cancellable and time out after 60 min with `RenderBusyError` → `project_busy` (`debleed_tracks_tool` / `set_track_debleed_tool` wait ≤30 s).
- **Playback fallback:** Processed playback waits ≤2 s then falls back to segment render; premix/transport stems wait ≤2 s then serve disk audio with `render_busy` / `X-Sharecut-Render-Busy: 1` (HTTP 503 `project_busy` if missing).
- **Atomic swap:** Writes temp file, drops `.hash`, swaps via `os.replace`, then writes new `.hash` ([persistence.md](persistence.md)). Stem rendering aborts before publishing `track_outputs.json` if inputs changed mid-render.

### Single-pass timeline render

Each track stem renders in **one** `ffmpeg` call (`engines/ffmpeg/render.py::render_timeline` via `engines/timeline_render.py::render_track_from_timeline` / `_render_placed_track`), running track FX once over the assembled filtergraph and reading stream `0:a:0`:

| Operation | Filter used |
|-----------|-------------|
| Retained pieces and abutting ordinary clip bodies | `concat` |
| Connected soft clip join | `acrossfade` with `render.crossfade_curve` |
| Independent placed actors (gaps, overlaps) | `adelay` + unnormalized longest `amix` |
| Authored window extent after track FX | `apad=whole_dur` then `atrim=duration` |

Crossfades extend only the connected component ending in the predecessor; authored windows select source intersections before source removals and keep local edge fades. Graphs >8,000 chars pass via file; OS argv limits raise `render_command_too_long`. Unresolvable delayed-input rates raise `render_rate_unresolved`; empty data chunks on bleed Restore raise `bleed_restore_clock_invalid`.

### Per-track audio cache (the bigger win)

`analyze_fillers_pauses` decodes each raw track once per needed rate (8 kHz for join/RMS, 16 kHz for waveform/breath) and slices in memory; processed stems, reconcile/precorrect, pause levels (built in 30 s chunks per track), and level profiles share the same cache. Caching raw decodes provides the primary speedup (~10x), while thread-pool gains matter mostly for `assemble_timeline` and larger track counts.

### Decoding each raw recording once per process

Raw decodes memoize in-process by path, stat stamp (with ctime), rate, and ffmpeg build, spilling evicted entries bit-identically ([engines/decode_memo.py](../src/podcast_mcp/engines/decode_memo.py), `PODCAST_DECODE_MEMO_*` in [setup.md](setup.md); worst-case temp footprint: 1.5 GiB spill + 6 GiB spool + 3 GiB retained evidence = 10.5 GiB). Single-cut approvals read only the local window around the cut when all non-FX tracks have fresh standard-rate PCM stems with recorded level profiles (`artifacts/level_profiles/stems/<track>.json`); batches ≥2 or FX chains read whole tracks (Windows lacks ctime, so same-size/mtime rewrites are unseen).

### Keeping propose's track evidence until Approve

Whole-track propose evidence (8 kHz float32, ~110 MiB/track-hr; ~329 MiB with 16 kHz) persists between batches under `artifacts/track_evidence/` (`PODCAST_EVIDENCE_KEEP_MB=3072`, `0` disables via `PODCAST_EVIDENCE_KEEP_MB=0`, so `podcast edit cut-range` reuses it; skipped on Windows, tmpfs/ramfs, or <2 GiB free beyond entry; [engines/retained_evidence.py](../src/podcast_mcp/engines/retained_evidence.py), [evidence_records.py](../src/podcast_mcp/engines/evidence_records.py)).

### Reusing an approval check (`PODCAST_VERDICT_CACHE`)

Source-remove neighborhood checks are cached by default (`PODCAST_VERDICT_CACHE=0` disables; `PODCAST_VERDICT_VERIFY=1` asserts parity; [edits/verdict_cache.py](../src/podcast_mcp/edits/verdict_cache.py)), warmed via `/api/pending-preview/warm`, and skipped for >1 s fades entering the window, timing holes without source audio, unreadable files, or when pending mutes changed the base. Batch checks read pre-batch level profiles; if any cut holds, Approve all re-runs neighboring applied cuts from the pre-cut state. `PODCAST_APPROVE_WINDOW_LOG` appends per-cut metrics to `approve-windows.jsonl` ([edits/approve_window_log.py](../src/podcast_mcp/edits/approve_window_log.py)).

### Which fingerprint answers which question

- **File identity (`util/fingerprint.py` `file_stamp`):** Cheap stat check ("same file as before?").
- **Render inputs (`.hash` beside `artifacts/tracks/<id>.wav`/`premix.wav`/`mastered.wav`):** Built from current project state? `track_render_hash` tracks clip source, path, and `(dev, ino, size, mtime)` (plus gate-driving words for gated stems/proxies).
- **Content (`services/media/proxy_variants.py`):** Same audio bytes anywhere?
- **`audio_basis` (`engines/audio_basis.py`):** Listener-audible digest for review approvals (ignores `cp -a`/touch/chapters/comments; samples three 1 MiB windows on large files).

Never substitute one kind for another.

### Room-tone levels

With `tighten.filler_pad_mode: room_tone`, the first pad/mute fill scans 10 ms frame levels at 16 kHz (cached per file version), then picks windows checked with Silero ([engines/room_tone_pool.py](../src/podcast_mcp/engines/room_tone_pool.py)); `silence` reads nothing. Pools under `room_tone_pools/` key on absolute path and file version, record asynchronously in host/MCP (5-minute retry cooldown on failure), and apply starting on the next batch.

### Conservative bleed planning cost

Up to 16 immutable acoustic gate plans are reused while `(dev, ino, size, mtime)`, transcript metadata, placements, and policy match (plans cached, not PCM); gate-overreach reports separate noise vs transcript components. Cut approval builds chain-track RMS evidence once per distinct track state across concurrent batches using ≤ `MAX_EVALUATORS` (4) threads.

### Decision: Applying and approving edits should be near instant, with exact safety checks

<!-- decision
id: D-edits-near-instant
status: accepted
date: 2026-10-28
decided-by: calebn
evidence:
- #1958
- #1559
- owner, 2026-10-26: "We need to do that if it will help us get our edits to near instant"
- decided 2026-10-26: edits near instant
- #2356
- owner, 2026-10-26: chose exact checks over faster approximate ones ("Ok we can go with A"), and asked that arbitrary limits on the edit path be found
- decided 2026-10-26: exact edit checks
- #2340
- #2365
- owner, 2026-10-26: "Yes, we can turn it on by default"
- decided 2026-10-26: verdict cache on by default
- #2357
- #2545
- owner, 2026-10-28: "go for the bigger savings", asking that it be reported accurately
enforced-by:
- tests/test_verdict_cache.py::test_the_cache_is_on_by_default_and_off_when_disabled
- tests/test_windowed_approve.py::test_approve_reads_every_check_on_the_profile_before_the_batch
- tests/test_windowed_approve.py::test_auto_apply_reads_every_check_on_the_profile_before_the_batch
manual-review: calebn times approve, mute and solo on a real episode; no test can judge near instant; calebn reviews any change that makes a safety check approximate or adds a fixed limit to the edit path
-->

Applying and approving edits should feel as immediate as in a DAW, and the algorithm is reworked where needed to get there. Mute and solo should never wait on reprocessing. This is a target, not a measured guarantee. A cut safety check is not made approximate to speed up a first approval, and a limit on the edit path is justified by what the edit needs. Cut checks computed in the background are reused at Approve unless turned off. Every check in a batch reads the loudness profile as it stood before the batch, which gives the larger speed-up.

### Decision: The speed floor is a 2018 4-core machine, and extra hardware is used automatically

<!-- decision
id: D-speed-floor-2018-four-core
status: accepted
date: 2026-12-17
decided-by: calebn
evidence:
- #4461
- owner, 2026-12-17: "Yes but can we use more CPU/RAM if it's available?"
enforcement: pending #4461
-->

Editing speed is judged on a 2018 4-core x86 machine with 8 GB of RAM and an SSD, and the oldest supported Mac and iPhone. More cores, RAM or a GPU should be used with no setup. Nothing measures the floor yet, and today GPU use covers only speech-to-text on NVIDIA with the CUDA libraries already installed.

## Refusals

Input refusals raise a coded refusal (`util/coded_error.py`), never a bare `ValueError` (e.g., `pipeline_config_value_invalid` for invalid config values, `invalid_detail` for unknown audition detail levels), naming what was refused and how to fix it across CLI, MCP, and Studio ([contributing.md § Errors](contributing.md)).
