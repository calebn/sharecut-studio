# Pipeline

Default step order (see [transcript-workflow.md](transcript-workflow.md) for transcript layers):

1. `ingest_tracks` — Probe audio, validate paths
2. `transcribe_tracks` — faster-whisper per dialogue track (and per extra source file). **Reuses** any stored transcript whose `audio_sha256` matches the media (legacy/seeded transcripts with words but no hash are adopted and stamped, unless the ASR caches show that track was only transcribed from other audio, which counts as changed audio; the media is re-hashed only when its size or mtime changed); ASR runs only for missing transcripts, changed audio, a changed explicit `transcribe.language`, or `transcribe.overwrite: true` (CLI `--force`, MCP/GUI `force_transcribe`, Studio Re-transcribe). Replacing a hand-edited transcript (`user_edited`) whether forced or because its audio changed, is refused in unattended runs (`TranscriptOverwriteRefused`) unless Studio Re-transcribe confirmed it (`overwrite_edited`) and overwritten with a warning plus "N edited overwritten" in attended runs (an assistant's run is refused either way while the host reviews agent edits). ASR skips silence with faster-whisper's built-in Silero VAD (`transcribe.vad`, same bundled model as `tighten.vad`) and hallucination-safe decode options (`transcribe.decode`: temperature `[0, 0.2, 0.4]`, `hallucination_silence_threshold` 2 s; `condition_on_previous_text` stays on and, when turned off, the vocabulary prompt is sent as `hotwords`); the prompt itself always leads with a fixed punctuation-priming sentence (`transcript_context.DEFAULT_PROMPT_PRIMER`), even with no Terms/Guest names/show title set, so a track whose first window would otherwise decode with no punctuation or capitals (#769) does not lock that style in for its whole length via conditioning; disable with `transcribe.initial_prompt: false`. The fallback temperatures sample, so each file decodes on a freshly loaded model whose sampler is seeded (`engines/transcribe.py` `DECODE_SEED`, not a setting and not part of the cache key): decoding the same audio again on the same machine gives the same words, where before a forced re-transcribe could differ by a few words (#2530). The cost is one model load per file (the transcript-probe decode shares the engine's model, and a model handed to the engine from outside is kept; a forked lane loads and seeds its own); a different CPU or GPU, model size or `cpu_threads` can still change the words. A transcript records the language ASR decoded in on both `Transcript.asr_language` and `Transcript.language` (normalized to a lowercase primary code: the explicit language, or Whisper's auto-detected `info.language` on a `null`/`auto` run, falling back to `en` for `language` only when neither is present), and preserves Whisper segment uncertainty (`segment_avg_logprob`, `segment_no_speech_prob`, `segment_compression_ratio`) on every word with a conservative fallback word `confidence` (≤ 0.55, or 0.5 when `avg_logprob` is absent) whenever `segment.words` is empty or lacks a word probability. An explicit `transcribe.language` that differs from it (`en` against `de`; `en-US` and `EN` count as `en`) re-transcribes that track in the new language on the next run, whether it starts from Studio, `podcast pipeline run` or MCP `pipeline_run`. Auto (`null`, `""`, `auto`) never re-transcribes, and a transcript with no recorded language (made before this field) is compared by its `Transcript.language` (`en` unless set), so a legacy `en` project switched to an explicit other language re-transcribes, one already in that language is reused, and it is never stamped with the requested language. Non-string values (YAML reads an unquoted `no`, Norwegian, as false) count as auto; quote `"no"`. A hand-edited transcript is never replaced by a language change alone: it is kept, the summary says "N edited track(s) kept in their earlier language (confirm replacing their edits to re-transcribe)", and replacing it takes the same confirmation as any edited overwrite (`overwrite_edited`). The summary starts with "N processed, M reused". Processed counts transcription jobs with results from the ASR cache or decoding, excluding jobs planned for re-timing. Reused counts existing project transcripts kept by the plan. Re-timing outcomes are reported separately. The summary also adds "low punctuation rate on `<track>`" (`transcript_timing.json` → `punctuation_flags`) when a dialogue track's punctuation rate lands far below its peers' average. After ASR, words whose loudest 10 ms frame is under their track's own audibility floor (`LevelProfile.audibility_floor_db`) or is digital silence are flagged `suspect_hallucination` (informational, never deleted; reused transcripts are re-flagged when audio, filter settings, word spans, relevant gains or placement, or selected media file revisions change; unchanged runs reuse stored flags without decoding selected media; the summary counts flags on every transcribed or reused track and adds "silence filter skipped on N track(s)" when a track cannot be decoded; that track keeps only aligner-evidence flags and is retried next run). A decode window that stays over the compression-ratio check after every fallback temperature can leave a repetition loop: hundreds of copies of one phrase timestamped inside well under a second. Before the ASR cache is written (and when an older cache is read), a run of at least 12 words squeezed together (word starts at most 62.5 ms apart inside a stretch holding more than 16 words in one second) is dropped when its own text has a zlib compression ratio of 2.4 or more, or when its decode window's `compression_ratio` is over 2.4 (the window test does not look at the text). The 2.4 is fixed and does not follow `transcribe.decode.compression_ratio_threshold`; an older cache has no window ratios, so only the own-text test applies to it. Words outside the squeezed run are kept, but a word that starts inside the run or within 62.5 ms before it goes with it. The drop itself is not stored in the cache, so the summary adds "dropped N looped word(s) at A-Bs on `<track>`" (A and B to two decimals, the log's precision; more than three jobs with a drop collapse to "dropped N looped word(s) on M tracks, first at A-Bs on `<track>`", M counting jobs) and `transcript_timing.json` → `asr_loops` holds one entry per transcribe job that had anything to report (`label`, `track_id`, `dropped`, `start`/`end`, null when nothing was dropped, `dense_words` (words of kept squeezed runs) and `looped_segments` (decode windows over the compression-ratio threshold that dropped no word)); the log carries the dropped time range. A stored transcript that is reused and still holds a loop (made before the guard) is repaired the same way on a plain re-run or Keep my fixes, with the own-text test only: `repair_reused_loops` drops the looped words after the plan has run, leaves the combined transcript to the step hook (it re-merges when one exists), and reports the drop like a fresh one. Archived words keep their place: their ordinals are renumbered around the dropped words. It skips `user_edited` transcripts and empty ones. It also skips a transcript holding a person's decision on any word (`audibility_locked`, `ignored` or `timing_edited`), which is left as stored with a warning in the log (the skip is per transcript: one such word keeps every looped word), and a repair renumbers the later word indices and archive ordinals and reopens the refine review. The repair is saved with the step's history entry, so Undo restores the looped words; the next run drops them again. The counts cover this run only: a repaired transcript has no loop left, so the next run reports nothing, but an older ASR cache that is repaired on read reports its drop again on every run that reads it. The guard is not a decode option, so the cache key is unchanged ([engines/asr_loops.py](../src/podcast_mcp/engines/asr_loops.py)). **Upgrading:** the VAD / decode options are part of the ASR cache key, so existing ASR cache entries miss once and Whisper re-runs the next time a track needs ASR. The default `transcribe.vad.threshold` moved from 0.4 to 0.25, so cached ASR for default settings re-runs once. Stored project transcripts are still reused by `audio_sha256` and keep their old words (no VAD) until Re-transcribe (`force_transcribe`, CLI `--force`). The next pipeline run still flags them. `transcribe.decode.temperature` is yaml / MCP `config` only (no Pipeline pane field). `transcribe.forced_alignment.enabled` (English only; a tri-state resolved once per run by `engines/asr_options.ForcedAlignment`: unset, the default, is **on when the word aligner is installed** (`podcast bootstrap --component word-aligner`) and unavailable when it is not; `false` keeps Whisper's times; `true` requires the model, and a run with `true` and no model fails before touching any transcript with the download command, never falling back silently, #780) re-times Whisper's words with a local CTC aligner right after ASR (it streams the 16 kHz decode once through `FFmpegEngine.stream_mono_f32` + `SequentialWindowReader`, holding about one ≤21 s window plus one decode chunk resident, whatever the track length (a single word span longer than 20 s, e.g. a Whisper word stretched across a silence, gets its own window as long as the span); spans come out identical to a whole-file decode, so caches stay valid, #730): results are cached beside the ASR cache, along with each placed word's `alignment_score` (mean CTC posterior); silent/dither windows within `SILENCE_MARGIN_ABOVE_DIGITAL_DB` (130 dB) of `DIGITAL_SILENCE_DB` are skipped before CTC normalization, and candidate placements with a silent window or mean posterior below `DEFAULT_MIN_ALIGNMENT_SCORE` (0.05) do not overwrite Whisper's timestamps or clear `deferred` (while non-silent low-posterior scores are still kept on `alignment_score` for evidence flagging); a score below `transcribe.forced_alignment.min_word_score` (default 0.01, 0 = off) also sets `suspect_hallucination` when the word's own track carries no speech over the aligned span (the silence filter's test against the track's own audibility floor, #1382; checked here) or another dialogue track is `evidence_bleed_margin_db` (3 dB) louder there (checked by `reconcile_transcript`, after `align_tracks` has settled the placement); the score alone never flags, since it is low by construction on one-to-four-frame words (#195, #780); words it cannot place keep Whisper's times clamped between their re-timed neighbours, so words stay in time order (a word the clamp collapses to zero length is flagged `deferred`), and all words keep Whisper's times when the flag resolves off (the summary then says "forced alignment unavailable: word aligner 'onnx-base' is not downloaded (…)" or "forced alignment off: transcribe.forced_alignment.enabled is false", and `transcript_timing.json` → `forced_alignment` carries `enabled`, `requested` (the raw value, `null` when unset), `installed`, `blocked` and `reason`); outcomes go to the summary ("N words re-timed", "N reused track(s) not re-timed (Re-time words to re-time)" for reused transcripts with words, in a language the aligner supports, whose `word_aligner` or `alignment_score_method` is not the current one, "forced alignment kept Whisper timestamps on N track(s)") and `artifacts/transcript_timing.json` → `forced_alignment`. Stored transcripts are re-timed by the run-only `retime_words` flag (Studio **Re-time words**, CLI `--retime-words`, MCP `pipeline_run(retime_words=true)`): it moves reused transcripts whose ASR cache is present (same model, language, vocabulary prompt and decode) into the run and re-aligns Whisper's cached words — Whisper itself does not run; a track transcribed before the punctuation-priming default (#769) has its cache keyed by the older, unprimed prompt instead, so `plan_retime` falls back to that prompt when the current one misses, and `run_transcribe_plan` sends re-timed jobs that same fallback prompt so the cache hits again rather than Whisper re-running; combining it with `--force` / `force_transcribe` is rejected. Hand-edited transcripts are re-timed only with the same confirmation Re-transcribe uses (`overwrite_edited`); otherwise the summary reports "N edited track(s) not re-timed (confirm replacing their edits to re-time)". Reused transcripts with no ASR cache for the current inputs are reported as "N track(s) with no ASR cache not re-timed (Re-transcribe to re-time)". A successful re-time reports "N reused track(s) re-timed from the ASR cache", and a track whose alignment fails reports "N track(s) not re-timed (forced alignment failed)". `transcript_timing.json` → `forced_alignment.retime` lists `retimed` / `failed` / `skipped_edited` / `skipped_no_asr_cache`. A `retime_words` run that has any track to re-time or transcribe fails before touching any transcript when the word aligner cannot load (not downloaded: `podcast bootstrap --component word-aligner`); one with nothing to run does not load or hash the aligner. `podcast transcribe` re-times only by re-running ASR (Re-transcribe / `--force`). Once word times are final the step trims implausible word spans on every dialogue transcript, fresh or reused: a filler, backchannel or discourse token over `analysis.heuristics.max_short_token_sec` (1.0 s), or any other word over `max_word_audibility_sec` (2.0 s), whose voiced audio fits that cap shrinks onto its own recording's voiced runs nearest the span's end (searching `word_span_end_slack_sec`, 0.3 s, past it), or to the span's last cap seconds when none is voiced; the old span stays in the word's `trimmed_from`, and the summary adds "N implausible word span(s) trimmed". A word holding more voice than its cap keeps its times and is marked `overlong` ([transcript-workflow.md § Word-span plausibility](transcript-workflow.md)). The anomalous-duration flag then runs on the final spans and also flags every `overlong` word. Cancel stops the step before the next track, between the segments of a track being decoded, and before each forced-alignment pass (`CancelledProgress`). Each ASR run reports `transcribe_audio` progress in audio seconds. The tracks of one call run side by side on the CPU when there are at least 8 usable cores and the free RAM allows (#2892): workers = min(tracks, `cpu_budget() // per_worker`, 70% of the RAM available now (on Linux, host `MemAvailable` capped by the smallest remaining memory allowance in the process's cgroup v1 or v2 ancestry, including hybrid unified layouts) divided by a budget of 2.4 GB per default-model worker (0.8 GB overhead plus the 1.6 GB model; deliberately above the roughly 1.5 GB per extra worker of the Mac run below), less for the smaller models whose size the code knows and 2.4 GB for any other), where `per_worker` is `cpu_threads` when set or 4 by default, each with its own model and its own engine state, while the word aligner and the speech levels are built once on first use and shared; the shared forced-alignment ONNX session budgets its intra-op threads (`min(4, max(1, cpu_budget() // workers))`, capped by `cpu_threads` when set, with `inter_op_num_threads=1`) inside the transcription pool's CPU budget; `cpu_budget() // 4` is 1 on a 4-core box, so there the tracks run one after another, as they do on a GPU. Per-decode threads do not depend on free RAM: a set `cpu_threads` is used verbatim on every worker. An unset count on a serial CPU decode is the smaller of 4 and `cpu_budget()`, so a one- or two-core limit is respected. When `OMP_NUM_THREADS` is present, the serial path leaves the thread count to CTranslate2, whose behavior depends on its build. Concurrent workers keep a default of 4 threads each. The progress heartbeat follows the most recently registered track row, so a slow track can look stalled while a newer one advances. Results keep track order and the first failing track in order raises. Measured on a 12-core Mac with three tracks: 474-564 s serial vs 263-322 s side by side, peak RSS 4.2 GB to 7.2 GB. The transcript cache key does not include the thread count.
3. `align_tracks` — Conversation-clock placement (bleed phrases / own-speech gaps); default on; uncheck for unrelated clips
4. `require_align_accept` — Gate until align done/waived (`align.accept.mode`; auto-waive with `--unattended`, but never moves above `align.large_move_sec`)
5. `debleed_tracks` — Pass 1 pre-compression waveform de-bleed (`debleed.enabled`, default on). Runs the refined spectral cancellation + phase-invariant power-domain fallback + adaptive double-talk-protected lag-compensated expander (`engines/debleed_hybrid.py`, `engines/debleed_pipeline.py`) across aligned dialogue tracks before room-tone extraction, gate fill, pass-1 stem render, and reconciliation, writing hash-addressed per-track artifacts under `artifacts/debleed/<track_id>_<hash>.wav` and recording `timeline.tracks[].debleed` (`TrackDebleed` with attenuation spans + `RestoreDebleed` inverse). Memory stays low on long episodes because full-length audio lives in unnamed scratch files in that folder, so the step needs about 1.8 GB of free disk per track-hour at 48 kHz and fails with a disk-space error before decoding when the volume is short ([audio-engineering.md § De-bleed memory and disk](audio-engineering.md)). Its blocks run in up to four child processes, about 1 GB of RAM each, with the same output as one process ([audio-engineering.md § De-bleed child processes](audio-engineering.md#de-bleed-child-processes)). Tracks with `debleed_disabled: true` are bypassed; clean tracks without measurable bleed stay untouched (`debleed: null`).
6. `extract_room_tone_beds` — Cut a room-tone bed from each dialogue track that has none, from its own quiet stretch, so the later steps that pick a fill find it (**no-op** unless `room_tone.extract_bed`, default on). A recorded or earlier-extracted bed is kept; a track with no clean stretch stays bedless and the summary names why. See [§ Room-tone extraction](#room-tone-extraction)
7. `fill_gate_holes` — room tone under each dialogue track's source-gate holes, the digital silence a recorder's noise gate (Zoom) leaves between words: the track's recorded bed, else comfort noise matched to its own noise under its speech, never another track. Sets `timeline.tracks[].gate_fill`; render and source-clock analysis (pass-1 stems, prosody, tighten/room-model/join continuity, and cleanup calibration) sum the fill under the track's media, so own audio stays byte-identical while downstream analysis sees filled room air instead of digital-silence collapse. See [§ Gate fill](#gate-fill)
8. `merge_transcript` — Explicitly initializes the stored combined source-clock transcript. The project commit publishes it to `objects/`; legacy combined-only text stays intact if no per-source transcripts exist.
9. `render_dialogue_stems` — Pass-1 per-track stems for audibility (queues no waveform pyramids; `assemble_timeline` does)
10. `reconcile_transcript` — Pass 1: audibility/bleed suppress; also re-flags the aligner's no-evidence words under the full gate now that the tracks share one clock (#780, [transcript-workflow.md § Aligner evidence](transcript-workflow.md)). Cached aligner-evidence flags are reused only while their evidence inputs still match: own-track gain and media revision before placement settles, then all dialogue gains, clip placement, and selected-media revisions after settlement. **Reuses** converged reconciliation counts across reruns and post-`assemble_timeline` pass 2 via `artifacts/reconcile/reuse.json` (`edits/reconcile_reuse.py`, summary prefixed `reused reconciliation: `) when `reconciliation_stale` is false, `last_reconciliation_hash` matches `audio_state_fingerprint`, and every input (full file stamps of media, fills, beds, sources, and fresh stems, FFmpeg build, `AnalysisPolicy`, `render`/`gate_fill` config, timeline state, transcript words, and `combined_transcript`) matches the previous run (`transcript_mode: off` removes the sidecar)
11. `precorrect_transcript` — Glossary, optional speaker attribution, and cross-track sync. **Reuses** converged precorrection across reruns via `artifacts/precorrect/reuse.json` (`edits/precorrect_reuse.py`, summary prefixed `reused precorrect: `) when a previous run converged (`moved: false`), `artifacts/transcript_precorrect_report.json` matches its recorded `report_sha256`, and every input (merged `TranscriptContext`, `AnalysisPolicy`, FFmpeg build, `audio_state_fingerprint`, `render`/`gate_fill` config, full file stamps of media, fills, beds, sources, fresh and existing stems, timeline state, transcript words, and speaker-ID model/profile stamps) matches the previous run; reuse hits still mark `REFINE_GATE` pending (`artifacts/transcript_refine_status.json`)
12. `require_transcript_refine` — Hard agent gate (`refine-done` / waive; auto-waive with `--unattended` / `PODCAST_BATCH=1` when mode is `waive_unattended`, never in an assistant's `pipeline_run` at `agent_review` `required`; the decision stays clear through approved cuts and renders, and goes stale only when word text changes: [transcript-workflow.md § What stales a refine decision](transcript-workflow.md#what-stales-a-refine-decision)); `analysis.unsure_word_confidence` (0.7) is the one line below which a word is unsure for the refine brief, `low_confidence_words_tool`, the mapped word flag (`unsure`) and the bulk-approve guard ([transcript-workflow.md § One unsure-word line](transcript-workflow.md))
13. `analyze_prosody` — Cache a per-track prosody profile (pitch, rate, energy, voice quality, prominent words, phrase boundaries) for `audition_context` to read, compositing any active source-clock gate fill in lockstep during streaming. On by default (`prosody.enabled`); a no-op with a clear summary when the optional `praat-parselmouth` backend is not installed. See [§ Prosody profile](#prosody-profile).
14. `analyze_focus_cuts` — writes `artifacts/focus_outline.md`: an **outline for the agent, not a cut list** (its `focus:*` hints are optional). Off unless `focus.enabled`; when off it writes nothing and only reports `skipped (focus.enabled=false)`. On long raw sessions, see [§ Long raw sessions](#long-raw-sessions-content-cut-before-tighten).
15. `focus_from_transcript` — No-op unless `focus.auto_apply`
16. `analyze_fillers_pauses` — Mark filler words and long pauses (**no-op** unless `tighten.enabled`). Manual `propose_edits` uses `tighten.edit_mode` (`ripple` default, or `mute`, which keeps the time, so pacing never shrinks or drops a mute to keep `min_gap_after_filler_sec`); every cut stays clear of the flanking kept words' measured voices, read against each track's own voice floor rather than a fixed dBFS level, or is skipped as `kept_voice` ([filler-cut-quality.md](filler-cut-quality.md), **Kept words keep their voice** and **Voice floor**); `tighten.intensity` (`light`/`medium`/`aggressive`, [filler-cut-quality.md § Intensity presets](filler-cut-quality.md#intensity-presets)) overlays preset values at propose time. The step also binds the room tone each proposed padded cut will play ([filler-cut-quality.md](filler-cut-quality.md#decision-a-cut-plays-the-room-tone-it-was-bound-to)), so a preview and every later approve play one fill.
17. `tighten_from_transcript` — Apply the filler and pause edit decisions that need no review (**no-op** unless `tighten.enabled`); a pause trim that fails a filler check waits for `approve_edits`
18. `apply_sound_actions` — Propose and apply each non-speech sound's suggested action (cut, lower or leave; [filler-cut-quality.md § Non-speech sounds](filler-cut-quality.md#decision-non-speech-sounds-get-a-suggested-action-not-a-cut-or-keep-verdict)) in this one step, so one undo reverts it. **On by default** and independent of `tighten.enabled`: it runs on `tighten.apply_non_speech` (no-op when false, which leaves the sounds pending). It uses the proposals on the project only when `analyze_fillers_pauses` completed earlier in the same run; otherwise (tighten off, `--from apply_sound_actions`, `--only`, a skipped analysis) it scans for sounds itself and keeps only the non-speech kinds (unclear sounds, laughs and possible missed words); filler, pause, repetition and restart proposals are never applied here and stay behind `tighten.enabled`. That self-scan turns the Whisper word probe off for the scan only (`propose_edits` and `analyze_fillers_pauses` still use `tighten.acoustic_gap_filler.word_probe`): acoustic defaults already Leave or Lower, so the probe cannot cut a real word and only adds load (#1608). The scan runs in a `batch_scope` and `frozen_state` shared with any worker threads (the scan calls `propose_tighten_edits`, so it uses threads on a project with enrolled speaker profiles and follows the `max_workers` rules under Performance), so each track's render fingerprint is read once, not once per sound, and each recording's identity stat is the first call's. Only this step drops a sound already lowered or left (`editorial.sound_actions`): it skips a pending proposal when one record and the proposal each cover at least 75% of the longer of the two (same track, same recording), so a re-run keeps a lower the editor removed by hand removed. `analyze_fillers_pauses`, `propose_edits` and Studio still list such a sound as pending. A laugh whose peer-speech check could not read audio stays pending and is reported as held; it is never recorded as a leave. A laugh with another speaker over it is lowered on its own track; a cut the speech guard would hold applies as the ripple across every dialogue track, and the summary names how many cuts went over another speaker
19. `debleed_tracks` — Pass 2 post-ASR refinement (`engines/debleed_roomtone.py`, #5695): layers gain-invariant off-speaker room-tone replacement onto the pre-compression de-bleed artifact (from the stored Pass 1 stage when it still fits, so Stages 1 and 2 are not repeated) using reconciled transcripts and verified `room_tone` beds before cleanup, compression, leveling, and final stem rendering.
20. `clean_audio` — F0-adaptive HPF (`0.78 * f0_p10_hz` clamped to 58–110 Hz, 80 Hz fallback; reads cached `ProsodyProfile` `f0.p10_hz` first with a pure-numpy YIN fallback) on dialogue except a fresh empty chain with positive clean-source evidence (see [Automatic cleanup bypass](audio-engineering.md#automatic-cleanup-bypass)); also calibrates unbypassed default-parameter `agate` and `afftdn` effects to the track's `LevelProfile` (skipping `afftdn` when SNR > 35 dB and skipping `agate` when contrast is insufficient)
21. `compress_tracks` — acompressor on dialogue, with the same clean-source bypass on fresh empty chains (when `compression.threshold_db` stays at its shipped default, calibrates threshold to `LevelProfile.loud_db` for level-invariant 3–6 dB peak GR regardless of input gain; an explicit override is honored verbatim; attack/release/makeup from `compression.*`; `makeup_db` 0–36 dB is converted to FFmpeg linear gain `10**(makeup_db/20)` in `[1, 64]`, omitted when 0; balance measures after it; the step owns each dialogue chain's single acompressor: any existing one, whether from an earlier run, the `podcast_standard` preset or `add_effect`, is overwritten in place with `compression.*` (position and bypass kept), extra acompressors are removed, and both are logged and counted in the step summary; to keep a hand-tuned compressor, skip the step: MCP `pipeline_run(skip_steps=["compress_tracks"])`, CLI `--skip compress_tracks`, or uncheck **Compress tracks** in the Pipeline pane)
22. `balance_tracks` — gain staging from **post-FX, speech-gated** loudness (the track's chain, own non-suppressed transcript words; ungated without a transcript); the summary reports the achieved level per track. When any track's `gain_db` or `balance_basis` changes, the step records a `balance_levels` entry in `editorial.edit_log` with a `RestoreTrackLevels` inverse so individual Restore can revert it. A track whose stored `balance_basis` digest still matches reuses its measured loudness without re-running the loudness measurement (the digest still probes the stream count) and takes its gain from the current target; the first run after the digest widened re-measures every track once; a chain that cannot render reads stale in render status and still raises in the step
23. `assemble_timeline` — Final stems after edits + FX
24. `reconcile_transcript` — Pass 2: post-FX audibility refresh (reuses `artifacts/reconcile/reuse.json` when `assemble_timeline` was a no-op and all reconciliation inputs stayed unchanged; recomputes whenever stems changed or inputs moved)
25. `mix_with_music` — Stages each music, intro, and outro track's `gain_db` (leaving `fader_db` untouched for user trim) from its un-enveloped source loudness relative to audible dialogue LUFS using `mix.music_under_vo_db` (-18.0 dB default) and `mix.duck_db` (-10.0 dB default; 0.0 disables automatic speech ducking), merges whole-stem fade envelopes (`mix.fade_in_sec`, `mix.fade_out_sec`), and applies automatic speech ducking (`mix:duck:g:` / `mix:duck:b:`) over transcript speech spans or track-relative acoustic speech spans when no transcript words exist. Unducked `-duck_db` headroom is applied only when automatic ducking wrote dips or when no speech overlaps the track (and dialogue is not continuous uncontrasted speech); if automatic ducking is skipped over active speech (such as envelope point-cap overflow), the track stages flat at `dialogue_lufs + music_under_vo_db`. When no audible dialogue track is present, loudness staging and ducking are skipped so standalone music/stinger mixes stay at unity. The step writes the whole-stem fade as four points with ids `mix:fade:in0|in1|out0|out1:<hash>` and scales `fade_in_sec` and `fade_out_sec` proportionally whenever `fade_in_sec + fade_out_sec > duration`, so short music clips and stingers fade cleanly without inverting point order or muting silently. Every other point of the volume envelope (explicit `ApplyDucking` dips `duck:g:`/`duck:b:`, your own points, and any `pan` envelope) survives a run: when a track already holds explicit `ApplyDucking` dips (`duck:g:`/`duck:b:`), `mix_with_music` keeps those dips untouched, stages unducked unity `gain_db` to `dialogue_lufs` (ignoring `mix.duck_db`, so default `-18.0 dB` dips land at `dialogue_lufs + music_under_vo_db` and custom `depth_db` dips land at `dialogue_lufs + depth_db` in either run order without double-attenuating), and only re-places its `mix:fade:` points (emitting `N fade points moved under ducking, re-run ducking` when a fade moved beside a dip). An older fade is replaced under one exact rule, and the summary says `replaced N older fade points`; see [envelopes.md § Mix fades](envelopes.md#mix-fades). **Reuses** `premix.wav` (summary "reused premix.wav") when nothing the mix reads changed: faders, mutes, peak ceiling, stems, a recorded mix hash and headroom trim (a premix whose true peak was not measured applies a 4x-oversampled safety limiter at the peak ceiling to prevent clipping, records no trim and is re-mixed), and the cached WAV has its complete declared payload. Rendered music, intro and outro stems are fingerprinted after envelope composition and gain staging, and a fresh one is not re-rendered; the premix is reused when no such stem re-rendered and no segment lane stem was refreshed, otherwise it is re-mixed (#2890, #2361). Segment lanes (no recording, clips inserted from a segment, [segments.md § Insert](segments.md#insert)) are stemmed and mixed too, but get no fade envelope: only their clips' own fades apply. Before the envelope loop the step re-renders a lane stem that is stale (for example after `ApplyDucking` on the lane) through `publish_stem` and adds `1 segment lane stem refreshed` (or `N segment lane stems refreshed`) to the summary; a muted lane is not in the mix and is left alone; a fresh stem is left alone, and dialogue stems are never re-rendered here. If `track_outputs.json` lacks a lane the mix needs, the step assembles the stems first, and raises `stem_missing` if one is still absent
26. `master_loudness` — masters to the podcast target from one `ebur128` pass over the premix: linear two-pass loudnorm (raising effective LRA up to 20 LU to preserve natural multi-guest range without dynamic fallback) when the gain fits under the true-peak ceiling, otherwise the gain into a 4x-oversampled limiter (150 ms release) plus a trim onto the target ([audio-engineering.md § Mastering plan](audio-engineering.md#mastering-plan--mastering-qc); `master_qc.json` records `premix_input`, `plan`, `normalization_type`, `limiter`, and flags dynamic-mode loudnorm fallbacks in `issues`); rebuilds a missing or stale premix first; writes `artifacts/master_qc.json` verification report and `artifacts/mastered.hash`. **Reuses** `mastered.wav` (summary "reused mastered.wav") when it was mastered from the current premix at the current `master.*` target (`mastered_is_fresh`, which includes `MASTER_SEMANTICS_REV`) and its cached WAV has its complete declared payload, `master_qc.json` exists, and the premix was not rebuilt by this step; a hit only re-judges the QC verdict against the current QC tolerances (#2890). Progress: `master_loudnorm` / `master_qc_measure` children in media seconds (ffmpeg `-progress`).
27. `export_deliverables` — re-masters when `mastered.hash` doesn't match the current premix and `master.integrated_lufs` / `true_peak_db` / `lra` ([audio-engineering.md § Mastering cache](audio-engineering.md#mastering-cache)). A master with no hash (mastered before #425) is re-mastered once, and an imported or legacy episode with only `mastered.wav` and no `premix.wav` is re-assembled, re-mixed and re-mastered instead of exported as-is; audio (WAV unless `export.wav: false`, plus MP3 by default or the formats in `export.formats` when set), SRT, MD; writes `artifacts/export_qc.json` (reconciliation staleness + mastering QC + unaccepted relative align drift rollup — check `ok` before shipping; a clean run is `ok` — `mix_with_music` does not stale reconciliation (#621)). **Reuses** unchanged audio formats individually (matching `audio_inputs` digest, size, mtime, and recorded ctime in `artifacts/export_render.json`, across non-audio edit heads) and unchanged text sidecars (byte-equal `.md`/`.srt`/`.txt`/`.vtt`/`.chapters.json`), rendering and atomically swapping only changed or missing deliverables while keeping `export_render.json` at the current `edit_head_id` (#2890)

Mix and master reuse validate uncompressed RIFF/RF64 WAV structure, declared payload bounds and frame alignment without decoding the audio. Empty, malformed or truncated cached WAVs are rebuilt through the existing atomic render path. This check does not detect changed sample values or a shorter WAV whose headers were rewritten consistently. Valid unchanged WAVs keep their bytes and modification times. Master QC admission requires a `measured` object whose values are numbers or `null`, or `null`; a missing field or another value type, including a non-numeric measured value, causes mastering to regenerate the report, including on export. A valid unmeasured report remains reusable.

Transcript quality runs **before** focus/tighten so search and narrative edits use reconciled, precorrected, refined text.

**One recording of several speakers.** Splitting a room or phone recording into a lane per speaker is not a pipeline step: run `podcast speaker split` (MCP `speaker_split_tool`) before the pipeline, with the speaker count (ShareCut Studio: track inspector → **Split speakers…**). The lanes share the recording's media, muted where another speaker owns the audio, and then run through every step above like any multitrack episode: per-lane FX, compression and balance. Equal-length lanes are held by `align_tracks`. See [multitrack-ingest.md § Split one recording by speaker](multitrack-ingest.md#split-one-recording-by-speaker).

## Room-tone extraction

The bed-planning result shapes in `services/document/room_tone_bed.py` are `typing_extensions.TypedDict`s for the same Python 3.11 reason (#4620).

`extract_room_tone_beds` (step 5, `group=transcript`, `depends_on=(require_align_accept,)`,
`noop_unless=room_tone.extract_bed`, default on) gives each dialogue track with no bed one
cut from its own audio ([audio-engineering.md § Extracted room-tone bed](audio-engineering.md#extracted-room-tone-bed)).
It runs right after `require_align_accept`, so the peer-at-floor check sees the final
alignment, and ahead of every step that picks or bakes a fill (tighten pads, sound actions,
`fill_gate_holes`, bleed-mute fills). The step checks its switch before it reads any audio:
off, it decodes nothing and changes nothing. Turning the switch on later does not rewrite a
fill an earlier run already baked; it shapes the fills chosen after it runs. `--from` a later
step skips it, as for any step. Turning the switch off does not remove beds already
extracted; one History undo of `after extract_room_tone_beds` does, per run, not per bed.
Music, intro and outro tracks are never given a bed. A gated stem (closed-gate frames — digital silence or detected lossy/dithered gate plateaus — outnumber its quiet live frames) is refused and keeps gate fill's comfort noise.

The switch is on by default, so a run on a project whose dialogue tracks have no recorded bed cuts one for each eligible track (once per track; later runs keep the bed and report it as kept). Projects that already ran before the default changed get the beds the next time they run the pipeline. A guest-started run cuts beds into the host project too, under the same "before pipeline run" checkpoint, so the host can undo. A staged step list that leaves the step unchecked keeps it off even with the switch on; reset the list or toggle the switch. A partly gated track can still get a bed, and gate fill then prefers it over comfort noise. Turn the switch off in Prepare's Advanced list or with `--set room_tone.extract_bed=false` to run without it.

The step runs in a default run unless the switch is off or a staged step list leaves it unchecked. It can be run alone from the CLI (`--only`) or MCP `pipeline_run`, and the GUI Advanced switch under Clean and level turns it on or off; the History undo above reverts it. When the step extracts one or more fresh beds, it also records an `extract_room_tone_beds` entry in `editorial.edit_log` with a `ClearExtractedBed` inverse so individual Restore can clear them; replacing an existing extracted bed writes `inverse: null` (`history_only`). One track can also be extracted or cleared on its own with `ExtractRoomToneBed` / `ClearExtractedRoomToneBed` ([audio-engineering.md § Extracted room-tone bed](audio-engineering.md#extracted-room-tone-bed)).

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
-->

A per-track Clear (`ClearExtractedRoomToneBed`) removes the current extracted bed and saves that track’s opt-out. Later automatic runs keep it off and report `auto_extract_disabled`. A successful explicit Extract restores the bed and clears the opt-out; a failed Extract leaves it off. Undo and Redo restore the bed and its opt-out together. To prevent automatic extraction on that run, turn off **Cut a room-tone bed from each track's quiet stretch** under **Clean and level** in Prepare’s Advanced settings or pass `--set room_tone.extract_bed=false` in the CLI. Either option skips automatic extraction for every track in the run. Prepare saves the setting for future runs of this project. The CLI override applies only to the current run. You can still use Extract room tone on an individual track.

| Setting | Default | Meaning |
|---|---|---|
| `room_tone.extract_bed` | `true` | Cut a bed for every eligible dialogue track that has none (except tracks explicitly cleared). A recorded or assigned bed is never replaced; a bed extracted from audio that has since changed is cut again. |

The summary reads `2 beds extracted (host 8.0 s, guest 5.5 s); 1 kept (recorded: has_bed); 0 none (...)`, with each track that kept its bed or stayed bedless and the reason. One track's failure never stops the run: an unexpected exception while extracting a track is logged, reported as `step_error` for that track, and the other tracks still extract and register. A bed that cannot be written says why: `unsafe_path` (a symlinked `raw/` that leaves the project), `access_denied` or `disk_full`; `unreadable_file` stays for audio that cannot be decoded or any other write failure.

## Gate fill

`fill_gate_holes` (step 6, `group=mix`, `depends_on=(ingest_tracks,)`) fills the holes a recorder's noise gate leaves in
a dialogue track before pass-1 stem rendering, reconciliation, prosody, and tighten analysis. Zoom records each participant through a gate, so between words those
tracks are exact digital zero, and the mix drops to dead air wherever every track is
gated at once. The step reads each track's media once for its holes and once for its
noise. It writes `artifacts/gate_fill/{track}_{digest}.flac` (the fill inside each hole,
digital silence elsewhere, on the media's clock) and sets `timeline.tracks[].gate_fill`.
Render and source-clock analysis (`TrackAudioCache`, `SessionAir`, `join_continuity`, `analyze_prosody`, and cleanup calibration) sum that file under the track's own media, so own audio stays byte-identical, and
our mutes, cuts and pads apply to the fill as they apply to the media. On media with
several audio streams the fill is measured on the first one and records `audio_stream: 0`;
a fill whose `audio_stream` is not 0, such as one measured before #2110, is ignored for
such media until the step runs again. On single-stream media nothing is recorded and an older fill stays in force.

| Setting | Default | Meaning |
| --- | --- | --- |
| `gate_fill.mode` | `auto` | `auto` fills every dialogue track that has source-gate holes (digital-zero runs or lossy/dithered near-floor plateaus, #5587): its recorded room-tone bed first, else comfort noise matched to its own noise under its speech. A track whose noise is not a floor (within 15 dB of its speech) or cannot be measured stays silent. A bleed-gate mute also takes the lane's own room tone ([Bleed mute fill](audio-engineering.md#bleed-mute-fill)). `off` clears every fill, bleed-mute fills included. |
| `gate_fill.fade_ms` | `10` | Raised-cosine fade in and out inside each hole (half the hole when it is shorter), so the gate's edges keep every sample. |

The step is idempotent: the same media and settings write the same file, which is reused.
Across runs and processes, `fill_gate_holes` (`edits/gate_fill_reuse.py`) also caches each
dialogue track's `GateFillResult` in `artifacts/gate_fill/reuse.json` keyed by `track.id`,
`gate_fill.fade_ms`, FFmpeg build, full media file stamp (including `ctime_ns`), and the
track's configured room-tone bed and VAD availability, verifying the written FLAC's
`[size, mtime_ns, ctime_ns]` stamp before reuse. Unchanged tracks (including 0-hole tracks)
skip hole detection and noise measurement; changing one track's media or bed recomputes only
that track, while `gate_fill.mode: off` clears every fill and removes `reuse.json`.
Within a running Studio process, repeated gate fills also reuse a successful comfort-noise
spectrum when the source revision, hole geometry and measured floor are unchanged. A full file
stamp is checked again after writing a fill so media replaced during the run is refused. Studio
still checks the recorded room-tone bed first and applies the current fade setting.
Undo of `after fill_gate_holes` restores the previous fill, and any run that changes at least one track's `gate_fill` also records a `fill_gate_holes` entry in `editorial.edit_log` with a `RestoreGateFill` inverse for individual Restore. A track with no holes, such as
a local recorder with a real room floor, is left alone. Rules, the comfort-noise estimate,
and lab evidence: [audio-engineering.md § Gate fill](audio-engineering.md#gate-fill-fill_gate_holes).

On the lab tape the step takes 20 s for three 28-minute tracks when their fills are already
written, and 26 s when it writes them. Per track that time is one native-rate decode for
holes and one 16 kHz decode for the room-tone sampler's floor and quiet runs (cached, and
shared with Tighten's room-tone pads; inside a batch the floor reads the batch's own 16 kHz decode). Then each track takes two decodes of its closures:
one for the closure profile (its measured hold), one for the hold's frames. A track with
no measured hold takes one decode of its own pauses instead of the second. Writing a fill
adds one FLAC encode.

## Long raw sessions: content cut before tighten

The default pipeline makes no content cuts: focus and tighten are off, so a raw 28-minute session exports at 28 minutes. On a long raw session (pre-show chatter, off-topic runs, meta talk), do the **content cut before you tighten**. Tighten proposals in material you later remove waste review time for both the agent and the human. On the lab tape, 62 of 80 `propose-edits` hits fell in pre-show chatter that the human edit drops.

1. **Content cut first** (timeline seconds, all dialogue tracks). Read the whole transcript (`podcast edit transcript` / `get_transcript(combined=true, format=timestamps)`) and decide the kept ranges. A content cut usually removes far more than the 15% guard, so get explicit sign-off on the kept ranges first. Then:
   - Cut from the end of the episode toward the start, so timeline times you already looked up stay valid. Otherwise search again after each ripple.
   - **Off-topic run or meta talk** (latest run first): run `podcast edit suggest-handoff-cut --keep-left-end <L> --keep-right-start <R>` (`suggest_handoff_cut_tool`). Then run `podcast edit ripple-delete --start <cut_start> --end <cut_end> --no-inaudible-opt` (`ripple_delete_tool(..., use_inaudible_opt=false)`). Omit track and speaker so all dialogue lanes must be quiet. See [inaudible-cuts.md § Narrative handoffs](inaudible-cuts.md).
   - **Dead start, last:** it is always the leftmost cut (`--start 0`) and shifts everything after it left, so cut it after every off-topic run. Find the first kept line's `timeline_start` with `podcast edit search --query "<first kept line>"` (`search_transcript_tool`). Then run `podcast edit ripple-delete --start 0 --end <timeline_start − ~0.5>` (`ripple_delete_tool`).
   - Use ripple deletes, not per-track `cut_time_range_tool` / `apply_edit_plan_tool` decisions. With peer speech in the window, those wait for review (`speech_energy_guard`, `on_conflict: review`) instead of rippling every track.
2. **Then tighten the kept range:** `podcast propose-edits` (`propose_edits`). The ripple dropped the removed words, so proposals come only from kept material, and there is no range argument. Content cuts still pending (`review_required`, not approved) keep their words, so approve them first. The ripple does not remove tighten proposals made before the content cut: reject them (`podcast edit reject --ids …` / `reject_edits_tool`) and propose again.
3. **`analyze_focus_cuts` is an outline, not a cut list.** It writes `artifacts/focus_outline.md` for the agent to read (**podcast-focus-episode**). Its heuristic `focus:*` hints are optional and often empty; it proposed 0 cuts on the lab tape. With the default `focus.enabled: false` it writes nothing and reports only `skipped (focus.enabled=false)`.

Skills: **podcast-pipeline-run**, **podcast-edit-natural-language** (content-cut tools), **podcast-tighten-dialogue**, **podcast-focus-episode**. Tool reference: [nl-editing.md § Long raw sessions](nl-editing.md#long-raw-sessions-content-cut-before-tighten).

## Prosody profile

`analyze_prosody` (step 11, `group=editorial`, `kind=tooling`, `depends_on=(precorrect_transcript,)`, `noop_unless=prosody.enabled`) gives the agent a prosodic description of delivery — pitch, rate, energy, voice quality, prominent words, and phrase boundaries — that the transcript alone cannot: it runs once per dialogue track's primary media, caches the result, and never mutates the timeline. `audition_context` (`play_context` / `audition_context_tool` / `guest_audition_context`) reads the cache; it never recomputes (#196). The DAW's **Prosody** layer reads the same cache through `GET /api/project/prosody` (`PlayService.prosody_overlay` → `edits.prosody_profile.prosody_overlay`, #719), mapped to the timeline via `SessionTimeline`. `tracks[].prosody.status` is `fresh` (`segments[]` capped at 6 plus `truncated`), `missing` or `stale` (with a host-only `hint`), or `unavailable` (the cache file could not be read or parsed; `error` is the redacted exception, and guests get the generic `prosody unavailable`). The profile fingerprints the reconciled, precorrected word set, so run it standalone (`podcast pipeline run --only analyze_prosody`) only after reconcile/precorrect have run: `--only` does not run dependencies. Any later change to the word set (a ripple delete, a new suppression) makes the profile `stale` until the next run recomputes it. It depends on `precorrect_transcript` rather than the `require_transcript_refine` gate: in a full run the gate still stops the pipeline before this step, and unchecking the gate in the Pipeline tab leaves `analyze_prosody` enabled on purpose. Profiling a not-yet-refined transcript is harmless because the step never mutates the timeline and a later refine edit changes the words fingerprint so the profile reads stale until recomputed. Guests (`guest_audition_context`, share HTTP `…/daw/audition-context`) get the same `tracks[].prosody` and `prosody_notes` as an allowlisted copy (status, segments, truncated; known segment fields only), so the host-only `hint` and exception text never reach guests. `audition_eval` passes `include_prosody=False` because prosody feeds no hypothesis gate.

The `audition_context` result shapes are `typing_extensions.TypedDict`s, not `typing.TypedDict`: pydantic rejects the latter below Python 3.12 and `requires-python` is `>=3.11` (#4620). The four analysis report shapes (`analyze_cleanup`, `audio_diagnostics`, `gate_overreach`, `reconciliation_status`; `services/document/analysis_report_results.py`) are `typing_extensions.TypedDict`s for the same reason, and the module avoids `from __future__ import annotations` so `NotRequired` keeps its meaning on 3.11 (#1811). The bleed-mute, handoff-cut and reconcile result shapes (`services/document/analysis_edit_results.py`) are `typing_extensions.TypedDict`s too. The applied-edit listing, revert, render status, edit impact and suggested-edit results (`services/document/edit_wire_results.py`) are `typing_extensions.TypedDict`s the same way: `EditService` casts the producers' dicts once, and a drift test pins their keys against the pydantic models they mirror (#1811). The audition-context and prosody-overlay reports (`services/document/play_compose_results.py`) are `typing_extensions.TypedDict`s the same way: `PlayService` casts the producers' dicts once, and a drift test pins their keys against the pydantic models and engine builders they mirror (#1811).

**Backend:** `praat-parselmouth` only (`engines/prosody.py`), behind the optional `prosody` extra (`pyproject.toml`) — no torch, no openSMILE (it would duplicate these features and ship a second native binary). Without the extra, the step is a no-op and reports `skipped (praat-parselmouth not installed; install the 'prosody' extra)`; `audition_context`'s `tracks[].prosody` then reports `status: "missing"` with a hint, same as before the step ever ran.

**Segmentation:** word gaps at or under `prosody.segment_gap_sec` (1.0s default) merge into one segment; a run longer than `prosody.max_segment_sec` (30s) is split. With no transcript yet, segments come from energy runs (`util.dsp.bool_runs` over a floor-dB mask) instead, so the step still produces a coarse profile.

**Bounded memory (#727):** the step streams each track once through `FFmpegEngine.stream_mono_f32` — 16 kHz mono float32, identical samples to `engines.ungated_audio.load_mono_full` — instead of decoding the whole track into memory. It analyses each segment in its own Praat `Sound` built over that segment padded by 0.5s on each side, served by `util.pcm_stream.SequentialWindowReader`: resident audio is about one window plus one decode chunk, whatever the track length, instead of holding the whole float32 decode plus its float64 copy plus Praat's own copy for a multi-hour track. With no transcript, a first streamed pass finds segments from a frame-RMS energy envelope, so the file decodes twice. Segment ends past the media end are clamped once the reader reaches EOF; a segment that clamps to `end <= start` is dropped. Because Praat's pitch and harmonicity silence/voicing thresholds are relative to the peak of the *analysed* `Sound`, a quiet segment is now judged on its own peak rather than the loudest moment elsewhere in the track (gain-invariant F0/HNR) — a behaviour change from whole-file analysis, hence `ALGORITHM_VERSION` 4. Version 5 (#1443): a track with no transcript starts its energy segments at the track's own audibility floor, not a fixed -40 dBFS. Since #2110 the decode reads the first audio stream. A profile of media with several audio streams records `audio_stream: 0`, and one without it reads stale until `analyze_prosody` runs again; `ALGORITHM_VERSION` stays 5, so single-stream profiles are kept. `analyze_prosody` (the in-memory array entry point, used by tests and other in-process callers) keeps the same per-segment-window behaviour, backed by a single-chunk reader; `analyze_prosody_file` is the bounded-memory entry point the pipeline step calls.

**Per segment:**

- **F0** — mean/median/p10 Hz (`p10_hz` is the 10th percentile of voiced frames, `NotRequired` on `ProsodyF0Wire` for older cached profiles) and sd/range in semitones (`Sound.to_pitch_ac`, `prosody.pitch_floor_hz`/`pitch_ceiling_hz`, defaults 75/500 Hz), plus voiced fraction. `edits.prosody_profile.track_f0_p10_hz` reads a fresh cached profile's `p10_hz` (falling back to the 10th percentile across segment `median_hz`, or pure-numpy YIN estimation on the audio file when no fresh profile is cached) to feed F0-adaptive HPF calibration (`engines/dynamics_calibration.py`).
- **Rate** — a De Jong & Wempe-style syllable-nucleus count: intensity peaks (`Sound.to_intensity`) at least 2 dB above the preceding trough, within 25 dB of the segment's own intensity ceiling, and coincident with a voiced pitch frame. `speech_rate` divides by segment duration; `articulation_rate` divides by duration minus interior pauses.
- **Pauses** — interior sub-floor intensity runs of at least `prosody.pause_min_sec` (0.25s); a run touching either edge of the segment is not a pause (a real segment boundary already covers it).
- **Energy** — mean/sd/slope (dB, linear regression over the segment), plus start/mid/end-third means, `drop_db` (start third − end third), and a `trend` (`falling` when `drop_db > 1.5`, `rising` when `< -1.5`, else `flat`).
- **Voice quality** — jitter/shimmer/HNR (`Sound.to_harmonicity_cc`, `To PointProcess (periodic, cc)`), flagged against Praat's standard voice-report thresholds (jitter local > 1.04%, shimmer local > 3.81%, HNR < 7 dB) as `jitter_high` / `shimmer_high` / `hnr_low`. An unmeasured value (Praat undefined/NaN) reports `0.0` with its flag `false`; a measured 0 dB HNR is `hnr_low`.
- **Prominent words** — up to `prosody.top_prominent_words` (5) per segment, ranked by a z-score fusion of F0 peak, energy peak, and duration-per-syllable (a crude vowel-group syllable count; no dependency).
- **Boundaries** — `strength = 0.5·pause + 0.3·lengthening + 0.2·pitch_reset` per word gap (each term clamped to `[0, 1]`); boundaries at or above `prosody.boundary_min_strength` (0.3) are kept (a weaker word gap is dropped even when it has a short pause), and the segment end is always included (`kind: "segment_end"`) as a natural chapter/cut-point signal.

No `NaN` is ever returned: every stat falls back to `0.0` (or an empty list) when a segment has no voiced frames, no words, or too few samples to measure.

**Cache:** `transcripts/prosody/{track_id}_{audio16}_{inputs16}.json`, mirroring the ASR transcript cache (`engines/transcribe.py`, `cache_id_part`) — `audio16` is the shared `edits.transcript_reuse.audio_identity` 16-hex prefix, `inputs16` hashes the algorithm version, `prosody.*` params, the installed parselmouth version, and a word-timing fingerprint (`edits/prosody_profile.py`). The reader (`load_track_profile`, used by every `audition_context` call) never hashes audio: it lists this track's cache files (normally one; the step prunes superseded profiles), picks the newest, and compares its stored `audio_size`/`audio_mtime_ns` against `stat()` plus the words fingerprint (`track_words_fingerprint`, #729, memoizes it in memory on the transcript's words revision, so it's recomputed (an O(words) sort + sha256, tens of ms at ~18k words) only after a words change in this process; the revision is process-wide, so an edit on any other track also forces one recompute; never persisted); it also reports `stale` when the stored `algorithm_version` differs from `ALGORITHM_VERSION` or (when parselmouth is installed) the stored engine `version` differs; and, only when this process has staged a pipeline working set by writing it (a Studio Pipeline-tab edit or run, `pipeline_set_config_tool`, Analyze `apply`, or `pipeline_run` with the default `use_working_set=true`, which stages its `config`), when the stored `params` differ from the staged `prosody.*` params (resolved once per `audition_context` call); a mismatch reports `status: "stale"` with a hint to re-run the step. Only reading the config (`GET /api/pipeline/config`, `pipeline_get_config_tool`) stages nothing. With nothing staged (a CLI or stdio MCP process that never wrote the working set, a restarted Studio server, or `pipeline_run(..., use_working_set=false)`), the reader trusts the stored params, because the working set is process-local. The writer (the pipeline step) is the only thing that hashes audio or reruns Praat, and it reuses a profile only when audio, words, params, algorithm version and parselmouth version all match, and refreshes those stat fields on a reuse (e.g. a touch with no content change). After each write the step deletes that track's superseded profiles, so one file per track remains. Files are matched by exact `{track_id}_{audio16}_{inputs16}.json` name, so `host` never reads or prunes `host_b`'s cache. Compute, write and prune run under a per-track `transcripts/prosody/{track_id}.lock` (filelock), so two concurrent runs never both run Praat for one track. A second run waits up to `PROSODY_LOCK_TIMEOUT_SEC` (600s) for that lock; at ~0.31s of compute per audio minute (see Measured performance below) it only times out behind a track tens of hours long, so revisit the timeout if per-segment cost or the timeout changes. A file with another `schema` is ignored. Cancellation is checked before each track, before each decode chunk of the no-transcript energy pass (`PCM_STREAM_CHUNK_FRAMES`, about 65s of 16 kHz audio), after that pass, and before each segment; one segment's Praat passes (at most `max_segment_sec` + 1s of audio) are not interruptible, and an ffmpeg read that stalls inside one window waits for the `PCM_STREAM_TIMEOUT_SEC` (600s) decode watchdog, as every `stream_pcm_f32` consumer does. If the media's size or mtime changes between the audio hash and the end of analysis (for example rewritten between the two no-transcript decodes), the step raises instead of caching a profile under the stale audio identity. See [persistence.md](persistence.md).

**Measured performance:** on a 6.4s real-speech fixture (`tests/fixtures/word_boundary/5338-24640-0003.wav`), `analyze_prosody_file` computes one track's profile in ~0.13s. On synthetic clips (the fixture tiled with 1s gaps, gold words shifted per copy), wall time and peak RSS (macOS `ru_maxrss`, bytes; KiB on Linux) for the streamed per-segment path (new, #727) versus the old whole-file-decode-then-whole-file-Praat-pass path:

| Clip     | New: wall | New: peak RSS | Old: wall | Old: peak RSS |
| -------- | --------- | -------------- | --------- | -------------- |
| 5 min    | ~1.6s     | ~162 MiB       | ~0.8s     | ~330 MiB        |
| 60 min   | ~18.4s    | ~169 MiB       | ~9.2s     | ~1878 MiB       |

These are one-off local measurements (macOS, September 2026, at commit db039dcd0), not asserted by CI. The bounded-memory claim itself is guarded by `tests/test_pcm_stream.py::test_resident_samples_stay_bounded` and `tests/test_prosody_engine.py::test_analyze_prosody_file_matches_array_path_with_bounded_windows`, which checks that each window and the reader's `buffered_samples` stay within one padded segment plus one decode chunk. Peak RSS for the new path stays flat as track length grows (dominated by the Python/numpy/parselmouth baseline, not the audio); the old path's peak RSS grows roughly linearly with track length (about 5.7x from 5 to 60 minutes, close to the 12x duration increase once the fixed decode/Sound-object overhead is accounted for). Wall time roughly doubles under the new path (~0.31s of compute per audio minute vs. ~0.15s for the old path at both sizes): cost is now per-segment contour extraction (`to_pitch_ac`/`to_intensity`/`to_harmonicity_cc`/`To PointProcess` on each segment's own padded `Sound`), which scales with speech duration plus 1s of padding per segment, rather than one whole-file contour pass computed once per track regardless of segment count.

**Praat reference spot check** (`tests/test_prosody_engine.py::test_prosody_matches_praat_reference_on_fixture`, parametrized over the array (`analyze_prosody`) and streamed-file (`analyze_prosody_file`) entry points, run when the `prosody` extra is installed): on the same fixture, the engine's segment F0 mean is within 5% of Praat's own `Get mean … Hertz`, the segment intensity mean is within 1.5 dB of Praat's `Get mean … dB`, and the computed speech rate falls in `[2, 8]` syllables/sec. `test_analyze_prosody_is_invariant_to_loudness_elsewhere` additionally checks that F0/HNR are gain-invariant across a loud/quiet two-copy track (see Bounded memory above).

Not implemented (see [ROADMAP.md](../ROADMAP.md)): the Wavelet Prosody Toolkit's continuous-wavelet-transform prominence/boundary version (git-only, needs PyQt, cannot be a PyPI dependency), AuToBI ToBI labels, an openSMILE/eGeMAPS cross-check, a desktop sidecar `prosody` extra, a stored F0 contour (the #719 overlay draws the energy thirds, boundaries and prominent words only), and `chapters` consuming boundaries directly. Pause-floor retention (`edits/pause_floor.py`) and trailing-silence absorption (`edits/inaudible_cuts.py`) now consume cached `articulation_rate` and `boundaries[].strength` from a fresh `ProsodyProfile` (without decoding audio or running Praat), falling back to the unscaled `0.18s / 0.55s / 0.40s` defaults when prosody is absent or stale.

## Conversation align (`align_tracks` + gate)

After ASR (while bleed phrases still exist in the transcript), **`align_tracks`**
places dialogue clips on one session clock:

0. **Locks first** - when every dialogue stem has the same duration (within ~50 ms; the Analyze `pre_aligned` case) each stem is held as method `hold` (a lone same-length clip in a mixed set only gets the soft `same_length_prior`); a manifest-pinned offset (the clip's own `track_id:clip_id` entry in `meta.ingest_alignment`, or the speaker-label entry when that label is unique among dialogue tracks, with `align_method: "manual"`) is kept as method `manual`, and the plan records the offset that placement represents against the reference clip it overlaps most. Locked clips keep their established geometry, including a recorded identity placement when the reference changes. A first-time identity hold without an established placement rebases onto the overlapping reference clip's lead-in. Only `align.realign: true` (GUI Pipeline pane, MCP `config={"align": {"realign": true}}`, or `podcast pipeline run --realign`) re-scores them.
1. **Bleed n-grams** - same phrase on two+ tracks gives a weighted-median Δt. Bleed counts only when at least `align.min_bleed_matches` (5) n-grams cluster **and** carry at least `align.bleed_min_share` (0.3) of the weighted matches; n-grams made only of filler/stopwords ("i don't know") count 0.2x, and repeated phrases are down-weighted by their multiplicity. Sub-second Δt (`align.bleed_identity_sec`) is confirmed with waveform xcorr before apply; identity only when acoustic lag is ~0. `align.bleed_identity_sec` is capped at `align.large_move_sec`.

Scoring normalizes each transcript word a small constant number of times per plan instead of once per clip. Each track's peer n-gram set (the other tracks' words, after the long-word filter) is built when first needed and reused for every clip, pass and placed-interval rebuild of that `plan_conversation_alignment` call. The reference's bleed index (its normalized words, n-grams, counts and each n-gram's positions in the reference, so a clip looks up only its own distinct n-grams) is built once per plan when the reference has tokens; with an empty reference the per-clip path is kept. Both live only for the call, because word timing changes when a plan is applied.
2. Else **own-speech / VAD gaps** - occupancy excludes bleed copies and stretched ASR words; N-way union; hierarchical coarse-to-fine sweep over a bound from the longest dialogue file (`align.max_offset_sec: 0` = auto). Applied when confident about a multi-second move (not search-wall). Local **silence-midpoint** refine (±2s, capped to ~0.3s drift) polishes the peak.
3. Else **late-join occupancy** - after leading file silence, park the first real speech island in a host silence long enough to hold it (silence-mid minus utterance center, or silence start if mid would overhang). Apply only when turn-taking **clearly beats identity**. Method `gaps_late`; then the same local silence-mid refine. Sparse one-off bleed bigrams are for human/agent diagnosis, not the default clock.
4. **Weak hold** - when gaps and late-join are not confident, `weak_hold` at 0.
5. **Bleed latency** (all lanes, locked or scored) - each recorder track reaches the session clock after its own capture and network latency, even when every file has the same length (Zoom). A voice copied onto another mic arrives there at that mic's latency plus the copy's path delay (room, loudspeaker, monitoring), so the lag of a speaker's direct track behind its copy measures the difference between the two tracks' latencies, less that path delay. Near each lane's planned placement (the planned move rounded to the 5 ms envelope hop, so a large scored move stays within the 0.5 s lag search), `engines/bleed_latency.py` measures every ordered pair from 30 ms level envelopes (`engines/envelope_lag.py`) in 30 s windows, counting only frames where the source out-levels the mic by 6 dB. A window counts when its best envelope correlation is at least 0.4 and beats shifted nulls by 0.15, and the best lag is a peak at least one hop inside the search with lower correlation on both sides (a peak on the boundary means the true lag is probably outside it, so the window abstains). A pair counts when at least 5 windows are supported and at least 60% of them are settled: within `align.bleed_lag_tolerance_sec` (0.04) of the pair's median, a neighbour, or a consensus Theil-Sen line. A lane whose latency steps for a long stretch sits off the median there, but each of its windows agrees with its neighbours; a wrong-syllable peak agrees with neither. The settled windows split into runs only at sustained steps (plateaus of at least two consecutive windows separated beyond the deadband), so transient `> 20 ms` outlier jitter does not shatter runs or zero out the Theil-Sen slope (#5629). A clean linear crystal-oscillator drift (`<= 300 ppm` with tight residuals within the deadband around the Theil-Sen line) is modeled (`drift_rate_sec_per_sec`) and solved in least squares as `consistent`; steeper runaway clock drift or erratic wandering beyond the tolerance marks the pair `drifting`. A step between runs is not a trend, so a long step reads as steps, not as drift or scatter (#1090). Pair lags are then taken back by each lane's planned move, so lags and latencies are reported against where each lane sits before the run. Weighted least squares over the counted pairs (reference latency 0) gives one latency per lane and a residual per pair; a residual above the tolerance is a conflict.

   **Direction decides confidence.** Direction is judged where the lane sits, not at a scorer's planned move (a guess, such as the lab's -182 ms waveform match under `--realign`). A direct track that trails its own copy (pair lag > 0) can only be latency: a path delay makes a copy later, never earlier. A copy that arrives after the direct sound fits a loudspeaker loop or monitoring as well as latency, and agreement across mics does not separate them (a remote voice played into two rooms arrives late on both by the same network delay). So the solve runs twice: over every counted pair (for conflicts and the proposal value), and over the pairs latency alone explains (lag at least minus the deadband; this value is applied). Each lane gets one decision (`bleed_latency.tracks[].decision` in the artifact):

   | Reason | Decision | What happens |
   | --- | --- | --- |
   | `latency` | apply | Connected to the reference through pairs latency alone explains. Placed where it sits minus its latency (method `bleed_lag`, replacing its scored or `hold` plan). A manifest-pinned (`manual`) lane keeps its placement and gets the shift as a proposal (`manifest pin kept; align.realign to apply`). |
   | `copy_later` | propose | Solved only through copies that arrive later, on one pair or on several agreeing pairs. The bleed never moves it, even with `align.realign` (a scored plan still applies); the shift is `candidate_offset_sec` and the reason the host reads is the plan's `proposal` and the summary note `<lane>: bleed lag +0.15s proposed (a copy arrives 150 ms after the direct sound on 1 pair; ...)`. Nudge with `move_clips_tool` if you hear it is latency. |
   | `conflict` / `drifting` | flag | Pairs disagree beyond the tolerance, or the lane has only drifting pairs. Left in place; summary `bleed lag pairs conflict: <lane>` or `bleed lag drifting: <lane>`. |
   | `aligned`, `reference`, `no_bleed_evidence` | keep | Latency within the deadband, the reference lane, or no measurable bleed. Unchanged. |

   **Deadband** (`align.bleed_lag_deadband_sec`, 0.02). A lane whose latency where it sits is within the deadband (`aligned`) does not move, `align.realign` included; a scored plan that would have moved it becomes method `bleed_lag_kept` (summary `kept <lane>`), except that a clip sitting at its recorded `bleed_lag` placement reads `bleed_lag` again (below), so a re-run's summary names the move that placed it instead of `kept <lane>`. On the lab tape window lags spread with MAD 7.5 ms (sigma about 11 ms), so the median of the minimum 5 windows has a standard error of about 6 ms; 20 ms is three of those and four envelope hops, while re-measuring an aligned lane moves its estimate by a hop or less (2.5 ms on the lab). Re-runs therefore converge: a second `--realign` moves nothing (its summary repeats the first run's). A plan that would be `bleed_lag_kept` for a clip sitting at a recorded `bleed_lag` placement (within `DURATION_EPS_SEC`) is labelled `bleed_lag` again, as the placement that put it there was. So is a `hold` plan on a clip with no timing map, with the placed offset instead of 0. Both need no `skipped_reason` and no `candidate_offset_sec`, and a manifest-pinned `manual` lane never changes. When a person moved the clip more than `DURATION_EPS_SEC` off its record, a `hold` or `bleed_lag_kept` plan over an old `bleed_lag` record is still read as `bleed_lag`, and the rewritten record says `bleed_lag`, so the move does not become a locked one. A re-run over its own output therefore reports the same method and summary, and the unattended gate and export QC still see the move; geometry, timing and a person's nudges are untouched.

   **Latency steps** (`engines/bleed_lag_segments.py`, #1071, #1090). A Zoom-style jitter buffer can re-time a track when its talker resumes after a pause, then ease it back over seconds to tens of seconds. On the lab tape Audra's track trails her bleed on Caleb's mic by 130-150 ms most of the time and by 185-225 ms in the first stretch after several of her pauses, so one latency per lane leaves those stretches echoing. For a lane decided `latency` or `aligned` whose clips read one media file, the stage finds where that latency steps. It reads the lane's media in source time against every pair the lane shares with a track on the reference clock, in both directions: the lane's voice copied onto another mic, and another voice copied onto the lane's mic (both copies move with the lane's latency). A pair counts when it is `consistent` and its talker's direct track trails its copy, as for the latency solve; a copy that arrives later can carry a loudspeaker path's own jitter. Lanes join the clock outward from the reference: a lane is solved from its pairs with tracks already on the clock and then placed there by its own pieces, so a lane reached only through another does not read that lane's steps as its own; a last pass adds the pairs with every placed lane. Each pair is searched within 100 ms of its steady lag, the median of its 30 s window lags measured on the lane's media, so where the pieces already sit cannot move it. Pairs add as independent log-likelihoods.

   Units are the lane's talk spurts: its full-band (48 kHz) envelope open, split at silences of at least 60 ms. A frame is silent only when its 30 ms RMS is 45 dB under the lane's voice level and its every sample peaks 35 dB under it (10 dB over the gate, the crest of a noise floor sitting at it; -60 and -50 dBFS on the lab tape), so a step never skips or repeats a click the RMS averages away. The 8 kHz decode used for lags hides sibilants, so it never decides silence.

   Dynamic programming picks segments of whole spurts, each at its own best lag, minimising Gaussian log-likelihood plus a step cost per segment, where the widest silence between neighbours holds the step plus 20 ms on each side. Each spurt is scored on its own correlation, in 30 ms independent frames less the three a correlation spends, and a segment's fit is the sum over its spurts. A spurt whose copy has no variance the float64 sums can resolve (a Zoom-gated mic held at the envelope floor, 75 dB under its voice, where rounding noise is all the correlation would see) correlates at 0 and adds no evidence, so the pieces do not move under envelope jitter below float32 quantization (1e-12 and 1e-6 dB across 10 seeds on the lab tape). One correlation over a whole segment would also score how its spurts' levels line up between the tracks, which follows the talker's loudness and the room, not the lane's timing: on the lab tape it pulled the lone phrase at 568 s into the piece before its 41 s pause, 55 ms off. A segment needs combined correlation at least 0.4 and its lag pinned by its evidence: every lag beyond the deadband fits worse by 1.92 nats (its 95% likelihood-ratio interval lies inside the deadband), counted over the talker's own voiced frames. A short clear phrase passes (182 clean frames on the lab tape); a long flat stretch does not, and neither does a lone click, whose surrounding silence correlates perfectly with the copy's. A second pass keeps the best subset of those steps in which every kept step exceeds the deadband and fits its silence, judging each step between the merged pieces either side of it: two neighbours inside the deadband become one piece, and the step before them is measured against that piece, not against one a dropped step created. A last pass moves each step into the widest silence among the positions its evidence cannot tell apart, where moving it across spurts changes their fit by less than 1.92 nats, together and one by one: a jitter buffer re-times a track when its talker resumes after a pause. The search stays within 100 ms because speech envelopes correlate again one syllable away.

   The step cost is chosen per lane by cross-validation. Each spurt's frames are dealt to five folds in 200 ms chunks, about a syllable, so every spurt keeps four fifths of its evidence in training. Dealing whole spurts to folds left a held-out lone phrase only its neighbours to be predicted from, so it scored against any cost that gave the phrase its own piece. Each fold is predicted from pieces fitted on the others at each cost from 0.5 to 64 nats and with no steps, each spurt scored at its piece's lag. A cost whose held-out fit is worse than the best by more than 1.96 standard errors of the paired per-spurt differences is ruled out, and of the rest the smallest wins, since every piece it keeps is pinned by its own evidence. On the lab tape costs from 0.5 to 32 nats are within that noise (held-out excess 0 to 101 nats against 11 to 104), 64 and no steps are ruled out (171 against 116, 259 against 140), and 0.5 wins. The synthetic step fixture also picks 0.5, with the same two pieces.

   A lane with steps gets one plan per clip. A clip that holds a step's whole silence keeps its id and gets a timing map (`Clip.timing`, #2860) with a step in that silence, in lane source seconds, in the same `align_tracks` history entry, so one undo removes the map. The step sits at the middle of the silence plus half its size: a negative step skips `|step|` of silence, a positive one leaves a hole of that size, filled with room tone, so a step never skips or inserts a word. On a normal run, a clip trimmed before the end of its source can take additional steps whose full quiet spans fit after its planned source slip. The complete map must fit the existing timeline window and media bounds. A clip already at its segment's shift (within the deadband) with the same steps is `bleed_lag_kept`. Segments are measured from the lane's media and the other tracks, never from where the pieces sit, so a re-run finds the same segments and keeps every step; a clip already at its recorded placement keeps its `meta.ingest_alignment` entry, so the re-run writes no history entry, and its plan keeps the recorded `bleed_lag` method and timing steps rather than reading `bleed_lag_kept`. The usual rules hold: a manifest-pinned lane keeps one clip and the constant proposal, a `copy_later` lane is only proposed, and a `conflict` or `drifting` lane is flagged and left whole. A clean clock drift gets a rate instead of steps (below). The step summary reads `<lane>: bleed lag steps at 31 silences (110-220 ms; step cost 0.5 nats)`.

   **Clock drift** (#5589). A recorder whose clock runs fast or slow drifts against the reference by a steady rate: 80 ppm is 48 ms across a 600 s episode, so one latency leaves each end 24 ms off. When the latency solve models a clean drift, each pair reports its Theil-Sen line (`drift_rate_sec_per_sec`, and `intercept_sec` at session second 0, window lags read at their window's centre), solved per lane like the latencies and from the same pairs as its `latency_sec` (`latency_at_zero_sec`, `line_rate_sec_per_sec`). When that line moves the lane by more than the tolerance across its span (as a pair's trend must to read as drift, so a steady lane's slope noise does not), `align_tracks` puts every clip of the lane on the line instead of one offset, short clips included, so the clip starts at `timeline_start * (1 - rate) - latency_at_zero_sec` and its timing map gets `drift_ppm` (`(scale * (1 - rate) - 1) * 1e6`, stored to 0.1 ppm), which the renderer and the web player play as a varispeed (method `bleed_lag`, detail `...; clock drift -80.0 ppm`). On 600 s synthetic two-recorder lanes at ±80 ppm the solve reads 67 to 111 ppm (the worst, a -80 ppm session, reads 111 ppm, 31 ppm off) and when it writes a rate, every second of the lane lands within 10 ms of the reference clock. A drifting lane gets no steps, because the step search reads the lane's media on its own clock, where a drift reads as a staircase; a clip that already carries a rate keeps it when its lane only needs a steady move, and is kept as it is inside the deadband, so a re-run makes no move. Rates over 300 ppm stay flagged. **Uncorrected drift is named.** With three or more tracks, when every measured pair touching one lane drifts the same way (read on plateau levels, so small latency steps do not hide it), the pairs among the other tracks hold steady, and the run wrote no rate or steps that follow it, the step summary starts its notes with `clock drift not corrected: <lane> (<file>) drifts about N ms against the other tracks, ...` and says what to do: run align again first, and if the note stays, listen at the start, middle and end, split and nudge clips, or replace that file and align again (`bleed_latency.clock_drift_lane`). A longest file at 80 ppm with 60 ms jitter-buffer steps gets its rates in about half of synthetic 840 s calls; in 48 such calls, 23 did, 24 got this note and 1 kept only `bleed lag drifting: ... (left in place)`. The note changes no placement. It is not guaranteed. Two tracks cannot say which one drifts, and a session whose pairs read too few windows or disagree gets no note. Three things keep a real drifting lane from being lost (#5589, `tests/test_align_clock_drift.py`). (1) The 20 ms deadband step detector reads a weak pair's noise at a jump, and on a long drifting pair each such jump started a new plateau, so the pair read `drifting` and was dropped from the solve. That left only the opposite pair of two recorders that hear each other, a copy that "arrives later", so a 4.5 s start offset that applied without drift was only proposed with it. Whenever the time-ordered fit calls a pair `drifting`, whatever the length of the session, its windows are labelled by their level on the drift line instead (`_drift_levels`: the rate that puts most window pairs within the deadband once the slope is taken out, refined within levels, at most one level per 5 windows), and a stepped reading is kept only when the stepped pairs share exactly one lane, the one whose buffer steps (else every stepped pair keeps the time-ordered reading, so a single pair between a stepping lane and a drifting one is not read as one line). The level readings stand when their solve flags fewer lanes than the time-ordered readings' solve, or as many while applying a lane that solve flags (with two tracks, any lane it applies), and only when it leaves no lane in conflict (unless a pair reads stepped); otherwise the time-ordered solve stands, so a call the level fit cannot improve is placed exactly as the time-ordered readings place it, and a call without real drift or steps is placed identically except where the time-ordered readings end in a conflict on a thin pair. A pair the level fit would turn from `drifting` into a clean drift stays `drifting` when its reverse pair, with 10 or more windows, reads `scattered` (a lane that only a staircase of steps explains cannot be confirmed by its copy). In a call with three or more tracks, a lane the level solve applies where the time-ordered one flagged it is named in the summary (`<lane>: placed using a measured clock drift; latency jumps after pauses, theirs or the reference's, are not corrected (listen after pauses)`), unless a steps note already covers it; the note is also added to each moved lane's plan detail and can drop on a re-run, so listen to such a lane after pauses. The pair counts when it has at least 10 settled inlier windows and the levels explain it as a clean drift that is real: more than the tolerance across the span and at least 20 ppm. A pair that reads `drifting` without a real drift (plateaus read as a slope) is marked steps-only and keeps that reading, and a pair with fewer than 10 settled inlier windows keeps it too, so a thin pair the time-ordered fit reads `drifting` is dropped from the solve. Two independent recorders started seconds apart align the same with and without drift. (2) The reference is the `Host` track, else the longest file, but a longest file that drifts against every other track is replaced. A recorder whose clock runs slow, or whose jitter buffer stalls, records the longest file; as the reference it handed its drift to every other lane or left them flagged. With three or more tracks, when every unsteady pair (one whose line really drifts, with or without steps, and has at least 10 settled inlier windows; a steps-only pair, or a thinner one, is not) has exactly one track in common and that track is the reference, `align_tracks` plans again with the longest of the other tracks as the reference, but only when the first plan flags a lane and the reference is in a stepped pair (a drift the first plan already places, or steps on another lane, are left on the reference's clock: a swap there gained nothing, and a stepping lane is never chosen because of the steps it carries), and keeps the new plan unless it flags more lanes; the summary then says which file was set aside (`reference is lana: audra drifts against every other track, so it was set aside as the reference`) beside `ref=`. Steps alone never replace the reference: a stalling reference with no drift stays the reference, and the other lanes are placed against it with an offset and no steps, which can leave them off by its step in its stalled stretches. A `Host` track is never replaced; two tracks cannot say which of them is odd. (3) A lane with latency steps and a drift (a call's jitter buffer on a slow clock) draws parallel sloped plateaus in its pairs, which no time-ordered run reads; the same level labelling reads them, as two or more levels that each hold at least 5 windows (a stray window is not a level, so a plain drift is never read as steps), but only where the fitted line really drifts (more than the tolerance across the span, at least 20 ppm); a steps-only pair gets no accepted level fit, so a lane that steps without drifting is never swapped or noted: it is stepped in its silences, flagged `left in place` by the time-ordered fit where its pairs read `drifting` as in a short session, or given one offset with no steps and no note. The lane is the one in more stepped pairs than any other (a tie names none, except with two tracks, where it names the non-reference lane). Such a lane gets its offset and `drift_ppm`, but not its steps: the step search reads the lane's media on its own clock, so each stretch stays off by the step it sits on, and the plan and the step summary say so in some sessions (`<lane>: latency steps not corrected on a drifting lane (A/B the voice after pauses)`; a lane develop already places with a rate carries no note). Where the lane that steps and drifts is not the reference, run 1 gives it its offset and `drift_ppm` only in some sessions, more often in some shapes and at one drift sign than the other; in the others it is left in place, proposed, stepped as develop steps it, or moved with an offset and no rate, the steps note is not always printed, and a placed lane can sit up to about 0.2 s off in the stretches its steps leave uncorrected: listen to it after pauses. In some of these sessions the summary proposes a shift for such a lane as a loudspeaker or monitoring copy (`<lane>: bleed lag -0.38s proposed (a copy arrives ...`) where develop says `bleed lag drifting: <lane> (left in place)`; the placement is the same as develop's, and the cause is the lane's own drift and steps, not a loudspeaker or monitoring path, so listen before applying the proposal: applying it can help, and rarely hurts. When the lane that steps is the reference (it stays put, and the lanes placed against it sit on or between its levels, up to its step off), the summary and each moved lane's plan say `<reference> is the reference and its latency steps are not corrected for the others (A/B the voices after pauses)`. When the stepped pairs cannot name one lane (a tie), the note names the stepped pairs (`latency steps in audra/lana are not corrected on a drifting lane ...`) and never a lane by itself. On a re-run the lane already sits on its line and carries its rate, so its pairs only step, and a steps-only pair reads as the time-ordered fit reads it: `drifting`, with its measured lag. A lane you nudged off its line is never reported as kept. On the next run it is moved back (after a nudge of more than about half a second sometimes only part of the way, so run align again until it no longer moves), flagged `left in place`, or on two tracks a copy later than the direct sound is proposed; which one happens depends on the session, not on the size of the nudge. The rate stays on the clip. Known limits: When a `Host` or the longest file drifts and steps, run 1 can move the other lanes onto or between its levels, move one and flag the other, move none (as develop), or, with no `Host`, swap the reference instead; its summary can carry the reference note (`<reference> is the reference and its latency steps are not corrected for the others`), the tie note (`latency steps in a/b are not corrected on a drifting lane ...`), the `placed using a measured clock drift` note, or none, and a re-run can print only `2 moved (...)` with no note. A moved lane can sit up to about the step (0.2 s; 226 ms measured) off the reference's base. Develop flags both lanes in some of these sessions (seeds 7, 11, 12, 1300 at +80 ppm) and moves both without a note in others (1300 at -80 ppm and 840 s, 1303, 8), where the head matches it. A re-run can also set the reference aside where run 1 did not, and move a lane that was correct by a few tens of ms (seed 2604 at +80 ppm, 600 s: run 1 places both lanes as develop does; run 2 sets the longest file aside (and run 3 repeats it), move a lane that sat exactly on the new reference by 24 ms, and re-place the set-aside lane at the new reference's start, 165 ms from where it sat, while the summary says `left in place`; develop leaves both lanes exact and flags them). A re-run can also swap the reference back. Listen to those lanes after pauses. When the reference's own clock drifts and another lane steps (a call whose longest file runs slow and whose jitter buffer stalls a different lane), the first run or a re-run can place the stepping lane: once a lane sits on the reference's clock, the stepping lane reads as drifting against it and is placed on one of its levels with its steps not corrected, up to the step (0.2 s) off its base in the other stretches; in some drift-and-steps sessions a re-run flags the stepping lane (or, with a stepping reference such as a `Host` or the longest file, the lanes placed against it) `drifting`/`pairs conflict` and `left in place`, as a lane with no rate is, and the steps or swap note can appear on a later run or drop on a re-run. The swap is decided from each run's own pairs, so in a drift-and-steps session where run 1 swapped the reference and placed the other lanes on it, the reference's remaining pairs can read steady on a re-run, the swap is not tried again, and a lane placed against the stepping, drifting original reference sits on or between its levels: it can then sit up to its step off, and a re-run can move it, with no steps note on that re-run (the reference's pairs read `drifting`, not stepped). The same holds on a first run where no pair reads stepped (a reference that drifts and steps, read as one clean line by the other lanes' pairs): the lanes are placed and moved with no steps note, on one of the reference's levels, and a lane can sit up to the step (0.2 s) off its base: listen to them. When such a lane already carries a rate, the summary and the lane's plan say so instead of a bare `left in place` (`bleed lag drifting: audra (left in place; clock rate +83.3 ppm kept: listen, and nudge only if it sounds off)`): the rate is on the clip, the lane is not re-placed, and the text cannot tell a lane in place from one a producer nudged, which is why it says to nudge only if it sounds off. A reference that was set aside because it carries the only rate is set aside again unless the new plan would flag more lanes (the swap is tried only when the reference is in a stepped pair and the first plan flags a lane); then `ref=` returns to it, the swap and steps notes drop, and the accept lapses once. The level fit belongs to the latency solve only: the step search and the clipped-onset reader call `measure_pair` without it, so a session whose pairs read no real drift is stepped and planned by the time-ordered fit alone. Sessions whose measured trend sits near the tolerance (30 to 35 ppm over 1320 s is 40 to 46 ms against 40 ms; 80 ppm over 600 s is 48 ms) or near the 20 ppm floor can take either path (on a 600 s two-recorder session at ±80 ppm the first run can place the lane with no rate, about 11 to 14 ms off on average and up to about 33 ms, as the time-ordered readings place it; a re-run often, but not always, writes the rate; a 1320 s two-recorder session at -80 ppm, seed 1801, is placed on run 1 with no rate as develop places it, 55 ms off at the worst of three points, and a re-run writes the rate, 80 ppm and 3 ms off, which develop never writes), depending on the audio; a rate already on a clip, whichever run wrote it, is named in the flag of a lane left in place; on the drift path they are placed as accurately (on seeds measured against the synthetic ground truth, the mean error is within 2 ms of the other path's). A pair of fewer than 10 inlier windows that contradicts its reverse pair, which has at least three times its windows, is left out of the solve, so a thin pair cannot make a well-measured lane conflict. A lane solved only through one-way later copies stays `copy_later` whatever its lag or drift.

   On the lab tape (rev 3b414c4c, guests unpinned) Audra's lane gets 31 steps (36 on main). Of the 82 15 s windows measured in every run, 3 are off by more than the 20 ms deadband (7 on main) and 2 by more than 40 ms (2 on main), and none is more than 10 ms worse than main. Fixed: 510 and 518 s (-30 and -35 ms to 0), 1253 and 1260 s (-25 to -5), and the lone phrases after long pauses at 568 s (+10 to -10) and 1171 s (+15 to +5). Steps in silences cannot fix two windows. At 728 s (-95 ms) the phrase at 740.4-741.5 s peaks at about 20 ms, 125 ms under the steady lag and outside the 100 ms search. At 1666 s (-65 to -50 ms) the lag eases from about 160 to 135 ms inside one 7.3 s talk spurt with no silence to step in (#1089). The 1118 s window (-145 ms on main from 197 frames, indistinguishable from 0) no longer measures. The loudest audio any step skips or repeats peaks at -58.4 dBFS (-50.3 on main).

   The pair table and per-lane result are in the artifact under `bleed_latency` (with the `tolerance_sec` and `deadband_sec` it ran with; null when lane audio cannot be read). Each stepped lane is under `bleed_lag_segments` with the `step_cost` cross-validation chose and its `segments` (`start_sec` in lane source time, `shift_sec` timeline-minus-source, `frames`, `correlation`, and the `gap_sec` silence the step sits in).
6. **Missing word starts** (`edits/clipped_onsets.py`, #1059) - once the clips are placed, the step measures each copy path again where the lanes now sit and checks every opening of a speaker's own track whose sound reached another mic more than `align.bleed_lag_tolerance_sec` earlier. A **clipped start** (the track jumps straight to the word's level, past every whole start on that lane, and its sound lines up with the copy at zero shift: a gate opened mid-word) moves the word's start to the opening (old start in `snapped_from`; every run puts it back and judges again, so the result depends only on where the lanes sit now; a word a person re-timed keeps its start and is never judged) and gets its own `Align tracks` timeline comment. A word that is whole but plays late (its sound matches the copy shifted back by about the lead) is alignment's to fix: nothing is flagged, moved or reported. The pass also runs when align skips, so stale comments are withdrawn. The summary adds `N word starts missing from their own track (see comments)`. The flag favours precision: it misses cuts under about 70-80 ms, cuts that take a word's whole first syllable, lanes with fewer than 20 whole starts, and noisy rooms. Rule, limits and lab evidence: [multitrack-ingest.md § Word starts missing from their own track](multitrack-ingest.md#word-starts-missing-from-their-own-track).

**Upgrading from earlier releases:** `align.min_bleed_matches` rose from 2 to 5, and bleed now also needs `align.bleed_min_share`. Re-running align on an existing project can fall through to gaps/late-join or a hold where it used to take a bleed clock. To restore the old bleed trust for a project, set `align.min_bleed_matches: 2` and `align.bleed_min_share: 0`.

**Large moves:** any candidate above `align.large_move_sec` (1.0 s) must be confirmed by waveform xcorr (at least 3 windows, peak at least `align.large_move_min_peak` and at least 10 standard deviations above the window's other lags, residual within `align.acoustic_agree_sec`). Unconfirmed candidates are held at 0 as `unconfirmed_hold`; the candidate stays in the artifact (`candidate_offset_sec`, `acoustic_confirmed`) and the step summary so a person can listen and nudge. The artifact records the `large_move_sec` the scorer ran with; `align status` / `align brief`, the unattended gate and export QC all use that value (falling back to config), so a per-run override is honoured everywhere.

A whole-file clip (the only clip on its lane reading that media, starting at the file head, or
at timeline 0 at the lead-in placement `meta.ingest_alignment` records) is re-placed from the
offset. A timed clip that still covers its entire source file keeps the physical source end
when its base shift is positive. Its timeline end follows its timing map. A head trimmed and
rippled to timeline 0 takes the slip path below. A
split, trimmed or rippled track instead keeps every clip's timeline window and slips its source
range by the delta between its current and target shift (the plan offset plus the shift of the
reference clip it overlaps most) — a head that would land before the file start trims the clip
(timeline start moves later, source start clamps to 0), and a tail past the file end
clamps too. A measured bleed correction can return a shifted clip to zero using the same
placement rules. When the delta would leave a piece with no audio, or applying it would newly
stack two same-source clips on the timeline (`same_source_timeline_overlaps`, #520), the
whole track is left unchanged: its plans get `skipped_reason` (naming each newly stacked clip
pair, up to six; surfaced in the step summary as `skipped <track> (...)` and in the artifact),
while `offset_sec` is kept so the
unattended gate still sees the move. `meta.ingest_alignment` is written from each placed
clip's source-to-timeline shift via `SpeakerIngestAlignment.from_source_to_timeline_shift`
(readers use its `source_to_timeline_shift_sec` property); (`session_start_in_file_sec = max(0, -shift)`,
`content_align_sec = max(0, shift)`), which reproduces the old whole-file values exactly.
Writes `meta.ingest_alignment`, clip geometry, and `artifacts/alignment/conversation_align.json`.
**Reuse.** `align_tracks` skips planning, applying and writing the artifact when a full run changed none of its own inputs and those inputs are unchanged now. `artifacts/alignment/reuse.json` records the input key the run left (`edits/align_reuse.align_input_key`: clips, tracks without their mix fields, `sources`, timeline duration, `meta.ingest_alignment`, each transcript's word text/times/confidence/`suppressed`, the full file stamp (device, inode, size, mtime and ctime) of every track and source media file, the FFmpeg build id, the `align` config section except `align.accept`, and `ALGO_VERSION`), `moved` (the key changed across the run), the artifact's SHA-256 and the run's summary and skip reason. A run reuses it only when `moved` is false, the key matches and the artifact still has those bytes; it then sets the gate exactly as that run did and still runs the clipped-onset pass, and its summary starts `reused alignment (inputs unchanged)`. A run that moved a clip, relabelled `meta.ingest_alignment` or changed a word start never arms reuse, so the run after it recomputes. `align.realign`, an injected acoustic function, a missing or corrupt sidecar, a planner version change, or any edit to those inputs recomputes. The held-placement, measured return-to-zero and whole-file tail fixes invalidate cached plans from older builds. A person’s acceptance remains governed by the placement and plan evidence below. The clipped-onset pass keeps its own cache, `artifacts/alignment/onsets.json`: the clipped leads its audio judgment found, under `align_reuse.onset_input_key` (clips, tracks without their mix fields, `sources`, timeline duration, media file stamps (device, inode, size, mtime and ctime), the FFmpeg build id, the dialogue lanes in order, `align.bleed_lag_tolerance_sec` and `ONSET_ALGO_VERSION`). A run whose key matches reads those leads instead of decoding every lane; which word each lead opens on, the snaps and the comments are worked out again on every run from the words and comments as they are, so a person's edit to either is never undone or kept by the cache. A missing, corrupt or unwritable cache recomputes and never fails the step, and so does a stored row that is not a clipped lead. Media that cannot be resolved under the workspace has no key: both caches are neither read nor written for it. `align.realign` ignores the stored leads (a fresh decode) and still stores what it finds. When the audio is unchanged but cannot be read on this run, the stored judgment still applies, where a full run would have reported nothing.
Never blades/splits one WAV into multiple clips. Several raw files per speaker stay
several whole clips (`source_id`).

**`require_align_accept`** blocks later steps until `podcast align done` / waive. Unattended /
`PODCAST_BATCH=1` with `align.accept.mode: waive_unattended` keeps the scorer result and
auto-waives (it does **not** skip the scorer; an assistant's `pipeline_run` at `agent_review` `required` never does). The waiver records the current alignment plan digest without granting a human drift exemption. The plan digest hashes each plan row without its `detail` and `proposal` prose (method and offsets as written), and a stored digest of the whole row list, as older accepts wrote, still covers the artifact it was written against (the first re-run after an upgrade rewrites the prose, so it pends once). An equal-length lock is a pure function of the lane durations, so swapping a stem for another recording of the same duration changes no plan row and keeps an accept. Re-running `align_tracks` leaves the gate sidecar untouched, so a person's accept or waiver stays, only when the gate was `done` or `waived` before the run from a source other than `align` (a skipped run) or `unattended`, `align.realign` is off, and the accept covered the project both before and after the run; any other run marks it `pending` as before. It never auto-waives a move above `align.large_move_sec`, including an `unconfirmed_hold` candidate above it: the gate stops and names the tracks so a person listens first. It also stops when an unlocked clip's current placement sits more than that off the reference, which is the same check export QC runs, so an unattended run the gate waived passes the `alignment` QC unless the clips are edited later. If an accepted artifact is missing or unreadable, the gate and export QC fail until alignment is rerun and reviewed. Uncheck **Align tracks** in the Pipeline
pane when files are unrelated segments — the gate cascade-disables with it.
`merge_transcript` still depends only on `transcribe_tracks` so skipping align does not
disable ASR.

**v1 limits (documented, not solved here):** one offset per file (split pieces share it); no
clock-drift piecewise sync; mixdown/stereo “everyone on one track”; Whisper silence hallucinations
beyond VAD, safer decoding and the `suspect_hallucination` flag (#521), plus the local forced
aligner's no-acoustic-evidence flag (`transcribe.forced_alignment.min_word_score`, #195).

`export_qc.json` includes an `alignment` block. Each dialogue clip's relative drift from the reference is measured on every stretch between reference edits (slivers under 1 s ignored), so ripple cuts cancel out. A stretch where the *reference* track itself has no clip (its own track-local punch hole, or before its first / past its last clip) is scored against whichever flanking reference clip reads closer to zero, so a shared cut landing mid-hole in the reference doesn't misread as drift (#771), while a clip genuinely offset on both sides of that hole still fails. **Known limitation:** when one long reference hole spans two or more shared cuts, a guest clip placed between those cuts can still read drift, because the flanking-clip scoring only looks at the reference clips immediately before and after the whole hole, not at the shared cuts inside it. Drift above the threshold is an issue when no person accepted the alignment: missing, pending or waived by `unattended`. A person's `align done` / waive records each clip's relative drift (`accepted_drift` in the status file). Once later edits make that accept stale, only a clip that moved more than the threshold from its accepted drift is an issue, and the message says the accept is stale. A locked (`hold`/`manual`) clip is exempt only while it still sits where align locked it. The artifact records each clip's source range and relative drift (`rel_drift_sec`), so split pieces keep the exemption (matched by source overlap on the same track), and a clip pinned under a later reference clip is measured against that clip. An `unconfirmed_hold` candidate above the threshold that no person accepted, and an unreadable align artifact, are issues too. All of these are warnings when `align.accept.mode: off`.

`export_qc.json`'s `timebase` block also carries `stacked_clips`. Two clips that read the same media file and overlap by more than 50 ms on the timeline form a hard `timebase.issues` entry (#520). This applies to clips on one lane regardless of role, and to clips on separate dialogue lanes. Each stack row pairs `track_ids[i]` with `clip_ids[i]` and counts once against each distinct lane. `podcast doctor` reports the same stacks as warnings. Alignment rejects a move that introduces a new stacked pair and restores that lane's clip placement.

`timebase` counts words outside every clip's source range as `unmapped_words`, a hard issue. Whisper's zero-length words (`end <= start`, or inverted by at most one 20 ms ASR step) are padded to a 1 ms span (`word_source_span`, the same convention as the GUI word views). A zero-length word stamped exactly at a kept clip's source end (a cut that starts at the word) maps onto that clip's last 1 ms (`SessionTimeline.map_word_spans`), not unmapped. Those that land on the timeline are `zero_length_words` with a `timebase.warnings` entry (an ASR timing flag that does not flip `ok`, #621). Words that end more than 20 ms before they start are `inverted_words`, a hard issue (corrupt timing from a bad merge or manual edit). Plain `max_drift_sec` after ripple cuts is a warning. Misalignment between tracks is the `alignment` block's hard issue (#519), and same-source stacks are hard issues (#520).

CLI/MCP: `podcast align status|brief|done|waive` / `align_*_tool`. Skill: **podcast-align-audio**.

Each step returns a short human-readable **summary** (counts of tracks, cuts, suppressions, QC issues, etc.). The runner stores it on `PipelineStepLog.message` and surfaces it in CLI `--json-progress` (`Completed {step}: {summary}`) and the DAW Pipeline tab. `PipelineService.run()` returns a `PipelineRunResult` (`last_step`, `steps`, `export_qc`, `export_qc_path`, `ok`); CLI `pipeline run` prints one line per step plus, when this run exported, an `Export QC: ok|FAILED (…)` verdict line — see § CLI result and --strict below. MCP `pipeline_run` returns `Completed through {last_step}`, then the same per-step lines as the CLI (status, step and its summary, so an align note such as an uncorrected clock drift reaches the agent), then the verdict lines when this run exported, then any notices. When a Studio run fails or is cancelled, the error ends with `Finished before it stopped:` and a line for each step that finished, with its summary. Its code is the failure's own (for example `transcript_overwrite_refused`), `pipeline_failed` for an uncoded failure, or `pipeline_cancelled`; it begins with a coded failure's whole message, its host paths removed, or for any other failure with the cleaned first line, never a traceback or host path. A missing model or an unsupported override keeps its own error. A Studio pipeline job's terminal snapshot carries the verdict as `result.export_qc` (`ok`, `issues`, `warnings`) plus `result.export_qc_path`. Intra-step phases use the shared progress framework ([progress.md](progress.md)) — engines called from steps pick up the bound reporter via `resolve_progress()`.

## Configurable run (GUI / MCP)

A pipeline job snapshot may carry `step_progress: { step, unit, current, total, fraction, eta_sec }` for the step that is running (#4712). The key is absent, not null, when the step reports no determinate total or a total of 1 or less, on every other job kind, on a terminal snapshot, once a cancel is requested and in the guest projection. It is fed only by the running step's own task (the task named like the step): `unit` is `tracks` for `transcribe_tracks`, `balance_tracks`, `extract_room_tone_beds` and `render_dialogue_stems`, else `items`, and parallel per-track children such as `transcribe_audio:<id>` never write it. A step that counts nothing itself falls back to the summed media seconds of the allowlisted children `master_loudnorm` and `master_qc_measure` (`unit: seconds`); a child that fails or cancels is not counted as done, and no other child task feeds it. `fraction` is `current / total`, held from falling only while `total` is unchanged (a later child that grows the total lowers it honestly). It clears on the next `Running <step>`, on `Completed <step>`, on failure or cancel of the step's own task, on cancel and when the job ends. `eta_sec` is set only for `seconds`, from the same `fraction`, once it is at least 0.15 and the step has run 8 s, with one child live; it is null for track and item counts. The whisper.cpp backend opens its transcribe task with no total, so on that backend the Transcribe bar is the track count and there is no time left. `current` and `total` stay the step counter.

Prepare stages these switches per episode in the current GUI/MCP host process. They reset to defaults when that process restarts and are not stored in the episode file. The browser's **New projects start with this** preference is On unless the person chose Off. It survives in localStorage and applies only when Home creates a new episode; it is not reapplied to an existing episode after a host restart.

Prepare calls `apply_sound_actions` **Apply sound actions**. Its switch controls automatic application, not all sound discovery. Turning it off leaves `analyze_fillers_pauses` free to discover acoustic suggestions when that analysis is enabled. It is the second step under **Find suggestions** in Advanced, so skipping the Find suggestions row on a plan skips both steps. Its cost hint is conditional because the step can reuse proposals generated earlier in the same run. The new-audio plan resolves each row against saved enabled steps and its config gate. Session-disabled rows say **Off in Advanced** without Skip or Include; partially enabled groups list only the operations that will run.


Prepare's Advanced list shows `extract_room_tone_beds` under **Clean and level** as a switch that reads on only while `room_tone.extract_bed` is true, and turning it on or off sets that setting with it, as for **Apply sound actions**. The Prepare plan treats it as an operation of the Clean and level row while it is on (#3602), naming it when only some of that row's operations run, and Skip on that row skips it for the run, so new tracks get no durable bed until a later full run; fills then fall back to the track's own audio (see `docs/audio-engineering.md` § Extracted room-tone bed).

Studio's Prepare stage sends a run-only `skip_steps` when the person skips plan rows for new audio (#2908): the steps the saved `enabled_steps` leave off plus the skipped rows' steps. An explicit `skip_steps` wins over `enabled_steps` on the server, and the working set is not changed. In a successful host job, the Transcribe entry in `steps[]` reports `reuse: { reused, recomputed }` when it measured transcript results. The first count comes from the plan’s retained recording transcripts. The second counts transcripts the step produced and stored, including results built from cached ASR words. These counts stay with the job, so a later run or retry starts with its own counts. An interrupted run and a run that re-times words provide no transcript reuse counts. Prepare shows the counts on the Transcribe row and in its finished-run feedback.

The settings the GUI and `podcast pipeline config` expose are `PARAM_FIELDS` in
`pipeline/meta.py`. Each one's type and default are read from the bundled
`.agents/defaults/pipeline.yaml`, so they cannot drift from it; the label, description, bounds,
group and affected steps are written by hand as a `_ParamSpec` (give `type` only where the YAML
value cannot say it, such as a whole number for a `number`). `scripts/export_pipeline_params.py`
writes `contracts/pipeline-params.json`, listing every exposed setting and every YAML key left
unexposed; `make generated-check` fails when a YAML key is added, removed or retyped without
regenerating it, so each new key is either given a `_ParamSpec` or visibly left unexposed.
The YAML itself ships in the wheel as `podcast_mcp/defaults/pipeline.yaml`; `podcast_mcp.config.defaults.defaults_dir()` finds it there, or in `.agents/defaults/` in a checkout.

Tighten application uses the run's supplied settings, including
`tighten.breath_handling.enabled`. It does not reload global defaults between
proposal and application. Disabled breath handling uses geometric pause checks;
the original quiet floor and structural checks still apply.

On phones, selecting a Pipeline step opens its parameters in a modal Dialog with
a visible Close button, Escape dismissal, and focus restoration. Wider shells
show the same form inline.

The toolbar scrolls with the content at every height in one panel scroller.
The original pinned-on-tall behavior is removed to avoid an overlay and
scroll-owner switches during resize. See [GUI integration](gui-integration.md#progress)
for the layout contract.

ShareCut Studio Pipeline pane and MCP tools share a **working set** of enabled steps + yaml-derived params:

- `GET`/`PUT` config and `POST` analyze — see [gui-integration.md](gui-integration.md) § Pipeline tab
- One effective config per request: a service resolves it once with `ProjectWorkspace.effective_config()` (the staged working set, else the shipped defaults) and passes it into the edit and engine functions as a required `defaults` argument. A value tuned in the Pipeline tab therefore applies to interactive tighten (`EditService.propose_tighten`), Play and its previews, ad-hoc cuts and joins, bleed inspection, proxies and render preview, not only to `pipeline_run`. `edits/` and `engines/` never read the shipped YAML themselves (`tests/test_effective_config.py` pins it). The one exception is `config.shipped_tighten_defaults()`, the baseline `tighten.intensity` compares a tuned key against.
- The staged working set also governs export: `PipelineService.export_audio` and `render_final` read `run_defaults_for(project)`, so a changed Master LUFS or True peak re-masters on the next export in the same process (the working set lives in the GUI / MCP server process; `podcast pipeline export-audio` has none and uses the shipped defaults, so it re-masters whenever those differ from what the last master used). Changing back re-masters again; leaving them unchanged reuses `mastered.wav`. An assistant's export that waited for the host runs with the settings pinned on its item instead.
- The host Studio `POST /api/export/deliverables` request also accepts an optional `target` for one-off variants: `broadcast` (-23 LUFS), `podcast` (-16 LUFS), or `streaming` (-14 LUFS). Omitted or null `target` follows the canonical export path above, including its configured LUFS. A variant requires a positively verified current premix; missing or stale mixes fail with Refresh guidance and are never rebuilt or replaced by a canonical master. Variants use the existing master peak/LRA settings and QC limits, and only publish when measured output passes QC. Their immutable bundles are listed through the existing export-file inventory. This backend slice does not add CLI/MCP target parity, UI controls, range exports or folder selection. Isolated generation requires safe directory descriptors on Linux or macOS; unsupported hosts return `export_variant_storage_invalid` before staging or rendering, while the default export path remains available.
- Config payload includes `whisper_models` with per-model `cached`; Prepare uses the working-set `transcribe.model`. Choose Fast, Balanced or Best in the Models sheet (Recommended or Less accurate on an iPhone); choosing a size checks status, while Get or Update starts a download. Pipeline `components.whisper.state` is `installed` only with the selected weights on disk. Pipeline **Run** never Hugging Face–pulls on its own: MCP/CLI/REST fail fast (`model_needed`) if `transcribe_tracks` would run and weights are missing, while the GUI shows the Model need row in place and continues after **Get**; use bootstrap, the Models sheet or that row to download.
- On an Intel Mac using ONNX Runtime 1.23.2, a run that requires word timing returns `model_override_unsupported` if a custom word aligner is configured. Unset `PODCAST_MCP_WORD_ALIGNER_MODEL` to use the verified model.
- MCP: `pipeline_get_config_tool`, `pipeline_set_config_tool`, `pipeline_analyze_tool`, then `pipeline_run` (skill **podcast-pipeline-tune**)
- MCP `pipeline_run` by an assistant while the host reviews agent edits runs nothing until the host approves it in Studio; it then runs the listed steps and settings as a background job, and `pipeline_get_config_tool` reports it under `run`; `transcribe_track` waits the same way, as a run of `transcribe_tracks` alone. It cannot waive the gates, start past one that is not clear (for align, a `done` or `waived` review of the current align plans that `align_tracks` has not reset still counts for this check, so host-approved cuts, clip moves, added media and a host undo of `align_tracks` do not re-arm it; the gate step itself stays strict, including when the run puts an unticked one back) or replace a hand-edited transcript ([decision](share-tokens.md#decision-host-agent-edits-wait-for-the-host-by-default))
- CLI: `podcast pipeline run --unattended`, optional `--skip a,b,c`, `--realign` (re-score equal-length / manifest-pinned stems in `align_tracks`), `--force` (re-runs ASR over existing transcripts for that run only; `transcribe.overwrite` in the advanced group is the persisted equivalent; `force_transcribe` on `pipeline_run` / `POST /api/pipeline/run` is run-only and never saved to the working set), repeatable `--set path=value` (run-only override, never saved; unknown keys (dotted, or as leaf keys of a mapping value such as `focus={...}`) and unknown `effects.<preset>` names (dotted or as keys of `effects={...}`) are rejected; `effects={}` is accepted and is a no-op (it merges onto the `effects:` overlay and does not clear it) — same lifetime as `--realign`/`--force`; e.g. `--set focus.enabled=true` turns on focus without a custom `PODCAST_MCP_PIPELINE_DEFAULTS` file), and `--strict/--no-strict` (default strict: exit 1 when this run exported and QC is not ok; `--no-strict` reports the verdict and exits 0; see § CLI result and --strict). `podcast pipeline list [--json]` shows each step's enabled / no-op / disabled state under the effective config. `podcast pipeline config [--set path=value ...] [--json]` previews the effective config (defaults + `--set`), the `PARAM_FIELDS` values (marked `*` where overridden), and step states — nothing is persisted. `podcast pipeline analyze --project P [--set path=value ...] [--json]` runs Analyze against that config and prints each reason with its evidence, any `suggested_skip_steps`, the per-track `report_summary.tracks` numbers, and a ready-to-paste `podcast pipeline run ... --set ...` line built from the analyze `--set` overrides plus the patches (project path shell-quoted).
- Validation: only CLI `--set` rejects unknown dotted keys and unknown `effects` preset names; MCP `config` (`pipeline_set_config_tool`, `pipeline_run`) and GUI `PUT /api/pipeline/config` keep only the top-level key filter (`ALLOWED_CONFIG_TOP_KEYS`), since a working set's `effects:` overlay may define custom preset chains. Every path that merges a config (`merge_pipeline_config`: CLI `--set`, MCP `config`, GUI config PUT and run) also rejects an unknown `tighten.filler_pad_mode` with an error naming `silence` and `room_tone` (CLI: a `--set` usage error; GUI: HTTP 400 with the message as `detail`; MCP: the tool error). `mix.duck_db` (default `-10.0` dB, range `-30.0..0.0` dB) sets how far `mix_with_music` ducks music under dialogue from its unducked bed level (`0.0` disables automatic speech ducking).
- Enabling a step expands `depends_on`; missing audio tools or models show as component badges; model badges offer downloads, while audio tools require a supported pair or desktop reinstall
- **Analyze** proposes static knobs from diagnostics (hum, noise floor, gate, bleed, clipping, pre-aligned equal-duration dialogue, digital-silence dialogue stems); any gate-overreach finding always proposes a milder `effects.gate` (-6 dB threshold, applied once per Analyze call regardless of how many tracks are flagged), seeded from the resolved `gate` preset when the working set has none (see [audio-engineering.md](audio-engineering.md#effect-presets-source-of-truth)); loudness measure→target still happens inside balance/master at run time. Every reason carries an `evidence` dict (the measured numbers plus the threshold compared against), and `report_summary.tracks` lists one row per dialogue track's health numbers even when no reason fires. A dialogue track that could not be measured for digital silence reports `digital_silence_fraction: null` with `digital_silence_skipped` (`missing_audio` or `decode_failed`) rather than looking clean. `pre_aligned` only *hints* — `suggested_skip_steps: ["align_tracks"]` — since `apply` patches config only, never `enabled_steps`; an agent or person applies the hint (`enabled_steps`, or CLI `--skip`); while the host reviews agent edits an assistant's `enabled_steps` without `align_tracks` is refused, because `require_align_accept` would go off with it. `apply` (GUI and MCP, via `services.pipeline.analyze_working_set`) deep-merges only `patches` onto the working set as staged when the scan finishes, so a config edit made during the scan is kept. CLI `pipeline analyze` and MCP `pipeline_analyze_tool` both report progress through `services.pipeline.suggest_pipeline_tuning`, which runs the `health` phase (a named `analyze_health` child wrapping `analyze_cleanup`, itself advancing once per dialogue track) then the `digital_silence` phase (a named `analyze_silence` child advancing once per dialogue track as it scans for digital silence); the GUI's `POST /api/pipeline/analyze` runs the same service as a cancellable `kind=analyze` pipeline-slot job, so ShareCut Studio shows those phases and per-track counts over SSE, and Cancel stops the scan between tracks without applying anything (a cancel that lands after `apply` merged the patches keeps `result`, `applied: true`, on the cancelled snapshot).

### Analyze checks

| code | measured | threshold | patch |
| --- | --- | --- | --- |
| `hum` | mains hum detector | fixed heuristic | seeds `effects.noise_reduction` |
| `noise_floor` | astats noise floor against the stem's voice level | within `NOISE_FLOOR_UNDER_VOICE_DB` = 35 dB of it | none (advisory) |
| `gate_overreach` | gate risk/issues from cleanup | risk in `{high, medium}` or issues present | `effects.gate` threshold -6 dB (once per call) |
| `bleed` | bleed ratio | `AnalysisPolicy.bleed_ratio_warn_threshold` | none (advisory) |
| `clipping` | peak level / flat factor | `CLIPPING_PEAK_LEVEL_DB` = -0.3 | `compression.makeup_db = 0.0` |
| `pre_aligned` | equal-duration dialogue stems | `DURATION_EPS_SEC` | none; `suggested_skip_steps: ["align_tracks"]` |
| `digital_silence` | share of source-audio blocks within `DIGITAL_SILENCE_LSB` (2) steps of zero at the file's own bit depth (`engines.asr_silence.peak_envelope`), the same at any recording level | `DIGITAL_SILENCE_VAD_FRACTION` = 0.5 | `transcribe.vad.enabled = true` (only when VAD was off) |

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

`pipeline run` prints, to stdout (TTY or not), one line per step (`{status} {step}`, plus `: {message}` when the step returned a summary), then — only when this run completed `export_deliverables` with status `ok` — an `Export QC: ok|FAILED (N issue[s]), M warning[s] (<path>)` line with each issue listed below it. The last line stays `Pipeline complete. Last step: {last_step}`.

The default has been `--strict` since #628; it was opt-in before because of the false QC failures fixed in #621. It exits 1 when this run exported and the QC verdict is not ok; it prints `Export QC is not ok; exiting 1 (pass --no-strict to exit 0).` to stderr. `--no-strict` prints the same report and exits 0. A run that never reached `export_deliverables` always passes, so partial runs such as `--only ingest_tracks` in scripts need no flag. A QC file left over from an earlier run is never read.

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

Completed steps commit progress even when they make no editable change. History comparison excludes the pipeline cursor, so disabled focus/tighten and music-free mixing reuse the current snapshot. A run adds a starting snapshot only when needed, then one per changed editable state.

Each step's save merges onto the saved project (`ProjectWorkspace.checkpoint()` / `save_merged()`), so a volume, mute, comment or cut saved while the run is going survives and later steps see it. A volume or mute saved during the stems step does not stop it. A merged save replaces whole project sections (tracks, pipeline runs, render state) in place, so steps and the runner re-fetch objects from the project after each save rather than keep earlier references; the runner re-resolves its run each step. If another request and the run changed the same value, that step saves nothing and fails with a message that says in plain words what changed and to run it again ("The cuts changed while this was running, so its result wasn't saved. Run it again."); the log has the exact places. If a step's save fails before the project file is replaced (any error, not only a conflict), the step is not marked done in memory either, so a later save cannot record it as completed. An undo or redo during a run, even before the first step, also stops it: the message says an undo or redo changed the project (conflict key `history.lineage`), nothing is saved, and the history index stays as the saved project has it. Writers in other processes commit under the same `project_commit_lock`, so this holds across processes too (#213).

Each step runs on a private copy of the project. Its changes become visible to concurrent playback and render snapshots in one `project_state_lock` swap after the step, merged with any in-memory edit made meanwhile (#357), so a snapshot sees the project from before the step or after it, never half. Guards inside a step still watch the live project: the stem render compares its snapshot against the project the copy was taken from (`util.project_state.live_project`), so an uncommitted in-memory edit during FFmpeg still fails the step with `project changed during stem rendering`. A value both the step and another edit changed fails the step with the same message and publishes nothing to the project; stems, premix or master the step already wrote stay on disk, and since each `.hash` names the snapshot it was built from, freshness checks judge them against the live project and the re-run reconciles them. A failed or cancelled step still publishes what it changed; if that conflicts with an edit made meanwhile, the partial changes are dropped with a warning, and the step reports its own error either way. A step must not hand its private copy to work that outlives it (background waveform builds capture paths, not the project).

What someone adds or changes while a step cuts has the times from before the cuts: a pinned shot, a title, B-roll, a comment, a chapter, a social clip, a volume curve, a suggested edit (also on an exact range), a recording that waits for a place. Before the step's result is saved, the runner takes in the saved project (`SavedProject.catch_up`), moves what differs on both sides by the step's cuts (`edits/move_replay.py`) and merges them (`pipeline/step_publish.py`), so the addition ends up where it would be had it been there when the step began. The words of a new transcript that lie in a cut are archived, and Restore of a cut puts back what it took of the additions. Nothing runs twice, however long the step took. The save lock is held from that look at the saved file to the step's own save, so nothing lands in between; all the suggestions are moved in one pass, which keeps that to a few seconds for a two hour show with hundreds of cuts. In auto the camera shots are then cut again around the step's cuts ([video-editing.md](video-editing.md)). A pending cut or mute of which nothing is left goes, as after a cut by hand.

Some changes can't be combined with a step's cuts, so they stop it with the message above:

- sound put, moved or taken away on a track that the step cut, a new speaker's recording included: nobody checked the cuts against their words ("The tracks changed" or "The cuts changed")
- the volume, a fade or a mute of a clip that the step cut in pieces ("A clip's settings changed")
- a speaker's track made a music track, or the other way round ("A track's settings changed")
- words of a transcript that the step changed too ("The transcript changed")
- a suggested cut that someone rejected and the step made ("The suggested edits changed")

The step's line in the run's log then has the status `error` and the message. While a step runs its status is `running`, never `ok`. Only a step that cut something does any of this; the others save as before.

## Tighten params

Pipeline auto-tighten stays **off** (`tighten.enabled: false`) until the golden-ear bar in [filler-cut-quality.md](filler-cut-quality.md). Manual `propose-edits` / `apply-edits` still read these keys. A config with no `tighten.enabled` key counts as `false` everywhere: the step bodies, the Pipeline checklist defaults and `pipeline list` all read the step's `StepMeta.noop_unless` gate (`pipeline.meta.step_noop_reason`).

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
| `tighten.isolated_filler_candidates` | `true` | Propose a lone hard filler (not a discourse marker) without a cluster; `light` turns this off |
| `tighten.min_filler_cluster` | `2` | Min lexicon hits in a gap cluster before a discourse marker (or, with isolated candidates off, a hard filler) is a candidate |
| `tighten.max_pause_sec` | `1.2` | Inter-word gap before pause trim |
| `tighten.breath_handling.enabled` | `true` | Co-remove adjacent breaths and keep both final edges of a splice out of breaths and other sound. A pause trim shrinks to the longest stretch of air inside it, measured against each recording's room tone (read once, where nobody in the session is speaking, and how far it spreads), so no edge sits inside a sound on any track the ripple cuts. A pause trim that removes under a tenth of its pause is not proposed (`imperceptible`); one with an edge more than 10 ms off the span pacing proposed says `:air_edges`, and the rest are reviewed or applied by the checks a filler gets ([filler-cut-quality.md](filler-cut-quality.md) § Decision: Pause trims cut only air and apply when they pass the filler checks, #1055) |
| `tighten.filler_pad_mode` | `room_tone` | Fill for ripple pads and approved mutes: `room_tone` (the recorded bed, else a steady stretch at the track's noise floor chosen from its audio, 0.15 s clear of speech and of digital silence, and none on a track gated to digital silence; [filler-cut-quality.md](filler-cut-quality.md) § Where room tone comes from), or hard `silence`; any other value is rejected |
| `tighten.acoustic_gap_filler.enabled` | `true` | `filler:acoustic` proposals for voiced audio inside ASR gaps; only `apply_sound_actions` acts on them (Lower for a laugh with another speaker over it, otherwise Leave), never the tighten cuts |
| `tighten.acoustic_gap_filler.min_gap_sec` | `0.35` | Shortest gap scanned (floor `0.35`) |
| `tighten.acoustic_gap_filler.max_run_sec` | `1.5` | Longest voiced run proposed (ceiling `1.5`) |
| `tighten.acoustic_gap_filler.max_frames` | `600` | 10 ms frames per scan window (ceiling `600`, ~6 s); a longer gap is scanned in overlapping windows |
| `tighten.acoustic_gap_filler.word_probe` | `true` | Each proposed acoustic run is heard by the project's `transcribe.model` in ±1.5 s surrounding context with sensitive Silero VAD (differential intact vs span-muted decode, or 0.3 s silence padding when isolated); a run that drops a non-hesitation word when muted gains `:possible_word` (still proposed, never auto-applied). A model that is not installed leaves the proposals unlabelled and counts `word_probe:unavailable`. A span whose decode fails counts `word_probe:failed` and Propose still returns. A track the English-only `transcribe.model` refuses (another language) counts `word_probe:language_unsupported` once and is not heard again. Listening reports a named `word-probe` progress child once per heard span. The `apply_sound_actions` self-scan (when `analyze_fillers_pauses` did not run) forces this off for that scan only (#1608). |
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

The server supplies the ordinary Studio format choices: MP3 (128 kbps), WAV, FLAC and **M4A (AAC)** in Deliver; WAV (default), MP3 (192 kbps) and M4A in Edit's range Export options. Select one or more available formats. Deliver continues to write WAV automatically when the project enables it; existing configured recipes are retained without substituting another codec. Unavailable presets show why. M4A is offered beside MP3 and FLAC. It is one tested codec and container pair: AAC-LC from FFmpeg's `aac` encoder in an `ipod` (M4A) container at 128 kbps (a low-rate source such as 8 kHz mono comes out lower, because the encoder caps its rate), keeping the source's channel count and tagging title and album (`M4A_AAC`, pinned to the Deliver export settings by `contracts/export-presets.json`). A bare `{ext: m4a}` entry in `export.formats` or `export-audio --formats`, or `m4a` in a bounce's `formats`, gives it; an `m4a` entry that sets other keys is encoded as written, and still needs its codec and the `ipod` muxer in the build. Hosts differ: Apple Podcasts' RSS feed and Spotify for Creators accept M4A/AAC, while Apple's subscriber upload takes WAV, FLAC or MP3. A raw `.aac` stream is not offered. A build without the encoder or the `ipod` muxer, or one whose encoder listing cannot be read, refuses an `m4a` export by name before it encodes. Opus, Vorbis and AIFF are not ordinary picker presets; existing configured recipes remain available ([#2260](https://github.com/calebn/sharecut-studio/issues/2260)).

Each `formats` entry is passed to FFmpeg (`-codec:a`, `-b:a`, optional `-f`, `sample_rate`, `channels`, `extra_args`). `extra_args` can write any file, so at agent review `required` an assistant cannot set them or export with them ([share tokens](share-tokens.md#decision-host-agent-edits-wait-for-the-host-by-default)). Omit the `formats` key to keep legacy behavior (single MP3 using `mp3_bitrate_kbps`).

One-off encode without re-running the full pipeline:

```bash
podcast pipeline export-audio --project episode.sharecut
podcast pipeline export-audio --project episode.sharecut \
  --formats '[{"ext":"opus","codec":"libopus","bitrate_kbps":96}]'
podcast pipeline export-audio --project episode.sharecut --formats '[{"ext":"m4a"}]'
podcast pipeline export-audio --project episode.sharecut --target streaming
```

MCP: `export_audio_tool` with optional `formats` (same array shape) and optional `target` (named variant loudness target; refused with `export_range_target_conflict` if combined with `start_s`/`end_s`). Cancel running exports in Studio via `cancel_export_tool` on the host MCP (refused for an assistant at the default agent review; otherwise it answers `{"cancelled": true, "job_id": "...", "project_path": "..."}` or `{"cancelled": false, "status": "idle", "project_path": "..."}`, or raises `export_running_elsewhere` when an external process holds `artifacts/exporting/`).
At agent review `required`, an assistant's `export_audio_tool` or `render_final` that would replace a file, or a Part `overwrite` of a taken name, waits for the host and then runs as a Studio job ([share tokens](share-tokens.md#decision-host-agent-edits-wait-for-the-host-by-default)).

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
The podcast listing reads these files (audio, WAV length, SRT, VTT, chapters) to resolve its facts; see [podcast-feed.md](podcast-feed.md). After the files publish, `export_episode_deliverables` writes `<name>.feed.xml` too when the listing has no blocker (not for an export an assistant runs itself at agent review `required`); a failure there never fails the export ([podcast-feed.md § Writing the feed file](podcast-feed.md#writing-the-feed-file)).
Caption limits are validated and transcripts are serialized before audio encoding.
Audio and transcripts are staged before any export file is replaced. A preparation
or encode failure, or cancellation before publication, preserves the previous files.
The final replacements of the whole-episode export do not form a crash-atomic transaction across files.

A running export can be cancelled from either one, the way Studio's Deliver page **Cancel** does (#1164). Both pass a `cancel_check` to `PipelineService.export_audio`, which checks it before mastering, before encoding and while ffmpeg encodes (the running encode is stopped). Deliverables replace `export/` only after every file is written, so a cancelled export leaves an earlier one untouched and leaves no temp files. Mastering is not interrupted: a cancel during it takes effect once the master is ready. An encode that exits nonzero after a cancel was requested reports the cancel, not a failure.

- **CLI.** The first Ctrl+C (SIGINT) cancels (`cli/cancel.py::sigint_cancel`). A terminal Ctrl+C signals the whole foreground process group, so every child the command starts inside that block (mastering and encode ffmpeg, ffprobe) runs in its own session (`util/process.py::detached_children`): the terminal's SIGINT reaches only the CLI, and the cancel check stops the encode. The command prints `Export cancelled. Files from an earlier export are unchanged.` to stderr, writes nothing to stdout and exits 130. A second Ctrl+C kills those children's process groups (`kill_detached_children`) and quits at once with exit 130, also during mastering. A signal that ends the command (SIGHUP when the terminal closes, SIGTERM from `kill`, SIGQUIT from Ctrl+\) kills them the same way, then passes the signal on, so the command still ends by that signal; a signal ignored on entry (`nohup`) stays ignored. The block also kills any child still running when it exits, so no ffmpeg is left behind. SIGKILL to the CLI is the exception, since no handler runs. After a signal ends the command, the earlier export is unchanged; the stopped encode's `.partial` temp stays in `export/` until the next export of that format removes it. A Ctrl+C that lands after the files were written prints `Cancel came too late. Exported N files to export/.` to stderr, then the usual JSON, and exits 0.
- **MCP.** `mcp/request_cancel.py::install_request_cancel` binds the request's cancellation (`notifications/cancelled`, or the client dropping the request) to `current_cancel_check()`, and `export_audio_tool` passes it to `export_audio`: the encode stops and the tool raises `CancelledProgress("Export cancelled")`; the task ends `cancel` on the progress plane (a Studio Activity chip shows it cancelled). Whether the client still sees a reply depends on the transport: after `notifications/cancelled` the SDK sends no response for that request, but an in-process `auto`-mode client that cancels its own call can still receive the tool's error. Check `export/` or make the next call rather than relying on a reply either way.

#### Export a Part of the episode

`export-audio --start S --end E [--name NAME] [--overwrite]` (CLI; start and end are required together) and `export_audio_tool(start_s=, end_s=, name=, overwrite=)` (MCP) export the timeline range `[S, E)`, in seconds, as a Part beside the episode files instead of the whole episode (`PipelineService.export_part`, `export/part.py`). The host `POST /api/export/deliverables` takes `range: {start_s, end_s, name?, overwrite?}` for the same job. `name` and `overwrite` without a range are refused (`export_part_options_need_range`; a CLI `BadParameter`). The range must be finite, end after it starts, be at least 1 s long and lie inside the timeline, or the route answers 400 `export_range_invalid`; a range with a named loudness `target` answers 400 `export_range_target_conflict` (named variants are whole-episode files, a Part uses the canonical target).

- **Audio.** The Part is cut from `premix.wav` and mastered on its own with the same two-pass engine and the export's loudness target, so it lands on target whatever the rest of the episode measures. Cutting it from `mastered.wav` would keep the episode's one gain. The cut and its master are temporary files under `artifacts/parts/`.
- **Edges.** A short fade (the join micro-fade, 10 ms by default) is applied to the start and end of the mastered Part, so a Part cut mid-speech does not click. Its length, and the loudness between the fades, are unchanged. A `--formats` entry for an extension the plan already has (for example `wav`) replaces the default entry rather than adding a second file.
- **Names.** By default `<Episode> - Part <N>.<ext>`, with the episode name shortened so "Part N" is never cut. `N` is one more than the highest Part number any file in `export/` carries, in any extension, so the next number is one above the highest existing Part (deleting the highest frees its number again); it is picked under the render lock. `name` is the file stem as typed, with no extension: it is refused, never rewritten, when it is empty, holds `/ \ : * ? " < > |` or an invisible, control or direction character, starts or ends with a space or a dot, looks like an unfinished export temp, is a Windows device name, is over the byte limit, ends in a Part extension, or reads as `<Episode> - Part N` in any case or digit form without being spelled exactly so (`export_part_name_invalid`, 400). A name equal to `<Episode> - Part N` is numbered Part N; any other name is a custom Part with no number and does not use one up. Matching ignores case, so a hand-placed `ep - part 2.mp3` counts as Part 2.
- **Existing names.** A name whose files already exist (any regular file of `<name>.<ext>` for the audio, transcript and chapters extensions, recorded or hand-placed) is refused with `export_part_name_exists` (409) unless `overwrite` is true; the message lists file names, never paths. The episode's own names (its stem, `.readable.txt`, `.feed.xml` and the rest of its set, and the Video studio's `<Episode> captions` and `<Episode> captions 9x16`, `1x1` and `4x5`) and a directory or symlink in the set are refused with `export_part_name_reserved` (409), and `overwrite` does not lift that. The route checks first, so a refusal starts no job, and the service checks again under the render lock; a name another writer takes in between answers 409 `export_part_name_taken`, and a replace the system refuses (a file open elsewhere) answers `export_part_replace_failed` with the earlier export unchanged.
- **Overwrite.** `overwrite` replaces every earlier file of that name, so a stale sidecar (an old chapters file, a wider format list) does not outlive the new export. Each old file is first renamed to a hidden `.<file>.<id>.replaced` backup, the new files are published without clobbering, and the backups are deleted. A failure, a cancel or a refused rename (`export_part_replace_failed`, for example a file open on Windows) puts the old set back byte for byte (a file the system will not let go of can stay behind). Cancel is not checked while a Part is being mastered, only before and after. A reader of the folder can see the swap in progress; there is no snapshot. The swap is journaled in a hidden `.<name>.replace-<state>.json` (`swapping`, then `linking`, then `published`; the state is the file name; its content lists the exact old and backup names), so a process that dies mid-swap is recovered, never left as a mix and never leaving hidden `.replaced` files or a stale journal. The next Part export (of any name, before it picks a number or checks names, under the render lock) and the host's export-files listing (only when it finds a journal and no render is running) run the recovery. The export also deletes the `.partial` temps a crashed Part export left for a Part's file names, never the episode's own; the listing does so only when it recovers a journal. A `swapping` or `linking` journal rolls back, so the old set is back byte for byte; a `published` journal always means a complete committed set, so it rolls forward and the new set stands (a file the user deleted since stays deleted). If a failure hits after that commit, the rollback first moves the journal back to `linking`, and if it cannot, it keeps the new set. A readable journal names the only backups recovery restores or deletes, so a stale `.replaced` file it does not list is left alone. If the journal is unreadable, recovery works from the `.replaced` names alone, and then a stale same-name `.replaced` file is taken too. Running the recovery again changes nothing. If the system refuses (a file open on Windows) the journal stays; the export does not start and fails with the error code `export_part_recovery_failed`, and recovery may already have changed some files (the next run finishes it); the listing logs and carries on. After a roll back the Part's record still matches its files; after a roll forward it lists as not current. `overwrite` without a name does nothing.
- **Sidecars.** SRT and Markdown only when the episode has transcripts (an episode with none gets neither); VTT and TXT only when a `<Episode>.vtt` or `.txt` already sits in `export/`; never the reading copy. A word belongs to the Part when its midpoint is in `[S, E)`, and every time is shifted by `-S`. Chapters at or after `E` are dropped, and the chapter in progress at `S` opens the Part at 0:00 unless another begins within 0.5 s after `S`. A Part with no chapter writes no chapters file.
- **Untouched.** `mastered.wav`, its QC and hash, `export_render.json`, the episode's own export files and the feed file.
- **Result.** The same job (kind `export`) reports `{"paths", "file_ids", "part": {"number", "name", "replaced", "start_s", "end_s", "master": {"target_integrated_lufs", "target_true_peak_db", "measured", "issues"}}}`; `master` is the Part's own measurement.
- **Listing.** The host listing shows each Part file as kind `part`, labelled `Part N · 12:00–24:30` (a hand-placed Part with no record is labelled `Part N` alone), or `<name> · 12:00–24:30` for a custom name (numbered Parts first, then custom ones by name). `artifacts/export_parts.json` (version 2, keyed by the stem as written) records the number, edit head, range and each file's size and mtime; so a Part goes stale after an edit, and is current again after Undo, by the rule canonical audio follows. Guests do not list or open Parts, and the archive leaves them out.

### Applied export settings

The host settings read and terminal export evidence are documented in
[GUI integration](gui-integration.md#export-settings-evidence). Canonical export
keeps its private defaults snapshot from before the render-lock wait and overlays
explicit request formats. The episode composer resolves the ordered WAV-plus-format
tuple once, renders that tuple, and captures it after successful publication.
Evidence uses the same defaults snapshot for master targets and QC limits.
Cached unmeasured masters still skip unused QC-limit conversion; malformed
optional limits omit evidence without failing an otherwise successful export.

Named export snapshots settings under the render lock. Its settings read shares
the strict request normalizer. Fresh and cached terminal evidence comes from
admitted bundle audio specs and QC target/limits, never later ambient defaults.
Publication and cache reuse recheck the certified mix and normalized request
under the project lock. A moved edit head also requires at least one new comment.
Apart from history, only the addition of new comments and any matching retry
records can pass this check. The job reports the edit head admitted under the
lock. The immutable bundle receipt keeps the edit head from the start of its render.
Named MP3 zero bitrate remains invalid. Missing or null uses 128.

The stateless version-1 comparison basis hashes a domain-separated private
recipe with type-preserving scalar encoding. It describes supplied producer
settings, including unresolved encoder choices, rather than byte equivalence
or measured audio quality. Unrelated configuration does not participate.
Explicit retry formats stay ordered and independent of configured formats;
implicit formats and WAV policy resolve again for each attempt. A later failed
read leaves comparison unknown and does not invalidate saved output.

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

Word-timed splitting, sentence/phrase break preference, the minimum on-screen time
(merge/hold), and the CLI's matching `--max-duration-sec` / `--max-chars-per-line` /
`--max-lines` options are documented in
[transcript-workflow.md § Captions](transcript-workflow.md#captions-srtvtt).

## Performance

Each completed step still commits its canonical state and `last_completed_step`
synchronously for crash resume. An unchanged history-index mirror and unchanged word blobs
skip duplicate writes; a bulk word correction leaves the combined transcript to the mutation hook, which
re-merges it once per mutation when one exists and its inputs moved. History trims oldest undo entries toward a 400-snapshot limit while
preserving the redo tail.

Step **order** is always strictly sequential (each step's input is the previous
step's output) — but two steps run the independent work they loop over on threads
internally, via a shared thread-pool helper (`util/parallel.py`):

| Step | What runs concurrently |
|------|-------------------------|
| `assemble_timeline` / `render_dialogue_stems` | Each track's stem is rendered concurrently (`_render_track_stems`) |
| `export_deliverables` | Each configured output format is encoded concurrently |

`debleed_tracks` also runs its blocks side by side, in child processes rather than threads, sized by cores and free RAM and not by `performance.max_workers` ([audio-engineering.md § De-bleed child processes](audio-engineering.md#de-bleed-child-processes)).

An applied cut's private project copy copies only what a cut writes. `edits/project_copy.cut_copy` deep-copies the timeline clips and tracks, gives the edit log, chapters, comments, `meta.ingest_alignment` and each transcript's word lists new containers, copies each edit decision shallowly, and shares every other section and every word and archive-entry object with the project it was cut from. `_SECTION_COPIES` has a row for each project field. The scan that binds each leaf of the new render to the leaf of the old render playing the same recording (`edits/cut_effects._same_recording_leaves`) and the scan for a lane's clips (`SessionTimeline._recording_clips`) compare each distinct path pair once, not once per leaf or clip: `_same_recording_leaves` within each source id and fill group, `_recording_clips` once per stored path string. Both give the same result as the walks they replace.

`tests/benchmark_tighten.py` (`pytest -m slow`) times Find hits and apply per cut on a synthetic project (budgets: apply 2 s per range, propose 0.5 s per cut). Its tracks must be real audio on disk: a track that cannot decode gets no audio cache, so every candidate falls back to one ffmpeg spawn per window read and the run takes minutes (#1129). `tests/test_benchmark_tighten_smoke.py` runs each scenario on a 40-word project in the normal suite so the benchmark cannot rot unnoticed.

Analyze's digital-silence fraction (`engines/asr_silence.digital_silence_fraction`) is
cached in-process per (resolved path, `file_revision` — device, inode, size, mtime — a
SHA-256 of the file's first and last 64 KiB), so re-running Analyze
from the GUI or MCP server does not re-decode unchanged dialogue stems; each CLI
`podcast pipeline analyze` is a fresh process and decodes once. An atomic replace or an
in-place rewrite re-measures when it changes the inode, size, mtime or either 64 KiB end
(so unstable or reused `st_ino` values no longer hide a replacement with new audio at
either end); only a same-size edit confined to the middle of the file that also keeps
inode and mtime keeps the cached value until the GUI/MCP process restarts.

The stem duration check (`probe_wav_duration_sec`, used by `stem_is_fresh`,
`render_status_report` and the bleed-mute rewrite) reads the shared
`engines.media_probe` cache. It stores successful `AudioProbe` metadata per resolved
path and `file_revision`, up to 1024 file revisions per process across every open
project. Returned metadata is copied so callers cannot change cached values.
Rendered-media checks use `AudioProbe.duration_sec`, the first audio stream's length from its first sample; a late audio start is `AudioProbe.audio_start_sec` and the renderer adds it at each seek. MPEG-TS, Matroska/WebM with video, and streams without a trustworthy duration use a packet scan; the container duration is kept only for files with no audio or, flagged `duration_estimated`, when the scan fails. Reviewed
bleed discovery uses the same metadata with a separate strict first-audio-stream
duration policy that refuses unknown, nonfinite, estimated or multiple-audio-stream
extents. Every document snapshot that carries
`render_status` (MIX, CLIPS, FX, ENVELOPES, TRANSCRIPT_AUDIO, SHELL) re-reads hashes
and stats but spawns no ffprobe for an unchanged stem. A publish swaps the file
(`render_atomic`), so it always re-probes. Failures are not cached. Writers must replace
a probed file or change its size or mtime; an in-place rewrite that keeps both is
unsupported and keeps the old duration until the process restarts.

The stem step first reads each renderable track's fingerprint (`stem_fingerprint`:
`track_render_hash` plus the expected stem length) under `project_state_lock`, with no
project copy, and keeps every stem that matches it (`stem_matches`). Only when a stem is
stale does it take one deep snapshot; workers render that snapshot and write each hash
from it. After the render, the live project and (if the project file moved) the saved one
are compared against the hash each stem was rendered or found fresh at — a changed hash,
or a changed renderable track set, keeps the new invalidations and fails before
publishing `track_outputs.json`; retry the render for the new state. On-demand processed
playback (`play processed:<id>`, `/api/audio`) decides the stem and segment-cache tiers
from the same fingerprint; it deep-copies only for a segment render, and keys that cache
by the snapshot's own hash (#358). A warm decision hashes only that track's own inputs and
stats its files; it makes no deep copy of every track's transcript and the history, so its
cost no longer grows with the project's history.

`track_render_hash` includes each clip's selected `source_id`, resolved media path, and
file revision (device, inode, size, and nanosecond mtime). A track without clips uses its
primary media. Missing media gives a stable identity for diagnostic reads; rendering
still rejects missing media. Replacing selected media or changing a
clip's source therefore rebuilds its stem before export remixes the premix. An in-place
rewrite that preserves all four stat fields is not detected by this check.

`audio_basis` (`engines/audio_basis.py`) is a second, looser fingerprint of what a listener
hears. It digests `track_audio_payload(..., stable=True)` of every audible track plus the mix
gains, mutes and the premix peak ceiling. The stable payload leaves out the render revision, edit ids, device,
inode, ctime, mtime and absolute paths. It names media by `source_id`, workspace-relative
path, size and `media_content_digest` (SHA-256 over the size and three 1 MiB windows: start,
middle and end, or the whole file at 3 MiB or less; cached by path, size and mtime). An edit
that keeps the size and falls between the windows is not seen, and neither is a same-size,
same-mtime rewrite within one process. Derived
files (de-bleed, gate fill, bleed Restore media, a hole's room-tone bed) are named the same
way. A `cp -a` copy, a touch (a gate-filled track loses its fill when its media stamp no longer
matches the fill's, as a render does), a moved project folder or an app update keeps the basis. A clip
cut, move, trim, fade or gain, a music-bed gain or move, an FX change, a mute or a fader move
changes it, and an undo returns the same value. Chapters and comments do not enter it. Stem
hashes still use `track_render_hash`, which `track_audio_payload(..., stable=False)` keeps
byte for byte.

Transcript-gated stems and source proxies also hash gate-driving word timing,
suppression and ownership metadata, selected peer media, and persisted source
scope. Caption timing alone does not stale ungated audio. Refresh reconciles
gated tracks against evidence without the transcript gate before rendering the
final gate-driving metadata, so the published stem matches its saved hash.

Tighten proposal snapshots speaker profiles and speaker-ID settings once before
candidate analysis (candidate analysis runs on threads by default only when enrolled speaker profiles are loaded (at most min(8, cpu_budget()); serial on a 1-core machine), otherwise serial unless `max_workers` is an explicit N >= 2; 1 is always serial). The read-only snapshot gives every candidate the
same bleed decision inputs and avoids repeated profile file reads.
Tighten decodes raw dialogue audio when an eligible primary transcript gap needs
an acoustic scan or when gathering finds a cut candidate. When gathering yields
no candidates, Tighten returns the skip counts and applies the normal
replacement policy to pending proposals without preparing timeline evidence.
When there are candidates, the run builds timeline evidence once on the
caller's thread and shares it with analysis and the apply's cut-speech check
(#2364). The check measures the recordings before effects and reuses that
evidence for its probe windows.

Writers of stems, premix and master (stem render, mix, master, export, Refresh, de-bleed apply (metadata and the stem rerender; the DSP is prepared before any lock, `engines/debleed_plan.py`), on-demand `ensure_stem`) hold the per-workspace render lock `artifacts/render.lock` (cross-process, re-entrant; #482). A second export or Refresh waits instead of mixing over the same premix. An export and `render_final` take the render lock first and only then checkpoint the saved project, so they render it as saved when the wait ends. A waiter polls in 0.5 s slices: a cancelled pipeline run, export or Refresh (the GUI render-preview job, which a cancel also stops between its assemble and mix steps), or a cancelled host MCP request, stops waiting (`CancelledProgress`), and after 60 min it raises `RenderBusyError` (a `ProjectBusyError`, so a `filelock.Timeout`, with a fixed message; every adapter's busy-lock choke point maps it to `project_busy` — GUI routes to HTTP 503, the CLI's root `BusyErrorGroup` to `Error: <message>` + exit 1, MCP tools and guest remote MCP to a structured `is_error` result, #488). MCP `debleed_tracks_tool` and `set_track_debleed_tool` wait at most 30 s (`REQUEST_RENDER_LOCK_TIMEOUT_SEC`) so an agent is not left waiting up to an hour; cancelling the request stops the wait sooner ([nl-editing.md](nl-editing.md#cancelling-a-long-tool)). Playback never queues behind a render: processed playback with `rerender` waits at most 2 s, then plays a segment render of the current edits instead of rebuilding the stem (also when the project lock is busy; this does not set `render_busy`); a premix rerender (`play --source premix --rerender`, GUI `/api/audio?rerender=1`) and a transport stem build wait at most 2 s, then serve the premix or stem already on disk, which may be stale, and report `render_busy` (`TransportPath.render_busy`, `PlayResult.render_busy`, `render_busy` in `podcast play` / MCP play JSON, and the `X-Sharecut-Render-Busy: 1` header on `/api/audio`); a stem fallback also reports `stem_is_fresh`. A busy project lock (`filelock.Timeout` after 30 s, from `ensure_stem`'s invalidation clear or the premix save) takes the same fallback without `render_busy`, because it comes after the render: the file on disk is the fresh one. With nothing on disk they re-raise the timeout, which `/api/audio` maps to HTTP 503 `project_busy`. Lock order: render lock, then the project locks (`project_state_lock`, `project_commit_lock`); never take the render lock while holding those (a first acquire under the commit lock raises `RuntimeError`). Pipeline steps and `rerender_preview`, whose first argument is the project, use the `@with_render_lock` decorator; services, which hold `self.ws.project`, use `with render_lock(project):`. Stem worker threads never take it (the file lock is thread-local). `PlayService.ensure_stems` renders several stale stems in parallel under one hold of it (the preview trim measure, `mix_trim_db`, uses it), so the hold lasts about as long as the slowest stem, not the sum of them; the 2 s playback wait applies once to that hold. Readers never take it.

Stems, premix and master are published through `util.atomic_render.render_atomic`: render to a sibling temp, drop the `.hash`, `os.replace` the WAV, then write the new hash from the same project snapshot (#356), so a `.hash` only ever names the bytes beside it (a stem through `engines.play_audit.publish_stem`; the master's hash is already dropped when mastering starts). A writer holding the render lock first deletes temps (`<name>.<pid>.<hex>.partial.wav`) a crashed writer left beside its target. Bleed-mute apply publishes its gated stem through `publish_stem` too; a gated render longer than the timeline is rejected before the swap, so the old stem and its hash stay (`duration_mismatch_after_gate`). `mix_with_music` re-renders music, intro and outro stems with their merged fade envelope (fade points plus any dip and user points) through `publish_stem`, so their `.hash` names the faded render and a later envelope edit stales them. Processed playback reads the stem's file identity before the freshness check and again after its extract; if a publish swapped the stem in between, it discards the extract and falls back to segment render.

Configure via `performance.max_workers` in `pipeline.yaml`:

```yaml
performance:
  max_workers: 0   # 0 = auto (cpu_budget-based, capped at 8); 1 = serial; N = explicit cap. Tighten analysis runs on threads (automatic count capped at cpu_budget) when enrolled speaker profiles exist and max_workers is 0 or unset, and stays serial otherwise unless N >= 2
```

Tighten reuses the spectral features of each edge side while it compares all
placements for one splice. Coalescing also builds its placed-speech index on
the first eligible pause and reuses it for the rest of that call. The clips
and transcripts stay fixed during those checks. Each cut still goes through
the same placement and pause-loss checks, in proposal order.

`performance.accelerator` is `auto` (default) or `cpu`. The hardware probe (`util/hardware.py`) detects an NVIDIA GPU, Apple Silicon (Core ML), DirectML, the ONNX Runtime execution providers and the cores this process may use (affinity and container quota); `podcast doctor` and the support bundle print the result in plain words. `PODCAST_ACCELERATOR=cpu` overrides the setting for support. Speech-to-text is the first step to read them: on a machine with an NVIDIA GPU that CTranslate2 can use and enough GPU memory for the chosen Whisper model (about 1 GB for tiny and base, 2 GB for small, 3.5 GB for the default `large-v3-turbo`, 5.5 GB for `large-v3`), faster-whisper runs on the GPU (float16, else int8_float16, else int8), and on the CPU (int8) everywhere else, including Apple Silicon, where CTranslate2 has no GPU backend. If the GPU model will not load, or a run fails with an error that names CUDA, cuBLAS, cuDNN or the GPU (GPU out of memory, missing CUDA libraries, driver mismatch), each engine (one per pipeline step) logs one warning (with the error) and redoes the work on the CPU, and stays on the CPU until it is rebuilt (the next run, or a restart of a long-lived server); other run errors, including a host out-of-memory error, are raised as before, so a bad file is not transcribed twice. The span check used by tighten (`edits/acoustic_word.py`) stays on the CPU until GPU output is proven equivalent for it. The CUDA runtime libraries (cuBLAS, cuDNN) are not installed by Studio: without them the CPU is used. The transcript cache key has no device in it, so a transcript made on either device is reused on the other. Every other model path adopts the probe in its own change.

Worker and thread counts start from one number, `cpu_budget()` in `util/hardware.py`: the cores this process may really use, which is the smaller of the logical cores, the CPU affinity and the container CPU quota. Code does not call `os.cpu_count()` (a test enforces it), so a container limited to 2 cores gets 2-core pools instead of the host's 16. `performance.max_workers` still overrides the automatic worker count. The pending-preview mix window and the pending warm follow `performance.max_workers` too; the warm runs at most 3 tracks at once on the 4-core floor machine because each decodes its whole recording. Background work whose worker cap was tuned on that floor scales with the cores above it (`spare_core_workers` in `util/parallel.py`, #4461): `cpu_budget() * floor_count // 4`, so an 8-core machine runs twice the floor count and a smaller machine keeps the floor count. This covers the pending warm (3 on the floor), the speech guard's peer level profiles (4) and the waveform pyramid builds (2). A worker above the floor count is added only while 70% of the RAM free now holds a 3-hour recording's decode for it (twice the float32 samples at the rate it decodes), so a machine short of free RAM keeps the floor count. Each of these reads free RAM on its own, so two running at the same moment can together plan for more than 70%; they rarely overlap, and the decodes behind the guard are a worst case. Pyramid builds stream their decode, so they scale with cores alone. Tighten proposals (`propose_tighten_edits`) gather candidates serially unless `max_workers` is an explicit N >= 2. Their candidate analysis is serial when `max_workers` is 1, and on N threads for an explicit N >= 2. With `max_workers` 0 or unset it is serial, except on a project with enrolled speaker profiles, where it uses the automatic thread count capped at `cpu_budget()` (at most 8; serial on a 1-core machine). This is a behaviour change: with enrolled profiles, `max_workers` 0 or unset now means threads, and only `max_workers: 1` forces serial. Without profiles the analysis is mostly GIL-bound numpy and Python. Measured on the synthetic benchmark project (4 CPUs, #2364), threads lost from 150 to 2400 words: 1000 words took 13.0 s serial and 23.3 s on 4 threads, and 600 words took 8.3 s serial and 15.2 s on auto (both from the code before #4544, when auto meant threads for every project, on a 4-CPU cloud machine; the Mac figures below are a different machine: on the same synthetic 600-word project #4544 took 5.2 s before the cache slice and 3.32 s serial now). The speaker-embedding model call is inferred to release the GIL (from the lab-tape result below, 56.3 s against 130.5 s, not a separate measurement), but the window decoding and ranking around it do not. With enrolled profiles, one analysis pass keeps a memo of scored cut windows, shared by the bleed guard and the cut-scope checks, so a window asked about twice is embedded once. The apply step builds its own context and memo and embeds its windows again. Two threads can still score the same window at once, which only costs a duplicate embedding. Measurements from the lab tape (Mac, #2364, 31 decisions, ONNX runs 1152 down to 660): the default took 56.3 s against 130.5 s with `max_workers: 1`, and 205.8 s on #4544. On the synthetic 600-word project, which has no enrolled profiles, the default is serial and equals `max_workers: 1` (3.27 s against 3.32 s, serial against serial); 4 workers took 3.82 s there, so threads do not pay without profiles. Raw non-WAV media (ffmpeg window reads) was not measured and can set an explicit `max_workers` N >= 2. Tighten runs its speaker owner guard and first peer-scope check only on candidates the gate and pause checks accepted (#2364), so a candidate rejected earlier no longer pays for speaker embeddings. On the synthetic benchmark project the accepted decisions and skip counts match what develop produced (pinned by `tests/test_tighten_early_rejection.py`); with no speaker profiles that project never rejects a candidate for ownership or scope, so it does not exercise the label changes. A one-off run with a stubbed speaker assessor (not pinned by a repo test) showed the same label shift as below: a candidate that the stub called bleed and a cheaper check also rejected now reports the cheaper label (`breath` in ripple mode, `inaudible` in mute mode) instead of `not_owner`. Rejection labels shift for candidates that fail more than one check; the cheaper check's label now wins:

- Over `not_owner`: `pacing`, the paced-span `bounds` return, every gate label (including the gate's own `scope` / `scope_unavailable`), the post-gate `bounds` check, the pause labels (`source_geometry`, `no_room`, `no_air`, `pause_not_shorter`, `imperceptible`, `pause_effects`, a measured pause's own `scope` / `scope_unavailable`) and `risky`.
- Over the first scope's `scope` / `scope_unavailable`: the same labels without `pacing` and the paced-span `bounds` return, which already came first on develop.
- A parent that would fail the guard or first scope and whose retention retry finds no passing trial now reports `no_air` instead of `not_owner` / `scope`; a parent whose retry passes and then fails the late checks keeps its guard or scope label.
- A measured pause makes one extra peer-scope call before the late checks, so a pause the guard rejects (`not_owner`) or the late first scope rejects (`scope` / `scope_unavailable`) pays for at least one call develop skipped.

On the Mac lab tape (3 profiles), develop against this change gave 31 byte-identical decisions; two paired runs averaged about 218 s on develop and about 81 s here, scope calls fell from 667 to 235 and ONNX runs from 1152 to 267, and the only skip-count difference was 2 candidates labeled `not_owner` on develop and `no_air` here. These are Mac measurements relayed by the coordinator on #2364; the raw tape output is not in the repository.

Supported hardware, as of this release:

| Platform | Speech-to-text | Other models (aligner, speaker embedding, VAD) |
|---|---|---|
| Windows or Linux with an NVIDIA GPU, current driver and the CUDA 12 libraries (cuBLAS, cuDNN 9) | GPU when the model is expected to fit in GPU memory (a coded estimate per model size, not a measurement); falls back to the CPU if the GPU fails | CPU |
| Apple Silicon | CPU (CTranslate2 has no Metal backend) | CPU (Core ML was slower or too memory-hungry in the #2249 Mac benchmark) |
| Everything else | CPU | CPU |

The CUDA libraries are not installed by Studio, and the Windows (DirectML) and Linux (CUDA) ONNX Runtime builds are not shipped: the stock `onnxruntime` wheel is used everywhere. `podcast doctor` says where speech-to-text will run and, when an NVIDIA GPU is present but unused, why; for a GPU the speech engine cannot see it also says what to update. To force the CPU for support, set `PODCAST_ACCELERATOR=cpu` (or `performance.accelerator: cpu`).

To decide whether a model path should use the accelerator, run `python scripts/benchmark_accelerators.py --path <name>` (lab only, not shipped; `--path onnx-model --onnx FILE` times any ONNX file). It runs the path on the CPU and then on this machine's best accelerator (whatever `PODCAST_ACCELERATOR` says), each in its own process, and prints one table: median time, load time, first-run time, peak host memory (RSS; GPU memory is not counted), the largest output difference against the CPU run, and a plain verdict. Inputs are seeded random, so it is a timing and agreement check, not a quality check; batch axes are 1, other dynamic axes take `--dynamic-dim`, and `--dim NAME=SIZE` sets one named axis of an ONNX model (an input array over 256 MB is refused, and a `--dim` name that matches no axis is an error). A path that is not clearly faster, that uses more memory than the speed-up pays for, or whose output differs stays on the CPU. New paths register in `PATHS` in the script.

The ONNX models (word aligner, speaker embedding) load through `engines/onnx_session.py`. Each has an `ACCELERATE_*` flag in its module, off by default, that lets the session try the accelerator providers and rebuild on the CPU if loading or running fails. Measured on Apple Silicon with Core ML (#2249): the word aligner was 2.37x slower, used 6.75x the memory and its output differed (5e-3), the speaker embedding was 1.17x slower with 3.8x the memory, and Silero VAD was faster (18 vs 29 ms) but used 1.77x the memory, so all three stay on the CPU. Flip a flag only when the benchmark above passes its verdict on the target hardware.

Tighten proposals run candidate analysis on threads under `max_workers: 0` only when enrolled speaker profiles are loaded (otherwise serial; #2364). Set `max_workers: 1` to force every thread-pool step
serial and single-threaded (not the de-bleed child processes, up to four at once) — useful when
debugging a specific cut/render issue and you want deterministic, reproducible
single-threaded behavior. `master_loudness` is not parallelized
(its plan and renders depend on the ebur128 pass-1 measurement of the same file).

### Single-pass timeline render

Each track stem is assembled in **one** `ffmpeg` invocation
(`engines/ffmpeg/render.py::render_timeline`, driven by `render_track_from_timeline`)
rather than rendering one part file per clip and concatenating. A single
`-filter_complex` graph prepares source pieces and compiles their audio expression.
Full tracks and authored seek windows share source-aware preparation and placement
in `engines/timeline_render.py::_render_placed_track`.

A clip's retained pieces form a sequence. Its room tone stays inside the piece
it fills. A crossfade extends only the connected component ending in the saved
predecessor, using native sequential `acrossfade`. Independent actors retain their
placement and are summed afterwards. The maximum natural component end is the
lane frontier. Source removals and joins keep their intentional contraction.
The crossfade cap uses the first retained right piece, including the local
selected piece in a window. FFmpeg groups selected leaves from the same resolved
recording into one bounded MediaSeek input.

| Operation | Filter used |
|-----------|-------------|
| Retained pieces and actually abutting ordinary clip bodies | `concat` |
| Connected soft clip join | `acrossfade` with `render.crossfade_curve` |
| Independent placed actors, including gaps and overlaps | `adelay` + unnormalized longest `amix` |
| Requested-window extent after track FX | `apad=whole_dur` then `atrim=duration` |

Authored windows select source intersections before applying source removes.
They retain local edge-fade policy and are not guaranteed to equal slices of a
cached full stem. Final padding and trimming preserve the requested extent
after stream format negotiation and track effects. Full tracks follow their
natural frontier without forced padding or output trimming.

Every `adelay` is followed by `asetpts=N/SR/TB`. After `atrim` cuts a seeked input,
`adelay` would otherwise emit its silence without timestamps. Completed mixes
are reframed without padding so frame-evaluated track
effects and envelopes keep advancing through gaps and after shorter actors end.

Each `adelay` is placed at the rate the render graph runs at there (#2025). One
`ffprobe -dumpgraph` dry run (`negotiated_rates`) reads that rate from the graph with an
`abuffer` per distinct input in the format the decoder reports, and the delay is wrapped in
`aformat=sample_rates=<rate>` before and after `adelay`. The trailing pin keeps `adelay`'s
output at that rate when a filter after the mix forces another one and the dry run disagrees
with the real run. A plain RIFF WAV (mono or stereo, 8/16/24-bit integer or 32/64-bit float
PCM) gives its format from the header, with no process spawned (#2082); the dry run reads WAV
headers the same way, and a Restore render's clock observers decode every input. Every other
input is decoded for one frame by `ffmpeg`, side by side, and the decoded probe maps `0:a:0`,
the stream the graph's `[i:a]` takes (#2104); the answer is kept in memory by
path and file stamp until the file changes, or until it is the least recently used of 1,024
answers. The analysis decoders map `0:a:0` the same way (#2110): `load_mono_full`,
`load_channels_full`, the decoded-source spool, the `load_mono_window` fallback,
`stream_pcm_f32`, `stream_mono_f32`, `decode_window_f32`, `extract_segment`,
`measure_loudness_blocks`, `measure_loudness` (`check_loudness`), `FFmpegEngine.astats` (#2131) and the join-continuity click batches read the first audio
stream, as the render graph's `[i:a]` does, so a file with several audio streams is
judged on the stream it plays. `check_loudness`, the `astats` reader and the loudness blocks read only the filter's own stderr lines, so tag text such as a title of `I: -16.0 LUFS` is not taken as a measurement (#2143). A graph over 8,000 characters goes to `-/filter_complex <file>` (and
`-graph_file <file> -i dummy` for the dry run) so it does not count against the command line.
A render fails with `render_rate_unresolved` when no rate can be read for a delayed input
that has no decodable audio, or a WAV whose header reads but FFmpeg cannot decode (a LIST chunk
under 4 bytes before the data chunk (`LIST` or `list`), an SMV0 chunk before the data chunk, or
less data than one sample frame; an XMA2 chunk before the data chunk also goes to the probe,
which decodes it when it can). The rate lookup runs only when some input is delayed or the
render is a Restore render; then it covers every input. A render with neither, such as a single
clip at 0 s, never consults it, so an undecodable WAV there still fails at the final run. A WAV with an
empty data chunk renders at its header format, but a Restore render whose clock observers decode
every input fails on it with `bleed_restore_clock_invalid`. The track mix, its true-peak
measurement and the stacked waveform also read a graph over 8,000 characters from a file. A
render, track mix, true-peak measurement, stacked waveform, cancellable encode or source-proxy
audio pass fails with `render_command_too_long` when the operating system refuses the command line.

It then runs the track FX chain **once** over the fully assembled audio. Besides
collapsing N+1 subprocess spawns into one, this keeps stateful filters
(`acompressor`, `agate`, `deesser`, `afftdn`, `loudnorm`) continuous across clip
joins instead of resetting their state at every boundary, which removes the
pumping/discontinuity artifacts that per-clip rendering could introduce at cut
points.

### Per-track audio cache (the bigger win)

Independent of any thread pool, `analyze_fillers_pauses` decodes each
track's raw source audio once for each required sample rate up front
(`edits/audio_cache.py::TrackAudioCache`, built in `propose_tighten_edits`):
8 kHz for join/RMS measurement and 16 kHz for waveform-boundary and breath
analysis. Each later cached window read is an in-memory NumPy slice. The
`engines/pcm_cache.py::TrackRmsCache` applies the same pattern to processed
stems; `analyze_gate_overreach` also caches raw-audio reads.

Within one pipeline run, reconcile and precorrect can share the decoded PCM
of a fresh published stem. The run holds up to 128 MiB of these samples in
memory. A changed file stamp or decoder input gets a fresh read.

The run also keeps the last acoustic echo scan, keyed by a digest of what the
scan reads: the gain-normalized samples of each track in order, their voice
levels and the analysis rate. A later cache set with the same content reuses it,
whether or not it decoded its own audio, so reconcile and precorrect scan once.
Only the last scan is kept, and only within one pipeline run: a later run or a
standalone command scans again.
Any change to those inputs scans again, and each set gets its own result list.
The scan profiles directed mic pairs on up to four threads, fewer when free RAM
is short ([audio-engineering.md](audio-engineering.md#de-bleed-child-processes)).

A pause trim reads the speech-band level of every dialogue track around the pause. The
band filter is an FFT, so `TrackAudioCache.band_levels` (`BandLevels`) makes the levels
a 30 s block at a time, once per track and run, under a lock the candidates
share when threads are on, and the word indexes it reads the room between words with are built once per
run (`_word_indexes`). On a 1-hour, 4-track episode with 300 pauses the levels cost
7 s in all (every block once) and 4 ms a call after that, where filtering each pause's
own window took 52 s (172 ms a call).
The track's speech level, the ceiling a trim removes a sound whole under, is read from the same
blocks once for the whole track, so every pause classifies a sound alike.
The track's level profile (`LevelProfile`, #1195, #1443), and with it the voice floor, is measured once per audio
file revision (`engines/level_profile.file_level_profile`) and kept in memory; a caller with no decoded track (approving a
cut, a natural-language edit) reads the same profile through `track_level_profile`. An approval batch reads the profile of each track from its first timeline build, before the batch's cuts, for every check of the batch.
The full cleanup report passes one processed-stem cache set through its
subanalyses, and the project join sweep shares source decode and calibration
per track while checking each join with a bounded high-rate window.

Measured before #2364 (when tighten analysis was threaded by default) on a real 65-minute, 2-track episode (`analyze_fillers_pauses`, 181 final
decisions, byte-identical output across all variants):

| Variant | Time | vs. original |
|---------|------|---------------|
| Original (serial, no cache) | 110.4s | 1x |
| + thread-pool parallelism only | 18.0s | 6.1x |
| + per-track audio cache (serial) | 11.2s | 9.9x |
| + audio cache + parallelism | 10.9s | **10.1x** |

The cache is the win; threads are optional. The historical
benchmark's uncached path spent most of its time spawning `ffmpeg` for each
candidate window. Current PCM WAV window reads use the in-process decoder;
other containers retain the `ffmpeg` fallback. The cache still eliminates
repeated decoding and leaves the remaining per-candidate work small enough that
thread-pool overhead and the cache's one-time decode cost roughly cancel out
further concurrency gains for this step, which is why tighten proposals default to serial when no speaker profiles are enrolled (#2364); with enrolled profiles they default to threads (see the `max_workers` notes above). Parallelism still matters more for
`assemble_timeline` (real per-track rendering work, not just tiny reads) and for
episodes with more dialogue tracks.

**Pause-trim air (#1055).** Telling air from sound reads every dialogue recording once
per proposal run, in two bands, over its whole length (`edits/session_air.py`), where the
first version read a window around each pause. On `tests/benchmark_tighten.py`'s
1000-word synthetic project (two tracks), `propose_tighten_edits` takes a median of 11.3 s
serial and 9.9 s threaded (`performance.max_workers` 1 and 0, measured before #2364 made 0 serial for tighten when no speaker profiles are enrolled; on the code before #4544, which still ran auto as threads for every project, the same project took 13.0 s serial and 23.3 s on 4 threads on a 4-CPU cloud machine) against 9.1 s and 7.2 s on
`main`, over four alternating runs per side (11.0 to 11.5 s, 9.8 to 10.0 s; 9.0 to 9.3 s,
7.1 to 7.3 s). The branch proposes more decisions (160 against 116, the extra pause trims
that now get their air), so the cost per decision is 70 ms serial and 62 ms threaded
against 79 ms and 62 ms. Approving the pause trims the reviewer would (44) and applying
takes 7.5 to 9.3 s against 5.1 to 7.2 s. The reading is cached on the run, so its cost is
per recording, not per pause.


### Decoding each raw recording once per process (#2359)

Propose and approve, and every later call in a session, used to decode the same raw recording again.
`TrackRmsCache.from_recording` (`engines/decode_memo.py`) keeps one decode per file and rate for the life
of the process. `edits/audio_cache.decode_track` (both rates of a raw track), the gate-overreach and
join sweeps' raw reads, and `join_continuity`'s source samples use it. A temp render, a processed stem
and the ungated evidence render stay on `from_timeline_stem`, which keeps nothing.

- **Key**: resolved path, device, inode, size, mtime, ctime, sample rate and the ffmpeg build. A change to
  any part is a miss; `ctime` catches a copy that restores size and mtime.
- **No stale store**: the file is stat'd before and after a decode and stored only if the stamps match;
  a file whose mtime or ctime is in the last 2 seconds is neither stored nor served (`cp -p` keeps an
  old mtime but not the ctime). The decode opens the resolved path the key names, so a file symlink flipped
  during a decode cannot store another file's audio under this key (#2710); a parent directory swapped
  and restored mid-decode still can.
- **Single flight**: one lock per key, so two callers of one file decode once while the 8 kHz and 16 kHz
  decodes of a track still overlap. An error is never stored; callers queued behind a failed decode retry
  one at a time, never in parallel. A speculative profile build may cancel its cold desktop decoder
  only before another reader joins that key; existing waiters retain the shared decode, later arrivals
  retry the same exact build after cancellation, and in-process native decoders still finish the unit.
  Partial decoded bytes never enter the memo or the level-profile records.
- **Cap**: `PODCAST_DECODE_MEMO_MB`, default 768, least recently used out first by array bytes; an
  entry over the cap is not stored. Reading a rewritten file drops its earlier decode (same path and rate)
  even when the new decode is not stored (over the cap, racy, or changed during the decode). A 3100 s
  track is 99 MB at 8 kHz and 198 MB at 16 kHz. `PODCAST_DECODE_MEMO_MB=0` keeps nothing and every call is the
  uncached build; a value that is not a finite number (`inf`, `nan`, `1e400`, text) is the default. The
  memo keeps up to the cap after a batch ends, which the batch scope's own caches do not.
- **Idle release**: `PODCAST_DECODE_MEMO_IDLE_S` (default 90) seconds with no hit or store and no decode
  running, and the memo clears itself so a finished session does not hold the cap's worth of RSS. A daemon
  timer, armed only while the memo holds an entry, checks the idle clock (`time.monotonic`) and re-arms for
  the remainder if it fired early, or for a full idle if a decode is in flight, so a decode that overlaps
  the deadline can push the release to about two idle periods after the last use. `0` (or a negative
  number) never releases; a value that is not a finite number is the default; one above a day (86400)
  counts as a day. If the timer thread cannot start, the memo keeps its entries. The next call after a
  release maps the spilled entry (below), or decodes again if there is none.
- **Spill** (the release of the memo's RAM is a demotion, not a drop): the idle release, and an eviction past
  the cap, copy each entry's samples to an unlinked temp file in the decode spool's directory
  (`decoded_source.spill`) and serve them from a read-only map, so Approve after a review pause does zero raw
  decodes for files unchanged since propose and no anonymous memory stays resident. The entry keeps its
  key (path, full stamp including ctime, ffmpeg build, rate) and the same stat and racy checks at lookup;
  the bytes are a raw copy, so a mapped hit is bit-identical (`PODCAST_VERDICT_VERIFY` and
  `PODCAST_EVIDENCE_VERIFY` compare it with a fresh decode). A hit is never promoted back to RAM. A racy,
  rewritten or over-cap decode is never stored, so never spilled; a stamp that differs drops the spilled
  entry of that path and rate; a different ffmpeg build drops the whole tier.
  - **Cap and idle**: `PODCAST_DECODE_MEMO_SPILL_MB` (default 1536, least recently used out first; `0`
    keeps nothing and is the memo without this tier) and `PODCAST_DECODE_MEMO_SPILL_IDLE_S` (default 2700,
    capped at 86400; `0` never drops). Together with the decode spool's 6 GiB and the retained evidence's
    3 GiB the worst case in the temp directory is 10.5 GiB; each spill needs its size plus 2 GiB free and
    the three tiers do not coordinate, so parallel spills may overshoot by one entry each. Two 1 h tracks
    at both rates are about 659 MiB.
  - **Exact**: the spill is written outside the memo lock, so a lookup meanwhile is served from RAM and
    the swap happens only if the entry is still the one copied. One demoter runs at a time, so one spill
    is in flight. An eviction is queued (at most half the cap of bytes, or less if the spill cap is
    smaller; more is dropped) and written by a short background thread, never inside the decode that
    evicted it. The idle release queues every RAM entry at once (no half-cap bound, since they were
    resident already) and the timer thread writes them.
  - **Transient RAM**: an entry stays in anonymous memory until its spill is swapped in. Peak anonymous
    memory is the cap plus up to half the cap of evicted entries waiting for the writer, and up to twice
    the cap while an idle release is still writing and new decodes are stored meanwhile. `held_bytes()`
    counts the RAM tier of the cap only.
  - **Entries**: at most 64 mapped entries are kept (`MAX_SPILLED_ENTRIES`), whatever the bytes, so the
    descriptors cannot grow with many short recordings; the least recently used go first.
  - **Timer**: one daemon timer, armed for the earliest deadline of what is held (RAM `IDLE_S`, spilled
    `SPILL_IDLE_S`; a setting of 0 or less is "never" and is not a deadline), re-armed sooner when a later
    store needs it, and never with a zero delay. Setting the spill cap to 0 at run time drops the spilled
    tier at the next lookup.
  - **Fallback**: Windows, tmpfs, too little free space, a spill larger than the cap or any error (a full
    disk, a short write) drops the entry as before; nothing is raised and no temp file is left.
  - **Descriptors**: each mapped entry (64 at most) holds one until its last view is gone (four for two tracks at two
    rates), on top of the retained evidence's. A view handed out earlier stays valid after a release or
    `clear`, and its map is freed with it.
- **Read-only**: with the memo on, the samples a caller receives are read-only on every path (stored,
  served, over the cap, racy, changed during the decode, or a stat failure), so the first caller sees
  what later callers see. Only the memo-off path returns the decoder's writable array.
- **Hits** return a fresh `TrackRmsCache` over a read-only view of the stored samples, so a caller cannot
  change another caller's audio; `speech_profile` is measured again per wrapper.
- **Verify**: with `PODCAST_VERDICT_VERIFY=1` or `PODCAST_EVIDENCE_VERIFY=1` each hit decodes the file
  again outside any batch scope and fails unless the samples are bit-identical.

An approval decodes source audio only where its check reads it (#6503). A cut accepted by hand reads words, so it
builds no whole source caches, and a replacement pad's fade reads the 8 kHz level cache alone
(`edits/audio_cache.source_jump_caches`). The check's timeline levels read their raw recordings through this memo, side by
side (`engines/pcm_cache.recording_samples`). An agent's approval of a source removal
with no hand-set edges still decodes every dialogue track at both rates, unless it reuses an earlier check.

Approving a single cut reads only the stretch around it of each fresh stem (`edits/cut_proof.py`,
`CarriedTimelineRms`), bit-identical to the whole decode there and on the same level profile. That needs every
dialogue track with no active effects chain to have a fresh mono or stereo PCM stem, at 16, 22.05, 24, 32,
44.1, 48, 88.2 or 96 kHz, whose profile the server already holds or has recorded. A whole read of a fresh stem
by a cut check (propose, approve, the idle warm) or a reconcile records its 8 kHz profile in `artifacts/level_profiles/stems/<track>.json`
(one per stem, measured from the decoded samples), so a restart costs no whole read. The record is bound to
the stem's path, inode, size, mtime and ctime, the sample rate and the FFmpeg build, and carries a checksum;
anything else is refused. Windows reports no change time, so there a stem rewritten in place with the same
size and mtime is not seen (publishing a stem swaps in a new file). A stereo window goes through the whole
decode's own mono mix in FFmpeg, one more short process per read, so it is exact too. Otherwise, so for a stem
at another rate (such as 8 kHz), with more than two channels or truncated, or with no held or accepted record
(a stem rendered and not yet read whole by one of these), every track is read whole, and so is a check that reads past the
stretch (a word longer than it). Batches of two or more and the warm itself read whole.

### Keeping propose's track evidence until Approve (#2359)

Propose builds each chained track's whole-track evidence (`engines/track_evidence.py`, 8 kHz float32,
110 MiB per track-hour; 329 MiB with the 16 kHz waveform that only a tree with mute or ignored-word spans
reads, built in the same pass) and its batch store died with it, so the check pass and Approve each
resampled the same tracks again. `RetainedEvidence` keeps the finished arrays between batches. A batch
store is still the front of every read and asks it on a miss, so what a batch holds and which reads take
a window are unchanged.

- **Where**: each array is written to an unlinked temp file in the decode spool's directory and served as
  a read-only map of it, so nothing anonymous stays resident while idle; the kernel reclaims the mapped
  pages under pressure. Peak anonymous memory is main's. Mapped pages count as file-backed RSS while touched.
- **Key**: the tree, the curve and the full stamp (device, inode, size, mtime, ctime) of every source. The
  decode spool is keyed the same way plus the ffmpeg build. Entries are dropped when a build resolves a
  different ffmpeg; a hit resolves nothing, so a binary swapped
  since the build is noticed at the next miss. A build during which the binary changed is not kept.
- **No stale keep**: stored only if every source still has the stamp of the key after the build and none
  changed in the last 2 seconds.
- **Cap**: `PODCAST_EVIDENCE_KEEP_MB`, default 3072 of disk, least recently used out first. The cap is soft
  while a reader holds arrays: eviction and release drop the store's references and a map is freed with
  the last array over it. With the decode spool's 6 GiB the worst case in the temp directory is 9 GiB.
  `0` keeps nothing. At most 32 entries are kept (each holds two descriptors for its maps). The cap is
  read live but a lowered value only takes effect at the next store. The free-space check is made per
  build, so parallel builds may together use more than the headroom; a full disk falls back as below.
- **Exact fallbacks**: no retention on Windows, on a RAM-backed temp directory (tmpfs) or with less than
  2 GiB free beyond the entry; a failed spill hands the caller the RAM arrays and keeps nothing. A dropped
  entry is evaluated again.
- **Idle release**: `PODCAST_EVIDENCE_KEEP_IDLE_S`, default 2700, as for the decode memo (waits for builds
  in flight; `0` never releases).
- **Verify**: `PODCAST_EVIDENCE_VERIFY=1` evaluates again on every hit and compares the bits.
- **Recorded for the next process** (#2359): a build is also written to `artifacts/track_evidence/<digest>.evd`
  (a JSON header line with the key, the lengths and a blake2b checksum of the rates, lengths and samples, then the float32 samples of each rate), so a fresh `podcast edit cut-range` reads the
  evidence the pipeline built instead of decoding the tracks again. The digest covers the tree, the curve, the
  full stamp of every source, the rates, the ffmpeg build (path, version, full stamp of the binary) and a code revision
  (`evidence_records.RECORD_REV`, bumped by hand). A test pins the retained path's decode, downmix,
  evaluator, FFmpeg probe and resampler code to that revision. A declined build uses the renderer,
  including its render clock, without writing a record. Recording leaves the project file untouched.
  A record is written only under the same
  conditions as a keep (sources unchanged and at least 2 seconds old) and only if the disk keeps the decode spool's 2 GiB headroom free afterwards.
  Recording is best effort: an error while naming, reading or writing a record means no record and the build goes on. A record that is damaged, short, long, of another key or rates, fails its checksum, or whose header is not a JSON object is not read and
  the tree is evaluated again and the record rewritten. A record that is read is touched, so a hot record outlives an unread one. The newest 24 records and 1 GiB are kept (by write or
  read time); the newest record is always kept, even above the byte cap. A stale temporary file of an interrupted write is removed after 10 minutes.
  `PODCAST_EVIDENCE_KEEP_MB=0` turns the records off too (none written or read). With `PODCAST_EVIDENCE_VERIFY=1` a record is compared with a fresh evaluation, not used.

### Reusing an approval check (`PODCAST_VERDICT_CACHE`, #1958)

Approving a source remove observes the cut's neighbourhood (peer speech, acoustic edges, pauses)
and then checks the written result; that is nearly all of an approval's cost. It is on by
default; `PODCAST_VERDICT_CACHE=0` (or false, no, off) turns it off, but `PODCAST_VERDICT_VERIFY=1`
keeps it on. The host's idle background warm (`/api/pending-preview/warm`) checks the
pending cuts on a copy, at low priority, with the interactive intent Approve all uses (the intent
is part of the check, so a check made for another intent is never reused), stopping as soon as
an approval starts, and an approval reuses the check of every cut whose neighbourhood is unchanged. The key
(`edits/verdict_cache.py`) hashes the cut, the intent, the whole settings mapping, what every
track plays within 6 s of the cut plus the longest fade, and for a pause at least 13 s out and
out to the words its check observes. The longest fade is the cut crossfade, the pad fade, or the
fade of a clip on the cut's track whose edge touches the cut (`cut_quality.fade_reach_sec`).
The window is on the timeline, so a clip placed away from its source time counts where it plays.
For a clip with a timing map, the key reads transcript words in the source span that actually
plays in that window. When the window falls inside a timing hole with no source audio, the cut
runs without a cached verdict.
A cut is never cached when a clip fade over 1 s, on any track, runs into its window. `verdict_cache.SEMANTICS` names the rule that judges a stored verdict, so a change to what a check assesses (such as leaving a manual long fade out of the assessed effects) ends the reuse of verdicts made before it.
An unchanged long fade outside the window does not prevent cache reuse. Editing a dialogue
clip's fade between warming and approval changes the batch-base stamp described below, even when
the fade is outside the cut's window. Any crossfade join of a clip in the window, whichever side
its neighbour is on, adds the overlap and the borrow to the key's `joins` (`crossfade_ms_at_join`,
the larger of the shorter fade and half the longer, and the `join_borrow_sec` of `join_render_fields`);
these account for the rendered neighbour's edge-piece length and for mutes that limit
borrow, including on clips outside the window. A join with no overlap adds nothing.
When two adjacent clips end before the window and the left clip's borrowed tail
can reach into it, the cut runs uncached. The guard also allows 1 ms before the
window because rounding the seam, borrow and window boundary to frames can put
that tail inside the rendered window. The key also carries `base_profile`, the digest
(`cut_proof.BatchBase.stamp`) of the batch-base profile inputs of every dialogue track (its
clips, mutes, fades and more). The stamp is computed once per batch, at its first check and before anything is
applied, so a clip edit applied inside the batch does not move it, and neither does any edit to a
non-dialogue track, which the stamp does not read. So for those edits the key moves through `joins` or the window's own hashes. The render shortens a fade to half its clip, so a ramp
in the window can depend on a clip end outside it. When a fade in the window is longer than half
its clip, the key hashes that clip's length. The key also hashes the words in the window and the
span the pause is observed over. That span is its two ends, which the longest fade of a touching
clip on the track can widen, also one ending before the window. It hashes the edit
log's pad records it reads (#2439). A pad-purpose record with no `pad_samples` is hashed. So is
`pad_samples` that is neither a list nor a tuple, on any record. For a list or tuple, each sample is hashed if
it is malformed, or if its range is invalid (non-finite, below 0 or not increasing). The check
applies `pad_sample_range` to a sample only when it is on the pause's own recording, so the key
hashes an invalid-range sample whole whatever recording it names (for another recording that is
more than needed, and harmless). A sample is also hashed if its source range is within that reach,
or if its recording does not resolve (also when far). Every well-formed sample's recording is
resolved before range classification. If that recording becomes unavailable, the key includes
an unresolved marker even for near or invalid-range samples. Restoring resolution removes the
marker. Only a valid, resolvable, far sample is left out, and so is a record without samples that
is not a pad. The key also hashes the recordings' file revisions, the policy tables and the
speaker-profile files. The key also
covers the fade ramp ends outside that window of the clips from the window start onward (a clip
past it, or the far end of one straddling it), hashed on the source clock with the words around
them, because the check assesses every ramp; clips ending before the window are excluded, since a
cut only ripples what follows it (a pause is the exception only through its span, above: a fade on
such a clip enters the key only if it moves an end of that span). The cheap,
timeline-dependent part always runs again: the placement, the written cut, and the room-tone
pads, which must equal what the entry recorded or the full check runs. A check that read an
unreadable file is never stored. A batch applied from the end backward builds its timeline audio
once and carries it while each next cut lies beyond that same reach of every applied cut
(`CarriedTimelineRms`); a cut within reach builds the audio again from the project as the earlier
cuts left it (#2357). At a 16, 22.05, 24, 32, 44.1, 48, 88.2 or 96 kHz source, a track with an
effects chain whose tree
the evaluator takes is evaluated only over the cut's reach (`WindowedTrackRmsCache`, which holds
those samples bit for bit and raises `WindowMiss` for any read outside them, on which the check is
made again on whole tracks); every other track is built whole. A rebuild plans every track's
window on the calling thread, which holds the project lock, then builds the windows together in
the worker pool (up to `cpu_budget()` windows at once), and each window's own two resamples (the
cut's reach and the track's tail) run side by side, so at most `min(tracks, cpu_budget())` x 2
ffmpeg conversions run at once (4 for two tracks at a budget of 2). The windows are built from the resampler's
calibrated warm-up and guard, which are whole resampling periods (`resampler_grid`:
6:1 into 8 kHz and 3:1 into 16 kHz at 48 kHz, 441:80 into 8 kHz and 441:160 into 16 kHz at
44.1 kHz). Any other source rate, a tree the evaluator declines, and a track whose evidence is
already stored take the whole-track build, with no speed-up. The auto-apply of tighten removes
(`RebuiltTimelineRms`) rebuilds whole tracks on every check and gets only the profile definition
below, no speed-up.

With `PODCAST_APPROVE_WINDOW_LOG` on (`1`, `true`, `yes` or `on`), each `approve_edits` call appends one
JSON line to `approve-windows.jsonl` (`edits/approve_window_log.py`, #2884) in the first log folder
(`~/Library/Logs/ShareCut Studio` on a desktop host). A suggested
preview or an edit plan that approves on a copy writes its own line. The line records, for each
cut, the route of every check that decided it (`carried`, `windowed`, `rebuilt`, or `whole` after a
`WindowMiss`; none when the verdict cache answered), for a windowed check its window, reach and a
state key (the digest of `BatchBase.stamp`'s inputs, read from the project the window is built
from; `null` when it cannot be built), and the cut's outcome: `applied`, `held`, `asked`,
`demoted` (left waiting beside a held cut) or `unresolved` (the call raised, or held it with no
report channel). Totals count every check, so a replayed pass counts again, and `held_rate` is
`(held + asked) / cuts`. A call that raises still writes its line, with `error`. It is off by
default: nothing is computed or written, and what Approve decides and produces is the same either
way. The line holds edit ids, a short digest of each track id and the state keys: no paths or
text. The digest is unsalted, so a guessable track id can be recovered from it.

Whichever way the audio is built, every check of a batch reads each track's level profile as it
stood before the batch's cuts (the batch-base profile, `BatchBase`), for approve, the idle warm and
the auto-apply alike. A verdict therefore does not depend on which other cuts of the batch were
applied first. The key carries two things for this: a `semantics` constant
(`verdict_cache.SEMANTICS`), which only separates entries within one process (the store is in
memory, so it matters when the constant changes under a running process, as in tests), and
`base_profile`, a digest of what determines each dialogue track's base profile
(`BatchBase.stamp`; the warm, the approve and the auto-apply all take it from their batch's
`BatchBase`). It is `track_render_hash` of the track (its clips with placement, fades, joins and
mute regions, the recordings' paths and file revisions, envelope, chain and gate), plus the
file revision of each room-tone bed a mute fill reads, the render's crossfade curve, and the
stem's file revision and hash sidecar. It decodes and builds no audio, so a batch whose checks
all hit builds nothing. The same inputs give the same digest, so an unchanged project keeps every
hit. Any change to a track's clips or files, such as a mute, a fade or a replaced file, changes
it, even where the profile would not move; that costs a hit and never a wrong verdict. Files are identified by their stat (device,
inode, size, mtime), as the stem freshness check identifies them, so a rewrite in place that keeps
the size and restores the mtime is not seen by either. A gated lane's stream count comes from a
cached ffprobe, which runs once per file on a cold cache. This is
why the idle warm and the approve differ when pending mutes apply first: approve's base has the
mutes applied and the warm's does not, so the warm's entries are not reused there.
`PODCAST_VERDICT_VERIFY=1` also runs the full check on every hit and fails if it differs; the
approve and cut tests pass in that mode except twelve that count checks (named in
`tests/conftest.py`) and the cache's own tests in `tests/test_verdict_cache.py`,
`tests/test_verdict_cache_downstream.py` and `tests/test_verdict_cache_fuzz.py` (a fixed-seed
cached-versus-cold comparison over random timelines, both reading the batch-base profile), which
set the flags themselves.

When a cut of the batch is held, Approve all runs the pass again for every applied cut whose check
read the held cut as removed: one whose window, the same window the key hashes, holds any part of
it (`verdict_cache.batch_cuts_read`), as well as one right beside it (#2360). An applied cut whose
window misses the held one would get the same verdict without it, so it keeps its verdict. The
pass resumes at the first such cut, from the project as it stood before that cut was applied,
and keeps every cut applied before it (#1958). It keeps that project for the 24 most recently
applied cuts (`_RESUME_MARKS`); a resume further back, or at the pass's first applied cut,
replays the pass from the start. A cut demoted for sitting beside a held one resumes the pass
the same way. The
propose check (`EditService.check_proposed`) is therefore one pass: approving the cuts it leaves
clean holds nothing more. With `PODCAST_VERDICT_VERIFY=1` it runs that second approval and fails
if it holds anything.

### Which fingerprint answers which question

The repo has three kinds of revision check, and they answer different questions (#1946, #1895):

- **File identity** (a stat stamp, `util/fingerprint.py` `file_stamp`: `(dev, ino, size, mtime_ns, ctime_ns)`): "is this the same file I looked at before?" Cheap, no read. Each site keeps the part it always did and builds its own key from it. The extra parts differ on purpose: `ctime_ns` and `ino` catch a replaced file with a restored mtime, and a path in the key keeps shared caches apart.
  - `.revision` `(dev, ino, size, mtime_ns)`: `util/project_state.py` and `engines/decoded_source.py` (plus the sample rate).
  - The whole stamp: `services/document_sync/snapshot_cache.py`, `project/store.py`, `services/document/boundary.py`, `services/collaboration/review_versions.py`, `engines/alignment_audit.py` and the premix a published mix was verified against (`services/collaboration/frozen_view.py`, carried there by `review.py` and `listen_link.py`).
  - `.content` `(size, mtime_ns)`: `util/batch_scope.py`, `util/model_manifest.py`, the sync poll meta, the golden-ear fingerprint, the waveform pyramid key and watch signature, transcript and prosody reuse (the stored audio size and mtime), the gate-fill media check (`engines/gate_fill.py`: the stored media size and mtime and the fill file's own size and mtime in its render-hash payload) and the media identity in the `play_audit` hashes.
  - Mtime alone: the play-cache keys `path:mtime_ns` (`mtime_ns_if_file`) and the prosody profile ordering.
  - A few readers keep their own `stat` on purpose, because their keys carry other parts or compare against a stored value (pinned in `tests/test_fingerprint.py`).
- **Render inputs** (the `.hash` beside `artifacts/tracks/<id>.wav`, `premix.wav` and `mastered.wav`): "were these bytes built from the project as it is now?" It names the project snapshot and render parameters, not the file, and is written after the `os.replace` so it only ever names the bytes beside it (#356).
- **Content** (the proxy-variant hashes in `services/media/proxy_variants.py`): "is this the same audio?", independent of where or when it was written.

Do not substitute one for another: a stat stamp cannot say a stem is stale against an edit, and a `.hash` cannot say a file was replaced behind the render lock.

### Room-tone levels

With the default `tighten.filler_pad_mode: room_tone`, the first pad or mute fill on a track streams its source audio once at 16 kHz into 10 ms frame levels (`engines/room_tone.py`; inside a batch that already decoded the file at 16 kHz, it reads that decode instead), cached in-process per file version. Each pick then reads one window of the length it needs and runs Silero on it (an error from Silero rejects that window, so a failing detector leaves the fill silent). On the lab tape's three 28-minute tracks the level pass takes about 1.2 s per track, nearly all of it `ffmpeg` decode (8 kHz decodes no faster). Approving every proposal took 5.5 s (ripple, 26 edits) and 4.5 s (mute, 54) against 3.7 s and 1.8 s for the word-gap sampler it replaced. The level pass (3.6 s for three tracks) is most of that; the picks themselves cost less than the old per-window reads. `filler_pad_mode: silence` reads nothing.

A track's room-tone pool (`room_tone_pools/` under the project's artifacts) is keyed by the recording's absolute path and file version (device and inode included), so a project that is saved as, moved, packaged as `.sharecut` or cloned has none under its new key and every pad picks live. Measured numbers are in the PR that added the recording. The pick logic, the key and the record format are unchanged, and a pool recorded for a moved project equals a fresh import's. A project's tracks are recorded side by side (ingest, the pipeline's ensure step and the background thread): every dialogue recording's floor is measured once, together, and then each track's pool is picked from the cached floors, so the wait is the slowest track's, not the sum (the floor cache holds 8 recordings; with more dialogue tracks some floors are measured again, as before). The pools are the ones recorded one track at a time.

Recording.

When the host starts serving a project (`--project` at startup, or a project opened in Studio: `set_served_project`, which `GET /api/document/state` reaches through the pin), `engines.room_tone.schedule_room_tone_pools` queues, once per recording, the missing pools of the dialogue tracks that have media: one low-priority daemon thread records them side by side from its own deep copy of the project, taken under `project_state_lock` (the thread never reads the live project), and the pool recording does not hold the route (opening the project to schedule it does). Nothing is queued for a project whose workspace directory is not absolute, when the project lock stays busy for 2 s, or when preparation or thread startup raises an ordinary exception (the next call tries again). A failure during claim registration, snapshotting, project-lock release or thread construction releases only that call's pending claims. `KeyboardInterrupt` and `SystemExit` during preparation propagate after cleanup, so a later call can retry. This cleanup contract ends before `Thread.start()`, where an interruption does not establish whether the worker started. A pool that cannot be recorded (no voice detector, unreadable recording) is not queued again for 5 minutes (the idle warms and the import step still try it when they run). Ingest (`add_track`, `set_track_media`) queues through the same call. The host's idle preview warm and the verdict warm (`warm_pending_checks`) record a missing pool themselves and wait for a recording that is under way before they render or check, so previews and verdicts use the pool picks Approve will use. After a successful Approve, `EditService.approve` queues the pools too, for a process that never loaded the project through the host (MCP, CLI): that Approve picked without the pool and the next batch reads it. An Approve that raises queues nothing and writes no pool record. A CLI command is one process whose pool thread is a daemon and ends with it: a project used only from one-shot CLI commands usually keeps picking live; the host and the MCP server record it.

Batch visibility. Inside a batch scope `read_room_tone_pool` returns its first answer, None included, and `room_tone_pool_digest` follows it. A pool that lands while an Approve, a warm or a preview render runs is first used by the next batch, so each track's picks are the same all through one batch; with several tracks lacking a pool, a track first read after another track's pool landed can start pooled while the other stayed live.

One-time transition. For a project whose pool is new, the room-tone fill of its pads changes once, from live to pooled picks, and equals a fresh import's (the clips digest changes once). An Approve that runs while the pool is still being recorded picks live, as before. A fill sample a user auditioned before then can differ from the one the next Approve writes.

### Conservative bleed planning cost

The first acoustic gate plan decodes selected source evidence. Owner activity uses streamed RMS batches, and interval indexes restrict protection and output envelopes to relevant spans. Up to 16 immutable plans are reused while selected media revisions, transcript metadata, placements, and policy remain unchanged. Owner and peer media revisions include device, inode, size, and nanosecond mtime, so an atomic replacement invalidates evidence even when size and mtime are preserved. The cache holds serialized metadata and plans, not decoded PCM. An uncached short audition can still require whole-source evidence; reuse avoids repeating that work for later windows.

Gate-overreach reports separate noise and transcript components when both gates exist on one track. Noise-gate tuning uses the noise component only. A gated Refresh reconciles against current evidence before transcript gating and retains a fresh status only if the rendered audio fingerprint still matches the measured state. Reconciliation reuses a verified fresh ungated stem; a stale stem or a track with transcript gating requires a fresh render without the transcript gate.

Cut approval builds its chain-track RMS evidence (`engines/track_evidence.py`, #1958) once per distinct track state while any batch runs: the store is shared by batches running at once, such as an Approve all and the background warm of its checks. `build_track_rms_caches(unprocessed=True)` plans every chain track on the caller's thread in track order, then evaluates the trees the batch store lacks in a pool of at most `MAX_EVALUATORS` (4) threads, each worker inside the caller's batch scope. The pool is also capped at the machine's core count. A track's two decode rates (`edits/audio_cache.decode_track`) run two at a time. A track whose evaluation fails falls back alone and is read last, as before. An error the fallback does not catch surfaces after all the trees are evaluated. A single missing tree is evaluated on the caller's thread.

## Refusals

A step or edit that refuses its input raises a coded refusal (`util/coded_error.py`), not a bare `ValueError`: `fill_gate_holes` and the other analysis steps refuse a bad config value with `pipeline_config_value_invalid`, and the audition context refuses an unknown detail level with `invalid_detail`. The message names what was refused and what to do next; CLI, MCP and the Studio toast all show it with its code (#1810, [contributing.md § Errors](contributing.md)).
