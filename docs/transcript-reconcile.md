# Transcript reconciliation and bleed detection

Operational guide for per-track audibility classification, bleed suppression, and overlap analysis. Complements the [podcast-transcript-reconcile](../.agents/skills/podcast-transcript-reconcile/SKILL.md) skill and [architecture.md](architecture.md).

For regression fixtures and CI thresholds, see [fixture-catalog.md](fixture-catalog.md).

---

## How bleed is detected

For each word window, reconciliation compares RMS on the word's own track against every other dialogue track at the same timeline position, or, for a mic with a measured bleed path into this one, at that path's copy lag ([below](#words-are-judged-at-the-copy-lag-1052); `compute_word_audibility_map` in `audio_audit.py`).

**Zero-duration / sub-5ms words** (ASR junk with `start == end`) cannot be RMS-measured. Isolated ones are tagged **`inaudible`** with `reason: zero_duration_word` so reconcile can suppress them out of the combined transcript. When the same track has **normal-duration neighbors** on both sides, the token is tagged **`deferred`** (`sandwiched_zero_duration_word`) and is **not** auto-suppressed — keeps glue words like `what` between `know` and `I'm`.

**Short words** (about **40-100 ms**) are judged by the loudest **10 ms** frame in the mapped window, not the span mean, so a brief function word between confident neighbours is not marked inaudible when only the mean sits under the voice floor (#1594).

**Anomalously long words** (duration &gt; `max_word_audibility_sec`, default **2.0 s**) skip full-span mean RMS. `transcribe_tracks` already trims such spans onto their voiced audio ([transcript-workflow.md § Word-span plausibility](transcript-workflow.md)), so this guard sees only what the trim leaves: `overlong` words (more voice than one token, so missing words), words whose recording could not be decoded, and `ignored` words. Stretched Whisper tokens that cover speech + silence + peer talk would otherwise look like bleed/inaudible. They are tagged **`deferred`** with `reason: anomalous_word_duration` and are **not** auto-suppressed — neither mean-RMS nor identical-text overlap (`overlap_text_match_losers`).

A word is tagged **`bleed`** when another track's RMS exceeds the own-track RMS by at least **`bleed_dominance_db`** (default **6.0 dB**), the dominant track sounds above its own voice floor, **and a bleed path from that track into this one is measured** ([below](#bleed-pairs-the-source-wins-by-lag-not-by-loudness-774)). On a pair with no measured path a quieter word is two people talking, not a copy: it keeps its own audibility (`audible`, or `inaudible` under its track's voice floor) and `dominant_track` stays empty; the levels stay in the row's `track_rms_db` for review (#774). Measured on the lab tape: every acoustic bleed tag on a pair with the remote participant, and every tag of the co-host's mic as bleed of the host (no path that way; `bleed_echo` puts it below its null), was the speaker's own voice by pitch and spectrogram (caleb "hello", "Stay", "I"; audra "She's", "Keep", "Or", "beat", "Can"), so no `bleed` tag is written without a path. Reconcile uses rendered stems when available; when stems are absent, it projects raw media through `SessionTimeline` first. A missing raw source produces no measured path.

| Heuristic | Default | Meaning |
|-----------|---------|---------|
| `bleed_dominance_db` | 6.0 | Required RMS gap (other − own) for bleed |
| `max_word_audibility_sec` | 2.0 | Longer ASR words → `deferred` (no mean-RMS suppress) |

**The floor is the track's own (#1324).** The `inaudible` verdict compares speech-band RMS to a speech-band voice floor (#1377); bleed dominance and `track_rms_db` stay full-band. There is no fixed dBFS level in this table. A word is `inaudible` when that speech-band RMS is under its own track's speech-band floor, and a mic is a bleed source only while it sounds above its own. The floor is the track's `LevelProfile.voice_floor_db`, `max(S − 27 dB, R + 6 dB)` for the track's speech level S and room R, measured once per audio file revision and sample rate ([audio-engineering.md § Detection levels](audio-engineering.md#detection-levels)), and tighten reads the same figure ([filler-cut-quality.md § Voice floor](filler-cut-quality.md)). So the same recording at any gain, or a quieter copy of it, gets the same verdicts and the same transcript. A track with no live audio has an infinite floor, so every word on it is `inaudible`; a track that was not decoded has no floor and judges nothing inaudible. A track whose loudest frames (the 99th percentile of its live 10 ms frames, not its 90th-percentile speech level) sit within 6 dB of its room has no quiet to find (its floor would sit over its own speech), so it judges nothing inaudible either (`audibility_floor_db`). Contrast is read from the loudest frames so that a speaker who talks under a tenth of the time on an ungated track, whose speech level is room tone, keeps the floor `R + 6 dB`; a steady tone has no louder frames and takes the fallback. The ASR silence filter that sets `suspect_hallucination` reads the same `audibility_floor_db` (#1366, [transcript-workflow.md](transcript-workflow.md)), so a word flagged silent at transcribe time and a word judged `inaudible` here use one measurement.

**The bleed path reads each track against its own voice (#1324, #1443, #1376, #5629).** The echo pairs and the copy lag read every track through `LevelProfile.live_gain` (`TrackRmsCacheSet.path_samples`), so their open and source levels are offsets under each live track's voice level (`LevelProfile.live_reference_db`), and pair discovery stays gain-invariant at any per-track gain — including low-contrast live tracks where `path_reference_db` stays `0.0` for `speech_energy_guard`. Frames enter correlation when the source is in voice and the other mic is open on its own scale; when enough of those frames also have the source louder on the normalized levels, only that quieter-bleed subset scores. Direction comes from overlap-normalized NCC lag clustering over ±300 ms (`EchoConfig.max_lag_sec = 0.30`) and the null (#774, #5629), not as-recorded loudness and not a `path_reference_db` gap. The voice level is the speech level, or 6 dB under the loud level for a speaker who talks under a tenth of the time, whose speech level is room tone; for speakers with under 1% own-dominant speech whose spoken words clear `loud_db + 6 dB`, `audio_audit` lifts the track's voice offset to the 90th percentile of those own-dominant spoken words. Reported `level_db` and which side was louder as recorded still add each track's reference level back for review; that reporting path does not drop or flip a directed pair. De-bleed normalizes each track by the same voice level (`engines/debleed_envelope.py`). See [audio-engineering.md § Detection levels](audio-engineering.md#detection-levels) for the offsets and their limits.

Bleed uses **acoustic dominance**, not identical ASR text. Overlapping words with different transcripts are still bleed candidates when the other mic is louder.

When two tracks with a **measured bleed path** ([below](#bleed-pairs-the-source-wins-by-lag-not-by-loudness-774)) have **identical overlapping text** but dominance is below `bleed_dominance_db`, reconcile also applies **text-match suppression** (`overlap_text_match_losers` in `engines/bleed_text_match.py`). On a pair whose bleed runs one way the source mic wins by the path's lag. On a pair with bleed both ways the weaker mic’s word is marked `suppressed` with `reason: text_match_overlap`; winner selection uses audibility status, ASR confidence, then own-track RMS. Pairs where either word exceeds `max_word_audibility_sec` are skipped — a stretched token’s overlap is not a reliable duplicate. On a pair with **no measured path** identical words are two people saying the same thing, and both stay: on the lab tape every trunk text-match decision on a pair with the remote participant (8 Whisper, 4 aligned, 2 agent) was such a coincidence, with no true duplicate among them (#774).

**One target per word (#782).** Reconcile does not write the acoustic verdict and then the text-match verdict in turn. It computes one target per word — the acoustic verdict, overridden by `bleed` + the winner's track where the word loses an identical-text overlap — and `_reconcile_word` writes and reports only the fields that differ from the stored word. The text-match candidates are the words the acoustic verdict leaves unsuppressed, not the words currently stored as unsuppressed, so both verdicts derive from the audio and the text alone. A repeat run on unchanged audio and transcript therefore reports `0 suppressed, 0 unsuppressed, 0 reattributed, 0 status updates`; a non-zero count on a re-run means something upstream changed. `ignored` and `audibility_locked` words are outside both verdicts. The read-only `overlap_duplicates_tool` still excludes words by their stored `suppressed` flag.

**Scope bounds the write, not the target (#805).** `word_targets` (`engines/transcript_reconcile.py`) computes the target for every word in the project, whatever the pass's `track_id` / `start_sec` / `end_sec`. A track- or window-scoped pass writes only the words in its scope, but it judges each identical-text pair with the partner's *computed* target even when the partner is out of scope, never with the partner's stored `suppressed` flag. So the target a scoped pass reaches for an in-scope word is the one a full pass reaches, and alternating full and scoped passes (per-track auto-reconcile after an audio edit, then a pipeline or render reconcile) changes nothing after the first pass. Before this, a lana-scoped pass on the lab tape read the out-of-scope winner of lana "Bye." by its stored flag, found no winner, unsuppressed the word, and the next full pass suppressed it again. Computing every word's target costs no extra stem decoding: the acoustic map already covers every dialogue track because bleed needs the other mics' RMS. `word_targets` is the one place to read what reconcile would write, so previews and other readers cannot drift from the writer.

**Chain rule: a loser to a loser is still a loser.** Identical-text pairs on a bleed pair are judged independently. A word that loses its pair is suppressed even when its winner loses a different pair, because losing says only that this copy is the weaker recording of a word another mic already carries; the winner losing elsewhere does not make this copy the better one. On a chain A → B → C (A loses to B, B loses to C) the result is A and B suppressed, C kept. This rule only guarantees every pass, full or scoped, reaches the same answer. The lab tape's three-person sign-off (lana "Bye.", audra "Bye.", lana's second "Bye.") used to be such a chain and kept one "Bye." of three; those pairs have no bleed path, so all three now stay (#774).

**Preview equals apply (#791).** The one-target computation runs whether or not the call writes it. `reconcile_transcript_tool` with `dry_run=true` (and `podcast edit reconcile-transcript --dry-run`) folds in the text-match override the same as an apply, so a word that loses a text match is never listed as an `unsuppress` in the preview when the apply would keep it suppressed. `flag`/`suggest` mode (`update_status` without suppressing) tags a text-match loser's `audibility_status`/`dominant_track` as `bleed`/the winner's track too — the word is marked but not removed, matching what `reconcile` mode would do to it. Applying (`apply_suppression`) always writes `audibility_status`/`dominant_track` for every reconciled word in scope, even when a direct engine call passes `update_status=False`: a word is never left `suppressed` with a stale `audibility_status`/`dominant_track` from before the call.

| Heuristic | Default | Meaning |
|-----------|---------|---------|
| `bleed_text_match_enabled` | true | Suppress identical overlap dupes (loser verdict overrides the acoustic one) |
| `bleed_text_match_min_overlap_sec` | 0.02 | Minimum timeline overlap for text-match rule |
| `bleed_text_match_min_dominance_db` | 3.0 | Minimum track-relative RMS dominance (dB) required for overlap and two-way echo-twin suppression (protects simultaneous crosstalk) |

Configure under `analysis.heuristics` in pipeline defaults (workspace `pipeline.yaml` or `PODCAST_MCP_PIPELINE_DEFAULTS`).

**Success gate (transcript):** `overlap_duplicates` → `text_match_count == 0` after reconcile in the scoped window, ignoring remaining pairs that include an anomalously long ASR token, and ignoring pairs on a measured bleed pair whose onsets do not fit the path (next section): those are two people saying the same word, and both stay.

### Bleed pairs: the source wins by lag, not by loudness (#774)

Loudness cannot tell a same-room copy from the speaker on a Zoom-recorded host track. Measured on the lab tape: the host mic (caleb) carries the co-host (audra) about **150 ms before** her own track, because her stream reaches the recording host over the network while the room bleed reaches his mic at once; Zoom's gain often brings that copy to or above her own level. So the loudness tiebreak kept the copy and suppressed her word ("that's" at 1629.07 s), and a short copy 150 ms early no longer overlapped its source, so the overlap rule never saw it and the duplicate stayed.

Reconcile therefore measures the bleed path first. `TrackRmsCacheSet.echo_pairs` (`engines/pcm_cache.py`) runs the [`echo_risk`](audio-engineering.md#agent-audition-context-v2) statistic (`engines/bleed_echo.py`, `echo_risk_pairs`) on the timeline-clock audio in the cache, once per cache set and shared by the acoustic verdict and the text rule. It uses rendered stems when present. Otherwise it decodes each selected source file once and maps current-lane clip spans through `SessionTimeline.lane_clip_spans`. Extra recordings retain their own file identity. Overlaps sum and gaps stay silent. If any selected file or required samples are unavailable, the whole lane supplies no raw acoustic evidence. A **bleed pair** is a directed pair that clears that null-calibrated test, except `echo_risk_pairs` then drops a co-open fallback reverse when the other direction holds. The quieter-source fallback stays when it is the only risk. Both-ways voice-dom and both-ways fallback stay. `audition_context_tool` (`echo_profiles`) does not apply that drop, so its `echo_risk` set can include a reverse that reconcile dropped. On the lab tape that is audra → caleb and no pair with the remote participant.

For each measured bleed pair (one-way or two-way, #5629), `echo_twin_paths` (`engines/bleed_text_match.py`) builds an `EchoTwinPath`: the transcript-side lag between a source word and the bleed mic's copy. With at least 6 identical-text twins within ±0.5 s it is the median onset delta around their densest 50 ms bin (−150 ms on the tape, with a 30–40 ms spread; the remote pairs have no such peak). With fewer twins the acoustic `lag_ms` stands in. A measured clock drift (`drift_ppm`, with `lag_at_sec` where `lag_ms` holds, from `bleed_echo`) carries into the path as `drift_ppm` and `anchor_sec`: twin deltas are taken back along the line before binning and `is_twin` follows `lag_at(source_start)`, so 100 ppm (0.36 s over an hour) stays inside tolerance (#5589). The tolerance is ±150 ms, which covers ASR onset error plus the jitter of a network-delayed track. Then:

- On a **one-way** bleed pair (`two_way=False`), a bleed-mic word with the same normalized text as a source-mic word, starting at the path's lag ± tolerance, is the copy. It loses (`audibility_status: bleed`, `dominant_track` = the source mic, `reason: echo_twin`) whether or not the two words overlap in time, unless the bleed mic clearly dominates the source mic by at least `bleed_text_match_min_dominance_db`.
- On a **two-way** room pair (`two_way=True`), both directions keep an `EchoTwinPath` and `_echo_twin_losers` requires acoustic dominance (`src_rms - bld_rms >= bleed_text_match_min_dominance_db`, default **3.0 dB**, on the voice-normalized scale), so genuine delayed echo twins are caught while simultaneous crosstalk ("yeah"/"okay") stays intact.
- Identical words on a one-way pair at any other spacing are two people talking, for example a sign-off said together. Neither loses; the overlap loudness rule is not applied to a one-way bleed pair at all.
- A source word the acoustic verdict already suppresses anchors no copy: its copy on the bleed mic is then the only place the word survives, so it stays (aligned run: audra "to" 804.87 and "who" 1629.47, both below the audibility floor). A source word the no-path rule restores anchors again: audra "Keep" 1661.02 was tagged bleed of lana with no lana path, so it is audible and caleb's "keep" 1660.82 loses to it.
- The acoustic verdict follows the same rule: `bleed` + `dominant_track` only along a measured direction. So on the lab's one-way pair caleb's words can be bleed of audra, audra's never bleed of caleb, and nobody's word is bleed of the remote participant.
- A pair flagged in both directions also runs the overlap loudness rule with the `bleed_text_match_min_dominance_db` (3.0 dB) floor. A pair with no measured path gets no text-match suppression at all.
- Stretched ASR tokens (`max_word_audibility_sec`) are skipped on both sides, as in the overlap rule. The acoustic verdict per word is unchanged: a copy the RMS rule already tags as `bleed` never reaches the text rule.

Measured and rejected: correcting the level by the path's `level_db` (−18 dB on the tape) does not work on a Zoom track, because its gain raises the copy to the speaker's level when the host is silent, so a corrected level would call every such copy the host's own speech.

Lab result (`pipeline run --only reconcile_transcript`, trunk → this rule): Whisper-timed run 12 audra words restored (incl. "that's"), 20 caleb copies suppressed, 12 caleb words that were 300–1200 ms from their twin restored, and the 8 coincidence words on pairs with the remote participant restored (incl. the three-person "Bye." at 1686–1687 s); forced-aligner run 7 audra words restored, 45 caleb copies suppressed, 4 coincidence words restored; agent-edited run 1 restored, 6 copies suppressed, the 2 "Bye."s restored.

With the acoustic verdict on the same rule (no path, no `bleed`): Whisper-timed run 95 words change, 70 restored (30 caleb, 15 audra, 25 lana) and 25 retagged `inaudible` and still suppressed; forced-aligner run 79 (59 restored, 19 retagged, caleb "keep" 1660.82 newly an echo twin of the restored audra "Keep"); agent-edited run 14 (9 restored, 5 retagged). Every changed word is one the rule names, lana's decisions change nowhere else, a dry run reports what the apply writes, and a second pass reports 0 on all three.

### Words are judged at the copy lag (#1052)

A remote participant's own track trails their voice on an in-room mic. Read at 0 lag, their copy on the host's mic looks like the host's word, because their own track has barely started. A host word just after them looks like theirs, because their track still carries the syllable they finished. So on a bleed pair the acoustic verdict reads the source mic at the pair's copy lag:

- **The lag.** `TrackRmsCacheSet.copy_path` measures a steady lag per directed bleed pair from level envelopes (`envelope_lag.copy_lag`). It compares syllable contours over every frame within 300 ms of the source's open track, needs 20 s of them (and a stronger match under 30 s), and needs a peak inside ±300 ms that beats shifted nulls. The copy's timbre must then confirm the lag, as described [below](#confirming-a-copy-lag-1070). It reads no transcript. When it abstains (too little of the source's speech, no clear peak, no timbre at the lag, mics on different sample clocks) the lag is 0 and every word gets its 0-lag verdict. When a source lane's recorder latency steps (`engines/bleed_lag_segments.py`, #1071), each word reads that source at the lag of the stretch it sits in, not the pair's steady lag alone (#1333). The lane's steps are measured once per reconcile and cached, including the answer "this lane does not step", so a long recording with a steady lag and no steps costs one measurement per lane, not one per word (#1685).
- **The rule.** The dominance rule is unchanged (`bleed_dominance_db`, the source above its own voice floor, a measured path), with the source read at the lag. A word at the source's level stays its own speaker's.
- **Crosstalk.** The lag can take a word that the 0-lag reading leaves with its own speaker only if the word also sounds like the copy. The median fine-spectrum match of its frames with the source at the lag (`engines/copy_timbre.py`) must reach the copy's likeness. The likeness is the 40th percentile of that match where the source, at the lag, talks in its louder half and out-levels the open mic. A soft own word spoken over a louder peer sits under the peer at the lag but carries its own speaker's harmonics, so it keeps its 0-lag verdict with `reason: unlike_copy`. The check runs one way: a word that the 0-lag reading gave away and the lag gives back needs no timbre.
- `audibility_map_tool` rows report the levels the verdict used in `track_rms_db` (dB over each track's own voice level, the voice scale, [audio-engineering](audio-engineering.md); a track with no voice contrast stays in dBFS) and the lags in `copy_lag_ms`.

On a realigned episode the lag is about 0, so nothing changes. Lab evidence (rev 3b414c4c, seeded Zoom tracks at offset 0, not realigned, Whisper word times):

- The lag is 140 ms for Audra into Caleb, and the likeness is 0.34.
- Without the timbre check, 55 of Caleb's acoustic verdicts change. 12 of them are Caleb's own words during crosstalk, such as "also", "imagination", "probably", "Dolly" and "need", with match 0.03–0.25. The check keeps all 12.
- After the text-match rule, against main, 9 Caleb words move to Audra: "Oh," 504.94, "It's" 678.58, "We're" 686.82, "Or" 1046.82, "And" 1341.00, "raid" 1491.38, "No," 1610.36, "Always" 1663.24 and "Bye." 1686.74. Audra's transcript has each word at the lag, except "raid", which is her "the right"; the gold edit mutes Caleb there.
- 8 words return to Caleb: "to", "that.", "they", "that", "could", "We're" 1070.82, "The" 1086.98 and "your". Main's gate had turned down 63% of that "We're" and 43% of "The".
- "go." 1572.32 and "a" 1622.56 are Audra's copies that main gave her only by 0-lag accident. They now read as Caleb's acoustically, and the echo-twin rule still gives both to Audra.
- With the transcript bleed gate (removed in #5631) on, 0 s of Caleb's unsuppressed words were turned down. His stem at 1483.84–1491.84 s went from −10.7 to −14.4 dB against the ungated stem. At 1656.40–1664.40 s it stayed at −1.2 dB.
- In that second passage the gate's own-voice check, not a transcript word, kept most of the copy at full level: 2.81 s of 5.96 s, against 0.64 s kept by the two words left. "You're" 1658.58 is at Audra's level at the lag, and at "Keep" 1660.68 Audra's track is still gated shut. Handing both to Audra by hand took the passage only to −1.5 dB.

---

### Confirming a copy lag (#1070)

Level alone cannot tell a copy from own sound that starts and stops with the
source's: people laughing together, or a voice whose syllables fall on the
source's. A copy is the source's voice, so it also matches the source's fine
spectrum (the log spectrum less its smooth envelope) at the lag, and not the
source's other syllables. The copy's likeness, the 40th percentile of that match,
must beat by 0.15 the likeness of the same frames against the source's speech 1
and 2 s away (3 to 10 s away, pooled, when the source is silent at all four), with
a null under 0 counting as 0. It needs at least half a second of frames. A call
app's gate that opens late on every word moves the level lag later, so the
likeness is read from 50 ms before the lag up to the lag, where it is highest. The
frames are those where the source, at the lag, talks in its louder half and this
mic is open and quieter than it; if those do not confirm, every such frame with
this mic open. See `engines/copy_timbre.py`.

**Limits** (#1190). Fine spectrum is mostly pitch. Own sound whose pitch follows
the source's (singing in unison or an octave apart, chanting a line together,
speaking along at its pitch) matches at the lag and nowhere else, so it reads as a
copy. A copy of a source whose other syllables share its spectrum (a
near-monotone talker, a repeated phrase) can fail; that bleed is kept. The same
music bed on both lanes is a real copy of the bed and can pass (#1187).

**Evidence** (synthetic trials of this check, 100 per kind at each of 20, 25, 30
and 60 s of the source's speech, recorded before #5631). Own sound at its own
pitch that switches on and off with the source's passed the level match alone in
604 of 4,800 trials from 20 s, and none with the timbre check. Unison singing
passed 97 to 100 of 100 and pitch-following speech (±0.3 semitone) 96 to 100.
True copies: Audra's lab copy against her own track passed 17, 49, 54 and 68 of
100, and synthetic room copies 93, 296, 299 and 300 of 300.

## transcript_mode

| Mode | Use when |
|------|----------|
| `reconcile` | Production and bleed fixtures — updates metadata **and** suppresses bleed/inaudible words |
| `flag` | Smoke tests (`tests/fixtures/e2e_pipeline.yaml`) — tag only, keep short canned transcripts intact |
| `suggest` | Like flag; cleanup report includes suppression keys |
| `off` | Disable audibility analysis |

**E2e split:** `aligned_dialogue` uses `flag`; `synthetic_bleed_60s` uses `tests/fixtures/synthetic_bleed_e2e_pipeline.yaml` with `reconcile`.

---

## Debugging “no bleed words”

When `bleed_words_tool` or `audibility_map_tool` returns all `audible` during known cross-talk:

0. **Check the pair has a measured bleed path** — `audition_context_tool` reports `echo_risk` per directed pair. Without a path no word is tagged `bleed`, whatever the dominance gap (#774): a mic that carries no copy of the other voice has nothing to suppress. Zoom's per-participant suppression can leave a same-room pair with a path one way only.
1. **Check the dominance gap** — at the overlap midpoint, guest RMS minus host RMS must be ≥ `bleed_dominance_db`. A gap of ~5.8 dB will miss the 6.0 threshold.
2. **Confirm stem freshness when stems exist** — stale `artifacts/tracks/` can skip re-render and produce misleadingly quiet stems. After changing raw WAVs or FX, delete `artifacts/` or run `assemble_timeline` on a clean workspace copy.
3. **Pipeline order** — the normal path renders stems before audibility: `ingest_tracks` → `transcribe_tracks` → `merge_transcript` → `render_dialogue_stems` → `reconcile_transcript` (pass 1); pass 2 after `assemble_timeline`. Reconcile can measure from mapped raw media when stems are absent. See [transcript-workflow.md](transcript-workflow.md).
4. **Audition** — `play_audio_tool` on both tracks in the overlap window before changing heuristics.
5. **Last resort** — lower `bleed_dominance_db` slightly in workspace `pipeline.yaml` (e.g. 5.0) only after listening confirms real bleed is present but below threshold.

### Mix-side tuning (when audio sounds doubled)

Reconciliation fixes **transcript metadata**, not waveforms. When the premix is muddy and bleed is weakly detected:

- **Duck the primary speaker** in the overlap window so the off-mic track dominates on the wrong mic.
- **Increase cross-inject** (guest into host) in controlled tests.

The committed synthetic fixture recipe (validated in CI):

```yaml
# ground_truth/manifest.yaml bleed_events excerpt
window: {start: 12.0, end: 16.0}
duck: {into: host, gain_db: -30}
inject:
  - {from: guest, into: host, gain_db: -10}
  - {from: host, into: guest, gain_db: -32}
```

Regenerate and validate: `python3 scripts/build_synthetic_bleed_fixture.py` (fails if bleed count &lt; `expected_metrics.json` floors).

---

## Ship gate: staleness at export time

Reconciliation pass 2 runs after `assemble_timeline`, the last step that changes dialogue
audio. `mix_with_music` is not in `PipelineRunner.AUDIO_AFFECTING_STEPS`: it only writes
music/intro/outro envelopes and stems and mixes (#621). A clean full run therefore
exports with `reconciliation.stale: false`. A
`render_dialogue_stems` or `assemble_timeline` run that rendered nothing (all stems cached) leaves the flag alone while the fingerprint still matches; a fingerprint change such as a pan envelope still marks it stale. `export_qc.json` still reports staleness if
anything changed dialogue audio after pass 2 (an edit, FX, a partial `--from` run).
Inline re-assembles outside the runner (`ensure_current_premix` before mastering,
`mix_with_music` when `track_outputs.json` is missing) do not set the flag: they
re-render the dialogue state `audio_state_fingerprint()` already hashes, so a real
dialogue change still reads stale via `last_reconciliation_hash`, and a music-only
remix does not.
`export_deliverables` writes
`artifacts/export_qc.json` with the current `reconciliation_status()` and an explicit
issue message when stale, specifically so this doesn't ship unnoticed. See
[podcast-master-export](../.agents/skills/podcast-master-export/SKILL.md#final-ship-gate-export_qcjson).
If you see `reconciliation.stale: true` there, re-run `reconcile_transcript_tool` and
re-export. A Studio render returns at premix time and reconciles right after in the background; an export started meanwhile waits for it, and a thread that failed or was lost leaves the project stale. Only the pipeline step `export_deliverables` (CLI, MCP) writes the QC warning for that; the Studio export neither writes nor shows `export_qc.json`, so recovery there is the next audio edit, Refresh mix, or a CLI/MCP `reconcile_transcript_tool`.

## Typical workflow

1. `reconciliation_status_tool` — stale after FX/edits?
2. `render_preview` or `assemble_timeline` if stems are stale.
3. `audibility_map_tool` or `bleed_words_tool` — scope with `start_sec` / `end_sec`.
4. `overlap_duplicates_tool` — overlapping pairs with text-match hints (read-only).
5. `reconcile_transcript_tool` with `dry_run=true` to preview suppressions, then apply.
6. Hand off to [transcript-precorrect.md](transcript-precorrect.md) for glossary and cross-track sync.

Reconcile updates **transcript metadata only** by default. For acoustic follow-up once transcript bleed is clean, see [podcast-mute-bleed](../.agents/skills/podcast-mute-bleed/SKILL.md). Suppressing bleed words never removes the doubled voice from the mix: `audition_context_tool` measures that doubling on the fresh stems and reports it as `echo_risk` (pair, lag, level; [audio-engineering.md](audio-engineering.md#agent-audition-context-v2)), which points at the same skill. Reconcile runs the same measurement to pick the source mic on such a pair ([above](#bleed-pairs-the-source-wins-by-lag-not-by-loudness-774)).

**A lane with several takes (#1470).** A lane can hold several recordings, each with its own transcript on its own source clock (`Transcript.source_id`). Reconcile judges every placed recording's transcript (`engines/lane_words.lane_transcripts`, from `selected_source_transcripts`), each word at its own recording's placements on the timeline. Rows, suppression entries, `overlap_duplicates_tool` pairs (`source_a` / `source_b`) and text-match losers name a word by `(track_id, source_id, word_index)`, so a second take's word `i` never reads the first take's verdict `i`. Text-match and echo-twin compare words on the session clock (`session_start_a` / `session_start_b`): each word moved, both edges by one offset, through the clip that plays it (the longest clip that plays its start, else the longest it overlaps, so a cold-open teaser does not move the take's main placement). A word no clip plays has no session time and takes no part in text-match or echo-twin. Clips that name one recording two ways (implicit primary media and an explicit source of the same file) place the same transcript. An explicit `words` / `exclude_words` list for `apply_bleed_suppression_tool` or `apply_low_audibility_suppression_tool` gives each word's `source_id` (any source of that recording; an unknown one is refused with `word_source_unknown`); it may be left out only on a lane with one transcript, and a bare `word_index` on a multi-take lane is refused (`word_source_required`). Cross-track text sync in precorrect writes only a lane's first transcript. The word commands (`correct_transcript_tool`, `correct_transcript_phrase_tool`, `set_word_suppressed_tool`, `set_word_automatic_tool`, `set_words_ignored_tool`, their CLI and document commands) take an optional `source_id` naming the recording whose words `word_index` counts (`engines/lane_words.lane_transcript`); left out it addresses the lane's primary (source-less) transcript, and on a lane with several transcripts and no primary one a bare index is refused with `word_source_required` (an unknown recording: `word_source_unknown`) instead of landing on the first take (#1476). Only the edited take is flagged `user_edited`. Studio sends the first take's `source_id` with each word command; the other takes' words carry no `word_index` there, so they are edited by agents and the CLI, not the word inspector.

**User decisions survive reconcile (#768).** `set_word_suppressed_tool`, an applied `apply_bleed_suppression_tool` / `suppress-bleed` **with an explicit `words` list**, and `apply_low_audibility_suppression_tool` with an explicit `words` list all set the word's `audibility_locked: true` alongside `suppressed` — a named word list is a caller decision, not a heuristic pick. A locked word is skipped by every reconcile pass — acoustic and text-match — the same way an `ignored` word already is, so re-running reconcile (a re-render, pipeline pass 2, or a manual dry-run-then-apply) can't flip it back. Toggling `suppressed` again on the same word re-locks it at the new value.

**Return to automatic (#824).** `set_word_automatic_tool`, the `SetTranscriptWordAutomatic` document command, `podcast transcript suppress-word --automatic`, and Studio's word inspector "Return to automatic" button (shown next to the locked word's explanation) clear `audibility_locked` without touching `suppressed`. The word stays exactly as it was until the next reconcile pass runs — `reconcile_transcript_tool`, a pipeline `reconcile_transcript` step, or a render's pass 2 — which then computes and writes its target the same as any word that was never locked. All four surfaces route through `TranscriptService.set_word_automatic` (`edits/transcript_correct.set_word_automatic`), go through `ProjectWorkspace.mutate` (undoable), and take the same optional `expected_text` stale-index guard as `set_word_suppressed_tool`.

**Heuristic picks never lock, and they honor an existing lock (#781).** A `suppress-bleed` or low-audibility apply run *without* an explicit word list recomputes reconcile's own bleed/audibility verdict, so it does not set `audibility_locked` — locking a heuristic guess would pin it forever instead of letting a later pass recompute it. Speaker attribution (`engines/speaker_id.py`: `label_window`, `label_track_home_speaker`, `run_speaker_attribution`) is heuristic the same way; every one of these automatic writers routes its `suppressed` decision through `TranscriptWord.resolve_auto_suppression`, which returns the word's current `suppressed` unchanged when it is already locked, so none of them can flip a word a person or agent locked unsuppressed. `suppress_bleed_words`' heuristic (no `word_keys`) preview follows the same preview-equals-apply rule #791 gives reconcile: a word already locked unsuppressed never appears in `candidates`, since apply would leave it alone anyway (#802 review).

---

## Acoustic follow-up: pre-compression hybrid de-bleed

What reconcile reads depends on the track. With an active (not bypassed) effects chain it reads the track with the chain left out, built from the clips' sources, de-bled where de-bleed is active; when that read needs an FFmpeg render instead of the in-memory tree, the render leaves de-bleed out. A track with no active chain, or whose chain-free read fails, is read from its fresh stem, which is rendered from the active de-bleed source (raw media when the track has none or `debleed_disabled` is true). With no fresh stem, reconcile reads each clip's raw media, not the de-bleed file.

Acoustic bleed reduction runs independently of transcript reconciliation in the `debleed_tracks` pipeline step immediately after `require_align_accept` and before `extract_room_tone_beds` / `clean_audio` / `compress_tracks` ([audio-engineering.md § Pre-compression hybrid acoustic de-bleed](audio-engineering.md#decision-pre-compression-hybrid-de-bleed-replaces-transcript-coupled-acoustic-bleed-gates)):

1. `podcast edit debleed <project>` (or MCP `debleed_tracks_tool`; an agent's call is held for the host at agent review `required`) runs the phase-invariant two-stage hybrid engine on aligned raw dialogue tracks and writes `artifacts/debleed/<track_id>_<hash>.wav`.
2. `podcast edit set-debleed <project> <track_id> --disabled|--enabled` (or MCP `set_track_debleed_tool`; held for an agent at agent review `required`) bypasses or re-enables de-bleed for a specific track non-destructively (history-snapshotted).
3. `inspect_clip_bleed_tool` / `restore_clip_bleed_tool` restores raw source audio over any specific attenuated passage on a clip without disabling de-bleed for the rest of the track.
4. Audition with `play --compare`; `reconcile_transcript` then audits the resulting stems to keep transcript suppression metadata in sync.

### Read-ahead per opening (#1131)

This section records the transcript bleed gate, which was removed (#5631; [de-bleed](#acoustic-follow-up-pre-compression-hybrid-de-bleed) replaced it). It is kept as history; none of it describes current behavior.

Where the peer's track has just opened, its 100 ms level frames are diluted, and a
call app may open the peer's gate late, so the copy on this mic can start first. The
gate used to expect the copy at the next word's level for 200 ms before every
opening. Gaps between words are often shorter, so whole gaps got the next word's
level, and an own laugh or breath there was cut: 45.5% of an 800 ms laugh 4 dB over
the copy on a synthetic peer with 50–150 ms gaps (#1126).

The gate now keeps apart where the copy can be and how loud it is expected there:

- **Where the copy can be** still reaches 200 ms ahead of every opening. It decides
  which frames may be turned down and where own words' voiced runs stop, as before.
- **How loud the copy is expected**, when own sound is judged, reads ahead of each
  opening only as far as this lane has been sounding without a break up to it, at
  most 200 ms. Sounding means over the mic's own floor, the floor own-word protection
  uses, through dips shorter than the copy rings (50 ms). Each opening has its own
  read-ahead from its own evidence: there is no episode-wide number, and so no
  minimum count of openings and no fallback.
- **A lane quiet just before an opening** shows that the copy came with the track, so
  that opening reads nothing ahead, and sound near it is judged against what the
  track carries rather than its next word.
- **Sound running into an opening is not judged here.** It may be the start of a copy
  whose track opened late, or own sound, so the gate reads ahead from where it began,
  as far as before at most. The copy is never expected later than the lane heard it.
  A laugh lengthens the read-ahead only at the openings its sound runs into, and only
  from where that run began; at the other openings beside it the lane went quiet.

The coupling, spread and likeness are still read against the full 200 ms reach.
Re-reading them at the measured lead was tried and rejected: it moves own sound's
margin inside the peer's words, and a 100 ms breath 4 dB over the copy was cut whole.

Synthetic generality episodes (`tests/test_bleed_gate_generality.py`, since deleted), share of each
own sound changed, main → read-ahead per opening:

| Own sound beside the copy | main | per opening |
|---|---|---|
| 800 ms laugh, +4 dB | 45.5% | 5.6% (a burst on a loud word) |
| 800 ms laugh, +6 / +8 dB | 40.0% / 13.2% | 0 |
| 250 ms laugh, +10 dB | 23.4% | 0 |
| 500 ms laugh, +8 / +10 dB | 33.3% | 0 |
| Six 800 ms laughs, +4 dB | 45.5 / 38.2 / 0 / 60.0 / 100 / 41.7% | 5.6 / 38.2 / 0 / 38.2 / 17.0 / 1.8% |
| 800 ms laugh, +6 dB, mic floor −70 or −60 dBFS | 40.0% | 0 |
| 500 ms laugh, +8 dB, peer's track opening 30–120 ms late | 33.3% | 0 |

Copy left at full level, seconds and pieces, on the same synthetic peer with no own
sound, away from the host's words:

| Peer's track | main | one episode lead (rejected) | per opening |
|---|---|---|---|
| 180 ms late on 2 of 74 words | 0.21 s / 1 | 0.65 s / 4 | 0.21 s / 1 |
| 180 ms late on 7 of 74 words | 1.60 s / 6 | 2.09 s / 12 | 1.60 s / 6 |
| 30–120 ms late on every word | 2.46 s / 12 | 2.46 s / 12 | 2.46 s / 12 |
| 30–120 ms late on every word, mic floor −75 / −70 / −60 dBFS | 10.00 / 10.06 / 10.58 s, 41–43 | | 10.69 / 10.82 / 11.26 s, 45–46 |
| 180 ms late on every word | 7.14 s / 34 | | 7.27 s / 37 |
| 250 ms late on 7 or 15 of 74 words | 2.17 s / 13, 5.07 s / 26 | | 2.23 s / 15, 5.17 s / 29 |
| on time, own breaths +4 dB ending 20 ms before 10 openings | 0.84 s / 12 | 1.36 s / 19 | 0.84 s / 12 |

These figures were measured at #1134.

**The trade (owner decision, #1134).** No placement of own sound is touched more than
on main: 600 random laughs, breaths, "mm"s and crosstalk beside on-time, late and
partly late peers, with and without a mic floor, touched 12.6 s less in total. The
cost is copy: where the lane sounds into a late opening, the copy's level is expected
only from where that sound began, while the peer's 100 ms level frame there is still
diluted, so the loud start of a late word can stand over the expected copy and be
kept as own sound. On a peer whose track opens late on every word, or 250 ms late on
several, 0.06–0.76 s more copy stays at full level per synthetic episode, in up to 5 more
pieces, at −13 to +2 dB against the lane. Beside own sound the kept copy is not
confined to the 40/80 ms holds: across 200 random synthetic episodes it reached up to
1.78 s in one, and a 250 ms laugh 8 dB over the copy kept the lane at full level from
150 ms before it to 230 ms after it. Nothing at a single opening was found that tells a
late copy's start from an own laugh, so 'never trim more own sound than main' and
'never leave more copy than main' cannot both hold. The owner chose to keep own laughs
and breaths whole and accept slightly more leak on peers whose call app opens their
gate late.

**Late-opening copy is not reduced further.** On the peer opening 30–120 ms late on
every word, 2.5 s of the copy stays at full level, as on main. It is whole words, not
onsets: the 200 ms reach lends the peer's openings their word's level while the copy
there is still rising, which reads the coupling 3.4 dB low and the spread at 5.1 dB
instead of 1.7 dB, so copy bodies stand over the spread and count as own sound.
Re-reading the copy's level at the measured lead removes that copy but cuts the 100 ms
breath 4 dB over the copy whole, and five of six laughs beside a late-opening peer lose
6–100% where main kept them.

**Rejected** (#1130, #1134):

- Deciding per copy whether it needs the read-ahead from the lane's level in the
  frames the read-ahead raises (#1130). Own laughs sit in those frames, so a host who
  laughed four to six times switched it off, and a −70 dBFS mic floor alone switched
  the hold back on.
- One lead per episode, the 95th percentile of the openings' leads, skipping sound
  louder before an opening than after it (#1134's first round). The skip also threw
  out real copy: a late word's cut-off start, its consonant and the top of its swell,
  is louder than what follows the opening. And a percentile ignores late openings
  rarer than 5% of an episode. With 2–7 of 74 words late it read 0 ms and left up to
  twice the copy in twice the pieces (table above).
- Telling a late copy's start from own sound at each opening. A census of the
  openings found nothing that separates them: the fine-spectrum match with the
  peer's track after the opening was −0.1 to 0.2 for both, and the lane was louder
  before the opening than after it at 6 of 7 late openings and at every breath.
- The full read-ahead from where the lane's sound begins, or inside the word's first
  level frame. Both brought back main's trimming of laughs 4 dB over the copy and of
  repeated laughs: what trims a laugh is how far into the peer's word the expected
  level looks, not where the read-ahead starts.
- Not bridging 40 ms dips in the lane's sound: a breath ending 20 ms before an
  opening then read nothing ahead, and the copy at full level rose from 0.84 s to
  1.03 s.
- Letting the measured lead also decide where the copy can be. Synthetic episodes
  were unchanged, but on the lab tape the lane was turned down later after Caleb's
  words (886.25 s instead of 886.18 s), so 0.04 s more of the lab's level frames held
  Audra's copy at full level, though no sample over −62.7 dBFS changed.

**Lab tape** (rev 3b414c4c, Caleb's lane, on the bare and the realigned runs; the same
plans before and after the rebase onto per-channel judging, #1094/#1159): Audra's
and Lana's lanes are byte-identical to main. Caleb's plan changes where his mic is
near silent: main turns down 0.53 s more, 0.03 s of it his own sound over the copy on
the bare run, and the fix turns down nothing main keeps. Copy at full level (48.31 s
bare, 48.54 s realigned), chatter (1, 2) and Caleb words touched (0) match main.
Every sample whose gain changes is −62.7 dBFS or quieter. Caleb's mic is sounding
into 529 of Audra's 598 openings, so they still read the full 200 ms ahead; 21 read
nothing ahead and 48 part of it.

### Rejected: per-frame pitch and voice (#1066)

This section records the transcript bleed gate, which was removed (#5631; [de-bleed](#acoustic-follow-up-pre-compression-hybrid-de-bleed) replaced it). It is kept as history; none of it describes current behavior.

Level and timbre keep some of a peer's copy at full level: a copy that runs over
its usual level for whole phrases, and copy whose spectral match overlaps the
speaker's own sound. Three rounds tried to tell that copy from own voice per 10 ms
frame. Each frame's YIN f0 on the lane was compared with the peer's own track at the
copy lag. ECAPA or Resemblyzer embeddings judged runs of
1.5 s or more. None shipped, and the gate stayed level and timbre only.

- Round 1 called unpitched frames between copy pitch the copy. It cut a laugh
  injected 10 dB over the copy whole, and 21.2 s of untranscribed sound that main
  keeps.
- Round 2 cut only audio whose every pitch reading followed the peer. It was safe,
  but the unpitched copy between its cuts stayed, so the copy came in and out.
- Round 3 kept a run as own only with a syllable off the copy's pitch, and withdrew
  any cut that left a piece under 0.3 s.

Caleb's lane on the realigned lab episode, pitch only. The speaker backends moved
the copy at full level by at most 0.4 s:

| Caleb's lane | main | round 1 | round 2 | round 3 |
|---|---|---|---|---|
| Copy at full level (of 215.3 s) | 77.3 s | 42.7 s | 73.8 s | 73.0 s |
| of it at Audra's pitch | 16.4 s | 4.2 s | 12.9 s | 13.6 s |
| Owner-confirmed passages (of 17.4 s) | 3.62 s | 0.08 s | 3.20 s | 3.31 s |
| Kept copy pieces under 0.3 s | 8 | 1 | 39 | 5 |
| Unsuppressed Caleb words touched (of 2,372) | 0 | 0 | 0 | 0 |
| Untranscribed sound off Audra's pitch cut where main keeps it | 0 | 21.2 s | 0.11 s | 1.55 s |

Round 3 gained 4.3 s. On the owner-flagged passage at 1656.4 s the stem changed
−2.9 dB against main's −2.8 dB. Laughs and breaths injected 4–12 dB over the copy
lost no more than main takes, but at 2–3 dB over it one laugh in 144 lost 4% where
main keeps it whole, which the rule that own sound is never touched forbids.

What limits it is the copy's own unvoiced sound. 74% of the copy main keeps has no
pitch the lane can read: the peer's sibilants, and the ring after the peer's gate
shuts. In the owner-confirmed Audra-only passages, 23% of the copy's 30 ms readings
off her pitch stand more than 4 dB over what her own track predicts at the lag, up
to 19 dB, likely because the call software suppresses and gates her own track
there. By level and pitch that sound is a breath or a laugh, so no per-frame rule
can take it without risking own sound.

What would help instead:

- Better alignment, so retained-bleed alignment rather than the gate handles more
  of the copy: a per-track timing map (#1089) and the piecewise-lag residuals
  (#1090).
- Transcript attribution that stops keeping a peer's words as the lane's own
  (#1052). Reconcile now judges words at the copy lag
  ([above](#words-are-judged-at-the-copy-lag-1052)). On the unaligned lab run it
  moved "raid" and "Always" to Audra, but the 1656.4 s passage stays at −1.2 dB:
  the own-voice check keeps most of that copy, not a transcript word.
- Source separation, which would take the peer out of the mic rather than choose
  per frame. A future option.

---

## Synthetic and AMI fixtures

| Fixture | What it validates |
|---------|-------------------|
| `synthetic_bleed_60s` | Deterministic bleed SNR, reconcile suppressions, precorrect cross-track. Each word is its own tone: one stationary tone per track matched `echo_risk`'s time-shifted null and no path was measured (#774) |
| `ami_bleed_60s` | AMI word timings + synthetic overlap audio (headset WAV URLs unavailable) |

Build scripts encode the bleed recipes above:

- `scripts/build_synthetic_bleed_fixture.py`
- `scripts/build_ami_bleed_fixture.py` (imports `import_ami_words.py`, overlap windows from word timings)

AMI overlap pairs can exist without bleed tags if dominance stays under threshold — use synthetic_bleed as the **primary gold** for reconcile assertions; AMI as realism check (`e2e_real`).

---

## Manual bleed debugging

Listen-through checklist and CLI commands for `synthetic_bleed_60s` (12–16 s window) and `ami_bleed_60s`:

```bash
./scripts/run_bleed_debug_battery.sh
```

See [e2e-fixture-manual.md](e2e-fixture-manual.md#bleed-debugging).

## Related

- [transcript-precorrect.md](transcript-precorrect.md) — cross-track text sync after reconcile
- [speaker-attribution.md](speaker-attribution.md) — bleed-gated speaker pass
- [testing.md](testing.md) — `make e2e`, `make e2e-real`

## Reviewed bleed ranges

When a listener wants to review and manually mute a residual bleed passage beyond automatic pre-compression de-bleed, `propose_range_mute_tool(project_path, target, command_id)` stages a pending exact MUTE through the existing document command path. It cannot approve or apply. The interactive host reviews the pending audio and approves it in the GUI; an agent cannot approve at agent review `required` (`actor_not_permitted`; with agent review off it may approve only its own plain pending item). An approved mute preserves timeline duration, source media and transcript words, and supports History undo.

Current seals check selected clip geometry and media file identity, size and modification time. They do not hash file content or seal transcript metadata. A transcript change after discovery requires renewed review; it is not automatically detected as stale. Changed geometry or media revisions reject approval atomically. Approved timeline renders preserve the original mute envelope when a segment begins inside its fade or muted body, on every channel. Fractional source seek and trim timestamps retain FFmpeg microsecond quantization; different render paths can differ by one endpoint sample even with matching envelopes. Stateful FX can change later output, and premix peak normalization can change overall mix gain. Compare the selected stem and listen to the actual mix. Guest source-proxy timeline playback currently omits clip-local mute envelopes; use the rendered pending preview or host processed playback to review these edits.
