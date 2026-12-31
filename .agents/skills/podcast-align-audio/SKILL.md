---
name: podcast-align-audio
description: >-
  Conversation-clock alignment for multitrack podcasts: pipeline align_tracks
  (bleed/gaps scorer) plus require_align_accept gate; listen with play --compare,
  nudge clips, then `podcast align done`. Also covers pre-pipeline ingest suggest/verify.
  For session-clock concepts and anchor fine-tune only, see podcast-ingest-align.
---

# Align multitrack audio (conversation clock)

Use for **any** episode where speakers share one conversation but recorders
started/stopped at different times. Do **not** use file length as a sync signal
(except near-exact equal duration). Uncheck pipeline **Align tracks** when clips
are unrelated segments to arrange by hand.

Agents must **not** set `--unattended` / `PODCAST_BATCH` to skip the gate — clear
it with listen + `align_done_tool` (or an explicit waive). While the host reviews agent edits,
an agent's approved `pipeline_run` stops at this gate, and one that starts beyond it is refused, until the gate is
clear, whatever the mode or Batch setting says. The start-beyond check accepts a `done` or `waived`
review of the current align plans until `align_tracks` resets it to pending, so host-approved cuts,
clip moves and added media do not re-arm it (a host Undo or Go back restores the sign-off of that
step; a step that holds none reads an older build's status file, if the episode has one). The gate step itself stays
strict and judges the current clips, including when the run puts an unticked gate step back.

## Pipeline path (preferred after ASR)

Order: `transcribe_tracks` → **`align_tracks`** → **`require_align_accept`** →
`merge_transcript` → stems → reconcile.

| Step | Who | Behavior |
|------|-----|----------|
| `align_tracks` | Deterministic scorer | Locks first (`hold` when every dialogue stem is equal length, manifest `manual`); bleed phrase Δt when at least 5 weighted matches agree; moves above `align.large_move_sec` need waveform confirmation else `unconfirmed_hold`; else own-speech/VAD gaps; else late-join = first speech into a host silence (clear win vs identity); then bleed latency on every lane (its lag behind its own bleed on other mics, solved per lane across all pairs; moves a lane as `bleed_lag` only when its direct track trails its copy and its pairs agree within `align.bleed_lag_tolerance_sec`, proposes the shift when the copy arrives later, keeps a lane inside `align.bleed_lag_deadband_sec`; puts timing steps in each clip's quiet spans, including spans exposed by a normal slip of a clip trimmed before source end when the full map fits its timeline window); N speakers; whole-file clips re-placed and positive-base maps on whole files keep the physical source end, split/trimmed tracks slip source by the delta (edit points kept; ambiguous → track skipped with `skipped_reason`) |
| `require_align_accept` | Gate | Blocks until done/waived; `--unattended` auto-waives small moves when `align.accept.mode=waive_unattended` but stops on any move above `align.large_move_sec` |

### Gate (interactive / MCP)

An agent uses `align_done_tool` / `align_waive_tool`; the `done` and `waive` commands from your terminal follow the same agent review setting.

| Command / tool | Purpose |
|----------------|---------|
| `podcast align status` / `align_status_tool` | pending / done / waived + fingerprint |
| `podcast align brief` / `align_brief_tool` | Offsets, methods, clip geometry |
| `podcast align done` / `align_done_tool` | Clear gate after listen |
| `podcast align waive --reason …` / `align_waive_tool` | Explicit skip; the reason may be up to 2000 characters |

An agent's `align_done_tool` or `align_waive_tool` returns `pending_host_approval` while agent review is `required`; at `off` it applies as one History step the host can undo. While it waits the gate stays closed and the pipeline gate keeps stopping until the host approves. Never clear a gate another way. Never set `PODCAST_ACTOR=host` or unset your agent's variables to get past a refusal. From your terminal, the CLI `refine-done`, `refine-waive`, `align done` and `align waive` wait for the host the same way (`Held for host review:` at `required`; at `off` they apply); at `required`, `pipeline_run` and `pipeline_set_config_tool` refuse `unattended`. Stop, do not retry, and read `align_status_tool` after approval. A held cut approved before the stamp stays pending; the host re-approves it.

1. If pipeline stopped on the gate, read **`align brief`**.
2. **`play --compare --start 0 --end 90`** (and opening windows).
3. Nudge clips in Sharecut Studio (select-tool body drag, or `move_clips_tool` / `podcast edit move-clips`) if the rough clock is wrong. A host agent's nudge is held for host approval at agent review `required` (it applies at once at agent review `off` (the default)); the align is done only after the nudge has applied or the host has approved it, and the result is verified. Do **not** use `move_segment_tool` for that — it shuffles a time range on every dialogue track.
4. **`align done`** (or waive with reason). Re-running `align_tracks` resets pending.

Reading the brief: `hold` / `manual` stems are locked (equal length or manifest-pinned) and keep their established placement. Only a first-time identity hold without an established placement rebases onto the reference lead-in. Set `align.realign` to re-score: CLI `podcast pipeline run --realign`; MCP `pipeline_run(..., config={"align": {"realign": true}})` or `pipeline_set_config_tool(config=...)` (GUI: Pipeline pane "Re-align locked stems"). `unconfirmed_hold` rows keep the scorer's `candidate_offset_sec` at offset 0 because waveform xcorr did not confirm it; `align brief` lists `large_moves`. Listen, nudge with `move_clips_tool` if the candidate is real, then `align done`. Export QC flags an unaccepted `unconfirmed_hold` candidate until `align done`.

`bleed_lag` rows moved a lane by its measured recorder latency. Equal-length Zoom tracks can still trail their own bleed (the lab tape: Audra by 143 ms), which sounds like an echo or doubling on that voice. A/B the voice with `play --compare` before `align done`. A move needs a direct track that trails its own copy on another mic, because only latency does that. When the copy arrives later than the direct sound (a remote voice through a loudspeaker, or monitoring), the shift is only proposed, never applied, even with `--realign` and even when several mics agree. The summary then reads `<track>: bleed lag +0.30s proposed (a copy arrives 300 ms after the direct sound on 1 pair; ...)`. A single loudspeaker loop is this proposal, not a conflict. Listen, and nudge with `move_clips_tool` only if the lane really is late. A summary note `bleed lag pairs conflict: <track>` or `bleed lag drifting: <track>` means that lane was left in place: its pairs disagree beyond the tolerance or its lag trends across the episode inside stretches between steps (a lag that steps and holds is split into pieces, not flagged; a lane that both steps and drifts gets its offset, steps and `drift_ppm` together when the evidence is heard both ways or nothing conflicts; otherwise it gets at most its offset and `drift_ppm`, and the summary can say `<track>: latency steps not corrected on a drifting lane`, so A/B that voice after pauses). `<track>: latency steps not confirmed by the waveforms` means its steps rest on level evidence alone, which a live room can bend by up to 100 ms: A/B that voice after pauses and undo the align entry if it was in time before. The rest of this paragraph on drift and swaps is about a lane that steps and drifts when the joint solve is not used (`docs/pipeline.md`, Lane clocks, says when it applies). A note `latency steps are not corrected for N s of its audio` or `latency not confirmed ...` ends `(listen after pauses)`: A/B that voice there. Where the lane that steps and drifts is not the reference, run 1 gives it its offset and `drift_ppm` only in some sessions, more often in some shapes and at one drift sign than the other; in the others it is left in place, proposed, stepped as develop steps it, or moved with an offset and no rate, the steps note is not always printed, and a placed lane can sit up to about 0.2 s off in the stretches its steps leave uncorrected: listen to it after pauses. In some of these sessions the summary proposes a shift for such a lane as a loudspeaker or monitoring copy (`<lane>: bleed lag -0.38s proposed (a copy arrives ...`) where develop says `bleed lag drifting: <lane> (left in place)`; the placement is the same as develop's, and the cause is the lane's own drift and steps, not a loudspeaker or monitoring path, so listen before applying the proposal: applying it can help, and rarely hurts. With three or more tracks, if one recorder drifts against every other track, was the longest file, is in a stepped pair and the first plan flagged a lane, `ref=` names another track (the new plan is kept unless it flags more lanes) and the summary says `reference is <track>: <odd> drifts against every other track, so it was set aside as the reference`; steps alone never swap the reference, and a `Host` or manifest-pinned track is never set aside. A stepping reference, or a tie between stepping lanes, can get a summary note (none appears when no pair reads stepped), only where the lane really drifts (`<reference> is the reference and its latency steps are not corrected for the others`, or `latency steps in a/b are not corrected on a drifting lane`; the lane that steps is the one in most stepped pairs, a tie names the pair, and with two tracks the non-reference lane, the one placed against the reference): A/B those voices after pauses. A lane that only steps is never noted or swapped: it is stepped in its silences, flagged `left in place` where its pairs read `drifting` (a short session), or given one offset with no steps and no note. A re-run keeps a corrected lane's rate on its clip, but a lane that steps and drifts can read `drifting` and be flagged `left in place` on a re-run, and its steps note can appear late or drop; in a drift-and-steps session a swapped reference can be lost on a re-run, and the lanes placed against the stepping reference then sit on or between its levels (up to the step off), and a re-run can move them: A/B them. When the reference drifts and another lane steps, the first run or a re-run can also move that stepping lane onto one of its levels, with a summary note on some runs only (`<lane>: placed using a measured clock drift; latency jumps after pauses, theirs or the reference's, are not corrected (listen after pauses)`, also in each moved lane's plan detail), so A/B it after pauses. When a `Host` or the longest file drifts and steps, run 1 can move the other lanes onto or between its levels, move one and flag the other, move none (as develop), or, with no `Host`, swap the reference instead; its summary can carry the reference note (`<reference> is the reference and its latency steps are not corrected for the others`), the tie note (`latency steps in a/b are not corrected on a drifting lane ...`), the `placed using a measured clock drift` note, or none, and a re-run can print only `2 moved (...)` with no note. A moved lane can sit up to about the step (0.2 s; 226 ms measured) off the reference's base. Develop flags both lanes in some of these sessions (seeds 7, 11, 12, 1300 at +80 ppm) and moves both without a note in others (1300 at -80 ppm and 840 s, 1303, 8), where the head matches it. A re-run can also set the reference aside where run 1 did not, and move a lane that was correct by a few tens of ms (seed 2604 at +80 ppm, 600 s: run 1 places both lanes as develop does; run 2 sets the longest file aside (and run 3 repeats it), move a lane that sat exactly on the new reference by 24 ms, and re-place the set-aside lane at the new reference's start, 165 ms from where it sat, while the summary says `left in place`; develop leaves both lanes exact and flags them). A re-run can also swap the reference back. Listen to those lanes after pauses. A lane you nudged off its line is never reported as kept. On the next run it is moved back (after a nudge of more than about half a second sometimes only part of the way, so run align again until it no longer moves), flagged `left in place`, or on two tracks a copy later than the direct sound is proposed; which one happens depends on the session, not on the size of the nudge. Listen and nudge it back only if it sounds off. A flagged lane that carries its rate reads `left in place; clock rate ... kept: listen, and nudge only if it sounds off`. Lanes placed against a stepping reference (a `Host` or the longest file) can be flagged the same way on a re-run while keeping their rates: do not nudge them back by hand without listening. Read `bleed_latency.tracks` (`decision`, `reason`) and `bleed_latency.pairs` in the artifact. A lane the joint solve placed reads `apply` there and its pairs are not listed; a pinned lane keeps its entry from the one-latency solve, and its pairs with lanes the joint solve did not place. A summary note `clock drift not corrected: <lane> (<file>) drifts about N ms against the other tracks, ...` means nothing in the run follows that file's clock (for example a longest file that drifts with small latency jumps): run align again first; if the note stays, tell the host the file name, have them listen at the start, middle and end, then split and nudge clips or replace the file and run align again. No note does not prove there is no drift (two tracks never get it). On a manifest-pinned lane even a latency shift is only proposed (`manifest pin kept; align.realign to apply`); `--realign` applies it. A pinned lane gets no steps or drift rate, and its proposal comes from the one-latency-per-lane solve, so a pinned lane that solve flags `left in place`, or one that is the reference, gets no proposal. Music under the whole episode can hide a lane's steps with no note: listen to such an episode after pauses. `kept <track>` means the lane already sat within the deadband of its corrected placement, so re-running align does not move it. `<track>: bleed lag steps at N silences (110-220 ms; step cost 0.5 nats)` means the lane's latency changes during the episode (Zoom re-times a track after its talker pauses), so align split the lane in N of its silences and slipped each piece to its own latency. Steps and their cost are under `bleed_lag_segments` in the artifact (`step_cost`, `segments`). They come from one of two searches. The joint solve of steps and rate (`docs/pipeline.md`, Lane clocks) reads whole files and prices a step from the number of lags searched and of talk blocks. Its silence follows the mic: on an open mic with loud room tone it reaches 6 dB over that tone (up to 20 dB under the lane's voice, peaks 10 dB higher), so a step there can skip or repeat audible room tone, another voice or the talker's own very quiet sound; A/B those steps. Where the joint solve is not used, the step search reads every pair the lane shares with a track on the reference clock, chooses its cost by cross-validation, and steps only where 30 ms RMS is 45 dB under the lane's voice and every sample peak 35 dB under it (-60 and -50 dBFS on the lab tape). A re-run keeps the pieces and adds no history entry, and one undo of the align entry restores the single clip. A/B a stretch right after a long pause of that speaker, where the steps sit. A lone phrase between two long pauses can ride the piece before it when its own evidence is weak (on the lab tape, Audra at 568 s plays about 55 ms early); listen there too. A summary that says a lane's `timing not checked`, that lanes were `compared with each other but not with` the rest, that a lane was `placed +N.NNs by words and pauses alone and not checked`, or that `X and Y may be about N ms out of step` has not verified that alignment: listen where those voices answer each other before `align done`. The bracket after `out of step` says whether the run left the lane where it was, moved it off where faint bleed had it, or moved it elsewhere; either of the two voices can be the one that is off. Where a note says `this run changed the timing between` lanes, get those in time with each other before you move them together.

`N word starts missing from their own track (see comments)` means a call app's gate opened partway into a word: the speaker's track jumps straight to the word's level, in step with the word's copy on another mic. Bleed is never used as that speaker's audio, so the start is missing from the mix. Align moved each such word's start onto the opening (old start in `snapped_from`; every run puts it back and judges again, so re-runs in any order end the same) and left one `Align tracks` comment per word on that speaker's track. Play the span with the speaker's track and the named mic, then re-record, edit around the word, or resolve the comment (`resolve_comment_tool(..., by="agent")`; at agent review `required` an agent's resolve is held for the host) when the host keeps it.

A word whole on its own track but playing late (its track's sound matches the copy shifted back by the lead) is never flagged or moved, and nothing reports it: that is alignment left over, for `--realign`, a proposed shift, or the per-track timing map (#1089). The flag favours precision. It misses cuts shorter than about 70-80 ms, a cut that takes a word's whole first syllable, every clip on a lane with fewer than 20 whole starts or a gate that clips most openings, and everything in a noisy room (copy less than about 30 dB over the mic's floor), so no flags is not proof that no start is clipped.

List the comments with `list_comments_tool(..., include_resolved=false)` or `podcast comment list --open-only`. A resolved, replied or ticked comment survives re-runs and is never duplicated. Rule, limits and lab evidence: `docs/multitrack-ingest.md` § Word starts missing from their own track.

Upgrading: bleed now needs 5 clustered n-grams (was 2) plus `align.bleed_min_share`, so re-running align on an older project can give different offsets. `config={"align": {"min_bleed_matches": 2, "bleed_min_share": 0}}` restores the old bleed trust.

Artifact: `artifacts/alignment/conversation_align.json`.

A rerun whose inputs are unchanged since a run that moved nothing reuses that run (summary `reused alignment (inputs unchanged)`, sidecar `artifacts/alignment/reuse.json`); set `align.realign` to force a fresh plan and a fresh clipped-onset judgment (`artifacts/alignment/onsets.json`).

## Pre-pipeline ingest (optional)

Still useful before a project exists, or for VAD-only packs:

1. **`podcast ingest import DIR`** (or `ingest_import_folder_tool`) drafts `ingest.yaml` from a recorder export folder (videos count for their sound when it has no audio files; vendor hint is informational). An agent runs `--dry-run` first, reviews the labels, and passes `--speaker file=Name` overrides on the call that writes: it cannot replace a manifest, so a later change needs a new `--out` or the host. Does not copy audio or mint record URLs.
2. Or author `ingest.yaml` by hand with `session.reference_speaker` (several whole files per speaker OK — each stays one unsplit clip).
3. `podcast ingest suggest` → merge offsets → `ingest consolidate` (the host's: ask them to run it) → `ingest verify` → `play --compare`. Consolidate places each untrimmed clip on the session clock (guest `source_start` = lead-in, `timeline_start` 0); the reference speaker is `session.reference_speaker`. Pipeline `align_tracks` keeps that placement (guest offsets are rebased onto the reference clip).

Suggest is VAD-primary; pipeline align prefers **bleed phrases**, then **own-speech gaps**,
then **late-join occupancy** (first real island into a host silence that fits it).
Sparse one-off bleed bigrams are for listen diagnosis — not the default clock.

```bash
podcast ingest suggest \
  --audio-dir "/path/to/raw" \
  --manifest ingest.yaml \
  --analysis-start 0 \
  --analysis-duration 90 \
  --sweep-min 0 --sweep-max 240 --sweep-step 5 \
  --waveform-top 3
```

## Rules

1. **Recorder clock alignment** keeps each raw file as one clip; several files for one speaker move independently. After reconcile, use [podcast-mute-bleed](../podcast-mute-bleed/SKILL.md) for scoped retained-bleed corrections. That workflow may isolate complete direct phrases while preserving speech, unrelated audio, and manual placement locks on surviving fragments.
2. **Bleed is a clock** — same phrase on two tracks ⇒ same moment (before reconcile suppresses it).
3. **Bleed is not occupancy** — gap scoring uses own-speech / VAD, not raw ASR that includes the other mic.
4. **Never mark “aligned” from JSON alone** — listen with `play --compare`.
5. **Equal duration** — near-exact lengths soft-hold offset 0 when gaps/late-join are not confident; late joins use first-speech-into-host-silence occupancy.
6. **Never treat sparse bleed as gospel** — a single misheard bigram can help an agent listen-check; only agreed multi-match bleed is a scorer clock.

## MCP tools

| Tool | Purpose |
|------|---------|
| `align_status_tool` / `align_brief_tool` / `align_done_tool` / `align_waive_tool` | Accept gate |
| `ingest_import_folder_tool` | Draft `ingest.yaml` from a recorder export folder |
| `ingest_suggest_alignment_tool` | Pre-consolidate offset sweep + waveform PNGs |
| `ingest_verify_alignment_tool` | Post-consolidate VAD audit + `play_commands` |
| `play_compare_tool` | Sequential dialogue + premix audition |
| `play_audio_tool` (`compare=true`) | Same compare via play tool |
| `move_clips_tool` | Nudge clip `timeline_start` / `track_id` without a range shuffle (an agent's call is held for the host at agent review `required`; applied at once at agent review `off`) |

## Related

- Local retained-bleed alignment: `.agents/skills/podcast-mute-bleed/SKILL.md`
- Session clock concepts: `.agents/skills/podcast-ingest-align/SKILL.md`
- Pipeline order: `.agents/skills/podcast-pipeline-run/SKILL.md`
- Reference: `docs/multitrack-ingest.md`, `docs/pipeline.md`
