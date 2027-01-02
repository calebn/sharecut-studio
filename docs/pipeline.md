# Pipeline

Default step order (see [transcript-workflow.md](transcript-workflow.md) for transcript layers):

1. `ingest_tracks` — Probe audio, validate paths
2. `transcribe_tracks` — faster-whisper per dialogue track and extra source file. Rules: [§ `transcribe_tracks`](#transcribe_tracks).
3. `align_tracks` — Conversation-clock placement (bleed phrases / own-speech gaps); default on; uncheck for unrelated clips. See [§ Conversation align](#conversation-align-align_tracks--gate).
4. `require_align_accept` — Gate until align is done or waived (`align.accept.mode`). It auto-waives with `--unattended` or `PODCAST_BATCH=1` when the mode is `waive_unattended`, but never for a move above `align.large_move_sec`
5. `debleed_tracks` — Pass 1 pre-compression acoustic de-bleed (`debleed.enabled`, default on) across aligned dialogue tracks, before room-tone extraction, gate fill, pass-1 stems and reconciliation. Writes `artifacts/debleed/<track_id>_<hash>.wav` and records `timeline.tracks[].debleed` with its restore inverse. It needs about 1.8 GB of free disk per track-hour at 48 kHz and, when every track's duration is known, fails with a disk-space error before decoding when the volume is short ([audio-engineering.md § De-bleed memory and disk](audio-engineering.md)); its blocks run in up to four child processes of about 1 GB RAM each at 48 kHz (more at higher rates), with the same output as one process ([§ De-bleed child processes](audio-engineering.md#de-bleed-child-processes)). Tracks with `debleed_disabled: true` are bypassed; clean tracks without measurable bleed stay untouched (`debleed: null`).
6. `extract_room_tone_beds` — Cut a room-tone bed from each dialogue track that has none (**no-op** unless `room_tone.extract_bed`, default on). See [§ Room-tone extraction](#room-tone-extraction).
7. `fill_gate_holes` — Room tone under the digital silence a recorder's noise gate (Zoom) leaves between words. See [§ Gate fill](#gate-fill).
8. `merge_transcript` — Initialize the stored combined source-clock transcript. Legacy combined-only text stays intact when no per-source transcripts exist.
9. `render_dialogue_stems` — Pass-1 per-track stems for audibility (queues no waveform pyramids; `assemble_timeline` does)
10. `reconcile_transcript` — Pass 1: audibility/bleed suppression; also re-flags the aligner's no-evidence words now that the tracks share one clock ([transcript-workflow.md § Aligner evidence](transcript-workflow.md)). Reuses converged counts from the previous run when nothing it reads changed (summary prefixed `reused reconciliation: `; `artifacts/reconcile/reuse.json`; `transcript_mode: off` removes it)
11. `precorrect_transcript` — Glossary, optional speaker attribution, cross-track sync. A converged run is reused when its inputs are unchanged (summary prefixed `reused precorrect: `; `artifacts/precorrect/reuse.json`); a reuse still marks the refine gate pending (`setup.sign_offs.refine`)
12. `require_transcript_refine` — Hard agent gate (`refine-done` / waive). Auto-waives with `--unattended` / `PODCAST_BATCH=1` when the mode is `waive_unattended`, never in an assistant's `pipeline_run`. The decision stays clear through approved cuts and renders and goes stale only when word text changes ([transcript-workflow.md § What stales a refine decision](transcript-workflow.md#what-stales-a-refine-decision)). `analysis.unsure_word_confidence` (0.7) is the one line below which a word is unsure ([§ One unsure-word line](transcript-workflow.md))
13. `analyze_prosody` — Cache a per-track prosody profile for `audition_context` (`prosody.enabled`, default on; no-op without the optional `praat-parselmouth` backend). See [§ Prosody profile](#prosody-profile).
14. `analyze_focus_cuts` — Writes `artifacts/focus_outline.md`, an **outline for the agent, not a cut list** (its `focus:*` hints are optional). Off unless `focus.enabled`; when off it writes nothing and reports `skipped (focus.enabled=false)`. See [§ Long raw sessions](#long-raw-sessions-content-cut-before-tighten).
15. `focus_from_transcript` — No-op unless `focus.auto_apply`
16. `analyze_fillers_pauses` — Mark filler words and long pauses (**no-op** unless `tighten.enabled`). Manual `propose_edits` uses `tighten.edit_mode` (`ripple` default, or `mute`, which keeps the time, so pacing never shrinks or drops a mute to keep `min_gap_after_filler_sec`); every cut stays clear of the flanking kept words' voices, read against each track's own voice floor, or is skipped as `kept_voice` ([filler-cut-quality.md](filler-cut-quality.md), **Kept words keep their voice** and **Voice floor**). `tighten.intensity` overlays preset values at propose time ([§ Intensity presets](filler-cut-quality.md#intensity-presets)). The step also binds the room tone each proposed padded cut will play ([decision](filler-cut-quality.md#decision-a-cut-plays-the-room-tone-it-was-bound-to)), so preview and later approve play one fill.
17. `tighten_from_transcript` — Apply the filler and pause decisions that need no review (**no-op** unless `tighten.enabled`); a pause trim that fails a filler check waits for `approve_edits`
18. `apply_sound_actions` — Propose and apply each non-speech sound's suggested action (lower or leave; [§ Non-speech sounds](filler-cut-quality.md#decision-non-speech-sounds-get-a-suggested-action-not-a-cut-or-keep-verdict)) in this one step, so one undo reverts it. **On by default** (`tighten.apply_non_speech`; false leaves the sounds pending) and independent of `tighten.enabled`. It uses the project's proposals only when `analyze_fillers_pauses` completed earlier in the same run; otherwise it scans for sounds itself, with the Whisper word probe off, and keeps only the non-speech kinds. Filler, pause, repetition and restart proposals are never applied here. Only this step drops a sound already lowered or left (a record and a proposal that each cover at least 75% of the longer of the two), so a lower the editor removed by hand stays removed; `analyze_fillers_pauses`, `propose_edits` and Studio still list such a sound as pending. A laugh whose peer-speech check could not read audio stays pending and is reported as held. A laugh with another speaker over it is lowered on its own track; a laugh nobody talks over is left
19. `debleed_tracks` — Pass 2 post-ASR refinement: layers off-speaker room-tone replacement onto the pass-1 artifact using reconciled transcripts (and a verified room-tone bed where there is one, else the track's own quiet audio, or silence), before cleanup, compression, leveling and the final stems.
20. `clean_audio` — F0-adaptive high-pass (`0.78 * f0_p10_hz` clamped to 58–110 Hz, 80 Hz fallback) on dialogue, except a fresh empty chain with positive clean-source evidence ([§ Automatic cleanup bypass](audio-engineering.md#automatic-cleanup-bypass)). Also calibrates unbypassed default-parameter `agate` and `afftdn` effects to the track's levels (removing `afftdn` above 35 dB SNR and `agate` when contrast is insufficient)
21. `compress_tracks` — `acompressor` on dialogue, with the same clean-source bypass on fresh empty chains. A shipped-default `compression.threshold_db` is calibrated to the track's loud level for 3–6 dB peak gain reduction at any input gain; an explicit override is honored verbatim. `makeup_db` is 0–36 dB. The step owns each dialogue chain's single compressor: an existing one (an earlier run, the `podcast_standard` preset, `add_effect`) is overwritten in place (position and bypass kept) and extras are removed, both counted in the summary. To keep a hand-tuned compressor, skip the step: `pipeline_run(skip_steps=["compress_tracks"])`, `--skip compress_tracks`, or uncheck **Compress tracks**
22. `balance_tracks` — Gain staging from post-FX loudness, gated to the track's own non-suppressed words (ungated without a transcript); the summary reports the achieved level per track. A change to `gain_db` or `balance_basis` is logged as a `balance_levels` entry that Restore can revert. A track whose stored basis still matches reuses its measured loudness. A chain that cannot render reads stale in render status and raises in the step
23. `assemble_timeline` — Final stems after edits + FX
24. `reconcile_transcript` — Pass 2: post-FX audibility refresh (recomputes whenever stems or inputs changed)
25. `mix_with_music` — Stages each music, intro and outro track's `gain_db` relative to dialogue loudness (`mix.music_under_vo_db`, -18 dB; `mix.duck_db`, -10 dB, 0.0 disables automatic ducking), fades them (`mix.fade_in_sec`, `mix.fade_out_sec`) and ducks them under speech; `fader_db` stays the user's trim. Levels and explicit `ApplyDucking` dips: [audio-engineering.md](audio-engineering.md); fade points and reruns: [envelopes.md § Mix fades](envelopes.md#mix-fades). It reuses `premix.wav` (summary "reused premix.wav") when nothing the mix reads changed. Segment lanes (clips inserted from a segment, [segments.md § Insert](segments.md#insert)) are mixed without a fade envelope; a stale lane stem is re-rendered first (`N segment lane stems refreshed`), a muted lane is left alone, and this lane refresh never re-renders dialogue stems. If a stem the mix needs is missing the step assembles stems first (every stale stem, dialogue included) and raises `stem_missing` if one is still absent
26. `master_loudness` — Masters to the podcast target (linear two-pass loudnorm, or gain into a limiter when it does not fit under the true-peak ceiling; [§ Mastering plan](audio-engineering.md#mastering-plan--mastering-qc)). Rebuilds a missing or stale premix first; writes `artifacts/master_qc.json` and `artifacts/mastered.hash`. Reuses `mastered.wav` (summary "reused mastered.wav") when premix and `master.*` target are unchanged ([§ Mastering cache](audio-engineering.md#mastering-cache)); a hit only re-judges QC against the current tolerances
27. `export_deliverables` — Audio (WAV unless `export.wav: false`, plus MP3 by default or `export.formats`), SRT and MD when transcripts exist; re-masters when `mastered.hash` does not match ([§ Mastering cache](audio-engineering.md#mastering-cache); an episode with only `mastered.wav` and no `premix.wav` is re-assembled, re-mixed and re-mastered). Writes `artifacts/export_qc.json` (reconciliation staleness, mastering QC, unaccepted align drift, timebase problems); check `ok` before shipping. Unchanged audio formats and text sidecars are reused, and only changed or missing files are rendered and swapped

Cached mix and master WAVs are validated (RIFF/RF64 structure, declared payload, frame alignment) without decoding the audio, and empty, malformed or truncated ones are rebuilt; changed sample values, or a shorter WAV whose headers were rewritten consistently, are not detected. A `master_qc.json` without a `measured` value of numbers or `null` (or `null` itself) is regenerated.

Transcript quality runs **before** focus/tighten so search and narrative edits use reconciled, precorrected, refined text.

**One recording of several speakers.** Splitting a room or phone recording into a lane per speaker is not a pipeline step: run `podcast speaker split` (MCP `speaker_split_tool`) before the pipeline, with the speaker count (ShareCut Studio: track inspector → **Split speakers…**). The lanes share the recording's media, muted where another speaker owns the audio, and then run through every step above like any multitrack episode: per-lane FX, compression and balance. Equal-length lanes are held by `align_tracks`. See [multitrack-ingest.md § Split one recording by speaker](multitrack-ingest.md#split-one-recording-by-speaker).

## `transcribe_tracks`

**Reuse.** A stored transcript whose `audio_sha256` matches the media is reused (the media is re-hashed only when its size or mtime changed; legacy or seeded transcripts with words but no hash are adopted and stamped, unless the ASR caches show the track was only transcribed from other audio). ASR runs only for a missing transcript, changed audio, a changed explicit `transcribe.language`, or `transcribe.overwrite: true` (CLI `--force`, MCP/GUI `force_transcribe`, Studio **Re-transcribe**).

**Hand-edited transcripts** (`user_edited`). Replacing one, whether forced or because its audio changed, is refused in unattended runs (`TranscriptOverwriteRefused`) unless Studio Re-transcribe confirmed it (`overwrite_edited`), and in an assistant's runs while the host reviews agent edits. Attended runs overwrite with a warning and "N edited overwritten". Without that confirmation a language change never replaces one. The transcript is kept and the summary says "N edited track(s) kept in their earlier language (confirm replacing their edits to re-transcribe)".

**Language.** A transcript records the language ASR decoded in on `Transcript.asr_language` and `Transcript.language` (a lowercase primary code; `language` falls back to `en` when Whisper gave none). An explicit `transcribe.language` that differs (`en-US` and `EN` count as `en`) re-transcribes that track on the next run from Studio, `podcast pipeline run` or MCP `pipeline_run`. Auto (`null`, `""`, `auto`, or any non-string) never re-transcribes. YAML reads an unquoted `no` (Norwegian) as false, so quote `"no"`. A transcript with no recorded language is compared by `Transcript.language` (`en` unless set) and is never stamped with the requested one.

**Decode.** Silence is skipped with faster-whisper's Silero VAD (`transcribe.vad`) and decoding uses hallucination-safe options (`transcribe.decode`: temperature `[0, 0.2, 0.4]`, `hallucination_silence_threshold` 2 s; with `condition_on_previous_text` off, the vocabulary prompt is sent as `hotwords`). `transcribe.decode.temperature` is YAML / MCP `config` only. The prompt always starts with a fixed punctuation-priming sentence, with or without Terms, Guest names or a show title; `transcribe.initial_prompt: false` disables it. Decoding the same audio again on the same machine gives the same words; a different CPU or GPU, model size or thread count can change them. The VAD and decode options are part of the ASR cache key. Stored transcripts are still reused by `audio_sha256` and keep their old words until Re-transcribe. Every word keeps Whisper's segment uncertainty (`segment_avg_logprob`, `segment_no_speech_prob`, `segment_compression_ratio`); a segment without word probabilities gets a conservative `confidence` (at most 0.55, 0.5 without `avg_logprob`).

**Flags.** A word whose loudest 10 ms frame is under its track's own audibility floor, or is digital silence, is flagged `suspect_hallucination` (informational, never deleted). Reused transcripts are re-flagged when their audio, filter settings, word spans, gains, placement or media revisions change. A track that cannot be decoded adds "silence filter skipped on N track(s)", keeps only aligner-evidence flags and is retried next run. The summary also adds "low punctuation rate on `<track>`" (`transcript_timing.json` → `punctuation_flags`) when one dialogue track's rate is far below its peers'.

**Repetition loops.** A decode window that fails the compression-ratio check at every temperature can leave hundreds of copies of one phrase stacked in under a second. Before the ASR cache is written, and when an older cache is read, a run of at least 12 words squeezed together (starts at most 62.5 ms apart inside a stretch of more than 16 words in one second) is dropped when its own text has a zlib compression ratio of at least 2.4, or its decode window's `compression_ratio` is over 2.4 (that test ignores the text; older caches have no window ratios). The 2.4 is fixed, not `transcribe.decode.compression_ratio_threshold`. A word starting inside the run, or within 62.5 ms before it, goes with it. The summary adds "dropped N looped word(s) at A-Bs on `<track>`" (more than three jobs collapse to "... on M tracks, first at A-Bs on `<track>`") and `transcript_timing.json` → `asr_loops` has one entry per job that had a loop (`label`, `track_id`, `dropped`, `start`, `end`, `dense_words`, `looped_segments`). A stored transcript that is reused and still holds a loop is repaired on a plain re-run, with the own-text test only; Undo restores the words and the next run drops them again. It is left as stored, with a log warning, when it is `user_edited`, holds a person's or agent's decision on any word (locked, ignored, re-timed or corrected) or has deliberate text inside the loop. A repair reopens the refine review. Details: [engines/asr_loops.py](../src/podcast_mcp/engines/asr_loops.py).

**Forced alignment** (`transcribe.forced_alignment.enabled`, English only) re-times Whisper's words with a local CTC aligner. Unset (default) it is **on when the word aligner is installed** (`podcast bootstrap --component word-aligner`); `false` keeps Whisper's times; `true` requires the model and, without it, fails before touching any transcript with the download command, never falling back silently. A word it cannot place (mean posterior under 0.05, or a silent window) keeps Whisper's times, clamped between its re-timed neighbours (a word the clamp collapses to zero length is flagged `deferred`). `alignment_score` is the word's mean CTC posterior; a score below `min_word_score` (0.01, 0 = off) also sets `suspect_hallucination`, but only when the word's own track carries no speech over the span or another dialogue track is `evidence_bleed_margin_db` (3 dB) louder there (the other-track half is checked by `reconcile_transcript`, after `align_tracks`; extra source files get no gate). The summary reports "N words re-timed", "forced alignment kept Whisper timestamps on N track(s)", "forced alignment off: …" or "forced alignment unavailable: …", and "N reused track(s) not re-timed (Re-time words to re-time)" for reused transcripts whose aligner or score method is not the current one. `transcript_timing.json` → `forced_alignment` carries `enabled`, `requested`, `installed`, `blocked` and `reason`.

**Re-time words** (run-only `retime_words`: Studio **Re-time words**, CLI `--retime-words`, MCP `pipeline_run(retime_words=true)`) re-aligns, without running Whisper, the cached Whisper words of reused transcripts whose aligner or score method is not current; a cache made before punctuation priming is found by its older key. It cannot be combined with `--force`. Hand-edited transcripts need the same `overwrite_edited` confirmation, else "N edited track(s) not re-timed (confirm replacing their edits to re-time)". Other outcomes: "N track(s) with no ASR cache not re-timed (Re-transcribe to re-time)", "N reused track(s) re-timed from the ASR cache", "N track(s) not re-timed (forced alignment failed)", and `forced_alignment.retime` lists `retimed` / `failed` / `skipped_edited` / `skipped_no_asr_cache`. A Re-time words run with anything to re-time or transcribe fails before touching any transcript when the aligner cannot load. `podcast transcribe` re-times only by re-running ASR.

**Word spans.** Once times are final, implausible spans are trimmed on every dialogue transcript: a filler, backchannel or discourse token over `analysis.heuristics.max_short_token_sec` (1.0 s), or any other word over `max_word_audibility_sec` (2.0 s), whose voiced audio fits the cap shrinks onto its own recording's voiced runs nearest the span's end (searching `word_span_end_slack_sec`, 0.3 s, past it), or to the span's last cap seconds when none is voiced. The old span stays in `trimmed_from` and the summary adds "N implausible word span(s) trimmed". Spans a person set, ignored words and undecodable recordings are left alone. A word holding more voice than its cap keeps its times and is marked `overlong` ([transcript-workflow.md § Word-span plausibility](transcript-workflow.md)).

**Summary, progress and cancel.** The summary starts "N processed, M reused" (processed: jobs transcribed or served from the ASR cache, not re-timed ones). With faster-whisper, each ASR run reports `transcribe_audio` progress in audio seconds. Cancel stops before the next track, with faster-whisper between segments of the track being decoded, and before each alignment pass (`CancelledProgress`).

**Parallel tracks.** Tracks run side by side on the CPU when at least two workers fit (8 usable cores at the default 4 threads each) and free RAM allows. The worker count is min(tracks, usable cores // 4, 70% of free RAM divided by 0.8 GB plus the model size (2.4 GB for the default model and for unknown sizes)). On Linux, free RAM is the host's, capped by the process's cgroup allowance. A GPU runs them one after another. A serial CPU decode uses at most 4 threads (CTranslate2 picks the count when `OMP_NUM_THREADS` is set), and concurrent workers use 4 each. The thread count is not part of the transcript cache key. Results keep track order. The progress heartbeat names only the most recently registered track, so one slow track can look stalled while another advances. Measured on a 12-core Mac with three tracks: 474-564 s serial against 263-322 s side by side, peak RSS 4.2 GB to 7.2 GB.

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

`extract_room_tone_beds` (`depends_on=(require_align_accept,)`, `noop_unless=room_tone.extract_bed`, default on) cuts a bed from its own audio for each dialogue track that has none ([audio-engineering.md § Extracted room-tone bed](audio-engineering.md#extracted-room-tone-bed)). It runs before every step that picks or bakes a fill (tighten pads, sound actions, `fill_gate_holes`). Off, it decodes and changes nothing.

- Turning it on later does not rewrite a fill already baked. Turning it off does not remove extracted beds; one History undo of `after extract_room_tone_beds` does, per run. `--from` a later step skips it.
- Music, intro and outro tracks are never given a bed. A gated stem (closed-gate frames outnumber quiet live frames) is refused and keeps gate fill's comfort noise. A partly gated track can still get one, and gate fill then prefers it over comfort noise.
- A run on a project with bedless dialogue tracks cuts beds once per eligible track, including a project that ran before the default changed and a guest-started run (under the "before pipeline run" checkpoint). A staged step list that leaves the step unchecked keeps it off even with the switch on; reset the list or toggle the switch.
- Turn it off in Prepare's Advanced list (**Clean and level**) or with `--set room_tone.extract_bed=false`. It can run alone with `--only` or MCP `pipeline_run`.
- A run that extracts beds records an `extract_room_tone_beds` entry in `editorial.edit_log` that Restore can clear; replacing an existing extracted bed is history-only. One track can be extracted or cleared with `ExtractRoomToneBed` / `ClearExtractedRoomToneBed`.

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
| `room_tone.extract_bed` | `true` | Cut a bed for every eligible dialogue track that has none (except tracks explicitly cleared). A recorded or assigned bed is never replaced; a bed extracted from audio that has since changed is cut again. |

The summary reads `2 beds extracted (host 8.0 s, guest 5.5 s); 1 kept (recorded: has_bed); 0 none (...)`, with each kept or bedless track and the reason. One track's failure never stops the run; it is reported as `step_error`. A bed that cannot be written says why: `unsafe_path` (a symlinked `raw/` that leaves the project), `access_denied` or `disk_full`; `unreadable_file` covers audio that cannot be decoded and any other write failure.

### Decision: Room-tone beds are extracted by default, and a recorded one wins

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
enforced-by:
- tests/test_room_tone_extract.py::test_the_default_run_fills_bedless_voices_and_leaves_recorded_and_music_alone
- tests/test_room_tone_extract.py::test_a_recorded_bed_is_never_replaced
- tests/test_room_tone_extract.py::test_a_recorded_bed_still_lands_over_an_extracted_one
-->

Every project extracts a room-tone bed for each voice track that lacks one. A specially recorded bed always takes precedence over an extracted one.

## Gate fill

`fill_gate_holes` (`depends_on=(ingest_tracks,)`) fills the holes a recorder's noise gate leaves in a dialogue track. Zoom records each participant through a gate, so between words those tracks are exact digital zero and the mix drops to dead air wherever every track is gated at once. The fill is written to `artifacts/gate_fill/{track}_{digest}.flac` (digital silence outside the holes), recorded as `timeline.tracks[].gate_fill`, and summed under the track's media by render and source-clock analysis, so the track's own audio stays byte-identical and mutes, cuts and pads apply to both. On media with several audio streams the fill is measured on the first one (`audio_stream: 0`), and a fill whose `audio_stream` differs is ignored until the step runs again.

| Setting | Default | Meaning |
| --- | --- | --- |
| `gate_fill.mode` | `auto` | `auto` fills every dialogue track that has source-gate holes (digital-zero runs or lossy/dithered near-floor plateaus). It uses the track's recorded room-tone bed first, else comfort noise matched to its own noise under its speech. A track whose noise is not a floor (within 15 dB of its speech) or cannot be measured stays silent. `off` clears every fill. |
| `gate_fill.fade_ms` | `10` | Raised-cosine fade in and out inside each hole (half the hole when it is shorter), so the gate's edges keep every sample. |

The same media and settings write the same file. Unchanged tracks are reused across runs (`artifacts/gate_fill/reuse.json`; `gate_fill.mode: off` removes it), and media replaced during a run is refused. A run that changes a track's fill records an entry Restore can revert, and undo of `after fill_gate_holes` restores the previous fill. A track with no holes, such as a local recorder with a real room floor, is left alone. Rules, the comfort-noise estimate and lab evidence: [audio-engineering.md § Gate fill](audio-engineering.md#gate-fill-fill_gate_holes).

## Long raw sessions: content cut before tighten

The default pipeline makes no content cuts: focus and tighten are off, so a raw 28-minute session exports at 28 minutes. On a long raw session (pre-show chatter, off-topic runs, meta talk), do the **content cut before you tighten**. Tighten proposals in material you later remove waste review time for both the agent and the human. On the lab tape, 62 of 80 `propose-edits` hits fell in pre-show chatter that the human edit drops.

1. **Content cut first** (timeline seconds, all dialogue tracks). Read the whole transcript (`podcast edit transcript` / `get_transcript`, again from each `next_start_sec` until none is given) and decide the kept ranges. A content cut usually removes far more than the 15% guard, so get explicit sign-off on the kept ranges first. Then:
   - Cut from the end of the episode toward the start, so timeline times you already looked up stay valid. Otherwise search again after each ripple.
   - **Off-topic run or meta talk** (latest run first): run `podcast edit suggest-handoff-cut --keep-left-end <L> --keep-right-start <R>` (`suggest_handoff_cut_tool`). Then run `podcast edit ripple-delete --start <cut_start> --end <cut_end> --no-inaudible-opt` (`ripple_delete_tool(..., use_inaudible_opt=false)`). On the suggestion, omit track and speaker so all dialogue lanes must be quiet. See [inaudible-cuts.md § Narrative handoffs](inaudible-cuts.md).
   - **Dead start, last:** it is always the leftmost cut (`--start 0`) and shifts everything after it left, so cut it after every off-topic run. Find the first kept line's `timeline_start` with `podcast edit search --query "<first kept line>"` (`search_transcript_tool`). Then run `podcast edit ripple-delete --start 0 --end <timeline_start − ~0.5>` (`ripple_delete_tool`).
   - On each ripple delete, pass `--track <id>` (`track_ids`) for every track whose speech you mean to cut. Speech on any other track needs confirmation.
   - Use ripple deletes, not per-track `cut_time_range_tool` / `apply_edit_plan_tool` decisions. With peer speech in the window, those wait for review (`speech_energy_guard`, `on_conflict: review`) instead of rippling every track.
2. **Then tighten the kept range:** `podcast propose-edits` (`propose_edits`). The ripple dropped the removed words, so proposals come only from kept material, and there is no range argument. Content cuts still pending (`review_required`, not approved) keep their words, so approve them first. The ripple does not remove tighten proposals made before the content cut: reject them (`podcast edit reject --ids …` / `reject_edits_tool`) and propose again.
3. **`analyze_focus_cuts` is an outline, not a cut list.** It writes `artifacts/focus_outline.md` for the agent to read (**podcast-focus-episode**). Its heuristic `focus:*` hints are optional and often empty; it proposed 0 cuts on the lab tape. With the default `focus.enabled: false` it writes nothing and reports only `skipped (focus.enabled=false)`.

Skills: **podcast-pipeline-run**, **podcast-edit-natural-language** (content-cut tools), **podcast-tighten-dialogue**, **podcast-focus-episode**. Tool reference: [nl-editing.md § Long raw sessions](nl-editing.md#long-raw-sessions-content-cut-before-tighten).

## Prosody profile

`analyze_prosody` (`kind=tooling`, `depends_on=(precorrect_transcript,)`, `noop_unless=prosody.enabled`) gives the agent what a transcript cannot: pitch, rate, energy, voice quality, prominent words and phrase boundaries. It runs once per dialogue track's primary media, caches the result and never mutates the timeline. `audition_context` (`play_context` / `audition_context_tool` / `guest_audition_context`) and the DAW **Prosody** layer (`GET /api/project/prosody`, mapped to the timeline) read the cache and never recompute it.

- `tracks[].prosody.status` is `fresh` (`segments[]` capped at 6, plus `truncated`), `missing` or `stale` (with a host-only `hint`), or `unavailable` (unreadable cache; `error` is redacted, and guests get `prosody unavailable`). Guests (`guest_audition_context`, share HTTP `…/daw/audition-context`) get an allowlisted copy of `tracks[].prosody` and `prosody_notes`, never the hint or exception text.
- A profile goes `stale` when the words change (a ripple delete, a new suppression, a refine edit), when the audio, gate fill, algorithm version or parselmouth version changes, when the media cannot be read (or the profile was read from another audio stream), or, in a process that staged a pipeline working set, when the staged `prosody.*` params differ. Run it alone (`podcast pipeline run --only analyze_prosody`) only after reconcile and precorrect, since `--only` runs no dependencies.
- Without the optional `prosody` extra the step reports `skipped (praat-parselmouth not installed; install the 'prosody' extra to compute prosody profiles)`. There is no torch and no openSMILE (it would duplicate these features and ship a second native binary).
- Segments are word gaps at or under `prosody.segment_gap_sec` (1.0 s), split past `prosody.max_segment_sec` (30 s), or energy runs when there is no transcript. Each carries F0 (mean/median/p10 Hz, sd/range in semitones, voiced fraction; `pitch_floor_hz`/`pitch_ceiling_hz` 75/500), speech and articulation rate, pauses of at least `pause_min_sec` (0.25 s), energy (mean/sd/slope, thirds, `drop_db`, `trend` at ±1.5 dB), voice quality flagged against Praat's voice-report thresholds (jitter local > 1.04%, shimmer local > 3.81%, HNR < 7 dB; unmeasured reads `0.0` with its flag `false`), up to `top_prominent_words` (5) words and boundaries at or above `boundary_min_strength` (0.3; the segment end is always one). No `NaN` is returned.
- The F0 `p10_hz` feeds F0-adaptive high-pass calibration. Pause-floor retention and trailing-silence absorption use a fresh profile's articulation rate and boundary strength, else unscaled `0.18s / 0.55s / 0.40s` defaults.
- Cache: `transcripts/prosody/{track_id}_{audio16}_{inputs16}.json`, one file per track, under `{track_id}.lock` (a second run waits up to 600 s). Only this step hashes audio or runs Praat. If the media changes during analysis the step raises instead of caching. Cancel is checked between tracks, chunks and segments. See [persistence.md](persistence.md) and [engines/prosody.py](../src/podcast_mcp/engines/prosody.py).

**Measured performance.** On a 6.4 s real-speech fixture (`tests/fixtures/word_boundary/5338-24640-0003.wav`) `analyze_prosody_file` takes ~0.13 s per track. On synthetic clips (the fixture tiled with 1 s gaps), the streamed per-segment path against the old whole-file path (peak RSS from macOS `ru_maxrss`):

| Clip     | New: wall | New: peak RSS | Old: wall | Old: peak RSS |
| -------- | --------- | -------------- | --------- | -------------- |
| 5 min    | ~1.6s     | ~162 MiB       | ~0.8s     | ~330 MiB        |
| 60 min   | ~18.4s    | ~169 MiB       | ~9.2s     | ~1878 MiB       |

One-off local measurements (macOS, September 2026, commit db039dcd0), not asserted by CI. Peak RSS stays flat with track length (the old path grows about linearly, 5.7x from 5 to 60 minutes); wall time roughly doubles (~0.31 s of compute per audio minute against ~0.15 s).

Not implemented (see [ROADMAP.md](../ROADMAP.md)): the Wavelet Prosody Toolkit's continuous-wavelet-transform prominence/boundary version (git-only, needs PyQt, cannot be a PyPI dependency), AuToBI ToBI labels, an openSMILE/eGeMAPS cross-check, a desktop sidecar `prosody` extra, a stored F0 contour (the overlay draws the energy thirds, boundaries and prominent words only), and `chapters` consuming boundaries directly.

## Conversation align (`align_tracks` + gate)

After ASR, while bleed phrases are still in the transcript, **`align_tracks`** places dialogue clips on one session clock. Modules: [edits/conversation_align.py](../src/podcast_mcp/edits/conversation_align.py), [engines/bleed_latency.py](../src/podcast_mcp/engines/bleed_latency.py) and the `bleed_lag_*` engines; their docstrings hold the algorithms. User-facing drift and step behaviour: [multitrack-ingest.md](multitrack-ingest.md).

0. **Locks first.** When every dialogue stem has the same duration (within ~50 ms) each is held (`hold`). A lone same-length clip in a mixed set only gets `same_length_prior`. Audio the record room added later is not compared, and an accepted take or inserted segment gets no plan. Recordings of one record-room session are held where the session clock landed them (late joins, leaves and reloads included), because words and pauses compare one file with another and each file starts at zero; `align.realign` scores them again, but only waveforms can prove a move. They stay when the reference plays several files. Another file beside a room recording is scored but is not moved more than `align.large_move_sec` without waveform proof; a person is asked when words or pauses put it elsewhere. The gate and export check count a room recording's move from its place in the session (`room_offset_sec`); a place an earlier version guessed keeps the old rules. A manifest-pinned offset (`meta.ingest_alignment`, `align_method: "manual"`) is kept as `manual`, survives renaming, role changes and splits, and leaves with a removed track. Locked clips keep their geometry; a first-time identity hold rebases onto the reference clip's lead-in. Only `align.realign: true` (Prepare's Advanced list, MCP `config={"align": {"realign": true}}`, `--realign`) re-scores them.
1. **Bleed n-grams.** The same phrase on two or more tracks gives a weighted-median Δt. Bleed counts only with at least `align.min_bleed_matches` (5) clustered n-grams carrying at least `align.bleed_min_share` (0.3) of the weighted matches; filler/stopword-only n-grams count 0.2x and repeated phrases are down-weighted. A Δt under `align.bleed_identity_sec` (capped at `align.large_move_sec`) applies only when waveform xcorr confirms it, else the lane is held at 0.
2. Else **own-speech / VAD gaps** (occupancy excludes bleed copies and stretched ASR words): a coarse-to-fine sweep bounded by the longest dialogue file (`align.max_offset_sec: 0` = auto). A confident move over 2 s is refined to silence midpoints (±2 s, at most ~0.3 s drift) and applied.
3. Else **late join** (`gaps_late`): the first speech island after leading silence is parked in a host silence long enough to hold it, only when turn-taking clearly beats identity.
4. Otherwise a confident smaller gap offset applies as scored, and an unconfident one is held at 0 (`same_length` or `weak_hold`).
5. **Bleed latency** (every lane, locked or scored). Each recorder track reaches the session clock after its own capture and network latency, even when all files are the same length (Zoom), so the lag of a speaker's direct track behind its copy on another mic measures the difference. It is read from 30 ms level envelopes in 30 s windows, over frames where the source out-levels the mic by 6 dB. A window counts at correlation at least 0.4, beating shifted nulls by 0.15, with a peak inside the search; a pair counts with at least 5 windows and at least 60% settled within `align.bleed_lag_tolerance_sec` (0.04). Clean linear clock drift (at most 300 ppm) is modeled; steeper or erratic lag marks the pair `drifting`. Weighted least squares over the pairs (reference 0) gives one latency per lane; a pair residual above the tolerance is a conflict.

   **Direction decides confidence**, judged where the lane sits, not at a scorer's planned move. A direct track that trails its own copy can only be latency; a copy that arrives later also fits a loudspeaker or monitoring path, and agreement across mics does not separate them. Only pairs latency alone explains move a lane. Each lane gets one decision (`bleed_latency.tracks[].decision`):

   | Reason | Decision | What happens |
   | --- | --- | --- |
   | `latency` | apply | Connected to the reference through pairs latency alone explains. Placed where it sits minus its latency (method `bleed_lag`, replacing its scored or `hold` plan). A manifest-pinned (`manual`) lane keeps its placement and gets the shift as a proposal (`manifest pin kept; align.realign to apply`). |
   | `copy_later` | propose | Solved only through copies that arrive later, on one pair or on several agreeing pairs. The bleed never moves it, even with `align.realign` (a scored plan still applies); the shift is `candidate_offset_sec` and the reason the host reads is the plan's `proposal` and the summary note `<lane>: bleed lag +0.15s proposed (a copy arrives 150 ms after the direct sound on 1 pair; ...)`. Nudge with `move_clips_tool` if you hear it is latency. |
   | `conflict` / `drifting` | flag | Pairs disagree beyond the tolerance, or the lane has only drifting pairs. Left in place; summary `bleed lag pairs conflict: <lane>` or `bleed lag drifting: <lane>`. |
   | `aligned`, `reference`, `no_bleed_evidence` | keep | Latency within the deadband, the reference lane, or no measurable bleed. Unchanged. |

   **Deadband** (`align.bleed_lag_deadband_sec`, 0.02; derivation in `engines/bleed_latency.py`). A lane within it does not move, `align.realign` included, and a scored plan that would move it becomes `bleed_lag_kept` (summary `kept <lane>`). A clip still at its recorded `bleed_lag` placement reads `bleed_lag` again, so re-runs converge and report the same method and summary, and the unattended gate and export QC still see the move. A clip a person nudged is not turned into a locked one.

   **Latency steps** (`engines/bleed_lag_segments.py`). A Zoom-style jitter buffer re-times a track when its talker resumes after a pause, then eases it back. For a lane decided `latency` or `aligned` whose clips read one file, the step search reads every pair it shares with a track on the reference clock, in both directions, within 100 ms of the pair's steady lag, over talk spurts split at silences of at least 60 ms. Silent means 30 ms RMS 45 dB under the voice and peaks 35 dB under it (-60 and -50 dBFS on the lab tape), measured on the full band because the 8 kHz lag decode hides sibilants. A piece needs correlation at least 0.4 and its lag pinned inside the deadband; the step cost is chosen per lane by cross-validation (0.5 to 64 nats). A stepped clip keeps its id and gets a timing map (`Clip.timing`) with each step inside one of the lane's own silences (a negative step skips silence; a positive one leaves a room-tone hole), in the same undoable history entry. Re-runs find the same steps and write no history entry. A manifest-pinned lane gets the constant proposal instead, a `copy_later` lane is only proposed and a `conflict` or `drifting` lane is left whole. A normal run can also step a clip trimmed before its source end, where the whole map fits its window and media. The summary reads `<lane>: bleed lag steps at 31 silences (110-220 ms; step cost 0.5 nats)`. Why: [decision](multitrack-ingest.md#decision-step-a-lane-at-its-silences-with-a-timing-map).

   Lab tape (rev 3b414c4c, guests unpinned): Audra's track trails her bleed on Caleb's mic by 130-150 ms most of the time and 185-225 ms in the first stretch after several pauses. Her lane gets 31 steps (36 on main); of 82 15 s windows measured in every run, 3 are off by more than the deadband (7 on main) and 2 by more than 40 ms (2 on main), none more than 10 ms worse than main. Fixed: 510 and 518 s (-30 and -35 ms to 0), 1253 and 1260 s (-25 to -5), 568 s (+10 to -10) and 1171 s (+15 to +5). Steps in silences cannot fix 728 s (-95 ms: the phrase at 740.4-741.5 s peaks outside the 100 ms search) or 1666 s (-65 to -50 ms inside one 7.3 s spurt). The loudest audio a step skips or repeats peaks at -58.4 dBFS (-50.3 on main). Cross-validation there: costs 0.5 to 32 nats are within noise (held-out excess 0 to 101 nats against 11 to 104), 64 and no steps are ruled out (171 against 116, 259 against 140), and 0.5 wins.

   **Clock drift.** A recorder whose clock runs fast or slow drifts at a steady rate (80 ppm is 48 ms over 600 s). Without the lane clocks below, a modeled drift that moves the lane more than the tolerance puts every clip on the line: a start offset plus `drift_ppm` on its timing map, played as a varispeed (detail `...; clock drift -80.0 ppm`), with no steps. Rates over 300 ppm stay flagged. The longest-file reference is replaced only when it is the one track shared by every drifting pair (three tracks or more, and further conditions; a `Host` or pinned track is never replaced; summary `reference is lana: audra drifts against every other track, so it was set aside as the reference`). Uncorrected drift is named `clock drift not corrected: <lane> (<file>) drifts about N ms against the other tracks, ...`, a note that is not guaranteed. Every condition, re-run behaviour and what to listen for: [multitrack-ingest.md](multitrack-ingest.md). Synthetic measurements: on 600 s two-recorder lanes at ±80 ppm the solve reads 67 to 111 ppm, and when it writes a rate every second lands within 10 ms of the reference clock; with 60 ms jitter-buffer steps on a longest file at 80 ppm, of 48 synthetic 840 s calls 23 got their rates, 24 got the uncorrected-drift note and 1 only `bleed lag drifting: ... (left in place)`. Near the tolerance (30 to 35 ppm over 1320 s is 40 to 46 ms) or the 20 ppm floor a session can take either path: at ±80 ppm over 600 s a first run can place a lane with no rate, about 11 to 14 ms off on average and up to about 33 ms (a re-run often writes the rate), and a 1320 s session at -80 ppm (seed 1801) is 55 ms off at worst on run 1 and 3 ms off after a re-run. A re-run can also set the reference aside and move a lane that was correct (24 ms on seed 2604, +80 ppm, 600 s), so listen after pauses.

   **Lane clocks: steps and drift together** (`engines/bleed_lag_path.py`, `bleed_lag_wave.py`, `bleed_lag_session.py`, `edits/align_lane_clock.py`). `align_tracks` then reads each lane's whole file once more and solves its clock rate and steps in one search, and that result is final for steps. It replaces the plans of lanes on the clock when some lane steps or drifts, and when every lane is steady it drops steps the plan above gave and takes off stored ones. A moving lane gets its offset, a step in each silence where its latency steps and `drift_ppm`.

   - Each pair is scored in both directions on level envelopes and on waveforms. Levels alone are weak in a real room: on headset recordings of real meetings (AMI corpus) a copy's level correlates with its voice at 0.55 to 0.8, reverberation pulls the lag 10 to 25 ms late, and the step search took that for steps of about 100 ms on lanes that shared one clock.
   - Silence here is 45 dB under the voice, or on an open mic with louder room tone 6 dB over it (never less than 20 dB under the voice), peaks 10 dB higher, so a step on a noisy open mic can skip or repeat audible room tone, another talker or the talker's own very quiet sound.
   - **Not used** when the solve above flags any lane `conflict` or `copy_later`, unless every lane is heard both ways and the directions agree within the deadband (so a gated lane that really steps can stay flagged); when a lane's clips read more than one file, a file cannot be read, or a lane moves and the reference clip already has a timing map. Steps or rates it could not check stay, noted `<lane>: latency steps not confirmed by the waveforms (listen after pauses)` or `<lane>: clock drift not confirmed by the waveforms (listen at the start, middle and end)`. A pinned lane is never moved or stepped.
   - A rate is fitted up to 300 ppm (up to 150 ppm on a lane that also steps) and one under the tolerance over the file is stored as 0. A step sits late in its silence, at most 100 ms before the voice resumes.
   - The reference (`Host`, else the longest file) stays the reference unless it steps and another track holds steady with more tracks (`reference is lana: audra steps against every other track, so it was set aside as the reference`). A `Host` or pinned reference that steps stays (`align.realign` lifts the pin), and the summary says its steps are not corrected for the others when another track holds steadier.
   - Notes end `(listen after pauses)`: `latency steps are not corrected for N s of its audio, where no silence holds them`; `latency not confirmed for N s of its audio`; `latency not confirmed between phrases, only N s of talk could be compared` (under a minute of talk).
   - **Lanes align could not check** (measured lanes outside the group holding the reference, or the largest group): `cat, dan: compared with each other but not with ann, bob (listen where those voices answer each other: get cat, dan in time with each other if they are not, then move their clips together)` (naming any words-and-pauses move; when the run changed their timing by more than the tolerance it says by how much); `<lane>: placed +N.NNs by words and pauses alone and not checked against the other mics (...)`; or `<lane>: timing not checked, no clear reading against the other mics (...)`. Not printed for pinned or record-room lanes or ones already flagged or proposed. Recordings that share no sound get no note. When a note here or under **Faint bleed** may lead you to move a lane with a clip at 0:00, the summary adds `<lanes>: a clip at 0:00 cannot move earlier (to make one earlier, move every other lane's clips later instead)`.
   - **Faint bleed.** When every lane reads steady and a lane would be more than the tolerance from where the run leaves it (and is neither proposed nor skipped), the summary says `X and Y may be about N ms out of step`, with why: `judged from faint bleed, so nothing was moved`, `this run moved <lane> off where faint bleed had it`, or `this run moved <lane>, and faint bleed reads it elsewhere`. It cannot say which of the two is off.
   - **Limits.** Rules were set on synthetic mixes of real speech and on eight real meetings (AMI) with injected drift and steps; no real call with its own jitter buffer has been scored. A lane with gated silences whose talker is hardly heard elsewhere (or as loud there as on their own mic) keeps the plan above; a silent gated lane can sit over 40 ms off unheard; steps under the deadband are not found; a lane read steady gets none of the notes even where its talk steps with no silence; two tracks cannot say which drifts; with a music loop on every mic, 3 of 4 synthetic sessions left a stepping lane over 40 ms off with no note.

   The artifact's `bleed_latency` holds the pair table and per-lane result with `tolerance_sec` and `deadband_sec` (null when lane audio cannot be read). A lane the lane clocks placed reads `apply` with the clocks' latency and its pairs are left out. `bleed_lag_segments` lists each stepped lane's `step_cost` and `segments` (`start_sec` in lane source time, `shift_sec` timeline minus source, `frames`, `correlation`, `gap_sec`).
6. **Missing word starts** (`edits/clipped_onsets.py`). A word whose start reached another mic more than the tolerance before its own track opened, because a gate opened mid-word, moves to the opening (old start in `snapped_from`; each run re-judges, and a person's re-timed word is never judged) and gets an `Align tracks` timeline comment; the summary adds `N word starts missing from their own track (see comments)`. A word that is whole but late is left to alignment. The pass also runs when align skips. Rule, limits and lab evidence: [multitrack-ingest.md § Word starts missing from their own track](multitrack-ingest.md#word-starts-missing-from-their-own-track).

**Upgrading from earlier releases:** `align.min_bleed_matches` rose from 2 to 5, and bleed now also needs `align.bleed_min_share`. Re-running align on an existing project can fall through to gaps/late-join or a hold where it used to take a bleed clock. To restore the old bleed trust for a project, set `align.min_bleed_matches: 2` and `align.bleed_min_share: 0`.

**Large moves:** any candidate above `align.large_move_sec` (1.0 s) must be confirmed by waveform xcorr (at least 3 windows, peak at least `align.large_move_min_peak` and at least 10 standard deviations above the window's other lags, residual within `align.acoustic_agree_sec`). Unconfirmed candidates are held at 0 as `unconfirmed_hold`; the candidate stays in the artifact (`candidate_offset_sec`, `acoustic_confirmed`) and the step summary so a person can listen and nudge. The artifact records the `large_move_sec` the scorer ran with; `align status` / `align brief`, the unattended gate and export QC all use that value (falling back to config), so a per-run override is honoured everywhere.

**Placement.** A whole-file clip is re-placed from the offset. A split, trimmed or rippled track instead keeps every clip's timeline window and slips its source range by the offset delta (clamped at the file's head and tail). A timed clip that still covers its whole source keeps its source end when its base shift is positive, and a head trimmed and rippled to timeline 0 takes the slip path. When the delta would leave a piece with no audio or newly stack two same-source clips, the whole track stays and its plans get `skipped_reason` (summary `skipped <track> (...)`); `offset_sec` is kept, so the unattended gate still sees the move. Results are written to clip geometry, `meta.ingest_alignment` (`session_start_in_file_sec = max(0, -shift)`, `content_align_sec = max(0, shift)`) and `artifacts/alignment/conversation_align.json`. One WAV is never split into several clips; several raw files per speaker stay several whole clips (`source_id`).

**Reuse.** A run whose inputs equal those of an earlier run that changed none of them skips planning (summary `reused alignment (inputs unchanged)`), sets the gate as that run did and still runs the clipped-onset pass; `align.realign`, a planner version change or any input edit recomputes. The onset pass caches its audio judgment (`artifacts/alignment/onsets.json`); words and comments are re-derived each run, so a person's edit is never undone. When the audio is unchanged but cannot be read on this run, the stored judgment still applies, where a full run would have reported nothing. See [edits/align_reuse.py](../src/podcast_mcp/edits/align_reuse.py).

**`require_align_accept`** blocks later steps until `podcast align done` / waive. Unattended runs (`--unattended` or `PODCAST_BATCH=1`) with `align.accept.mode: waive_unattended` keep the scorer result and auto-waive (the scorer is not skipped; an assistant's `pipeline_run` never auto-waives). The waiver records the plan digest without granting a drift exemption. The digest ignores each row's `detail` and `proposal` prose, and a stored whole-row digest from an older accept still covers its artifact. Swapping a stem for another recording of the same duration changes no row and keeps an accept. Re-running `align_tracks` keeps a `done` or `waived` gate only when it was not from `align` (a skipped run) or `unattended`, `align.realign` is off, and the accept covered the project before and after; otherwise it marks it `pending`. The gate never auto-waives a move above `align.large_move_sec` (`unconfirmed_hold` candidates included) and names the tracks, nor an unlocked clip sitting that far off the reference, which is export QC's own check. A missing or unreadable accepted artifact fails the gate and QC until align is rerun and reviewed. Unchecking **Align tracks** disables the gate with it; `merge_transcript` depends only on `transcribe_tracks`, so skipping align does not disable ASR.

**v1 limits (documented, not solved here):** one offset per file (split pieces share it); no
clock-drift piecewise sync; mixdown/stereo “everyone on one track”; Whisper silence hallucinations
beyond VAD, safer decoding and the `suspect_hallucination` flag, plus the local forced
aligner's no-acoustic-evidence flag (`transcribe.forced_alignment.min_word_score`).

`export_qc.json` includes an `alignment` block. Each dialogue clip's relative drift from the reference is measured on every stretch between reference edits (slivers under 1 s ignored), so ripple cuts cancel out. A stretch where the *reference* track itself has no clip (its own track-local punch hole, or before its first / past its last clip) is scored against whichever flanking reference clip reads closer to zero, so a shared cut landing mid-hole in the reference doesn't misread as drift, while a clip genuinely offset on both sides of that hole still fails. **Known limitation:** when one long reference hole spans two or more shared cuts, a guest clip placed between those cuts can still read drift, because the flanking-clip scoring only looks at the reference clips immediately before and after the whole hole, not at the shared cuts inside it. Drift above the threshold is an issue when the alignment was not accepted: missing, pending or waived by `unattended`. An `align done` / waive counts whoever made it. An assistant's waits for the host while agent review is `required`, and an unattended waiver never counts. A done or waive records each clip's relative drift (`accepted_drift` in the sign-off). Once later edits make that accept stale, only a clip that moved more than the threshold from its accepted drift is an issue, and the message says the accept is stale. A locked (`hold`/`manual`) clip is exempt only while it still sits where align locked it. The artifact records each clip's source range and relative drift (`rel_drift_sec`), so split pieces keep the exemption (matched by source overlap on the same track), and a clip pinned under a later reference clip is measured against that clip. An `unconfirmed_hold` candidate above the threshold that was not accepted, and an unreadable align artifact, are issues too. All of these are warnings when `align.accept.mode: off`.

`export_qc.json`'s `timebase` block also carries `stacked_clips`. Two clips that read the same media file and overlap by more than 50 ms of unmuted timeline form a hard `timebase.issues` entry. This applies to clips on one lane regardless of role, and to clips on separate dialogue lanes. Each stack row pairs `track_ids[i]` with `clip_ids[i]` and counts once against each distinct lane. `podcast doctor` reports the same stacks as warnings. Alignment rejects a move that introduces a new stacked pair and restores that lane's clip placement.

`timebase` counts words outside every clip's source range as `unmapped_words`, a hard issue. Whisper's zero-length words (`end <= start`, or inverted by at most one 20 ms ASR step) are padded to a 1 ms span (`word_source_span`, the same convention as the GUI word views). A zero-length word stamped exactly at a kept clip's source end (a cut that starts at the word) maps onto that clip's last 1 ms (`SessionTimeline.map_word_spans`), not unmapped. Those that land on the timeline are `zero_length_words` with a `timebase.warnings` entry (an ASR timing flag that does not flip `ok`). Words that end more than 20 ms before they start are `inverted_words`, a hard issue (corrupt timing from a bad merge or manual edit). Plain `max_drift_sec` after ripple cuts is a warning. Misalignment between tracks is the `alignment` block's hard issue, as are same-source stacks.

CLI/MCP: `podcast align status|brief|done|waive` / `align_*_tool`. Skill: **podcast-align-audio**.

Each step returns a short human-readable **summary** (counts of tracks, cuts, suppressions, QC issues, etc.). The runner stores it on `PipelineStepLog.message` and surfaces it in CLI `--json-progress` (`Completed {step}: {summary}`). `PipelineService.run()` returns a `PipelineRunResult` (`last_step`, `steps`, `export_qc`, `export_qc_path`, `ok`); CLI `pipeline run` prints one line per step plus, when this run exported, an `Export QC: ok|FAILED (…)` verdict line (see § CLI result and --strict below). MCP `pipeline_run` returns `Completed through {last_step}`, then the same per-step lines as the CLI (status, step and its summary, so an align note such as an uncorrected clock drift reaches the agent), then the verdict lines when this run exported, then any notices. When a Studio run fails or is cancelled, the error ends with `Finished before it stopped:` and a line for each step that finished, with its summary. Its code is the failure's own (for example `transcript_overwrite_refused`), `pipeline_failed` for an uncoded failure, or `pipeline_cancelled`; The error message begins with a coded failure's whole message, its host paths removed, or with the cleaned first line of any other failure. It never holds a traceback or host path. A missing model or an unsupported override keeps its own error. A Studio pipeline job's terminal snapshot carries the verdict as `result.export_qc` (`ok`, `issues`, `warnings`) plus `result.export_qc_path`. Intra-step phases use the shared progress framework ([progress.md](progress.md)) — engines called from steps pick up the bound reporter via `resolve_progress()`.

## Configurable run (GUI / MCP)

A pipeline job snapshot may carry `step_progress: { step, unit, current, total, fraction, eta_sec }` for the running step. The key is absent, not null, when the step reports no determinate total or one of 1 or less, on other job kinds, on a terminal snapshot, once a cancel is requested and in the guest projection. `unit` is `tracks` for `transcribe_tracks`, `balance_tracks`, `extract_room_tone_beds` and `render_dialogue_stems`, else `items`; a step that counts nothing falls back to media seconds of `master_loudnorm` and `master_qc_measure` (`unit: seconds`). `fraction` never falls while `total` is unchanged. `eta_sec` is set only for `seconds`, once `fraction` is at least 0.15 and the step has run 8 s with one child live. The whisper.cpp backend reports no total, so Transcribe shows only the track count. `current` and `total` stay the step counter.

Prepare stages these switches per episode in the host process; they reset when it restarts and are not stored in the episode file, except the room-tone bed switch, which is [saved with the project](#decision-explicit-removal-of-an-extracted-room-tone-bed-persists). Its **Apply sound actions** switch controls automatic application, not discovery: off, `analyze_fillers_pauses` can still suggest sounds. Its **New projects start with this** preference, plan rows and Advanced switches (including the room-tone bed) are described in [gui-viewer.md](gui-viewer.md). Skipping plan rows for new audio sends a run-only `skip_steps` (saved-off steps plus skipped rows) that wins over `enabled_steps` and leaves the working set alone. A successful host job's Transcribe entry in `steps[]` reports `reuse: { reused, recomputed }` (kept transcripts, and ones the step produced, including from cached ASR words); an interrupted or re-timing run reports none.

The settings the GUI and `podcast pipeline config` expose are `PARAM_FIELDS` in
`pipeline/meta.py`. Each one's type and default are read from the bundled
`.agents/defaults/pipeline.yaml`, so they cannot drift from it; the label, description, bounds,
group and affected steps are written by hand as a `_ParamSpec` (give `type` only where the YAML
value cannot say it, such as a whole number for a `number`). `scripts/export_pipeline_params.py`
writes `contracts/pipeline-params.json`, listing every exposed setting and every YAML key left
unexposed; `make generated-check` fails when a YAML key is added, removed or retyped without
regenerating it, so each new key is either given a `_ParamSpec` or visibly left unexposed.
The YAML itself ships in the wheel as `podcast_mcp/defaults/pipeline.yaml`; `podcast_mcp.config.defaults.defaults_dir()` finds it there, or in `.agents/defaults/` in a checkout.

Tighten application uses the run's supplied settings (including `tighten.breath_handling.enabled`); it does not reload defaults between proposal and application.

ShareCut Studio's Prepare stage and MCP tools share a **working set** of enabled steps + yaml-derived params:

- `GET`/`PUT /api/pipeline/config` and `POST /api/pipeline/analyze`
- One effective config per request: a service resolves it once with `ProjectWorkspace.effective_config()` (the staged working set, else the shipped defaults) and passes it into the edit and engine functions as a required `defaults` argument. A value tuned in Prepare therefore applies to interactive tighten (`EditService.propose_tighten`), Play and its previews, ad-hoc cuts and joins, bleed inspection, proxies and render preview, not only to `pipeline_run`. `edits/` and `engines/` never read the shipped YAML themselves (`tests/test_effective_config.py` pins it). The one exception is `config.shipped_tighten_defaults()`, the baseline `tighten.intensity` compares a tuned key against. When the defaults file or the Whisper model changes while Studio is open, the working set follows: what someone changed in it stays, and everything else takes the new default.
- The staged working set also governs export: `PipelineService.export_audio` and `render_final` read `run_defaults_for(project)`, so a changed Master LUFS or True peak re-masters on the next export in the same process (the working set lives in the GUI / MCP server process; `podcast pipeline export-audio` has none and uses the shipped defaults, so it re-masters whenever those differ from what the last master used). Changing back re-masters again; leaving them unchanged reuses `mastered.wav`. An assistant's export that waited for the host runs with the settings pinned on its item instead.
- The host `POST /api/export/deliverables` also accepts an optional `target` for one-off variants: `broadcast` (-23 LUFS), `podcast` (-16) or `streaming` (-14); omitted or null follows the canonical export. A variant needs a verified current premix (missing or stale mixes fail with Refresh guidance and are never rebuilt), uses the existing master peak/LRA and QC limits, and publishes only when the output passes QC. A mix too uneven for one gain fails with that reason. It lists as current only while its mix, title and show name are the episode's. Variants are immutable bundles in the export-file listing; there is no CLI/MCP, range or folder support for them. Isolated generation needs safe directory descriptors (Linux or macOS); elsewhere it returns `export_variant_storage_invalid` before rendering.
- Config payload includes `whisper_models` with per-model `cached`; Prepare uses the working-set `transcribe.model`. Choose Fast, Balanced or Best in the Models sheet (Recommended or Less accurate on an iPhone); choosing a size checks status, while Get or Update starts a download. The config payload's `components.whisper.state` is `installed` only with the selected weights on disk. A run never Hugging Face–pulls on its own: MCP/CLI/REST fail fast (`model_needed`) if `transcribe_tracks` would run and weights are missing, while the GUI shows the Model need row in place and continues after **Get**; use bootstrap, the Models sheet or that row to download.
- On an Intel Mac using ONNX Runtime 1.23.2, a run that requires word timing returns `model_override_unsupported` if a custom word aligner is configured. Unset `PODCAST_MCP_WORD_ALIGNER_MODEL` to use the verified model.
- MCP: `pipeline_get_config_tool`, `pipeline_set_config_tool`, `pipeline_analyze_tool`, then `pipeline_run` (skill **podcast-pipeline-tune**)
- MCP `pipeline_run` by an assistant while the host reviews agent edits runs nothing until the host approves it in Studio; it then runs the listed steps and settings as a background job, and `pipeline_get_config_tool` reports it under `run`; `transcribe_track` waits the same way, as a run of `transcribe_tracks` alone. It cannot waive the gates, start past one that is not clear (for align, a `done` or `waived` review of the current align plans that `align_tracks` has not reset still counts for this check, so host-approved cuts, clip moves and added media do not re-arm it (a host Undo or Go back restores the sign-off of that step; a step that holds none reads an older build's status file, if the episode has one); the gate step itself stays strict, including when the run puts an unticked one back) or replace a hand-edited transcript ([decision](share-tokens.md#decision-host-agent-edits-wait-for-the-host-by-default))
- At agent review `off`, an assistant's `pipeline_run` or `podcast pipeline run` applies its steps at once but replaces no export: `export_deliverables` is taken out of the run, then exports only new files, with no feed file. A taken name waits for the host over MCP (the reply says so and gives the proposal id) and is refused in a terminal (exit 1). It turns a `waive_unattended` gate mode into `require` for that run, keeps the current gate mode and `align.large_move_sec` where its config would weaken them (a config it would save is refused instead, [share tokens](share-tokens.md#decision-host-agent-edits-wait-for-the-host-by-default)), and a run that would export is refused before anything runs when `export.formats[]` carries `extra_args`.
- CLI: `podcast pipeline run --unattended`, optional `--skip a,b,c`, `--realign` (re-score equal-length / manifest-pinned stems in `align_tracks`), `--force` (re-runs ASR over existing transcripts for that run only; `transcribe.overwrite` in the advanced group is the persisted equivalent; `force_transcribe` on `pipeline_run` / `POST /api/pipeline/run` is run-only and never saved to the working set), repeatable `--set path=value` (run-only override, never saved; unknown keys (dotted, or as leaf keys of a mapping value such as `focus={...}`) and unknown `effects.<preset>` names (dotted or as keys of `effects={...}`) are rejected; `effects={}` is accepted and is a no-op (it merges onto the `effects:` overlay and does not clear it), with the same lifetime as `--realign`/`--force`; for example, `--set focus.enabled=true` turns on focus without a custom `PODCAST_MCP_PIPELINE_DEFAULTS` file), and `--strict/--no-strict` (default strict: exit 1 when this run exported and QC is not ok; `--no-strict` reports the verdict and exits 0; see § CLI result and --strict). `podcast pipeline list [--json]` shows each step's enabled / no-op / disabled state under the effective config. `podcast pipeline config [--project P] [--set path=value ...] [--json]` previews the effective config (defaults, plus the saved room-tone switch with `--project`, + `--set`), the `PARAM_FIELDS` values (marked `*` where overridden), and step states. Nothing is persisted. `podcast pipeline analyze --project P [--set path=value ...] [--json]` runs Analyze against that config and prints each reason with its evidence, any `suggested_skip_steps`, the per-track `report_summary.tracks` numbers, and a ready-to-paste `podcast pipeline run ... --set ...` line built from the analyze `--set` overrides plus the patches (project path shell-quoted).
- Validation: only CLI `--set` rejects unknown dotted keys and unknown `effects` preset names; MCP `config` (`pipeline_set_config_tool`, `pipeline_run`) and GUI `PUT /api/pipeline/config` keep only the top-level key filter (`ALLOWED_CONFIG_TOP_KEYS`), since a working set's `effects:` overlay may define custom preset chains. Every path that merges a config (`merge_pipeline_config`: CLI `--set`, MCP `config`, GUI config PUT and run) also rejects an unknown `tighten.filler_pad_mode` with an error naming `silence` and `room_tone` (CLI: a `--set` usage error; GUI: HTTP 400 with the message as `detail`; MCP: the tool error). `mix.duck_db` (default `-10.0` dB, range `-30.0..0.0` dB) sets how far `mix_with_music` ducks music under dialogue from its unducked bed level (`0.0` disables automatic speech ducking).
- Kinds of value (`config/setting_kinds.py`): in your own defaults file and in `--set`, YAML's reading of `off` and `no` as false is undone where the shipped setting is text, one word for a list is a list of one, a quoted number is a number, and a group with nothing in it is empty. `--set` and the start of a run (`services/pipeline/run_limits.py`) refuse any other value of the wrong kind by name, such as `mix.duck_db must be a number, not 'loud'`. A run that exports also refuses `export.formats` and `export.captions` that would stop it at its last step: a format needs a known `ext`, or another one with its `codec`. `export.formats=mp3` or `[mp3, flac]` is enough. An unknown `align.accept.mode` or `analysis.transcript_refine.mode` is refused wherever a config is merged, since it would waive the review.
- Enabling a step expands `depends_on`. The config payload's `components` reports missing audio tools and models; a missing model shows as a Model need row in Prepare
- **Analyze** proposes static settings from diagnostics (table below); loudness measurement happens in balance/master at run time. Every reason carries `evidence` (measured numbers and threshold), and `report_summary.tracks` lists a health row per dialogue track even with no reason. A track that could not be measured for digital silence reports `digital_silence_fraction: null` with `digital_silence_skipped` (`missing_audio` or `decode_failed`). `apply` (GUI and MCP) deep-merges only `patches` onto the working set as staged when the scan finishes, never `enabled_steps`; `pre_aligned` only *hints* `suggested_skip_steps: ["align_tracks"]`, which a person or agent applies (at either agent review setting an assistant's `enabled_steps` without `align_tracks` is refused, because the gate would go off with it). CLI, MCP and GUI report the `health` and `digital_silence` phases per track; the GUI's `POST /api/pipeline/analyze` is a cancellable `kind=analyze` pipeline-slot job (Cancel stops between tracks without applying; a cancel after `apply` merged keeps `result`, `applied: true`).

### Analyze checks

| code | measured | threshold | patch |
| --- | --- | --- | --- |
| `hum` | mains hum detector | fixed heuristic | seeds `effects.noise_reduction` |
| `noise_floor` | astats noise floor against the stem's voice level | within `NOISE_FLOOR_UNDER_VOICE_DB` = 35 dB of it | none (advisory) |
| `gate_overreach` | gate risk/issues from cleanup | risk in `{high, medium}` or issues present | `effects.gate` threshold -6 dB (once per call) |
| `bleed` | bleed ratio | `AnalysisPolicy.bleed_ratio_warn_threshold` | none (advisory) |
| `clipping` | peak level / flat factor | peak at least `CLIPPING_PEAK_LEVEL_DB` = -0.3, or flat factor above 0 with a peak of `CLIPPING_MIN_PEAK_DB` = -20 or more (or unmeasured) | `compression.makeup_db = 0.0` |
| `pre_aligned` | equal-duration dialogue stems | `DURATION_EPS_SEC` | none; `suggested_skip_steps: ["align_tracks"]` |
| `digital_silence` | share of source-audio blocks within `DIGITAL_SILENCE_LSB` (2) steps of zero at the file's own bit depth (`engines.asr_silence.peak_envelope`), the same at any recording level | `DIGITAL_SILENCE_VAD_RATIO` = 0.5 | `transcribe.vad.enabled = true` (only when VAD was off) |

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

The scan for non-speech sounds is kept even though it is slow, and speed is sought without dropping it. The owner then allowed it to be unchecked by default; it is on by default ([filler-cut-quality.md](filler-cut-quality.md#decision-non-speech-sounds-get-a-suggested-action-not-a-cut-or-keep-verdict)).

## Resume from a step

```bash
podcast pipeline run --project episode.sharecut --from precorrect_transcript
podcast pipeline run --project episode.sharecut --unattended
podcast pipeline run --project episode.sharecut --from tighten_from_transcript
podcast pipeline run --project episode.sharecut --from assemble_timeline
podcast pipeline run --project episode.sharecut --only master_loudness
```

`--from reconcile_transcript` resumes at pass 1. Pass 2 reconcile is included when resuming from `assemble_timeline`.

Defaults: `.agents/defaults/pipeline.yaml` (tighten, mix, export, and other step parameters; `effects:` is only a by-name overlay on the FX presets built into `effects/presets.py`, see [audio-engineering.md](audio-engineering.md#effect-presets-source-of-truth)). Cut boundaries: [inaudible-cuts.md](inaudible-cuts.md). **Tuning filler/pause cuts:** [filler-cut-quality.md](filler-cut-quality.md). **Audio diagnostics and mastering QC:** [audio-engineering.md](audio-engineering.md). `config.load_defaults()` reads that file (or the one `PODCAST_MCP_PIPELINE_DEFAULTS` names) on each call but re-parses the YAML only when its contents change; each caller gets its own copy. Only the services layer calls it (through `run_defaults_for`), never `edits/` or `engines/`. Run-scoped audibility row reuse snapshots the first reader's nested defaults after excluding `_pipeline_*` runtime hooks, so changed defaults build fresh rows.

### CLI result and --strict

`pipeline run` prints, to stdout (TTY or not), one line per step (`{status} {step}`, plus `: {message}` when the step returned a summary). Then, only when this run completed `export_deliverables` with status `ok`, it prints an `Export QC: ok|FAILED (N issue[s]), M warning[s] (<path>)` line with each issue listed below it. The last line stays `Pipeline complete. Last step: {last_step}`.

By default (`--strict`) it exits 1 when this run exported and the QC verdict is not ok; it prints `Export QC is not ok; exiting 1 (pass --no-strict to exit 0).` to stderr. `--no-strict` prints the same report and exits 0. A run that never reached `export_deliverables` always passes, so partial runs such as `--only ingest_tracks` in scripts need no flag. A QC file left over from an earlier run is never read.

## Preview edit count

`podcast render-preview` and MCP `render_preview` return `edit_count` as the
number of records currently in `editorial.edit_log`, matching `podcast info`'s
`applied_edits`. This includes archived decisions and direct timeline operations.
Decision rows still in `edit_decisions` do not contribute, regardless of their
`applied` flag. Undo and redo restore this count with editorial state.

The count has the same meaning with `rerender=false` and when no premix exists.
It describes the project's applied records, not the freshness of the audio file
or the number of user actions.

## Edits during a run

Completed steps commit progress even when they change nothing editable; a run adds a starting history snapshot only when needed, then one per changed editable state.

- A volume, mute, comment or cut saved while the run is going survives, and later steps see it. Each step works on a private copy and publishes it in one swap after the step, so playback and renders see the project from before the step or after it, never half. A volume or mute saved during the stems step does not stop it.
- If another request and the run changed the same value, the step saves nothing and fails (`merge_conflict`) with plain words, for example "The cuts changed while this was running, so its result wasn't saved. Run it again." (the log has the exact places). The step is not marked done. An undo or redo of state independent of the running step or remaining run (such as comments, social clips, video edits, or fader/pan levels during audio-only steps) survives and merges cleanly into one step without resurrecting the undone edit. An undo or redo that changes an input facet the active run depends on (`pipeline/run_dependencies.py`) stops an in-process run immediately and returns an `invalidated_run` notice to run again, while an external run refuses to save its stale step result with `merge_conflict` (as does a pruned or truncated base history entry). Stem, premix or master files already written stay, and the next run judges them by their hashes. A failed or cancelled step still publishes what it changed, unless that conflicts with an edit made meanwhile.
- Additions made while a step cuts (a pinned shot, title, B-roll, comment, chapter, social clip, volume curve, suggested edit, a waiting recording) carry pre-cut times. Before saving, the runner moves them by the step's cuts, so they land where they would have been had they been there at the start; words of a new transcript that lie in a cut are archived, and Restore of a cut puts back what it took. In auto, camera shots are then cut again around the step's cuts ([video-editing.md](video-editing.md)). A pending cut or mute of which nothing is left goes.
- These cannot be combined with a step's cuts and stop it with that message:
  - sound put, moved or taken away on a track the step cut, a new speaker's recording included ("The tracks changed" or "The cuts changed")
  - the volume, fade or mute of a clip the step cut in pieces ("A clip's settings changed")
  - a speaker track made a music track, or the reverse ("A track's settings changed")
  - words of a transcript the step changed too ("The transcript changed")
  - a suggested cut that someone rejected and the step made ("The suggested edits changed")

The step's line in the run log then has status `error` and the message. A running step's status is `running`, never `ok`. Only a step that cut something does any of this.

## Tighten params

Pipeline auto-tighten stays **off** (`tighten.enabled: false`) until the golden-ear bar in [filler-cut-quality.md](filler-cut-quality.md). Manual `propose-edits` / `apply-edits` still read these keys. A config with no `tighten.enabled` key counts as `false` everywhere: the step bodies, the default step list and `pipeline list` all read the step's `StepMeta.noop_unless` gate (`pipeline.meta.step_noop_reason`).

| Key | Default | Role |
|-----|---------|------|
| `tighten.enabled` | `false` | Run `analyze_fillers_pauses` / `tighten_from_transcript` |
| `tighten.apply_non_speech` | `true` | Run `apply_sound_actions`: apply each non-speech sound's suggested action in one undo step, independent of `tighten.enabled`; `false` leaves the sounds pending |
| `tighten.intensity` | `medium` | `light` / `medium` / `aggressive` preset overlay applied at propose time |
| `tighten.repetition_candidates` | `true` | Propose review-only `repetition:` / `restart:` hits (`light` turns this off) |
| `tighten.retake_candidates` | `true` | Propose review-only `restart:retake:` hits for separated / multi-sentence retakes (`light` and `repetition_candidates: false` turn this off; never auto-applied) |
| `tighten.retake_max_gap_sec` | `20.0` | Maximum gap (seconds) between Take 1 and Take 2 for separated retake detection |
| `tighten.filler_words` | um, uh, erm, ah, like, you know, sort of, kind of | Lexicon; ASR words match with case and edge punctuation ignored (`Um.` = `um`) |
| `tighten.discourse_markers` | like, you know, sort of, kind of | Demoted tokens (adjacent-token phrase match): candidates only with an adjacent true disfluency/repeat, pause ≥ `discourse_pause_sec`, or ASR confidence &lt; `discourse_confidence_max`. Missing key = defaults; `[]` disables demotion. |
| `tighten.backchannels` | uh huh, uh-huh, mm hmm, mm-hmm, mm hm, mm-hm, mhm, uh-uh | Acknowledgments matched before fillers (split `Uh` + `-huh.` included) and never proposed; counted as `backchannel:{phrase}` skips. `[]` disables. |
| `tighten.discourse_pause_sec` | `0.35` | Flanking pause that qualifies a discourse marker |
| `tighten.discourse_confidence_max` | `0.6` | ASR confidence below this qualifies a discourse marker |
| `tighten.filler_next_word_lead_in_ms` | `80` | Kept before the next word's onset when a pad replaces a filler that ends at least 40 ms before it; otherwise `inaudible_cuts.min_word_margin_ms` is kept |
| `tighten.filler_prev_word_lead_out_min_ms` | `40` | Least of the previous word's release kept |
| `tighten.filler_prev_word_lead_out_max_ms` | `250` | Most of the previous word's release kept |
| `tighten.filler_prev_word_look_ahead_ms` | `300` | How far the release is followed to find quiet |
| `tighten.filler_post_pad_fade_in_min_ms` | `15` | Shortest fade-in after a pad or mute |
| `tighten.filler_post_pad_fade_in_max_ms` | `120` | Longest fade-in after a pad or mute |
| `tighten.filler_post_pad_look_ahead_ms` | `120` | Audio read after the cut to size that fade-in |
| `tighten.filler_post_pad_hot_under_speech_db` | `7` | The fade-in reaches its longest when the edge is this far under the track's speech level |
| `inaudible_cuts.max_shift_ms` | `80` | Most the word and waveform snap moves an edge; the trailing passes can extend the end further |
| `tighten.isolated_filler_candidates` | `true` | Propose a lone hard filler (not a discourse marker) without a cluster; `light` turns this off |
| `tighten.min_filler_cluster` | `2` | Min lexicon hits in a gap cluster before a discourse marker (or, with isolated candidates off, a hard filler) is a candidate |
| `tighten.max_pause_sec` | `1.2` | Inter-word gap before pause trim |
| `tighten.breath_handling.enabled` | `true` | Co-remove adjacent breaths and keep both final edges of a splice out of breaths and other sound. A pause trim shrinks to the longest stretch of air inside it, measured against each recording's room tone (read once, where nobody in the session is speaking, and how far it spreads), so no edge sits inside a sound on any track the ripple cuts. A pause trim that removes under a tenth of its pause is not proposed (`imperceptible`); one with an edge more than 10 ms off the span pacing proposed says `:air_edges`, and the rest are reviewed or applied by the checks a filler gets ([filler-cut-quality.md](filler-cut-quality.md) § Decision: Pause trims cut only air and apply when they pass the filler checks) |
| `tighten.filler_pad_mode` | `room_tone` | Fill for ripple pads and approved mutes: `room_tone` (the recorded bed, else a steady stretch at the track's noise floor chosen from its audio, 0.15 s clear of speech and of digital silence, and none on a track gated to digital silence; [filler-cut-quality.md](filler-cut-quality.md) § Where room tone comes from), or hard `silence`; any other value is rejected |
| `tighten.acoustic_gap_filler.enabled` | `true` | `filler:acoustic` proposals for voiced audio inside ASR gaps; only `apply_sound_actions` acts on them (Lower for a laugh with another speaker over it, otherwise Leave), never the tighten cuts |
| `tighten.acoustic_gap_filler.min_gap_sec` | `0.35` | Shortest gap scanned (floor `0.35`) |
| `tighten.acoustic_gap_filler.max_run_sec` | `1.5` | Longest voiced run proposed (ceiling `1.5`) |
| `tighten.acoustic_gap_filler.max_frames` | `600` | 10 ms frames per scan window (ceiling `600`, ~6 s); a longer gap is scanned in overlapping windows |
| `tighten.acoustic_gap_filler.word_probe` | `true` | Each proposed acoustic run is heard by the project's `transcribe.model` in ±1.5 s surrounding context with sensitive Silero VAD (differential intact vs span-muted decode, or 0.3 s silence padding when isolated); a run that drops a non-hesitation word when muted gains `:possible_word` (still proposed, never auto-applied). A model that is not installed leaves the proposals unlabelled and counts `word_probe:unavailable`. A span whose decode fails counts `word_probe:failed` and Propose still returns. A track the English-only `transcribe.model` refuses (another language) counts `word_probe:language_unsupported` once and is not heard again. Listening reports a named `word-probe` progress child once per heard span. The `apply_sound_actions` self-scan (when `analyze_fillers_pauses` did not run) forces this off for that scan only. |
| `tighten.acoustic_gap_filler.vad_backend` | `heuristic` | Breath rejection for each candidate run; `silero` is opt-in and falls back to the heuristic when unavailable |

Ordinary SOURCE REMOVE proposals and their coalesced final rows require complete unique continuous playback geometry. Crossing a prior source hole is a counted `source_geometry` skip. Pauses require positive actual played loss that passes the existing perceptibility rule before shared twins. They retain enough qualified original quiet without adding a replacement pad; strict geometry and effect checks preserve safe automatic eligibility. Automatic apply rechecks the final consumed window and fresh scope per row, excludes held rows from chosen speech, and applies only converged survivors. Saved selected approval and Suggested snapshot approval retain their separate transaction behavior.

Generated REMOVE/MUTE rows start pending. Coalescing touches only the generator's owned IDs, preserves excluded rows exactly, and counts invalid owned singleton or merged groups once. Focus supplies an effective hold sink for direct and pipeline callers; its summary includes held counts. Every selected origin placement must belong to the actual removal's canonical ripple lanes, or the row stays pending with `operation_scope`. Auto-apply discards held trials and restarts from the stable post-MUTE project after each new hold. Only the first complete hold-free survivor copy is adopted.

Propose summaries include `N discourse kept` (`discourse:{token}` skip counts) and, when relevant, `N acoustic (review)` / `N acoustic skipped` (`acoustic:*` skip counts) / `N word probe unavailable` / `N word probe failed` / `word probe skipped on N track(s): the model reads English only, so it can't listen to another language (use a multilingual model)` (`word_probe:*` skip counts). Full table and symptom → knob guide: [filler-cut-quality.md](filler-cut-quality.md).

## Export formats

Audio deliverables are configured under `export` in `pipeline.yaml`:

```yaml
export:
  wav: true
  formats:
    - ext: mp3
      codec: libmp3lame
      bitrate_kbps: 128
    - ext: flac
      codec: flac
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

Each `formats` entry is passed to FFmpeg (`-codec:a`, `-b:a`, optional `-f`, `sample_rate`, `channels`, `extra_args`). `channels: 1` takes the mean of the channels, so a mono file is as loud as each side, unless `extra_args` has a filter of its own. `extra_args` can write any file, so an assistant cannot set them or export with them at either agent review setting ([share tokens](share-tokens.md#decision-host-agent-edits-wait-for-the-host-by-default)). Omit the `formats` key to keep legacy behavior (single MP3 using `mp3_bitrate_kbps`).

One-off encode without re-running the full pipeline:

```bash
podcast pipeline export-audio --project episode.sharecut
podcast pipeline export-audio --project episode.sharecut \
  --formats '[{"ext":"opus","codec":"libopus","bitrate_kbps":96}]'
podcast pipeline export-audio --project episode.sharecut --formats '[{"ext":"m4a"}]'
podcast pipeline export-audio --project episode.sharecut --target streaming
```

MCP: `export_audio_tool` with optional `formats` (same array shape) and optional `target` (named variant loudness target; refused with `export_range_target_conflict` if combined with `start_s`/`end_s`). Cancel running exports in Studio via `cancel_export_tool` on the host MCP (refused for an assistant at either agent review setting; otherwise it answers `{"cancelled": true, "job_id": "...", "project_path": "..."}` or `{"cancelled": false, "status": "idle", "project_path": "..."}`, or raises `export_running_elsewhere` when an external process holds `artifacts/exporting/`).
At either agent review setting, an assistant's `export_audio_tool` or `render_final` that would replace a file, or a Part `overwrite` of a taken name, waits for the host and then runs as a Studio job ([share tokens](share-tokens.md#decision-host-agent-edits-wait-for-the-host-by-default)).

Both print `{"paths": [...], "master": {...}}`: the written files and `master_qc.json`, so the configured `target_integrated_lufs` / `target_true_peak_db` sit next to what the master measured.

Studio **Export deliverables**, CLI `export-audio`, MCP `export_audio_tool`, and the
pipeline export step use the same episode exporter (a range request goes to the Part export below instead). When transcripts exist, each
export refreshes SRT captions and Markdown alongside the selected audio formats, and a TXT or VTT transcript already in the export folder.
They use the current edited timeline, so removed words and their old timestamps do
not survive a re-export. The returned paths and Studio's result include these files.
When the project has chapters, the same export writes `<name>.chapters.json` in
[Podcasting 2.0 JSON chapters](https://github.com/Podcastindex-org/podcast-namespace/blob/main/docs/examples/chapters/jsonChapters.md)
v1.2 shape (`export/chapters.py`): `{"version": "1.2.0", "chapters": [{"startTime": <seconds>,
"title": "...", "img": "<url>"}]}`. Chapters are timeline seconds, the clock of the exported
audio, so `startTime` is the marker time rounded to milliseconds, sorted by time. `img` appears
only for a marker with an image URL. A project with no chapters writes no file and removes the
`.chapters.json` an earlier export left, after the new files publish.
The podcast listing reads these files (audio, WAV length, SRT, VTT, chapters) to resolve its facts; see [podcast-feed.md](podcast-feed.md). After the files publish, `export_episode_deliverables` writes `<name>.feed.xml` too when the listing has no blocker (not for an export an assistant runs itself); a failure there never fails the export ([podcast-feed.md § Writing the feed file](podcast-feed.md#writing-the-feed-file)).
Caption limits are validated and transcripts are serialized before audio encoding.
Audio and transcripts are staged before any export file is replaced. A preparation
or encode failure, or cancellation before publication, preserves the previous files.
The final replacements of the whole-episode export do not form a crash-atomic transaction across files.
On Windows a file that a program holds open can't be replaced: the export names it before it
encodes (`export_file_held`).

A running export can be cancelled from the CLI, MCP or Studio's Deliver page **Cancel**. It is checked before mastering, before encoding and while ffmpeg encodes; mastering itself is not interrupted. Deliverables replace `export/` only after every file is written, so a cancelled export leaves an earlier one untouched with no temp files.

- **CLI.** The first Ctrl+C prints `Export cancelled. Files from an earlier export are unchanged.` to stderr, writes nothing to stdout and exits 130; a second quits at once (exit 130), also during mastering. SIGHUP, SIGTERM and SIGQUIT stop the child processes too and end the command by that signal; a signal ignored on entry (`nohup`) stays ignored. SIGKILL is the exception; after a signal ends the command, the stopped encode's `.partial` temp stays in `export/` until the next export of that format. A Ctrl+C after the files were written prints `Cancel came too late. Exported N files to export/.`, then the usual JSON, and exits 0 ([cli/cancel.py](../src/podcast_mcp/cli/cancel.py)).
- **MCP.** `notifications/cancelled`, or the client dropping the request, stops the encode; the tool raises `CancelledProgress("Export cancelled")` and the task ends `cancel` (a Studio Activity chip shows it). Whether the client still gets a reply depends on the transport, so check `export/` or make the next call.

#### Export a Part of the episode

`export-audio --start S --end E [--name NAME] [--overwrite]` (CLI; start and end are required together) and `export_audio_tool(start_s=, end_s=, name=, overwrite=)` (MCP) export the timeline range `[S, E)`, in seconds, as a Part beside the episode files instead of the whole episode (`PipelineService.export_part`, `export/part.py`). The host `POST /api/export/deliverables` takes `range: {start_s, end_s, name?, overwrite?}` for the same job. `name` and `overwrite` without a range are refused (`export_part_options_need_range`; a CLI `BadParameter`). The range must be finite, end after it starts, be at least 1 s long and lie inside the timeline, or the route answers 400 `export_range_invalid`; a range with a named loudness `target` answers 400 `export_range_target_conflict` (named variants are whole-episode files, a Part uses the canonical target).

- **Audio.** Cut from `premix.wav` and mastered on its own with the export's loudness target, so it lands on target whatever the rest of the episode measures. The join micro-fade (10 ms by default) is applied to both ends. A `--formats` entry for an extension the plan already has replaces the default entry.
- **Names.** Default `<Episode> - Part <N>.<ext>`; `N` is one more than the highest Part number on any file in `export/` in any extension (deleting the highest frees it). `name` is a file stem with no extension, refused and never rewritten (`export_part_name_invalid`, 400) when empty, holding `/ \ : * ? " < > |` or invisible, control or direction characters, starting or ending with a space or dot, looking like an export temp, a Windows device name, over the byte limit, ending in a Part extension, or reading as `<Episode> - Part N` in any case or digit form without being spelled exactly so. That exact spelling is numbered Part N; any other name is a custom Part with no number. Matching ignores case.
- **Existing names.** Files already there (`<name>.<ext>` for audio, transcript and chapters, recorded or hand-placed) refuse with `export_part_name_exists` (409, file names only) unless `overwrite`. The episode's own names (its stem, `.readable.txt`, `.feed.xml`, the Video studio's `<Episode> captions` and `<Episode> captions 9x16`, `1x1`, `4x5`) and a directory or symlink in the set refuse with `export_part_name_reserved` (409) whatever `overwrite` says. The route checks first, the service again under the render lock: a name taken in between answers `export_part_name_taken` (409); a replace the system refuses (a file open elsewhere) answers `export_part_replace_failed` with the earlier export unchanged.
- **Overwrite** replaces every earlier file of that name, so a stale sidecar does not outlive the new export. A failure or cancel puts the old set back byte for byte (a file the system will not let go of can stay behind); cancel is checked before and after mastering, not during it. The swap is journaled, so a process that dies mid-swap is recovered by the next Part export or export-files listing: back to the old set, or forward once the new set was committed. If recovery cannot run the export fails with `export_part_recovery_failed`. `overwrite` without a name does nothing. Details: [util/atomic_render.py](../src/podcast_mcp/util/atomic_render.py).
- **Sidecars.** SRT and Markdown only when the episode has transcripts (an episode with none gets neither); VTT and TXT only when a `<Episode>.vtt` or `.txt` already sits in `export/`; never the reading copy. A word belongs to the Part when its midpoint is in `[S, E)`, and every time is shifted by `-S`. Chapters at or after `E` are dropped, and the chapter in progress at `S` opens the Part at 0:00 unless another begins within 0.5 s after `S`. A Part with no chapter writes no chapters file.
- **Untouched.** `mastered.wav`, its QC and hash, `export_render.json`, the episode's own export files and the feed file.
- **Result.** The same job (kind `export`) reports `{"paths", "file_ids", "part": {"number", "name", "replaced", "start_s", "end_s", "master": {"target_integrated_lufs", "target_true_peak_db", "measured", "issues"}}}`; `master` is the Part's own measurement.
- **Listing.** The host listing shows each Part file as kind `part`, labelled `Part N · 12:00–24:30` (a hand-placed Part with no record is labelled `Part N` alone), or `<name> · 12:00–24:30` for a custom name (numbered Parts first, then custom ones by name). `artifacts/export_parts.json` (version 2, keyed by the stem as written) records the number, edit head, range and each file's size and mtime; so a Part goes stale after an edit, and is current again after Undo, by the rule canonical audio follows. Guests do not list or open Parts, and the archive leaves them out.

### Applied export settings

The host settings read and terminal export evidence are documented in [GUI integration](gui-integration.md#export-settings-evidence). A canonical export uses the defaults snapshot from before the render-lock wait, overlaid with explicit request formats, for both the files and the evidence; malformed optional QC limits omit the evidence without failing the export. A named export snapshots settings under the render lock, and publication rechecks the certified mix and request under the project lock: a moved edit head passes only when new comments (and matching retry records) are the sole change, and then the job reports the admitted head while the bundle receipt keeps the render's starting head. A named MP3 bitrate of 0 is invalid; missing or null uses 128.

### Caption cue limits

`export_deliverables`' SRT (and `transcript export --format srt|vtt`) split cues at word
timings under `export.captions` in `pipeline.yaml`:

```yaml
export:
  captions:
    max_duration_sec: 7.0
    max_chars_per_line: 42
    max_lines: 2
    min_duration_sec: 1.0
    merge_max_gap_sec: 1.5
```

A sentence with another recording in the middle of it, such as an accepted take, splits
there. Word-timed splitting, sentence/phrase break preference, the minimum on-screen time
(merge/hold), and the CLI's matching `--max-duration-sec` / `--max-chars-per-line` /
`--max-lines` options are documented in
[transcript-workflow.md § Captions](transcript-workflow.md#captions-srtvtt).

## Performance

Each completed step commits its state and `last_completed_step` synchronously for crash resume ([persistence.md](persistence.md)). Step **order** is strictly sequential; `assemble_timeline` / `render_dialogue_stems` render tracks concurrently, `export_deliverables` encodes formats concurrently, and `debleed_tracks` runs blocks in child processes sized by cores and free RAM, not by `performance.max_workers` ([§ De-bleed child processes](audio-engineering.md#de-bleed-child-processes)). `tests/benchmark_tighten.py` (`pytest -m slow`) times Find hits and apply per cut (budgets: apply 2 s per range, propose 0.5 s per cut); its tracks must be real audio on disk.

```yaml
performance:
  max_workers: 0   # 0 = auto (cpu_budget-based, capped at 8); 1 = serial; N = explicit cap
```

- `max_workers: 1` forces every thread-pool step serial (not the de-bleed child processes). `master_loudness` is not parallelized.
- Tighten candidate analysis runs on threads when `max_workers` is N >= 2, or when it is 0 or unset and enrolled speaker profiles are loaded (up to min(8, cpu budget)); otherwise serial.
- Every count starts from `cpu_budget()` (`util/hardware.py`): the smaller of logical cores, CPU affinity and container quota, so a 2-core container gets 2-core pools.
- Background work tuned on a 4-core floor (pending warm 3, speech-guard peer profiles 4, waveform pyramids 2) scales with more cores, `cpu_budget() * floor // 4`; decoding workers above the floor are added only while 70% of free RAM holds a 3-hour recording's decode for each.

`performance.accelerator` is `auto` (default) or `cpu`; `PODCAST_ACCELERATOR=cpu` overrides it for support. `podcast doctor` and the support bundle print what the hardware probe found, where speech-to-text will run and why an NVIDIA GPU is unused. Speech-to-text is the only step that uses a GPU: with an NVIDIA GPU CTranslate2 can use and enough memory for the model (about 1 GB tiny/base, 2 GB small, 3.5 GB `large-v3-turbo`, 5.5 GB `large-v3`) it runs there; on a CUDA/cuBLAS/cuDNN/GPU error it logs one warning, redoes the work on the CPU and stays there until the next run or restart. Other errors, host out-of-memory included, are raised. The transcript cache key has no device, so results are shared.

Supported hardware, as of this release:

| Platform | Speech-to-text | Other models (aligner, speaker embedding, VAD) |
|---|---|---|
| Windows or Linux with an NVIDIA GPU, current driver and the CUDA 12 libraries (cuBLAS, cuDNN 9) | GPU when the model is expected to fit in GPU memory (a coded estimate, not a measurement); falls back to the CPU if the GPU fails | CPU |
| Apple Silicon | CPU (CTranslate2 has no Metal backend) | CPU (Core ML was slower or too memory-hungry in a Mac benchmark) |
| Everything else | CPU | CPU |

Studio installs no CUDA libraries and ships only the stock `onnxruntime` wheel (no DirectML or CUDA builds). To judge a model path on new hardware run `python scripts/benchmark_accelerators.py --path <name>` (lab only; `--path onnx-model --onnx FILE` times any ONNX file). It compares CPU and the best accelerator on seeded random inputs (timing and agreement, not quality). A path that is not clearly faster, costs more memory than the speed-up pays for, or differs stays on the CPU; the word aligner and speaker embedding each have an `ACCELERATE_*` flag, off by default. Measured on Apple Silicon with Core ML: the word aligner was 2.37x slower with 6.75x the memory and different output (5e-3), the speaker embedding 1.17x slower with 3.8x the memory, Silero VAD faster (18 vs 29 ms) with 1.77x the memory.

**Tighten threading measurements.** On the synthetic benchmark project (4 CPUs, no speaker profiles) threads were slower. 1000 words took 13.0 s serial and 23.3 s on 4 threads, 600 words 8.3 s serial and 15.2 s on auto (measured when auto meant threads); on a Mac, an intermediate version took 5.2 s before the cache slice and 3.32 s serial at 600 words, against 3.27 s at `max_workers: 1` and 3.82 s on 4 workers. On a Mac lab tape with 3 profiles (31 decisions, ONNX runs 1152 down to 660) the default took 56.3 s against 130.5 s at `max_workers: 1` and 205.8 s on that intermediate version. Running the speaker owner and peer-scope checks only on accepted candidates gave 31 byte-identical decisions there, about 81 s against 218 s when every candidate was checked, with scope calls from 667 to 235 and ONNX runs from 1152 to 267; the only difference was 2 candidates labeled `not_owner` before and `no_air` after. A candidate that fails several checks now reports the cheaper check's label. The raw output of these Mac runs is not in the repository. Raw non-WAV media was not measured.

### Render lock and publishing

- Writers of stems, premix and master (stem render, mix, master, export, Refresh, de-bleed apply, on-demand stems) hold `artifacts/render.lock`, cross-process and re-entrant, so a second export or Refresh waits. An export and `render_final` checkpoint the project after taking it. A waiter is cancellable and after 60 min raises `RenderBusyError`, which every adapter maps to `project_busy` (GUI HTTP 503, CLI `Error:` + exit 1, MCP structured error). `debleed_tracks_tool` and `set_track_debleed_tool` wait at most 30 s.
- Playback never queues behind a render. Processed playback with `rerender` waits at most 2 s, then plays a segment render; a premix rerender or transport stem build waits 2 s, then serves what is on disk, which may be stale, and reports `render_busy` (also `X-Sharecut-Render-Busy: 1` on `/api/audio`). A busy project lock takes the same fallback without `render_busy`; with nothing on disk `/api/audio` answers 503 `project_busy`.
- Lock order is render lock, then project locks. Never take the render lock while holding project locks. Stem worker threads never take it, and readers never do.
- Files are published through a temp file. The `.hash` is dropped, `os.replace` swaps the WAV, then the new hash is written ([persistence.md](persistence.md)), so a `.hash` only names the bytes beside it. Stem rendering fails before publishing `track_outputs.json` when a stem's inputs changed during the render; retry.

### Single-pass timeline render

Each track stem is assembled in **one** `ffmpeg` invocation
(`engines/ffmpeg/render.py::render_timeline`, driven by `render_track_from_timeline`)
rather than rendering one part file per clip and concatenating. A single
`-filter_complex` graph prepares source pieces and compiles their audio expression.
Full tracks and authored seek windows share source-aware preparation and placement
in `engines/timeline_render.py::_render_placed_track`.

A crossfade extends only the connected component ending in the saved predecessor (native sequential `acrossfade`); independent actors keep their placement and are summed. The maximum natural component end is the lane's frontier, and source removals and joins contract on purpose.

| Operation | Filter used |
|-----------|-------------|
| Retained pieces and actually abutting ordinary clip bodies | `concat` |
| Connected soft clip join | `acrossfade` with `render.crossfade_curve` |
| Independent placed actors, including gaps and overlaps | `adelay` + unnormalized longest `amix` |
| Requested-window extent after track FX | `apad=whole_dur` then `atrim=duration` |

Authored windows select source intersections before applying source removes, keep their local edge fades and are not guaranteed to equal slices of a full stem. The track FX chain then runs **once** over the assembled audio. Each `adelay` is placed at the rate the graph runs at there, and every analysis decoder reads the first audio stream (`0:a:0`), as the render graph does, so a multi-stream file is judged on the stream it plays.

A render fails with `render_rate_unresolved` when no rate can be read for a delayed input (no decodable audio, or a WAV whose header reads but FFmpeg cannot decode: a LIST chunk under 4 bytes before the data chunk, an SMV0 chunk before it, or less than one sample frame). The lookup runs only when some input is delayed or the render is a Restore render; a Restore render of a WAV with an empty data chunk fails with `bleed_restore_clock_invalid`. Graphs over 8,000 characters are passed from a file, and a command line the OS refuses fails with `render_command_too_long`.

### Per-track audio cache (the bigger win)

`analyze_fillers_pauses` decodes each track's raw audio once per needed rate (8 kHz for join/RMS, 16 kHz for waveform and breath analysis) and slices it in memory; processed stems, reconcile/precorrect, pause levels and level profiles are shared within a run the same way. The pause-trim speech-band levels are built 30 s at a time, once per track: on a 1-hour, 4-track episode with 300 pauses they cost 7 s in all and 4 ms per call, where filtering each pause's window took 52 s (172 ms a call).

Measured when tighten analysis was threaded by default, on a real 65-minute, 2-track episode (`analyze_fillers_pauses`, 181 final
decisions, byte-identical output across all variants):

| Variant | Time | vs. original |
|---------|------|---------------|
| Original (serial, no cache) | 110.4s | 1x |
| + thread-pool parallelism only | 18.0s | 6.1x |
| + per-track audio cache (serial) | 11.2s | 9.9x |
| + audio cache + parallelism | 10.9s | **10.1x** |

The cache gives most of the speed-up. Thread overhead and the one-time decode roughly cancel further gains, so tighten defaults to serial without speaker profiles. Parallelism matters more for `assemble_timeline` and for more dialogue tracks.

**Pause-trim air.** Telling air from sound reads every dialogue recording once per proposal run, in two bands, over its whole length. On the benchmark's 1000-word, two-track project `propose_tighten_edits` takes a median 11.3 s serial and 9.9 s threaded (when threads were the default) against 9.1 s and 7.2 s for a window around each pause (11.0 to 11.5 s and 9.8 to 10.0 s against 9.0 to 9.3 s and 7.1 to 7.3 s; four alternating runs per side), while proposing 160 decisions against 116, so the cost per decision is 70 and 62 ms against 79 and 62 ms. Approving and applying the 44 pause trims takes 7.5 to 9.3 s against 5.1 to 7.2 s. The cost is per recording, not per pause.

### Decoding each raw recording once per process

Raw track decodes are memoized for the life of the process, keyed by path, file stamp (ctime included), rate and ffmpeg build, so Approve and later calls do not decode again. Released or evicted entries spill to temp files and are mapped back bit-identical. A 3100 s track is 99 MB at 8 kHz and 198 MB at 16 kHz; two 1 h tracks at both rates are about 659 MiB. Spilled decodes (1.5 GiB cap), the decode spool (6 GiB) and retained evidence (3 GiB) make the worst case in the temp directory 10.5 GiB. Caps, idle times and the off switches are the `PODCAST_DECODE_MEMO_*` variables ([setup.md](setup.md)); rules: [engines/decode_memo.py](../src/podcast_mcp/engines/decode_memo.py).

An approval decodes source audio only where its check reads it. An agent's approval of a source removal with no hand-set edges still decodes every dialogue track at both rates unless it reuses an earlier check. Approving a single cut reads only the stretch around it of each fresh stem, with the same result as a whole read, when every track without an active effect chain has a fresh mono or stereo PCM stem at 16, 22.05, 24, 32, 44.1, 48, 88.2 or 96 kHz whose level profile the server holds or has recorded (`artifacts/level_profiles/stems/<track>.json`). Otherwise, and for batches of two or more, tracks are read whole. Windows reports no change time, so there a stem rewritten in place with the same size and mtime is not seen.

### Keeping propose's track evidence until Approve

The whole-track evidence propose builds (8 kHz float32, 110 MiB per track-hour; 329 MiB with the 16 kHz waveform that mute or ignored-word spans need) is kept between batches on disk (`PODCAST_EVIDENCE_KEEP_MB`, 3072, soft cap; with the decode spool at most 9 GiB) and recorded under `artifacts/track_evidence/`, so a new process (`podcast edit cut-range`) reads it instead of decoding. Nothing is kept on Windows, on a tmpfs/ramfs temp directory or with less than 2 GiB free beyond the entry. A damaged or mismatched record is rebuilt. `PODCAST_EVIDENCE_KEEP_MB=0` turns both off. Keys, fallbacks and verification: [engines/retained_evidence.py](../src/podcast_mcp/engines/retained_evidence.py), [evidence_records.py](../src/podcast_mcp/engines/evidence_records.py); variables: [setup.md](setup.md).

#### Decision: Approve may keep analysis in memory if it is managed well

<!-- decision
id: D-approve-keeps-analysis
status: accepted
date: 2026-10-30
decided-by: calebn
evidence:
- #2357
- owner, 2026-10-30: "can we manage our memory usage smartly?"
enforced-by:
- tests/test_retained_evidence.py::test_the_least_recently_used_entry_goes_first_past_the_cap
- tests/test_retained_evidence.py::test_idle_release_drops_entries_and_declines_and_the_next_read_builds_again
-->

Approve may hold analysis and decoded audio to be near instant, as long as it is bounded with established patterns: size caps, least-recently-used eviction, idle release and spilling to disk.

### Reusing an approval check (`PODCAST_VERDICT_CACHE`)

Checking a source remove's neighbourhood is nearly all of an approval's cost. The result is cached (on by default; `PODCAST_VERDICT_CACHE=0` turns it off, `PODCAST_VERDICT_VERIFY=1` keeps it on and fails on any difference). The host's idle warm (`/api/pending-preview/warm`) checks pending cuts ahead of time with Approve all's intent. A hit is reused only while the audio, words, settings, clips near the cut and the batch-base level profile are unchanged; the placement, written cut and room-tone pads are always rechecked. A cut is never cached when a clip fade over 1 s runs into its window, when its window falls in a timing hole with no source audio, or when a check read an unreadable file. A rewrite that keeps size and mtime is not detected. When pending mutes apply first, approve's base has them and the warm's does not, so warm entries are not reused there. Key contents: [edits/verdict_cache.py](../src/podcast_mcp/edits/verdict_cache.py).

Every check of a batch reads each track's level profile as it stood before the batch's cuts, so a verdict does not depend on which other cuts were applied first. When a cut of the batch is held, Approve all re-runs every applied cut whose window holds any of it (and any beside it), from the project before that cut, so approving the cuts the propose check leaves clean holds nothing more.

With `PODCAST_APPROVE_WINDOW_LOG` on, each `approve_edits` call appends one JSON line to `approve-windows.jsonl` (route and outcome per cut, `held_rate` = `(held + asked) / cuts`; ids and short unsalted digests only, so a guessable track id can be recovered; [edits/approve_window_log.py](../src/podcast_mcp/edits/approve_window_log.py)).

#### Decision: Reuse of background edit checks is on by default

<!-- decision
id: D-verdict-cache-on-by-default
status: accepted
date: 2026-10-26
decided-by: calebn
evidence:
- #2340
- #2365
- owner, 2026-10-26: "Yes, we can turn it on by default"
enforced-by:
- tests/test_verdict_cache.py::test_the_cache_is_on_by_default_and_off_when_disabled
-->

Cut checks computed in the background are reused at Approve unless turned off.

#### Decision: A batch approve judges each cut against the profile from before the batch

<!-- decision
id: D-batch-approve-prebatch-profile
status: accepted
date: 2026-10-28
decided-by: calebn
evidence:
- #2357
- #2545
- owner, 2026-10-28: "go for the bigger savings", asking that it be reported accurately
enforced-by:
- tests/test_windowed_approve.py::test_approve_reads_every_check_on_the_profile_before_the_batch
- tests/test_windowed_approve.py::test_auto_apply_reads_every_check_on_the_profile_before_the_batch
-->

Every check in a batch reads the loudness profile as it stood before the batch, which gives the larger speed-up. The description above states this.

### Which fingerprint answers which question

- **File identity** (a stat stamp, `util/fingerprint.py` `file_stamp`): "is this the same file I looked at before?" Cheap, no read. Each cache keys on the parts it needs.
- **Render inputs** (the `.hash` beside `artifacts/tracks/<id>.wav`, `premix.wav`, `mastered.wav`): "were these bytes built from the project as it is now?"
- **Content** (proxy-variant hashes in `services/media/proxy_variants.py`): "is this the same audio?", wherever and whenever it was written.

Do not substitute one for another: a stat stamp cannot say a stem is stale against an edit, and a `.hash` cannot say a file was replaced behind the render lock.

`track_render_hash` covers each clip's source, media path and file revision (device, inode, size, mtime), so replaced media rebuilds its stem; an in-place rewrite preserving all four is not detected. Transcript-gated stems and source proxies also hash gate-driving word data. Stem-duration and digital-silence caches are per process (Analyze's digital-silence fraction re-measures when device, inode, size, mtime or either 64 KiB end changes; a probed file rewritten keeping size and mtime keeps the old duration until restart). `audio_basis` (`engines/audio_basis.py`) is a looser digest of what a listener hears, for review approval: a `cp -a` copy, touch, move or app update keeps it (a gate-filled track loses its fill when its media stamp no longer matches the fill's); clip, fade, gain, FX, mute or fader changes move it and undo returns it; chapters and comments are excluded. It samples three 1 MiB windows of larger media, so a same-size edit between them is not seen.

### Room-tone levels

With the default `tighten.filler_pad_mode: room_tone`, the first pad or mute fill on a track reads its source once at 16 kHz into 10 ms frame levels (cached per file version); each pick then reads one window and runs Silero on it (a detector error rejects the window, leaving the fill silent). `silence` reads nothing. On the lab tape's three 28-minute tracks the level pass takes about 1.2 s per track, nearly all `ffmpeg` decode (8 kHz decodes no faster). Approving every proposal took 5.5 s (ripple, 26 edits) and 4.5 s (mute, 54) against 3.7 s and 1.8 s for the word-gap sampler it replaced; the level pass (3.6 s for three tracks) is most of that, and the picks cost less than the old per-window reads.

A track's room-tone pool (`room_tone_pools/` in the project's artifacts) is keyed by the recording's absolute path and file version, so a saved-as, moved, packaged or cloned project has none and picks live until recorded. The host records missing pools in a low-priority thread when it serves a project or ingests a track (side by side, from its own copy); the MCP server and host record after an Approve. A project used only from one-shot CLI commands usually keeps picking live. A pool that lands during a batch is first used by the next, and a new pool changes the fill of pads once (the clips digest changes once). A pool that fails to record is not queued again for 5 minutes. See [engines/room_tone_pool.py](../src/podcast_mcp/engines/room_tone_pool.py).

### Conservative bleed planning cost

The first acoustic gate plan decodes selected source evidence; up to 16 immutable plans are reused while media revisions (device, inode, size, mtime), transcript metadata, placements and policy are unchanged. The cache holds plans, not PCM. Gate-overreach reports separate noise and transcript components; noise-gate tuning uses the noise one. A gated Refresh reconciles against current evidence and keeps a fresh status only if the rendered fingerprint still matches.

Cut approval builds chain-track RMS evidence once per distinct track state while any batch runs, shared by concurrent batches, with at most `MAX_EVALUATORS` (4) threads capped at the core count; a failed track falls back alone.

### Decision: Applying and approving edits should be near instant

<!-- decision
id: D-edits-near-instant
status: accepted
date: 2026-10-26
decided-by: calebn
evidence:
- #1958
- #1559
- owner, 2026-10-26: "We need to do that if it will help us get our edits to near instant"
manual-review: calebn times approve, mute and solo on a real episode; no test can judge near instant
-->

Applying and approving edits should feel as immediate as in a DAW, and the algorithm is reworked where needed to get there. Mute and solo should never wait on reprocessing. This is a target, not a measured guarantee.

### Decision: Edit safety checks stay exact, and limits come from what the edit needs

<!-- decision
id: D-exact-edit-checks
status: accepted
date: 2026-10-26
decided-by: calebn
evidence:
- #2356
- owner, 2026-10-26: chose exact checks over faster approximate ones ("Ok we can go with A"), and asked that arbitrary limits on the edit path be found
manual-review: calebn reviews any change that makes a safety check approximate or adds a fixed limit to the edit path
-->

A cut safety check is not made approximate to speed up a first approval. A limit on the edit path is justified by what the edit needs.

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

A step or edit that refuses its input raises a coded refusal (`util/coded_error.py`), not a bare `ValueError`: `fill_gate_holes` and the other analysis steps refuse a bad config value with `pipeline_config_value_invalid`, and the audition context refuses an unknown detail level with `invalid_detail`. The message names what was refused and what to do next; CLI, MCP and the Studio toast all show it with its code ([contributing.md § Errors](contributing.md)).
