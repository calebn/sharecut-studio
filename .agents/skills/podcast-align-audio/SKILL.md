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
it with listen + `podcast align done` (or explicit waive).

## Pipeline path (preferred after ASR)

Order: `transcribe_tracks` → **`align_tracks`** → **`require_align_accept`** →
`merge_transcript` → stems → reconcile.

| Step | Who | Behavior |
|------|-----|----------|
| `align_tracks` | Deterministic scorer | Locks first (`hold` when every dialogue stem is equal length, manifest `manual`); bleed phrase Δt when at least 5 weighted matches agree; moves above `align.large_move_sec` need waveform confirmation else `unconfirmed_hold`; else own-speech/VAD gaps; else late-join = first speech into a host silence (clear win vs identity); then bleed latency on every lane (its lag behind its own bleed on other mics, solved per lane across all pairs; moves a lane as `bleed_lag` only when its direct track trails its copy and its pairs agree within `align.bleed_lag_tolerance_sec`, proposes the shift when the copy arrives later, keeps a lane inside `align.bleed_lag_deadband_sec`; puts timing steps in each clip's quiet spans, including spans exposed by a normal slip of a clip trimmed before source end when the full map fits its timeline window); N speakers; whole-file clips re-placed and positive-base maps on whole files keep the physical source end, split/trimmed tracks slip source by the delta (edit points kept; ambiguous → track skipped with `skipped_reason`) |
| `require_align_accept` | Gate | Blocks until done/waived; `--unattended` auto-waives small moves when `align.accept.mode=waive_unattended` but stops on any move above `align.large_move_sec` |

### Gate (interactive / MCP)

| Command / tool | Purpose |
|----------------|---------|
| `podcast align status` / `align_status_tool` | pending / done / waived + fingerprint |
| `podcast align brief` / `align_brief_tool` | Offsets, methods, clip geometry |
| `podcast align done` / `align_done_tool` | Clear gate after listen |
| `podcast align waive --reason …` / `align_waive_tool` | Explicit skip; the reason may be up to 2000 characters |

1. If pipeline stopped on the gate, read **`align brief`**.
2. **`play --compare --start 0 --end 90`** (and opening windows).
3. Nudge clips in Sharecut Studio (select-tool body drag, or `move_clips_tool` / `podcast edit move-clips`) if the rough clock is wrong. Do **not** use `move_segment_tool` for that — it shuffles a time range on every dialogue track.
4. **`align done`** (or waive with reason). Re-running `align_tracks` resets pending.

Reading the brief: `hold` / `manual` stems are locked (equal length or manifest-pinned) and keep their established placement. Only a first-time identity hold without an established placement rebases onto the reference lead-in. Set `align.realign` to re-score: CLI `podcast pipeline run --realign`; MCP `pipeline_run(..., config={"align": {"realign": true}})` or `pipeline_set_config_tool(config=...)` (GUI: Pipeline pane "Re-align locked stems"). `unconfirmed_hold` rows keep the scorer's `candidate_offset_sec` at offset 0 because waveform xcorr did not confirm it; `align brief` lists `large_moves`. Listen, nudge with `move_clips_tool` if the candidate is real, then `align done`. Export QC flags an unaccepted `unconfirmed_hold` candidate until `align done`.

`bleed_lag` rows moved a lane by its measured recorder latency. Equal-length Zoom tracks can still trail their own bleed (the lab tape: Audra by 143 ms), which sounds like an echo or doubling on that voice. A/B the voice with `play --compare` before `align done`. A move needs a direct track that trails its own copy on another mic, because only latency does that. When the copy arrives later than the direct sound (a remote voice through a loudspeaker, or monitoring), the shift is only proposed, never applied, even with `--realign` and even when several mics agree. The summary then reads `<track>: bleed lag +0.30s proposed (a copy arrives 300 ms after the direct sound on 1 pair; ...)`. A single loudspeaker loop is this proposal, not a conflict. Listen, and nudge with `move_clips_tool` only if the lane really is late. A summary note `bleed lag pairs conflict: <track>` or `bleed lag drifting: <track>` means that lane was left in place: its pairs disagree beyond the tolerance or its lag trends across the episode inside stretches between steps (a lag that steps and holds is split into pieces, not flagged). Read `bleed_latency.tracks` (`decision`, `reason`) and `bleed_latency.pairs` in the artifact. On a manifest-pinned lane even a latency shift is only proposed (`manifest pin kept; align.realign to apply`); `--realign` applies it. `kept <track>` means the lane already sat within the deadband of its corrected placement, so re-running align does not move it. `<track>: bleed lag steps at N silences (110-220 ms; step cost 0.5 nats)` means the lane's latency changes during the episode (Zoom re-times a track after its talker pauses), so align split the lane in N of its silences and slipped each piece to its own latency. The steps come from every pair the lane shares with a track on the reference clock, in both directions, and the step cost is chosen for this recording by cross-validation; both are under `bleed_lag_segments` in the artifact (`step_cost`, `segments`). Each step skips or repeats only silence: 30 ms RMS under -60 dB and every sample under -50 dBFS. A re-run keeps the pieces and adds no history entry, and one undo of the align entry restores the single clip. A/B a stretch right after a long pause of that speaker, where the steps sit. A lone phrase between two long pauses can ride the piece before it when its own evidence is weak (on the lab tape, Audra at 568 s plays about 55 ms early); listen there too.

`N word starts missing from their own track (see comments)` means a call app's gate opened partway into a word: the speaker's track jumps straight to the word's level, in step with the word's copy on another mic. Bleed is never used as that speaker's audio, so the start is missing from the mix. Align moved each such word's start onto the opening (old start in `snapped_from`; every run puts it back and judges again, so re-runs in any order end the same) and left one `Align tracks` comment per word on that speaker's track. Play the span with the speaker's track and the named mic, then re-record, edit around the word, or resolve the comment (`resolve_comment_tool(..., by="agent")`) when the host keeps it.

A word whole on its own track but playing late (its track's sound matches the copy shifted back by the lead) is never flagged or moved, and nothing reports it: that is alignment left over, for `--realign`, a proposed shift, or the per-track timing map (#1089). The flag favours precision. It misses cuts shorter than about 70-80 ms, a cut that takes a word's whole first syllable, every clip on a lane with fewer than 20 whole starts or a gate that clips most openings, and everything in a noisy room (copy less than about 30 dB over the mic's floor), so no flags is not proof that no start is clipped.

List the comments with `list_comments_tool(..., include_resolved=false)` or `podcast comment list --open-only`. A resolved, replied or ticked comment survives re-runs and is never duplicated. Rule, limits and lab evidence: `docs/multitrack-ingest.md` § Word starts missing from their own track.

Upgrading: bleed now needs 5 clustered n-grams (was 2) plus `align.bleed_min_share`, so re-running align on an older project can give different offsets. `config={"align": {"min_bleed_matches": 2, "bleed_min_share": 0}}` restores the old bleed trust.

Artifact: `artifacts/alignment/conversation_align.json`.

A rerun whose inputs are unchanged since a run that moved nothing reuses that run (summary `reused alignment (inputs unchanged)`, sidecar `artifacts/alignment/reuse.json`); set `align.realign` to force a fresh plan and a fresh clipped-onset judgment (`artifacts/alignment/onsets.json`).

## Pre-pipeline ingest (optional)

Still useful before a project exists, or for VAD-only packs:

1. **`podcast ingest import DIR`** (or `ingest_import_folder_tool`) drafts `ingest.yaml` from a recorder export folder (audio-only; vendor hint is informational). Review labels; `--speaker file=Name` to override. Does not copy audio or mint record URLs.
2. Or author `ingest.yaml` by hand with `session.reference_speaker` (several whole files per speaker OK — each stays one unsplit clip).
3. `podcast ingest suggest` → merge offsets → `ingest consolidate` → `ingest verify` → `play --compare`. Consolidate places each untrimmed clip on the session clock (guest `source_start` = lead-in, `timeline_start` 0); the reference speaker is `session.reference_speaker`. Pipeline `align_tracks` keeps that placement (guest offsets are rebased onto the reference clip).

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
| `move_clips_tool` | Nudge clip `timeline_start` / `track_id` without a range shuffle |

## Related

- Local retained-bleed alignment: `.agents/skills/podcast-mute-bleed/SKILL.md`
- Session clock concepts: `.agents/skills/podcast-ingest-align/SKILL.md`
- Pipeline order: `.agents/skills/podcast-pipeline-run/SKILL.md`
- Reference: `docs/multitrack-ingest.md`, `docs/pipeline.md`
