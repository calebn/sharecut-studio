# Multitrack ingest and alignment

Raw recordings often arrive as **several files** in one folder. The episode workspace should end up with **one dialogue track per speaker** (typically two tracks total).

CLI and MCP ingest commands call `IngestService` through the public
`podcast_mcp.services.media` facade. The implementation lives in
`services/media/ingest.py`; recorder-folder scanning remains in `ingest/`.

**Remote recordings:** each file has its own **start/stop** and **duration**. Ingest maps them to one **session timeline** — not the same file timestamp on every recorder.

**Two clocks:** transcript word times stay in each track's **source-media seconds**; the edited/deliverable audio runs on **timeline seconds**. `timeline.clips` bridge the two and `engines/session_timeline.py` (`SessionTimeline`) is the only place that maps between them. See [episode-format-v2.md § Timebase invariant](episode-format-v2.md#timebase-invariant).

**Agent workflow:** `.agents/skills/podcast-align-audio/SKILL.md` (pipeline `align_tracks` + gate, or pre-pipeline suggest → verify → listen). Session-clock background: `.agents/skills/podcast-ingest-align/SKILL.md`.

Alignment windows and consolidated WAVs read the **first audio stream** of a source file, the stream the render plays (#2110); re-run ingest and align on a project made before that with a multi-stream source.

`ingest consolidate` extracts **one WAV per listed source file** under each speaker (extras are kept as whole-file clips with `source_id`, not ignored). It does not mix multiple mics into one stem.

## Pipeline conversation align

Local retained-bleed alignment addresses a different problem from conversation
placement: a remote speaker can be present on another mic with a network delay
even after the recorders share a conversation clock. The transcript gate mutes or turns down such
a copy wherever the remote speaker's own track is talking (#945).
Where the gate must retain mixed audio, the planner may isolate and move one complete
direct-source phrase inside the requested region. It preserves the mixed lane,
requires quiet source slack on both ends, and rejects drift, conflicting peer
delays, or weak evidence. Mix-muted direct or retained lanes are skipped. Quiet destination overlap is
trimmed inside the affected region, without removing retained-word coverage.
On a timed clip, the foreign-word guard checks the source pieces that play in the phrase.
Saved local timing choices hold a correction when the seed plays material covered by the choice.
Existing manual recorder placement and saved local
manual/declined decisions are honored. Bypassing a recorder lock requires an
explicit scoped request and records override provenance; saved local choices
still take precedence. This does not move the whole lane or stretch voiced audio. A blended crossfade whose right clip starts before the left clip ends keeps the declared clock and is gated. A gate plan with no attenuation spans and an `unsupported_` or `unavailable_` reason is logged as a warning.
Per-clip recorder locks remain attached to surviving same-source material after
ordinary splits, quiet trimming, and scoped corrections. Phrase selection and
retained-word checks use the selected recording's transcript. Conflicting batch
footprints abstain; missing or unmatched direct phrases remain explicitly unresolved.
Local evidence decodes only its lag and shifted-null context. Projects using the
renderer's implicit full-media fallback can still apply bleed mute; local retiming
reports `unsupported_implicit_timeline_alignment` until explicit clips exist.
Reciprocal corrections and corrections that move any stationary retained-copy
reference in the same region abstain together. Unsupported measured interior
probes also abstain; three agreeing survivors cannot authorize unresolved portions
of a whole phrase. Equivalent primary/explicit references to the same recording
retain saved local choices through source pinning and reopening.

After `transcribe_tracks`, the default-on **`align_tracks`** step places dialogue clips on one session clock (bleed phrase Δt, else own-speech/VAD gaps; N speakers). **`require_align_accept`** gates later steps until listen/`podcast align done` (or unattended waive; never for moves above `align.large_move_sec`). Equal-length and manifest-pinned stems are locked (`hold`/`manual`) unless `align.realign`. Uncheck Align in the Pipeline pane when files are not one conversation. The accept sign-off (`setup.sign_offs.align` in the project) is a `edits/review_gate.ReviewGate` (`ALIGN_GATE` in `edits/align_accept_status.py`), the same gate transcript refine uses; the align module adds only the plan-digest, accepted-drift and unattended-findings policy. See [pipeline.md](pipeline.md) and skill **podcast-align-audio**.

When an existing timing map keeps an estimated move from being applied, the step
lists the clip as kept. The alignment artifact records the plan's offset and the
clip's resulting relative drift for review and export checks.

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

A dialogue track that is added after ripple cuts still plays its whole file in one piece, so one
offset can't keep it with the others: after each cut it would play too late by what was cut.
Before placing the clips, `align_tracks` therefore makes the edit log's cuts on such a track
(`edits/late_recording.py`). It measures the file against the episode as it was recorded, with
every other track whole and its cut words back, and then replays the cuts in order, with the gaps
they left. Time that was put in since, such as for an ad, is put into the track at the same place.
The words in those cuts leave the Script, and the track is added to each cut in the log, so
Restore brings its audio back with everybody else's. A gap gets no room tone on it.

Only a dialogue track that plays its whole file from 0:00 and that no cut in the log names gets
the cuts. It stays in one piece when its place is pinned or unsure, when every other track
carries clock correction, or when no other track has audio at every cut and plays at least 90%
of its file where the log's cuts and the time put in since put it, for example after a passage
was moved. Time counts as put in when everybody plays later from there on and the reference
went on talking or was cut there: put in where its lane is empty, its place is unsure. When the
others all stopped before that place or came in after it, nobody shows whether time was put in or
one voice was dragged, so the track stays in one piece too. After a speaker split, all lanes of one file get the cuts, or none do.

A clip that plays where the reference has none, past its end for example, moves as far as its
lane does for most of the time the two play together. So a drag of that clip alone stays.
A pickup on the reference track has a clock of its own, so it places nobody else's recording.

Restore finds a cut by the seconds of each file beside it. So a lane that a cut in the log holds
stays where it is (`edits/align_settle.py`) when words and pauses place it less than 0.1 s away,
or can't tell. Bleed measures finer and still moves it. So does `align.realign`, except where
Line up can't tell.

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

Equal-length files share one container clock, not one latency. Each recorder track reaches that clock after its own capture and network delay. On the lab Zoom tape, Audra's track trails her bleed on Caleb's mic by 143 ms, so the mix carried an early copy of her voice under the direct one. The last `align_tracks` stage measures each lane's lag behind its own bleed on the other mics, for every ordered pair, from level envelopes in 30 s windows (with a coarse 50 ms sweep up to `±15 s` when no match sits inside `±0.5 s`, still verified by the same 30 s windowed scorer so `> 0.5 s` staggered equal-length stems are recovered without false peaks). It then solves one latency per lane across all pairs (weighted least squares, reference at 0). A `hold` or scored lane moves by its latency (method `bleed_lag`) only when its direct track trails its own copy, which only latency explains, and its pairs agree within `align.bleed_lag_tolerance_sec` (40 ms). A copy that arrives after the direct sound can be a loudspeaker loop or monitoring, so the bleed never moves a lane solved only from later copies, on one pair or several, even with `--realign`; it gets the shift as a proposal. Direction is judged where the lane sits before the run, not at a scorer's planned move. A lane whose pairs conflict, or whose lag drifts erratically or past realistic crystal-oscillator rates (`> 300 ppm`), is flagged in the step summary and left in place; clean linear oscillator drift (`<= 300 ppm` with tight linear residuals) is modeled and solved in least squares (#5629), and a rate that moves a clip past the deadband is written to its timing map as `drift_ppm`, so the clip plays at the reference clock's rate end to end (#5589; [pipeline.md](pipeline.md)). Drift is a trend inside the stretches between sustained steps; a lag that steps and holds for a long stretch is stepped in its silences instead (#1090, #2860). A lane that both steps and drifts gets its offset, its steps and `drift_ppm` from one solve over whole files ([pipeline.md](pipeline.md), Lane clocks). That solve is not used when pairs conflict or a copy could come from a loudspeaker, unless every lane is heard both ways; the placement and flags described here then stand, a stepping and drifting lane gets at most its offset and `drift_ppm`, and the step summary says its steps are not corrected. With small steps (60 ms on an 80 ppm longest file in synthetic calls) it may get neither: nothing follows the drift, and in a call of three or more tracks the summary then usually says `clock drift not corrected: <lane> (<file>) drifts about N ms against the other tracks`; run align again first, and if the note stays, listen at the start, middle and end, split and nudge clips, or replace that file and align again. Where the lane that steps and drifts is not the reference, run 1 gives it its offset and `drift_ppm` only in some sessions, more often in some shapes and at one drift sign than the other; in the others it is left in place, proposed, stepped as develop steps it, or moved with an offset and no rate, the steps note is not always printed, and a placed lane can sit up to about 0.2 s off in the stretches its steps leave uncorrected: listen to it after pauses. In some of these sessions the summary proposes a shift for such a lane as a loudspeaker or monitoring copy (`<lane>: bleed lag -0.38s proposed (a copy arrives ...`) where develop says `bleed lag drifting: <lane> (left in place)`; the placement is the same as develop's, and the cause is the lane's own drift and steps, not a loudspeaker or monitoring path, so listen before applying the proposal: applying it can help, and rarely hurts. With three or more tracks, a longest-file reference that is the one track shared by every unsteady (drifting) pair is replaced by the longest of the others when the first plan flags a lane and the reference is in a stepped pair, and the summary says which file was set aside; steps alone never replace it, and a stepping reference or a tie between stepping lanes gets a summary note instead (only where the lane really drifts; a lane that only steps is never noted or swapped: it is stepped in its silences, flagged where its pairs read `drifting` as in a short session, or given one offset with no steps and no note). A pair of under 10 inlier windows that contradicts its reverse pair (three times its windows or more) is left out of the solve, so it cannot make that lane conflict; a call without real drift or steps is placed identically except where the time-ordered readings end in a conflict on a thin pair. The level readings stand when they flag fewer lanes than the time-ordered ones, or as many while applying a lane those flag (two tracks: any lane they apply), and leave no lane in conflict unless a pair reads stepped; a lane the level solve applies where the time-ordered one flagged it, in a call of three or more tracks, is named in the summary (`<lane>: placed using a measured clock drift; latency jumps after pauses, theirs or the reference's, are not corrected (listen after pauses)`, also added to each moved lane's plan detail), a note that can drop on a re-run; a reference that drifts and steps can be placed with no steps note when no pair reads stepped, and its lanes then sit on or between its levels (up to the step off): A/B them. A `Host` or manifest-pinned track is never replaced, and a swap is dropped when it would flag more lanes than the first plan (a stepping lane can be the new reference). On a re-run the corrected lane keeps its rate on the clip, but its pairs only step and read `drifting` with their measured lag, so a lane that steps and drifts (or lanes placed against a stepping reference, a `Host` or the longest file) can be flagged and left in place, and a lane you nudged off its line is never reported as kept. On the next run it is moved back (after a nudge of more than about half a second sometimes only part of the way, so run align again until it no longer moves), flagged `left in place`, or on two tracks a copy later than the direct sound is proposed; which one happens depends on the session, not on the size of the nudge; the steps note can appear late or drop, and a swapped reference can be lost on a re-run of a drift-and-steps session, after which the lanes placed against the stepping reference sit on or between its levels (up to the step off), and a re-run can move them. When the reference's own clock drifts and another lane steps, the first run or a re-run can place that stepping lane on one of its levels (up to the step off in the other stretches): A/B it. When a `Host` or the longest file drifts and steps, run 1 can move the other lanes onto or between its levels, move one and flag the other, move none (as develop), or, with no `Host`, swap the reference instead; its summary can carry the reference note (`<reference> is the reference and its latency steps are not corrected for the others`), the tie note (`latency steps in a/b are not corrected on a drifting lane ...`), the `placed using a measured clock drift` note, or none, and a re-run can print only `2 moved (...)` with no note. A moved lane can sit up to about the step (0.2 s; 226 ms measured) off the reference's base. Develop flags both lanes in some of these sessions (seeds 7, 11, 12, 1300 at +80 ppm) and moves both without a note in others (1300 at -80 ppm and 840 s, 1303, 8), where the head matches it. A re-run can also set the reference aside where run 1 did not, and move a lane that was correct by a few tens of ms (seed 2604 at +80 ppm, 600 s: run 1 places both lanes as develop does; run 2 sets the longest file aside (and run 3 repeats it), move a lane that sat exactly on the new reference by 24 ms, and re-place the set-aside lane at the new reference's start, 165 ms from where it sat, while the summary says `left in place`; develop leaves both lanes exact and flags them). A re-run can also swap the reference back. Listen to those lanes after pauses. A lane that already carries its rate says so in the flag (`left in place; clock rate ... kept: listen, and nudge only if it sounds off`). Where the measured drift sits near the tolerance or the 20 ppm floor (80 ppm over a 600 s two-recorder session included: the first run can place the lane with no rate, about 11 to 14 ms off on average and up to about 33 ms; a re-run often, but not always, writes it; a 1320 s two-recorder session at -80 ppm (seed 1801) can be placed on run 1 with no rate, as develop places it (55 ms off at the worst of three points), and a re-run writes the rate (80 ppm, 3 ms off), which develop never writes), a session can take either path, and on the drift path it is placed as accurately (mean error within 2 ms of the other path's). With two tracks the steps note names the non-reference lane, the one placed against the reference. A manifest-pinned lane keeps its placement and gets the shift as a proposed `candidate_offset_sec`, or no proposal where the one-latency solve flags the lane. A lane already within `align.bleed_lag_deadband_sec` (20 ms) of its corrected placement does not move, so re-runs are no-ops.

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

One latency is not always enough. Zoom's jitter buffer can re-time a track when its talker resumes after a pause, then ease it back. On the lab tape Audra trails her bleed by 130-150 ms most of the time and by 185-225 ms in the first stretch after several pauses (about 270 ms at the start of 646-660 s). So for a lane the bleed moves or keeps on latency grounds, `align_tracks` also finds where its latency steps, with each step inside one of the lane's own silences. It keeps the lane as one clip and gives it a timing map with a step in each of those silences, so the pieces play at their own latencies, in the same undoable history entry. A step skips or repeats only silence. For this step search the full-band audio there has 30 ms RMS 45 dB under the lane's voice level and every sample peak 35 dB under it (-60 and -50 dBFS on the lab tape; [audio-engineering.md § Detection levels](audio-engineering.md#detection-levels)); on an open mic whose room tone is louder than that, the joint solve of steps and rate takes silence as what stays within 6 dB of the room tone, up to 20 dB under the voice, peaks 10 dB higher (#5589). Such a step can skip or repeat audible room tone, another talker or the lane talker's own very quiet sound. Silence is judged on the full-band audio, because the 8 kHz lag decode hides sibilants. A manifest-pinned, `copy_later` or conflicting lane gets no steps; a drifting lane gets them only from the joint solve of steps and rate (#5589). That solve also checks these steps against the waveforms: it drops them where it reads the lane steady, and the summary marks them `not confirmed by the waveforms` where it cannot read the lane. Bleed is evidence of timing only; it is never used as audio for another speaker.

The rules are relative to each recording (#1090). Steps come from every pair the lane shares with a track on the reference clock, in either direction, not only from the reference mic. Each talk spurt is scored on its own correlation, so a phrase's level relation to its copy, which follows loudness and the room, cannot pull it into a neighbouring piece. A piece needs its lag pinned by its own evidence (its likelihood-ratio interval inside the deadband, counted in the talker's voiced frames), not a fixed frame count, so a short clear phrase is a piece and a lone click is not. A step is judged against the merged pieces either side of it, so two neighbours inside the deadband become one piece instead of forcing the step into the wrong silence, and where the evidence cannot place a step it goes in the widest silence. The step search chooses its step cost per lane by cross-validation on held-out frames of every spurt, the smallest cost whose held-out fit is not measurably worse than the best. Each pair's steady lag is measured on the lane's media, so a re-run finds the same steps, keeps the pieces and their `meta.ingest_alignment` records, and writes no history entry. Thresholds, the artifact fields and the lab numbers are in [pipeline.md § Conversation align](pipeline.md#conversation-align-align_tracks--gate).

A per-track timing map that keeps the lane as one clip and follows lag changes
inside continuous speech is planned in #1089. On the lab tape a lag change inside
one talk spurt (1663.8-1671.1 s) and a lag outside the 100 ms search (646-660 s, and
about 20 ms at 740.4 s) need that timing map.

The renderer plays a clip that carries a timing map (`Clip.timing`, #2858), and `align_tracks` now sets one (#2860). The step sits at the middle of the quiet span plus half its size, in lane source time, or at most 100 ms before the voice resumes when the joint solve of steps and rate placed it (#5589). A negative step skips that much silence, as the old split did. A positive step now leaves a hole, filled with room tone, where the old split replayed the same quiet source: a short audible change in the silence, never in speech. Each piece plays at its own shift, with the declick micro-fade (`inaudible_cuts.micro_fade_ms`, never below 0) at the inner joins and the clip's own fades on its outer edges. A positive step leaves a hole as long as the step, even under 50 ms. The hole is filled with the track's room tone (its recorded bed, else a pooled quiet sample) and is digital silence when the track has neither. The tone is laid out for the whole hole, so a play segment that cuts a hole matches the stem, and a pooled or own-audio tone never replays source that a negative step skips (a recorded bed is not filtered that way). Bleed Restore on a clip with a timing map restores each piece against its own source frame, sample rate and mask clock; a restore region inside one piece renders as that piece rendered as its own clip. A region that spans a join is merged by the Clip model into one parent interval with ramps at its outer edges only. The gate scope is authored per piece. When a late-gate interval crosses a source skip, inspection offers a Restore choice for each playable source fragment. Applying one choice stores that fragment. The aligner checks each clip when building its timing map. On a normal run, a clip trimmed before the end of its source can include quiet spans in its first placement exposed by its source slip when the complete map fits its timeline window. It declines the map for a clip with Bleed Restore regions or one that would need more than 200 timing steps. A render takes at most 200 steps per clip (`timing_map_too_many_steps`).

#### Word starts missing from their own track

After placing the clips, `align_tracks` checks every opening of a speaker's own track whose sound reached another mic first (#1059). Two different things look alike there:

- **A clipped start.** A call app's gate opened partway into the word. The track jumps from the gate straight to the word's level, and the sound just after the opening lines up with the copy on the other mic. Bleed is never used as audio for another speaker, so that start is missing from the mix.
- **A late track.** The word is whole on its own track, with its own attack, but plays late: the sound after the opening lines up with the copy shifted back by about the lead. That is alignment left over (a lane offset align could not solve or did not apply, or a local lag its pieces do not follow), not a clipped start.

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

Only a clipped start is flagged and moved. A late track is neither flagged nor reported: its words are whole, so moving their starts would only hide an alignment error, and this pass cannot measure the lateness reliably. Fixing it is alignment's job: `--realign` or applying a proposed shift for a lane offset, the silence-bounded pieces above (#1090) for a lag that steps, and the planned timing map (#1089) for a lag that changes inside speech.

For a clipped start, `edits/clipped_onsets.py` moves the word's start to where the speaker's own track opens and keeps the start it had in `snapped_from`. A start already at or after the opening is left alone. So is a word a person re-timed (`timing_edited`): the person's start wins, `snapped_from` is cleared by the edit, and the word's open comment is withdrawn on the next run. The word gets its own timeline comment, written by `Align tracks`, from where the missing part reached the other mic to the opening, naming the word, how much is missing and which mic has it. See [timeline-comments.md § Comments from Align tracks](timeline-comments.md#comments-from-align-tracks). The step summary adds `N word starts missing from their own track (see comments)`. The pass also runs when align skips, so a project with fewer than two dialogue lanes has its open comments withdrawn and its moved starts put back.

**Idempotent.** Each run first puts every moved start back on `snapped_from`, judges every word at its original time, and moves only the words it flags again. So the transcript depends only on where the lanes sit now: a default run followed by `--realign` leaves the same words and comments as a fresh `--realign`. Everything is judged before anything changes, so a failure leaves words, comments and clips as they were.

The rule reads the timeline after alignment, from 8 kHz level envelopes: a 30 ms frame every 5 ms, and a 5 ms frame every 1 ms for attacks. Every level threshold is relative to the episode's own measurements, and each fixed number has its reason in `edits/clipped_onsets.py`:

- **Copy path.** An ordered pair whose direct track follows its copy at one lag (consistent or drifting in `bleed_latency.measure_pair`), measured again where the lanes now sit. A scattered pair, or one with no bleed, flags nothing, because without a lag the mic's own speaker cannot be told from the copy. The coupling is the median of mic level less direct level over the frames that measurement counts.
- **Opening.** The speaker's track rises 12 dB (twice the 6 dB margin `measure_pair` needs to call one level over another) over its floor, its 5th-percentile level, after at least 100 ms below it (longer than the gaps between syllables), and stays up for two level frames. Over its first 200 ms (one syllable) it out-levels the mic by 6 dB, the margin `measure_pair` needs to count a frame as copy.
- **Copy onset and lead.** Walking back from the copy of the speaker's speech onset, the mic's run stays within 20 dB of the copy's level, the range a word's soft sounds span under its loudest vowel. Both onsets are read 20 dB under their own level, so a copy that only follows the direct sound never leads it. The walk stops at the speaker's previous sound and at 0.5 s. A copy onset more than `align.bleed_lag_tolerance_sec` (40 ms) before the opening is a lead: a shorter one is the timing error align itself calls aligned, and 40 ms is more than one 30 ms level frame.
- **Content shift.** The speaker's first 400 ms after the opening (two syllables, so one shift wins) is correlated with the mic at every shift from 0 to the lead. The best shift is how late the track plays that sound. It counts only at a correlation of 0.4, the match `envelope_lag` needs to call a lag supported. A late track matches at about the lead, which leaves nothing missing, so this is what keeps a late word from being flagged. The shift itself is not reported: it tells "nothing missing" from "something missing", but on real speech it often locks onto the syllable rhythm and misreads how late a track plays.
- **Attack.** The entry is the track's level over its first 10 ms after it opens, less the word's peak. A voice's own attack takes tens of milliseconds to reach the word's level; a gate opening into a word gets there within one 5 ms frame. The lane's attack profile is the entry at every opening whose copy shows it whole (the copy onset, at the path's lag, does not lead past the tolerance). An opening is abrupt when its entry is over the profile's 95th percentile, so even the hardest natural consonant starts on that lane set the bar. A lane with fewer than 20 whole starts has no profile, so nothing on it is abrupt.
- **Clipped.** The content matches, the opening is abrupt, and the lead less the late shift is still over the tolerance. A gate cut on a late track can be clipped too; only the part past the lateness counts as missing. Any other lead flags nothing.
- **Word.** The first transcript word whose original start is in the speaker's silence before the opening and that runs past it. Word starts are read 250 ms either side, because ASR misplaces them that far on gated tracks. An opening without such a word, such as a laugh, is not flagged.

**What it catches.** The flag is built for precision. In an adversarial synthetic sweep (about 270 recordings: late turns with and without crosstalk, plosive-heavy and fricative-heavy speakers, noisy rooms, gates that clip many openings) no flag was wrong and no late turn was flagged. Recall is limited, and each limit below fails silent, never as a false flag:

- **Cut length.** Over arbitrary turns (6 recordings, 36 cuts per length), a gate cut of 30 ms flagged 0, 60 ms 4, 100 ms 23 and 150 ms 10. In practice a cut has to be about 70-80 ms to flag, not the 40 ms tolerance: the copy onset is read 20 dB under the copy's level, so a 60 ms cut measures as a lead of about 45 ms.
- **A cut that takes the whole first syllable.** When the cut removes all of the word's first syllable, or all but its last few ms, the track opens on the next syllable's own attack, which is not abrupt. These are the most severe clips and they are missed; this is why 150 ms cuts flag less often than 100 ms ones.
- **Few whole starts.** A lane with fewer than 20 whole starts never flags, so a gate that clips almost every opening hides all of its clips.
- **Short clips counted as whole.** A clip whose lead stays within the tolerance (cuts up to about 50-60 ms) counts as a whole start, so a few such abrupt entries raise the lane's bar. In the sweep, with every opening clipped by 0-150 ms, the bar rose from about -19 dB to -4 to -7 dB in 3 of 6 recordings; with every cut between 20 and 60 ms it rose to -4 to 0 dB. That can hide a clip whose entry falls under the raised bar. In the sweep it hid none: counting only starts whose copy does not lead at all kept the bar near -19 dB and flagged exactly the same openings, because the long cuts enter near the word's peak. So the rule keeps the simpler tolerance test.
- **Noisy rooms.** The copy onset must clear the mic's floor by 12 dB while 20 dB under the copy's level, so nothing flags once the copy is less than about 30 dB over the mic's floor. In the sweep, with the copy near -38 dBFS, room tone at -70 dBFS or quieter left recall intact, -65 dBFS flagged 1 of 7, and -60 dBFS or louder flagged nothing.

**Comments on re-runs.** A word's comment id comes from the word (its lane, recording and original start), so a re-run that finds an opening a few ms away keeps the same comment. A re-run updates or withdraws its own open comments that no longer apply, for example after `--realign` shifts the lane. A comment someone resolved, answered or ticked stays as it is, and a run never adds a second comment over a word whose comment was answered. Undecodable audio flags nothing and leaves existing comments and moved starts alone.

Lab evidence (Whisper word times; the guest lane is a gated call track, the host mic carries its copy):

- **Lane shifted** (`--realign`, with the pieces above). Nothing is flagged and no word moves. The guest lane has 16 openings with a copy lead. Each opens with a normal attack, 18-64 dB under the word's peak, against the lane's whole-start bar of 15.6 dB under (95th percentile of 55 whole starts), so none is abrupt. The previous rule flagged 7 of these openings, and the owner heard every one of those words whole. A few of these words do play late on the guest's track; that residual is left to alignment (#1089).
- **Default run.** The manifest pin keeps the guest lane about 140 ms late (the shift is only proposed). Nothing is flagged and no word moves.
- **Re-runs.** A default run followed by `--realign` leaves exactly the words and comments of a fresh `--realign`.
- **Mix.** With every tighten candidate applied (aggressive, review ones included) and the preview rendered, the whole premix is bit-identical to `origin/main`'s.
- The remote speaker flags nothing: their pair with the host mic is scattered.

#### Acoustic confirmation windows

A waveform window confirms a lag only when its correlation peak clears the raw floor (`align.acoustic_min_peak`, `align.large_move_min_peak`) and also stands at least 10 standard deviations above the window's other lags. Both windows are first clipped at 2 robust standard deviations (`ROBUST_CLIP_SIGMA`), as in the cross-speaker search, so a few loud samples cannot carry the peak. Unrelated speech reaches raw peaks of 0.05 to 0.14 by chance, so the raw floor alone moved lanes to chance lags. At the default 8 s window, on 100 unrelated 240 s pairs of fixture speech, no window with a room floor reached 10 (highest 8.3 of 1,813) and 29 of 1,836 windows between gated mics did (highest 25.2), so a chance lag between gated takes is still possible. The median -30 dB bleed window scored 22. The committed lab clips are short (2 to 4 s windows): none of their 96 unrelated track pairs passes both tests, and every clip with audible bleed still confirms (scores 10.7 to 16.2). A small bleed lag that no window confirms is held at 0.

#### Accepting the alignment

An accept covers the current alignment plan as well as clip placement. A new plan, including a held acoustic candidate, needs a fresh review even when clip geometry is unchanged. If every acoustic confirmation window fails to decode, the large move remains an unconfirmed candidate held at identity for review.

## Record-session landing drift

After a live record session, `RecordLandingService` compares each recorded
keeper's sample count to that segment's recording-clock span (join to the
next overlapping file-acked segment or take end). `drift_ms` is that duration
error (`null` when unverified). `|drift_ms| > 50 ms` or a missing
`session_start` sets land JSON `align_fallback` as a **hint** to run pipeline
`align_tracks` after transcribe — land does not invoke it (no transcripts).
`engines.align.gcc_phat_result` remains the shared-source TDOA helper (tests
and later bleed confirm); `gcc_phat_offset` is the "0 on indistinct" wrapper
for those tests only. Independent dry keepers are not two sensors of one
source. Single-participant takes skip the check.
See [recording-session.md § Clock and landing](recording-session.md#clock-and-landing-on-the-timeline).

## Import a recorder export folder

Generic importer for a folder of per-speaker files (Zoom / Riverside / Zencastr / SquadCast *exports you already have locally*). It writes `ingest.yaml` and does **not** copy audio, create tracks, or mint `record` URLs. Vendor-specific folder layouts stay v1.

**Videos** (MP4, MOV, MKV, WebM, M4V) count for their sound in a folder without audio files: each becomes a speaker. Beside audio files a video is taken for somebody's camera and is left out with a warning, so nobody comes in twice. For someone who has no audio file there, name the person of the video: `--speaker "Ben.mp4=Ben"` (`Ben=Ben` does too while no audio file is called `Ben`). A video without sound, or one that can't be read or couldn't be checked in time, is left out with a warning that says which. One whose header has no length, as a browser or a crashed recorder leaves it, is measured by reading its sound. `suggest`, `report` and `consolidate` listen to the sound as the track gets it: the main sound track, with silence where the file has none. `consolidate` writes it into `raw/` once and moves it into place, or cuts the part that `--extract-start` asks for out of it. `suggest` and `report` write only what they listen to (mono, 8 kHz, 24 bit, up to the last window they can reach) to the folder for temporary files, and name that folder when its disk is full. A `consolidate` that fails removes the files that it made. Only the sound is used here. To bring the picture in too, add the files in Video, Cameras as a **New person** ([video editing](video-editing.md#a-new-person-from-a-camera-file)).

```bash
podcast ingest import "/path/to/export" --out ingest.yaml
# optional: --speaker audioJohnSmith….m4a="John Smith" --dry-run --json
# two takes of one mic (a restarted recording): give both files the same label,
#   --speaker take1.wav="Vicky" --speaker take2.wav="Vicky"
# and ingest.yaml gets one speaker with both `sources`, in file order. Only
# explicit --speaker labels merge; labels the scan derives that collide still
# get a numeric suffix ("Host", "Host 2").
```

MCP: `ingest_import_folder_tool`. Then continue with suggest → consolidate → verify (or pipeline `align_tracks`) as below.

**Label rules** (filename only; conservative): strip extension, vendor/noise tokens (`audio`, `track`, `recording`, `raw`, `wav`, dates `YYYY-MM-DD`, long digit runs, GUID-like ids, `zoom` / `riverside` / `zencastr` / `squadcast`), split on `_` `-` `.` and camelCase, title-case the remainder. Role words such as `host` / `guest` are **kept** (`host-caleb.wav` → `Host Caleb`). Empty remainder → `speaker_{n}`. `consolidate` makes track ids of the names. Names that give the same id, as those without Latin letters do, get a number: `speaker`, `speaker_2`.

Examples: `audioJohnSmith11234567890.m4a` → `John Smith`; `Jane_Doe-track-2026-01-02.wav` → `Jane Doe`.

**Vendor hint** (`zoom` | `riverside` | `zencastr` | `squadcast` | `unknown`) is informational from filename/folder tokens only — no layout assumptions. Only **top-level** files in the folder are scanned (no subfolders). Mix-named files (`mix`, `combined` as filename tokens; e.g. `session_mix.wav`, not substring `remix`) are skipped unless they are the only audio. Warnings cover duplicate labels, a much shorter file, mono vs stereo mix, sample-rate mismatch, and more than 8 files. Default bounds: 32 files and 12 hours of probed duration. A child symlink that resolves outside the folder is refused where its sound would be used, and listed as skipped where the file is left out anyway.

Home → “Import recorder folder” GUI is a follow-up.

Home's Import and drop (`ingestIntoNewProject` in `gui/web/src/ingest/ingestFiles.ts`) add each file as a track of a new episode, stop at the first failure, and report how many files were added.

`podcast episode add-track --file Ava.mp4`, MCP `track_add` and `track_set_media_tool` take a video file for its sound (`services/media/video_sound_file.py`). The sound is written to `raw/` as a WAV that starts where the video starts, decoded once, at the file's own sample rate. The video itself is not copied. The result says which of several sound tracks was used, and whether the sound stops early or has damaged parts. The `SetTrackMedia` command holds the project while it runs, so it takes a file of `raw/` as it is, also a video. In the browser a dropped video is not uploaded: a message says to add it in Video, Cameras, with a button that opens it. On Home it is said once the new episode is open, if audio was dropped with it.

A balanced microphone on a stereo input records its voice twice, the second time upside down. On headphones that sounds hollow. On one speaker, and in every mono read (the transcript, levels, Strip silence), the voice is gone. `engines/opposite_sides.py` finds such a file when it is imported in the browser, with `add-track`, `track_add` or `track_set_media_tool`: in the range of a voice, mono is at least 10 dB quieter than the louder side in nearly every loud half second, and the two sides keep one ratio. `raw/` then gets the louder side alone, as a FLAC, or as a float WAV where the file decodes to float, as an MP3 does. The result says so, and the file on your computer stays as it is. A damaged part becomes silence, so everything after it stays in its place. A track that is in the project already, a folder ingest and the sound of a video keep both sides.

The single-track import commands `podcast episode add-track` and MCP `track_add` accept Unicode track labels and speaker names. If a name contains a character the project cannot save as UTF-8, ShareCut asks for corrected text before copying audio into `raw/`. The project, existing media, and history stay as they were. Correct the field or omit it to use the track ID, then retry.

Empty-track creation and track metadata edits apply the same check to labels and speaker names. The host tools return `invalid_request` for this refusal.

## Workflow

1. Put raw files in a folder (e.g. `Audio Files/`), or run **`podcast ingest import DIR`** to draft `ingest.yaml` from filenames.
2. Review speaker labels (and `session.reference_speaker`, which must name one of the speakers); a file that can't be read as audio is left out with a warning; override with `--speaker file=Name` if needed.
3. **`podcast ingest suggest`** — VAD sweep for `session_start_in_file_sec` (+ optional waveform PNGs). stdout is JSON; its `yaml_snippet`, the fragment to merge into the manifest, is also printed on stderr. With `--out FILE` the JSON goes to the file and the fragment to stdout.
4. Merge suggested offsets into `ingest.yaml`.
5. **`podcast ingest consolidate`** — extract `raw/{speaker}.wav` (+ `_srcN` for extras) and register tracks/clips. A run never writes over a file or takes a name a source holds, also not an earlier consolidate's; it uses `{speaker}_2.wav` and on instead, so Undo and snapshots still play the earlier audio. When the project can't be saved, the files of that run go again. The tracks of the run replace all tracks of the episode, and a warning names the others that it removed, such as music. Without `--extract-start` the WAV stays whole and the primary clip is **placed** on the session clock (see Placement below). `--extract-start` alone trims from that session time to the end of the file; with `--extract-duration` it trims a window. An `--extract-start` that maps past the end of a speaker's primary file fails with an error naming the speaker and the file duration. Trimmed extracts are not re-placed. Short recordings are fine with default flags: a correlation window past EOF scores peak 0 and falls back to the session-start offset.
6. **`podcast ingest verify`** — VAD overlap audit on consolidated tracks, read through each track's clips (timeline clock).
7. **`podcast play --compare`** — hear each dialogue track then premix on the same window.
8. Or run the **pipeline** (transcribe → align_tracks → …) and clear the align gate.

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
| `--diag-dir` | workspace `artifacts/alignment` | Output directory for PNGs. A coding agent may name only a new or empty one, here, in `ingest verify` and in the MCP tools' `diag_dir` |

Suggest sweeps **each** non-reference guest independently. Cost is O(guests × sweep). Narrow `--sweep-max` / `--sweep-step` for interactive packs.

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
| Session clock | `session_start_in_file_sec` | `session_start_in_file_sec` in the manifest, else 0; `ingest suggest` sweeps candidates. No speech-onset guess: two speakers' first words are not one event (#1533) |
| Content fine-tune | `content_align_sec` / `session_offset_sec` | VAD turn-taking; optional transcript anchors |
| Trim | — | `file_trim = session_start + extract_start - content_align` |
| Placement | clip `source_start` / `timeline_start` | Whole-file (untrimmed) consolidate: `edits/ingest_placement.place_ingest_sources` (`offset_to_clip_geometry(content_align - session_start)`) so session t=0 is timeline 0 for every speaker; the raw WAV stays whole (non-destructive). Only the primary clip is placed; extra clips follow sequentially. `ingest consolidate` warns when a multi-source speaker's primary clip is placed, since the extras carry no session offset of their own. A lead-in longer than the primary file skips placement and `ingest consolidate` prints a `Warning:` line on stderr. Trimmed extracts (`--extract-start`, with or without `--extract-duration`) are not re-placed. Pipeline `align_tracks` rebases every guest offset (including a held offset of 0) onto the reference clip's placement, so a reference lead-in survives re-alignment. `manual` clips keep their placement; `hold` clips keep established placement, including a prior guest nudge or a recorded identity placement after a reference change. A first-time identity `hold` without an established placement is rebased onto the reference lead-in once. A timed clip whose source range still covers the whole file keeps its physical end at a positive base shift; `unconfirmed_hold` guests are rebased like `weak_hold`. A split, trimmed or rippled track is not re-placed as a whole file (a head-trimmed clip at timeline 0 counts as trimmed unless its shift still matches the recorded `meta.ingest_alignment` lead-in): each clip keeps its timeline window and only its source range slips by the offset delta, so blades and ripples stay lined up; a track where the delta would leave a clip with no audio, or would stack two same-source clips on the timeline, is left unchanged with a `skipped_reason` on its plans (see [pipeline.md § Conversation align](pipeline.md#conversation-align-align_tracks--gate), #520). |

Cross-speaker correlation uses `session.reference_speaker` as the reference (not the first-listed file).
Its bounded WAV windows accept 8-, 16-, 24-, and 32-bit integer PCM, normalize
by the source width, and average channels in float64 before resampling. The
recording keeper format remains 16-bit PCM.

For an `audio` speaker, `cross_speaker_offsets_sec` printed by `ingest
consolidate` is the raw estimator lag: positive means the guest content is
later in its source file. When that audio result is applied to a project,
ingest converts it to the session-clock placement shift (`content_align_sec`),
which has the opposite sign. Manifest and transcript offsets already use the
session-clock sign and are applied unchanged.

The audio lag comes from one search over every lag up to ±180 s that the two windows
can overlap (±90 s, about 1.4 million lags, for the default 90 s window; a lag longer
than the window cannot be found), so a chance match is easy to find. Both windows are
first clipped at 2 robust standard deviations (`ROBUST_CLIP_SIGMA`, from the median
absolute sample that is not digital silence): unclipped, one click or bump that lands in
both tracks carries the whole peak, and unrelated real speech peaked at z 30 to 65. The
lag is used only when its clipped peak stands at least 10 standard deviations above the
other lags (`CROSS_SPEAKER_MIN_PEAK_Z`) with at least 60 s of live audio, not digital
silence, in both windows (`CROSS_SPEAKER_MIN_LIVE_SEC`, counted in 10 ms frames that are
mostly not exact zeros, so the zero crossings and quiet floor of integer PCM count as
live). When the first window cannot confirm a lag (a speaker who joins at 180 s, or a
long pause), the windows that follow are tried in turn, up to 8 more
(`CROSS_SPEAKER_EXTRA_WINDOWS`) or until a file ends, and a lag from them is used only
when two of them confirm it within 20 ms (`CROSS_SPEAKER_AGREE_SEC`), since each extra
window is another chance for unrelated tracks to clear the bar: across 120 unrelated
900 s speech pairs (over the floor and gated, half with one side silent for its first
180 s) none took a lag. The report row then gives `correlation_window_shift_sec`, and its
VAD overlap is read in that window. Otherwise the speaker is held at 0 with
`align_method: audio_rejected`. Only speakers that the manifest and transcripts leave
unplaced are correlated. The old rule took any raw peak of 0.05.
Measured with `uv run python scripts/benchmark_cross_speaker_offsets.py --windows W
--trials 60 --null-trials 360` (tracks built from the lab's mic clips and LibriSpeech,
the two sides from disjoint takes, pauses over a -60 dBFS floor; bleed 20 to 300 ms late
through a small room, its window starting up to a third later in the session):

| Window | Unrelated pairs given a lag, old / new | Bleed found, -20 dB | -30 dB | -40 dB |
|---|---|---|---|---|
| 60 s | 18% / 0 | 68–97% / 100% | 3–13% / 100% | 0 / 92–95% |
| 90 s | 7% / 0 | 70–100% / 100% | 0–2% / 100% | 0 / 97–100% |
| 120 s | 2% / 0 | 48–100% / 100% | 0–2% / 100% | 0 / 98–100% |

Bleed cells are old / new; the new rule took no wrong lag, the old one up to 20%. With
60 to 120 s live none of the 1,080 unrelated pairs reached 9 (highest 8.6). Chance peaks
grow as live audio shrinks: at 45 s, 2 of 360 reached 9 and one 10.1, and gated tracks
(pauses as digital silence, so 2 to 33 s live in a 45 s window) reached 12.8. The
benchmark's speech pools run out at about 48 s live on a gated track, so it measures no
gated pair over the floor: a gated mic gets an audio lag only from a window holding 60 s
of its speech, so give `ingest consolidate` and `ingest report` a longer
`--analysis-duration` (a mic that speaks a third of the time needs about 180 s). Under
the old rule gated pairs took a wrong lag in 2% to 28% of trials. The lab's one same-room
pair (`lana_uh_cluster`, Audra and Caleb) scores 14.3 at its 157 ms lag but is 25 s long.
Not modelled: codecs, a remote call's network echo and music beds. A long WAV window is
read in several reads (one read stops at 16 MiB, 29 s of 96 kHz 24-bit stereo), and a
window past the file's end stops there, and a recording that ends before the window is
skipped, without an ffmpeg run. The rows
of `ingest report` carry `correlation_peak`, `peak_z` and `correlation_live_sec`, and an
audio lag under z 12 (`CLEAR_AUDIO_PEAK_Z`) is reported at medium confidence at best
(#5589). A speaker whose first source has no audio to align (under 12 bytes, or a WAV
empty or cut off before its first whole frame) is marked `no_audio` in `ingest report`,
which reports low confidence for any guest whose own or reference file has none, and
`ingest suggest` refuses with `ingest_source_has_no_audio`, naming each such speaker and
file. A cut-off compressed file is refused earlier, as `invalid_audio`.

**Primary score:** `simultaneous_speech_sec` (VAD overlap). **Secondary:** correlation peak, anchor match, drift between two windows (`drift_warning` in suggest output).

The VAD reads each window in one decode per 30 s block and frames it into 0.25 s chunks in numpy (`vad_speech_intervals`), not one ffmpeg process per chunk (#1546): a 90 s window of a compressed file takes seconds, not tens of seconds, and gives the same intervals, so a longer analysis window is affordable.

**Do not** use transcript word overlap alone to confirm sync on bleed-heavy tracks.

Waveform PNGs under `artifacts/alignment/` (`showwavespic` via ffmpeg) show whether energy peaks line up vertically.

## v2 project fields written by consolidate

- **`sources`** — the raw files per speaker (normally one; several takes of one mic are allowed)
- **`timeline.tracks`** / **`timeline.clips`** — one dialogue track per speaker; untrimmed clips carry the session placement (`source_start`, `timeline_start`)
- **`meta.ingest_alignment`** — per-speaker (or `track_id:clip_id` when a speaker has several whole-file clips or another dialogue track shares the speaker label; ingest and align share `ingest_alignment_meta_key`) `session_start_in_file_sec`, `content_align_sec`, `align_method`; the placement shift is `content_align_sec - session_start_in_file_sec` (`SpeakerIngestAlignment.source_to_timeline_shift_sec`)

## Ingest MCP tools

| Tool | Purpose |
|------|---------|
| `ingest_import_folder_tool` | Draft `ingest.yaml` from a recorder folder |
| `ingest_suggest_alignment_tool` | Pre-consolidate suggest |
| `ingest_verify_alignment_tool` | Post-consolidate verify |
| `play_compare_tool` | Sequential compare audition |
| `play_audio_tool` (`compare=true`) | Compare via play |

## Limitations (v1)

- Single global offset per **file** (split pieces share it; not piecewise drift inside one file).
- `suggest` sweeps **every** non-reference speaker vs the reference and writes
  `session_start_in_file_sec` for each into `yaml_snippet` /
  `recommended_session_starts`. Candidate list / drift / default waveforms still
  highlight the **first** non-reference guest (backward-compatible shape).
- Weak correlation / missing anchors: rely on VAD + listening.
- Pipeline `align_tracks` prefers consistent bleed n-grams, then own-speech gaps;
  equal-duration stems and manifest-pinned offsets are locked at their placement
  (`hold` / `manual`); `align.realign` (or `pipeline run --realign`) re-scores them.

## Track topology (combined call recordings)

Four kinds of track pair look alike at import and need different handling. `engines/track_topology.py` (`classify_pair_topology`) tells them apart from levels alone, so a codec copy with a scrambled phase still counts:

| Kind | What it is | Handling |
| --- | --- | --- |
| `independent` | No steady copy of the peer found: isolated mics, or bleed too faint or smeared to follow | No topology action; de-bleed still runs its own detection |
| `bleed` | The peer leaks in well under the track's own voice | De-bleed removes it automatically |
| `contains_peer` | The track carries every word of the peer about as loud as its own voice, as a call's combined recording does beside a clean local mic | Not bleed: swap in the solo file, or extract with the peer track |
| `duplicate` | Each track contains the other: an accidental mixdown copy, or a combined recording whose own speaker never talks | Keep one |

The peer counts as talking on a 20 ms frame where its track sits within 25 dB of its own voice level and the track does not lead it by 9 dB or more, each against its own voice. That keeps the track's own voice, bleeding into the peer's mic, from counting as the peer. On those frames the track's level is compared with the peer's at the de-bleed coupling lag; a level that stays within 4 dB of a constant offset on 55% of them means the track carries the peer. The offset gives the peer's level inside this track against the track's own voice, read where the track's speaker leads (each voice as the 90th percentile of its voiced frames). At -5 dB or louder, with the peer never talking while the track sits at its room floor (10% slack for dropouts), the track contains its peer; quieter, it is bleed. A copy at voice level that misses more words than that is `unknown`, because only bleed is cleaned automatically. The boundary sits between the loudest bleed (-6 dB) and the quietest combined recording (-3 dB) that #5693 expects; levels read within about 1 dB of true on synthetic pairs, so a real recording near either edge can land either way.

Once one track contains its peer, the other side is read again on only the peer's words that copy cannot explain (the peer at least 9 dB over the copy at every neighbouring 20 ms alignment), since a combined file holds the clean speaker's own words at their own level. The pair's coupling lag mostly describes that copy, so the lag is searched again (up to 500 ms) on those words; it counts only if it tracks clearly better than a typical lag. The clean mic then reads `independent` or `bleed` (with its own bleed lag), or `unknown` when the remote speaker says too little to measure. When both tracks read as containing the other, the one that misses more of the other's words is the clean side: a word counts as missed when the track holds it 9 dB or more under where its copy of the peer sits, for 100 ms or longer. With under 0.3 s missed on either side the pair is a `duplicate`. The track's own voice level is read only on leads of 100 ms or longer, so codec level swings on a copy never pass for a voice. Every level is relative to the track's own levels, so recording gain (J1, -12/-24 dB) moves nothing. A peer with under 3 s of voice, or a silent track, gives `unknown`.

Known limits: a combined recording whose level control drifts by 5 dB or more, or carries the peer more than about 8 dB over the owner's voice, stops tracking. Two mics bleeding into each other louder than about -10 dB both ways, or one loud bleed direction, can hide the other direction; a combined track beside a mic with the remote voice only about 10 dB down can read as a `duplicate`. When both people send the call's mix, either side can read as the container and the other `unknown`. A copy with long dropouts reads as a clean mic beside the full copy. Bleed in the mic beside a combined track can read up to about 4 dB louder than it is. Faint codec bleed (-24 dB and under) and short reverberant bleed often read `independent`.

### Topology report (`track_topology_tool`, `podcast bleed topology`)

`TrackTopologyService` runs the classifier on raw timeline audio (8 kHz, no stems needed, nothing changed) over every pair of dialogue tracks that hold audio, and lists each pair both ways in `pairs` (schema `track_topology.v1`). Without an end time it reads at most the first 30 minutes and says so (`window.truncated`). Clean mics and bleed stop there: de-bleed handles them. A track that contains its peer, and each duplicate pair, also becomes a `finding` with a plain message and the ways to fix it, recommended first:

| Finding | Actions |
| --- | --- |
| `combined_call_recording` | **Replace with solo file** (`track_set_media_tool`, host only), or **Extract automatically using** the peer (`debleed_tracks_tool`; de-bleed already takes a combined copy about 30 dB down outside crosstalk, and some of the peer's voice can remain where both talk at once) |
| `duplicate` | **Replace with solo files**, or **Mute** one copy (`track_set_mute_tool`) |

Each finding carries a timeline preview of its track (`engines/topology_preview.py`): the ten seconds holding the most of whichever voice talks less, given at least 2 s of each, the earliest of equal spots, started in a pause up to 1 s earlier when one keeps nearly as much (within 0.5 s). The peer's speaker talks where the clean peer track sits 12 dB over its room (shifted by the reported lag) and the track does not lead it by 9 dB or more, each against its own voice (so the owner echoing into the clean mic does not count), and the track's own speaker where the track does while the peer is quiet (100 ms margin each side); runs under 100 ms do not count. When no ten seconds hold both, two five-second clips stand in, one per voice (`peer`, then `own`), each left out with under 1 s of its voice. Two clips on one span (a recording under about 5 s) become one. A duplicate's preview is the ten seconds with the most talking. With fewer than two dialogue tracks nothing is decoded.

The Prepare stage (`gui/web/src/stages/prepare/TopologyCard.tsx` and `track.extractBleed`) surfaces cards from this report for `combined_call_recording`, `duplicate`, and loud `bleed` (`peer_level_db >= -15`) with decision-preview playback and Replace / Extract / Mute actions; `independent`, `unknown`, and quieter bleed stay hidden. Case 4 (a multi-speaker track with no reference peer) remains open.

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

A room mic or a phone recorder puts several people on one file. `podcast speaker split`
(`SpeakerService.split_speakers`; MCP `speaker_split_tool`, see **Agents** below) turns that lane into one
lane per speaker, so each can be levelled, EQ'd and processed like a multitrack
episode (#1095). ShareCut Studio runs the same service from Prepare's **Getting ready**
section (on a phone, the entry after Sources), every unsplit Source card (**Split speakers**), the track inspector, or
Commands and shortcuts (**Split speakers…**, below).

```bash
podcast speaker split --project P --track room --speakers 3 --dry-run
podcast speaker split --project P --track room \
  --enroll "Caleb=37.6:47.6" --enroll "Audra=428.5:434.1" --enroll "Lana=270.7:278.3" --apply
podcast speaker split --project P --track room --speakers 2 --crosstalk lane --apply
```

**Agents.** `speaker_split_tool`'s apply submits `SplitSpeakers`, which waits for the host by default (`pending_host_approval`) and applies at once at agent review `off`. The speakers are heard before the item is held; the approval splits with those turns and refuses a track whose recording changed. The dry run returns `plan_token` (null on a read-only project); passing it back splits with exactly the voices heard. The CLI and Studio split at once as the host; from a coding agent's terminal at agent review `required`, the CLI apply waits for the host too.

**Input.** The speaker count is required: from the call, or the one the user saved with
`set-speaker-count`. It is never inferred from the track count. `--enroll NAME=START:END`
(source seconds, repeatable) names a few seconds of only that speaker and seeds that
speaker's cluster. Enrolling some speakers and not others works: the rest are clustered
and numbered by when each first talks. `--name` (repeatable) sets every name and must
include each enrolled name. With no enrollment, the names go to the voices in the order
they first speak. With enrollment, an enrolled name keeps the voice seeded from its
spans (the clustering can still refine it) and the other names take the remaining
voices in order of first speech. Without `--name`, enrolled speakers come first and the
rest are `Speaker N`. An enrollment window that the end of the audio cuts to under 50 ms (800 samples at 16 kHz) is dropped, not embedded as a sliver; a shorter-than-a-second window of 50 ms or more is still embedded; a speaker whose spans all lie past the end is refused with `enrollment_past_end`. A span longer than the recording costs about as much as one that ends a window past it. An enrolled name with no spans is refused with `enrollment_empty` before any audio is read. Spans must be finite with 0 <= start < end; a bad span, including one with start equal to end, is refused with `enrollment_span_invalid` before any audio is read. The ECAPA ONNX speaker model is required. In Studio, the Prepare Source card offers the model download when needed. The speaker split refuses the CI mock backend.

**Memory and disk.** The recording is decoded to 16 kHz mono in a temporary file on the
project's volume, or in the system's temporary folder when the project folder is read-only
(`SampleScratch`, about 230 MB per hour, gone when the split ends or the
process dies), and the voice detector, frame levels and voice windows read it a part at a
time. A full disk stops the split before anything changes and says so.

**Data shape.** `engines/speaker_split.py` returns a `SpeakerAttribution`: turns that
cover the recording with no gaps, each with its speakers (most likely first, two or
more is crosstalk) and a confidence. `edits/speaker_split.py` applies it in one
`ProjectWorkspace.mutate()` entry:

- The original lane becomes the first speaker's lane. Each other speaker gets a copy of
  it: same `media.path`, same clip geometry, FX chain and envelopes. No audio is copied
  or decoded into the workspace.
- Each lane gets `mute_regions` wherever another lane owns the audio. Ownership follows
  the turns, so outside crosstalk exactly one lane is open at any moment and the lanes
  sum back to the recording. The 20 ms fades are centred on each hand-over, so one
  lane's linear fade-out and the next lane's fade-in sum to one.
- Flagged crosstalk plays once, on the lane of its most likely speaker (default
  `--crosstalk owner`): nothing plays twice, the lanes sum back exactly, and the turn
  keeps both speakers so the flag can be reviewed. A flag has two sources: a whole
  window where the runner-up sounds present (usually wrong: on the lab, 95% of that
  time is a pause or one person talking, see Failure modes), and a hand-over left
  inside a voiced run (see Hand-overs below; usually right).
  Two opt-ins: `--crosstalk both` plays it on every talking speaker's lane (the
  mix carries it twice, about +6 dB), and `--crosstalk lane` moves it to a shared
  `Crosstalk` lane (the sum stays exact, but a stretch of one speaker's turn then jumps
  to another lane's processing).
- Transcript words of the original lane go to the most likely speaker of the turn that
  holds their midpoint, and so do the words that earlier cuts took.
- Restore of a cut or a mute made before the split brings each part back on the lane that
  owns it.
- Cuts and mutes that still wait for review go to the lane that has most of their audio. A
  mute, or a cut on that track alone, over words of several speakers becomes one for each. A
  suggestion on a chosen range names every lane that has some of it. Restore of a mute on a
  lane never opens what the split mutes there.
- Comments go to the lane of whoever says the words they are on.
- Moving a span to another lane changes who says it and nothing you hear, but for the new
  lane's own track volume and effects. Its turn, words, mutes, one-lane gaps, volume points,
  comments and waiting suggestions go along, and so does what cuts took out of it, so Restore
  works on the new lane. As a rule both lanes have the same clips, and only the mutes change.
  Where they differ (a gap, a clip's level, a drawn fade, a nudge) the lanes swap their clips
  there (`edits/lane_pieces.py`), and moving the span back swaps them back. A waiting mute or gap
  never grows: where the new lane has other words in its range, it is narrowed to its own. The
  move is refused where the new lane is heard with something else at that time.
- A word can begin on one lane and end on the next. Ignoring it, muting it as words of the
  script (`EditSelectedRange` with `words`), or approving a mute or Lower of a sound takes its
  part on every lane, in one undo step and one Restore (`edits/word_mutes.py`); words of
  another speaker over it stay. A range drawn on one lane mutes that lane only.
- A crossfade beside a hand-over blends as it did before the split: a hand-over leaves the blend
  its room (`engines/clips_ops.MuteIndex`), every lane borrows the same, and the lanes sum to the
  recording. A DAW session gets a shorter blend there, clear of the hand-over, since an item has
  one fade at each end.
- Every lane's file holds the whole recording, so the cut checks and Tighten read a lane only
  where it plays (`engines/split_lanes.py`): a sound counts on the lane that owns it, never
  as another speaker talking on the muted ones.
- The steps that run after a split treat the lanes as one recording. **Transcribe** reads the
  file once and gives each lane the words of its own turns, on a first run as on a repeat
  (`edits/split_transcribe.py`). **Balance** measures a lane only where it plays, so a quiet
  speaker with few words, or none transcribed yet, is not levelled by the others. **Align**
  places all lanes together, from everybody's words (`edits/split_align.py`). When a
  lane was moved or trimmed on its own, Align leaves the split where it is rather than pull its
  lanes apart. A lane that was given its own file is placed by itself.
- A lane that gets a recording of another length, or is removed, leaves the split: it stands in
  `lanes` and `turns` as `<track id>~left`, so the lanes left keep to their own words and no
  line moves to it. A cleaned copy of the split recording stays a lane, and Transcribe gives it
  its own speaker's words only
- `editorial.speaker_splits[]` keeps the turns, so crosstalk is flagged in the project
  ([episode-format-v2.md](episode-format-v2.md#timeline-and-render)). Doctor and export
  QC skip muted time when they look for stacked copies, so they report exactly the
  audio two lanes play at once: none with `owner` or `lane`, the flagged crosstalk with
  `both`.
- `--room-tone-fill` lays the track's room tone (`engines/room_tone.py`, #1054) under each
  mute. It is off by default: the open lane already carries the bed, so every fill adds
  another copy of it to the mix. A gated recording has no room tone and stays silent.

**In ShareCut Studio.** In the host's **Prepare** stage, every unsplit dialogue
track with audio offers one-step entry to **Split speakers** from both the
**Getting ready** entry card (on a phone the card follows Sources) and the track's own **Source card**. **Split speakers…**
in the track inspector or Commands and shortcuts (`track.splitSpeakers`) also opens
**Prepare** straight into the **Split speakers** panel focused on that track. No heuristic
or warning infers a speaker count from the audio or project.

Inside the inline **Split speakers** panel, **Number of people** (2 to 8) starts blank
and is required user input. Once entered, Studio shows optional voice name inputs and
optional **Voice sample** start/end bounds (source seconds, with **Hear sample** to play
the mapped timeline span) for each person. Selecting **Find voices** runs a `dry_run: true`
preview pass (**Finding voices** progress row with **Cancel splitting**); if the speaker
model is missing, the panel offers **Get** (`Get the speaker model`) and reruns
automatically after download. The preview lists each discovered speaker's spoken duration
with **Hear**, overall overlapping-speech and low-confidence totals, and a turn list
with confidence percentages, **Low confidence** and **Overlapping speech** tags, a
**Needs attention** filter, and per-turn **Hear** playback. Changing the speaker
count or a sample marks the earlier preview stale until **Find voices again** runs. A name only
labels its voice, so a new one shows in the preview at once.

Selecting **Apply split** commits the split (**Applying split** progress row) and
refreshes **Sources** with the new tracks (named after the user's names or `Speaker N` in
first-speech order). On each card, select **Hear** to audition the voice and fill in
**Speaker name**. The completion message names the new tracks and offers **Undo** for the
split. The split is one undo step, with history entries `before split speakers` and
`after split speakers`.

The panel sends `path`, `track_id`, `speaker_count`, `names`, `enrollment`, and
`dry_run` to `POST /api/speaker/split` (`dry_run: true` for **Find voices**, `dry_run: false`
for **Apply split**). The `{name: [[start, end]]}` enrollment map uses source seconds, as
do CLI `--enroll` and MCP `enrollment`. With explicit names, include every enrolled name.
Without them, enrolled names come first. CLI and MCP also accept crosstalk and room-tone
fill options.

A preview keeps what it heard for a day (`edits/speaker_plans.split_plan_heard`). A later
preview or **Apply split** of the same recording, count and samples uses that, under any names
and after any cuts; another count, sample or recording is listened to again. The CLI's
`--dry-run` and `--apply` share it.

The endpoint checks the track, count, names, enrollment, and embedding backend
before starting the `split_speakers` pipeline-slot job (`SpeakerService.run_job`). When
`dry_run` is false, the job applies `SpeakerService.split_speakers` with the `owner`
crosstalk mode and room-tone fill off. Progress advances as the service embeds the
windows and finishes attribution. Both preview and apply return `AttributionSummary`
(`lanes[{track_id, name, muted_sec}]`, `crosstalk_sec`, `crosstalk_regions`,
`low_confidence_sec`, `low_confidence_regions`, `history_head_id` when applied, plus
`turn_details` with `timeline_spans` and `voice_clips` when `dry_run` is true). The
`*_regions` fields count regions. Low-confidence turns have confidence below
`LOW_CONFIDENCE` (0.5).

**Attribution.** Silero frames (20 ms) → 1 s windows every 0.25 s that are at least 30%
voiced → embeddings (the ONNX model embeds windows on a few threads at once; the results are
used in window order and are identical to the one-at-a-time result; progress and cancel are
checked per window, and a cancel can let up to 2x the thread count of windows finish) →
spherical k-means seeded from the enrollment spans (or k-means++)
→ each frame scores each speaker by the mean cosine of the windows covering it → a
Viterbi pass picks one speaker per frame, with a switch costing 8 (log-odds at cosine /
0.05) inside voiced frames and 1 in a pause → hand-overs settle into pauses (below).
Crosstalk is a whole window where the runner-up reads at least halfway from its own
absent level to its own present level, or a hand-over left inside a voiced run.

**Hand-overs** (`engines/speaker_hand_overs.py`, from the owner's listening round). A
frame score is the mean of the 1 s windows over it, so a turn shorter than a window has
its evidence smeared over the pauses beside it, and since a hand-over costs less in a
pause, the Viterbi pass alone can park a short turn in the silence next to its own voice
or end it inside its voiced run. On the lab it did both: one reply's turn held none of
its own voice, and the reply played on the neighbour's lane. After the Viterbi pass:

- *Voiced runs* form one fixed union before settlement. Global and provisional-cluster
  measurements select 20 ms frames at or above their floor-to-speech midpoint in dB.
  The floor is the 10th percentile of non-digital sound. Speech is the median of
  detector-positive sound, or all sound when the detector is unavailable. When no
  detector-positive sound exists, the global speech estimate uses the 90th percentile
  of sound. Cluster calibration first bridges eligible dips up to 40 ms and removes
  eligible runs under 60 ms within that cluster. Its median uses only the original
  eligible samples in surviving runs and needs at least three samples. Detector
  blips without a duration-qualified bridged run cannot seed cluster calibration.
  Its midpoint uses the lower of its own floor and the global floor, so speech-only
  labels can borrow measured background and quieter local background
  remains usable.
- With at least 6 dB between speech and a measured floor, actual detector-positive
  non-digital sound also joins the union, including quiet replies mislabeled or parked
  in an adjacent pause. Dips up to 40 ms bridge and runs under 60 ms disappear.
  Detector false positives that survive this duration filter remain protected voice.
  Duration-qualified false positives can also seed the local median and expand voice
  across louder background within their cluster. Digital silence cannot supply a
  floor or detector voice.
- Without a detector, embedding windows and switching use all frames as eligible,
  while run construction receives no detector evidence. At least one cluster must
  show 6 dB contrast within its own sound distribution before settlement can run.
  Every cluster with enough duration-qualified sound for calibration must also
  separate its median from the lower local or global floor by at least 6 dB.
  Otherwise the entire pass abstains, preserving provisional ownership. Contrast
  in another cluster cannot establish whether unresolved constant-level sound is
  quiet speech or background. Different flat speaker levels alone cannot establish
  a pause. With no measurable contrast, including gated constant-level speech,
  labels stay unchanged and this
  pass adds no crosstalk flags. Real all-true detector output remains distinct from
  an unavailable detector.
- *Evidence* for a stretch of voice is the mean of its own embedding (that voice alone:
  not pulled towards a long neighbour, but noisy when short) and its window scores (that
  voice in context). Under 0.3 s, too short to embed, it keeps its window scores.
- *A short turn* (less than a window of voice) keeps its whole run: a hand-over beside
  it may move to any pause within a window, between its neighbouring hand-overs, and
  does when the runs it hands over gain evidence.
- *A hand-over inside a run* moves to the pause just before or after the run when the
  piece it hands over sounds more like the other side. When neither piece does, or no
  pause is within a window, the run holds both voices with no pause between them: the
  cut stays and 0.25 s either side is flagged as crosstalk. A run under 0.3 s is too
  short for two people, and its hand-over always moves.
- Every other hand-over lands on the quietest cut of its own pause, and a turn left with
  no voice joins its neighbours at its quietest cut.

**Too high a count.** With more speakers than voices, k-means splits one voice into
two clusters and the split puts one person on two lanes. Nothing checks for this: the
count is the user's. Undo and split again with a lower count (a check is tracked in
#1340).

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

When it happens: a very short turn, such as a "yes", an "uh-huh" or a one-word reply under about a second, scores closer to a neighbour's enrollment than to the replier's own. Similar voices make it likelier (in #1204 the pair is Audra and Lana).

What you hear: after a split, the reply plays on the neighbour's lane, not the replier's. The lanes still sum back to the recording, so the mix sounds right. You notice it when you solo a lane, process lanes differently, or cut by speaker: the replier's lane has a hole and the neighbour's lane holds the reply.

What to do:

- Listen to each lane at hand-overs after `--apply`, as the [speaker attribution skill](../.agents/skills/podcast-speaker-attribution/SKILL.md) says, and use `--dry-run` first to read `low_confidence_sec`.
- To try more enrollment, have the host undo the split (an agent cannot run `history_undo` by default), then rerun `speaker_split_tool` with `enrollment` (the host's CLI: `podcast speaker split --enroll NAME=START:END`, repeatable per speaker), dry-run first. Give several clean spans, each at least a few seconds of only that speaker. This may not move the reply: #1204's tests with whole declared spans still chose the wrong speaker.
- If a reply stays on the wrong lane, select that span on the wrong lane and use **Move to {speaker}** in range actions (the host's CLI `podcast speaker move-lane-span`, MCP `speaker_move_lane_span_tool`, which waits for the host's approval when an agent calls it) to give it to the sibling lane; the range may hold cuts. One undo step. Range mute alone only silences the wrong lane; it does not reopen the right one.
- If one person got two lanes, merge them: a Source card's More menu has **Merge {speaker} into {speaker}** (`podcast speaker merge-lane`, MCP `speaker_merge_lane_tool`). It keeps every edit made since the split and is one undo step. Crosstalk of the two alone comes off a shared crosstalk lane, and crosstalk that both lanes played (`--crosstalk both`) plays once. The merge is refused, with what to do, when the lanes play different audio at the same time (one was nudged), when only one of them is muted, when they play different files, when bleed removal lowers the words that would move, and when a waiting recording has takes for both. With one lane left, the split's record goes too, so the recording can be split again.

Reopen #1204 on a user report, or when a method for short utterances passes the actual-run gate named in the block.

### Evidence: gold mixdown enrollment (#1621)

The gold mixdown (`source/gold/full-mixdown.wav` in the private lab checkout) is 184.679 s of the same three speakers after the human content cut. It is not the 28-minute Zoom sum in the table below.

`SpeakerService.check_split` raises `model_needed` when the ONNX model is not downloaded, or `speaker_backend_unavailable` when a download cannot help. The splits below were run with the since-removed Resemblyzer backend, with `podcast speaker split --track room --speakers 3`, and the same engine path as MCP `enrollment` and CLI `--enroll NAME=START:END` (source seconds). Enrollment spans are exclusive 8 s windows taken from the gold solos: Caleb `24.0:32.0`, Audra `149.75:157.75`, Lana `114.88:122.88`. No audio left the Mac.

| | Blind (`method=cluster`) | Enrolled (`method=enroll`) |
| --- | --- | --- |
| Speaker count | 3 (Speaker 1, Speaker 2, Speaker 3) | 3 (Caleb, Audra, Lana) |
| Lane open sec (`seconds_by_speaker`) | 84.22 / 55.94 / 44.52 | 84.08 / 55.94 / 44.66 |
| Lane `muted_sec` after `--apply` | 100.459 / 128.739 / 140.160 | 100.599 / 128.739 / 140.020 |
| `crosstalk_sec` | 2.60 | 3.48 |
| `low_confidence_sec` | 17.64 | 16.62 |
| Turns | 32 | 34 |
| Backend | resemblyzer | resemblyzer |

Each enrollment window plays on one lane for the full 8 s. Blind Speaker 1, 2, and 3 match Caleb, Audra, and Lana. Resemblyzer did not collapse this 184.7 s mixdown. Enrollment named the lanes and moved 0.14 s between Caleb and Lana. Collapse of one voice into two clusters remains a Resemblyzer failure on the longer mixdown (below, 0.5 s and 1.5 s windows).

### Evidence: lab mixdown (#1095)

Truth is the lab tape (rev 3b414c4c): the three aligned Zoom tracks summed into one
48 kHz mono file. A speaker is talking in a 20 ms frame when their own track is within
30 dB of its own speech level and the bleed gate's acoustic evidence (`_own_voice` over
`_foreign_speech`) does not call the frame a peer's copy. That gives 1,013 s with one
speaker (Caleb 684, Audra 153, Lana 175) and 141 s of crosstalk. Enrollment is
simulated with each speaker's earliest clean turns, 10 s per speaker.

Frame accuracy on one-speaker frames (crosstalk column: share of crosstalk frames given
to one of the people talking), per window length, ECAPA:

| Approach | 0.5 s | 1 s | 1.5 s | 3 s | crosstalk (1 s) | CPU s per audio hour (1 s) |
|---|---|---|---|---|---|---|
| A. k-means, k = 3, nearest window | 0.887 | 0.941 | 0.949 | 0.929 | 0.943 | 229 |
| B. enrollment only (10 s each), nearest window | 0.866 | 0.926 | 0.936 | 0.918 | 0.943 | 229 |
| C1. A + pitch and level edges | 0.912 | 0.949 | 0.951 | 0.936 | 0.934 | 230 |
| C2. B + pitch and level edges | 0.898 | 0.939 | 0.940 | 0.925 | 0.919 | 230 |
| D. enrollment-seeded k-means + level edges (shipped) | 0.918 | 0.951 | 0.949 | 0.925 | 0.954 | 230 |

Resemblyzer at 1 s: A 0.943, B 0.947, C 0.942, D 0.954, at 129 s per audio hour. Blind
k-means with Resemblyzer collapsed at 0.5 s and 1.5 s (0.518 and 0.614: one voice split
into two clusters); enrollment seeding fixed it. The shipped engine end to end (voice
detector, embedding, Viterbi) scored 0.951 with ECAPA both seeded and blind, per speaker
Caleb 0.962, Audra 0.971, Lana 0.888, in about 260 s per audio hour on an M2 Pro (one
run; embedding is most of it, 5,552 windows at about 20 ms each).

Pitch did not help at 1 s or longer, so the shipped edge refinement is level only: it
puts 80% of hand-overs in pauses against 61% for per-frame argmax, at the same accuracy.

**Hand-overs in pauses (owner listening round).** The owner heard a reply ("That's
good") on the wrong lane: the split had put that speaker's turn in the 1.1 s of silence
between her two bits of speech and given the reply to the speaker before her. Before and
after the hand-over pass, same run otherwise (seeded ECAPA, `owner`, whole tape):

| | Before | After |
|---|---|---|
| One-speaker frames to the right person | 0.9505 | 0.9526 |
| Caleb / Audra / Lana | 0.962 / 0.971 / 0.889 | 0.962 / 0.977 / 0.894 |
| Hand-overs on a voiced frame, not flagged | 115 of 317 | 0 of 294 |
| Hand-overs inside someone's talk spurt (truth, gaps under 0.1 s bridged), not flagged | 109 | 8 |
| Hand-overs left inside a run and flagged | 0 | 110 |
| Flagged crosstalk | 28 s | 79 s |

Of the 110 flagged hand-overs, 94 have two people talking within 0.3 s in the truth.
Most hand-overs the Viterbi pass put inside a run are real: of the 118 runs holding
one, 100 hold both speakers in the truth. Moving the cut out of every such run, judging
a short piece by its whole run, gave a speaker's words to the other lane (50 frames
fixed, 161 broken), which is why the cut moves only when the piece it hands over sounds
like the other side. Short-turn moves fixed
65 frames and broke 1. A run embedded alone was a worse judge than its windows (0.88
against 0.98 at 0.3-0.5 s), and windows embedding only their voiced frames scored
0.944, so the evidence averages the two rather than replacing the windows. The pass adds
about 8% to the split's time.

Rendered lanes against each person's original Zoom track (scaled like the mixdown),
seeded ECAPA, default `--crosstalk owner`:

| Lane | SNR vs own stem | mixdown vs own stem | own speech level | other voices left where only others talk |
|---|---|---|---|---|
| Caleb | 7.9 dB | 1.4 dB | +0.0 dB | -16.3 dB |
| Audra | 5.4 dB | -4.1 dB | -0.1 dB | -15.0 dB |
| Lana | 3.6 dB | -7.8 dB | -1.0 dB | -20.3 dB |

The lanes sum back to the mixdown within -76.7 dB over the whole tape. Before the hand-over pass, with `--crosstalk both` (one run
each) the SNR was 7.8 / 5.2 / 3.2 dB and the 28 s then flagged played twice, so the
whole-tape residual rose to -22.6 dB; with the pass, `both` would play the 79 s now
flagged twice. SNR stays low
because a lane keeps everything in its own turns: crosstalk, and Audra's room copy on
Caleb's mic, which follows her into her lane.

**Failure modes.**

- *Short talk.* 83% of the errors sit within 0.5 s of a speaker change and 73% inside
  talk spurts under 1 s (backchannels such as "uh-huh"), which a 1 s window cannot name.
  Lana, with the most backchannels, scores lowest. The hand-over pass keeps a short
  reply's run whole where its evidence points to the reply's speaker, but a reply that
  sounds like its neighbour on both its own embedding and its windows stays with the
  neighbour (on the lab, a 0.26 s sound just before the "That's good" reply).
- *Latched speech.* A hand-over inside a voiced run with no pause between the two
  speakers stays where the Viterbi pass put it, flagged. With `owner` the flag does not
  change the audio, so the cut can fall inside a word; review flagged turns.
- *Crosstalk detection does not work with learned embeddings.* On the lab, ECAPA flagged
  28-30 s as crosstalk at 5% precision and 1% recall: two voices at once read as neither
  speaker, not both, and 71% of the lab's overlap lasts under 0.5 s. That is why the
  default gives a flagged stretch to one speaker: with `--crosstalk both`, those flags
  play twice in the mix, and 95% of them are a pause or one person talking. The rule
  works where an embedding adds voices (the synthetic test backend). Overlap needs a
  dedicated detector or source separation (follow-up).
- *Blind clustering can split one voice.* Seen with Resemblyzer, and whenever the count
  is too high. Nothing flags it (#1340). Enroll a few seconds per speaker to avoid it.
- *Truth limits.* The bleed gate keeps some of Audra's copy on Caleb's mic as his own
  ([audio-engineering.md](audio-engineering.md)), so part of the Caleb errors and of the
  Caleb+Audra crosstalk is a truth artefact: 60% of Caleb's errors fall in his quietest
  quarter of frames.
