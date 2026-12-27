---
name: podcast-play-audition
description: >-
  The agent's ears and the user's playback. You cannot hear: before you approve,
  after you apply, and before you export, run audition_context_tool /
  `podcast play context` on every join and suspect window to measure what a
  listener would hear (speech_crosses_cut = a cut through a voiced onset or tail
  with the ms removed and the edge to trim to; echo_risk = same-room bleed, pair,
  lag, level; hum, clipping, stale stems, captions per track). Also plays audio
  by transcript topic or time range on the user's speakers when they say play,
  listen, hear, or audition.
---

# Play / audition audio

## Ears for an agent that cannot hear

Run **`audition_context_tool`** (CLI `podcast play context --start … --end …`) on
every applied join and every window you are about to sign off, before `render_final`
/ `export_deliverables`. It measures the audio; captions alone cannot show a clipped
word or a doubled voice. Read `hypotheses[]` and act on `next`:

| Code | What was measured | Do |
|------|-------------------|----|
| `speech_crosses_cut` | Voiced speech runs through a clip edge at a join in the window (raw source energy + voicing, not word times). `evidence.direction` is `clipped_onset` or `clipped_tail`, `removed_ms` how much voice the cut removed, `voice_edge_source_sec` where the voice really starts/ends, `asr_disagrees` when the transcript put the cut between words, `session_join` whether every track has an edge there. | Call exactly `evidence.fix`: `trim_clip_edge_tool(clip_id, edge, source_sec, mode)`. `mode=ripple` on a session-wide cut moves every track's edge together; `mode=gap` on a track-local edge moves only that edge. A ripple that would cut another speaker returns `needs_confirmation`; preserve the hold for explicit interactive approval in Studio. Or `suggest_handoff_cut_tool` to move the cut to a real silence. Then `render_preview` and re-check: the join reads clean (no `speech_crosses_cut`), or `join-sweep` passes it as `inaudible_splice`. A track whose own edge cannot move the full amount gets silence instead, so the tracks still move together. **End state:** if a join still `fail`s after the suggested fix, listen to it once (`play_audio_tool` ±1.5 s) and either accept it or record a waiver in your report; do not loop on it. A `join-sweep` row with a `speech` crossing is never a pass, whatever its verdict. After the host undoes, check the clip edges (`list_clips_tool`) rather than counting steps: a render records a history entry only when auto-reconcile changed transcript metadata. |
| `echo_risk` | One dialogue mic carries another speaker at one consistent lag far more often than the same two mics time-shifted (its null): `source_track_id`, `bleed_track_id`, `lag_ms`, `level_db`, `consistent_rate` vs `null_consistent_rate`, `examples`. The mix doubles that voice. | **Confirm before de-bleeding.** Listen with the `suggested_listen` compose entry at the first example, or read the per-pair evidence (a real path is several times its null; a remote guest has no acoustic path to the room). Then **podcast-mute-bleed** (`debleed_tracks_tool`, or `diagnose_bleed_tool` to verify residual bleed before/after). Transcript suppression alone leaves the echo in the mix. |
| `clip_skew` | Two tracks drifted apart relative to their alignment (at the window midpoint or across an interior join): a single-track ripple (a trim or cut on one track only) moved that track's later clips. `clip_skew.pairs[].skew_sec`. | Ask the host to undo, or redo it as a ripple trim (`trim_clip_edge_tool` `mode=ripple`), which moves every dialogue track. `source_delta_sec` alone is not skew (alignment offsets, room-tone fills, one-track rolls at session joins, punches, and solver `ClipTiming` steps are fine). |
| `clipping_in_window` / `hum_in_window` | Windowed astats / hum on the span; clipping needs a peak at or above -20 dBFS (near-silent gated tracks no longer trip it). | **podcast-audio-cleanup**. |
| `stale_render` | Stems or premix do not match the timeline; `limits` also says `echo_check_needs_fresh_stems` unless `fresh=true` measured the rendered window lanes. | `render_preview`, or pass `fresh=true` to measure the current window on the fly. |

Reconciliation can measure directed bleed from raw media when stems are absent. In `audition_context_tool`, `echo_risk` prefers fresh stems when available (covering the wider analysis span) and falls back to the rendered window lanes under `fresh=true` when stems are stale or missing — so one `fresh=true` call returns both live `speech_activity` and `echo_risk` without a full re-render.

`podcast edit join-sweep` / `join_qa_sweep_tool` runs the join checks on **every**
splice in one call (each row has `speech`, the report `speech_cross_count`); use it
after a content cut, then `play context` on the flagged joins for the full picture.
A splice both of whose sides are 18 dB or more under the track's own voice floor passes as `inaudible_splice`; a row
with a `speech` crossing is never a pass (the cut goes through that track's own voice,
fix it); `review` means listen. A join that still `fail`s after its fix gets one
listen, then accept or waive (see the table).
Word times are not enough for cut decisions: on the lab tape Whisper placed an
onset 490 ms late and the forced aligner 850 ms late; the energy check is what
catches the clipped entry, with or without the aligner model installed.

## Harness

**MCP (preferred for NL):**

| Tool | When |
|------|------|
| `audition_context_tool` | **Your ears.** Every applied join, every window before sign-off, and before play when diagnosing overlap / desync — per-track captions, stem freshness, typed `hypotheses[]` (`speech_crosses_cut`, `echo_risk`, hum, clipping), `suggested_listen[]`. Pass `windows=[{"start_sec": ..., "end_sec": ...}]` or `[{"edit_id": "...", "pad_sec": 0.5}]` (up to 20 entries) to batch-audit multiple windows in one compact `audition_context_batch.v1` call with top-level `verdict` (`clean` / `needs_attention` / `stale_blind`), `actionable_issues[]`, and shared episode metadata (`render_status`, `effects_by_track`, `limits`, deduplicated `prosody_hints`). Pass host-only `include_audio=true` (window `<= 6.0 s`, optional peak-safe `boost_db` in `[-24, +24]` dB) to attach a bounded 16 kHz mono WAV MCP `AudioContent` clip alongside the JSON report |
| `triage_review_queue_tool` / `resolve_triage_item_tool` (resolving is host only; an agent is refused) | Single-call ranked review bundle across pending edits, `deferred_queue`, and `low_confidence` words (with cross-track audible + suppressed bleed captions, `LevelProfile` `floor_margin_db`, Whisper/speaker/prosody evidence, and opt-in bounded `AudioContent` clips) plus host-only History-safe pre-resolution through `resolve_triage_item_tool` (an agent reads the queue and proposes), which preserves `speech_crosses_cut` safety gates; pass `item_ref` as `item_id` (or `expected_text` with a bare id) to resolve a word, and `audio_item_ids` accepts an `item_ref` too |
| `diagnose_bleed_tool` | Not a guest tool, read-only before-vs-after acoustic bleed diagnostic (works with zero pre-existing stems): measures peer-only residual bleed, ±500 ms local overlap-normalized NCC (`comb_filter_risk`, `echo_risk`, `clean`), room-floor continuity / pumping / dropout, own-speech preservation, and root-cause attribution (`not_enabled_in_pipeline`, `echo_lag_gt_40ms`, `lag_gt_300ms`, `shielded_by_unsuppressed_word`, `shielded_by_untranscribed_span`, `missing_transcript`, `peer_only_lt_20s_abstain`, `attenuate_20db_residual`, `off_speaker_zero_lag_mismatch`, `clobbered_bleed_restore`), with opt-in bounded raw-vs-processed A/B `AudioContent` clips (`include_audio=true`, `boost_db`). CLI: `podcast bleed diagnose` |
| `play_transcript_query_tool` | User names a topic or phrase — *"play where they talk about family"* |
| `search_transcript_tool` | Preview matches before playing (multiple hits) |
| `play_audio_tool` | Explicit time range or after you already have start/end |
| `play_compose_tool` | Simultaneous mix of a **subset** of tracks (e.g. host+guest, no music) for a timeline window |
| `play_audio_tool` (`follow_transcript=true`) | Gated mix or per-track audition after bleed suppress |
| `play_ab_tool` | **Before/after history A/B** — extract both snapshots first, hear A→~0.4s gap→B in one call |
| `play_ab_wavs_tool` | Replay two existing `play_cache` WAVs back-to-back (same concat) |
| `play_pending_preview_tool` | **Pending remove or mute** — Current / Suggested (the approved result) / A/B; does not mutate |

**CLI:**

```bash
podcast play context --project episode.sharecut --start 924 --end 930
podcast play --project episode.sharecut --query "family"
podcast play --project ... --query "pricing" --match 1 --padding 2
podcast play --project ... --source processed:host --start 12 --end 25
podcast play --project ... --source track:host --start 0 --end 10   # raw, no FX
podcast play --project ... --source premix --start 30 --end 45 --rerender
podcast play --project ... --start 145 --end 176 --follow-transcript
podcast play --project ... --source processed:olga --start 145 --end 176 --follow-transcript
podcast play --project ... --start 145 --end 176 --follow-transcript --compare
podcast play compose --project ... --track-ids host,guest --tier processed --start 12 --end 18
# Before/after probe (history indices): one call, no long gap between takes
podcast play ab --project ... --before-index 53 --after-index 55 \
  --source processed:vicky --start 74 --end 83 --gap 0.4
# Pending edit: Suggested renders the window as approving ships it (ripple, paced pad, fades)
podcast play pending-preview --project ... --edit-id cut1 --mode suggested
podcast play pending-preview --project ... --edit-id cut1 --mode ab --gap 0.4
```

## Audition context (captions before play)

When the user hears “two conversations at once,” overlap that isn’t simple crosstalk, or anything after ripple/tighten, call **`audition_context_tool`** (or `podcast play context`) **before** `play_audio_tool`:

1. Returns `schema: audition_context.v2` with per-track transcript text for the **timeline** window, `window.clock`, per-span `clock: source`, and a compact interleaved **`word_timeline`** (`clock: "timeline"`, `unit: "sec"`, `truncated`, `entries[]`, capped at 256 words) present at every `detail` level (and on `comparison.suggested`). Each `word_timeline.entries[]` item gives `track_id`, `text`, and window-clamped timeline `start`/`end`, omitting absent/false optional keys: positive audible `gap_before_sec` (not distorted by suppressed bleed), ASR uncertainty (`confidence`, `segment_avg_logprob`, `segment_no_speech_prob`, `suspect_hallucination`, `overlong`), and suppressed bleed tags (`suppressed: true`, `suppressed_reason`, `dominant_track`) — use it to diagnose crosstalk, misattribution, and cut gaps in one call without extra `get_transcript` / `audibility_map` lookups. Use `auxiliary_tracks` to find music and sound-effect placements that overlap the window. Each has its clip and source IDs and full paired timeline and source bounds in seconds. The track's `muted` field shows its saved mute state.
2. `hypotheses[]` are typed (`code`, `severity`, `confidence`, `evidence`, `next.fix.autonomy`). Treat `heuristic` as present-only. `auto_ok` is re-render / re-reconcile only; editorial/FX changes stay `needs_approval`. Windowed `hum_in_window` / `clipping_in_window` fire at **every** `detail` when the span is ≤60s (DSP on the span, not the whole stem). Longer windows emit `dsp_unavailable` instead of a full-file FFT. `speech_crosses_cut` and `echo_risk` (table above) fire at every `detail` regardless of span; the join check reads raw source around each clip edge, the echo check needs fresh stems.
3. `suggested_listen[]` gives ready-to-call play args (`source` premix / `processed:<id>`, or `track_ids` for `play_compose_tool`). Use `hypotheses[].next.listen` instead of inventing ranges.
4. `clip_skew.pairs` may list source-clock deltas at window mid. Unequal per-track cuts make those clocks diverge — remaining-clip math, not recorder desync. Do **not** run `podcast-align-audio` from it. Captions come from each track's `source_spans`. `stale_render` is the mix-trust warning.
5. Flags **`stale_render`** / **`stale_reconciliation`** so you don’t trust a stale premix against current captions (`limits` includes `needs_rerender` when stale).
6. Includes **comments**, **active effects** (non-bypassed), and **pending/applied edits** overlapping the window. Each pending `filler:acoustic` edit adds an `acoustic_gap_filler` hypothesis (`needs_approval`; `evidence` carries the edit id and its own `timeline_start` / `timeline_end`) — audition that span with `play_pending_preview_tool` before approving, since it may be a breath, laugh, or missed word.
7. `detail="full"` expands edit and comment payloads. `detail="visual"` adds waveform and spectrogram PNGs and `events[]` for their plotted labels. When the audio extract proves the full plot clock, use `word_boundaries.entries` for the wider list of word placements. Each row gives the lane, timeline bounds (`t`, `t_end`), plot bounds (`x`, `x_end`), and saved `suppressed` and `audibility_status`. A null status means unclassified. `word_boundaries.truncated` signals that more than 256 entries overlap that lane's window. Read the PNG for audio degradation (`plot.read_for`).
8. `summary` is a one-line caption dump for chat; `warnings[]` are one prose line per hypothesis (same count).
9. `limits` always includes `cannot_hear` — the model does not hear; play for the human. `whisper_word_times` means at least one dialogue track in the window still carries Whisper's own word times (`tracks[].word_aligner` is `null`; no forced aligner ran): treat word edges as approximate (measured 120 ms early at a lab cut, #775) and audition a cut point before trusting it. `podcast bootstrap --component word-aligner` then **Re-time words** (or `pipeline_run(retime_words=true)`; the host's CLI: `pipeline run --retime-words`) fixes it; with the model installed, alignment is on by default (#780).
10. Captions include **muted** dialogue tracks so `muted_track_speaking` can fire. The mix, play and bounce skip muted tracks; their stems still render, so an unmute plays in sync.
11. Host `full` and `visual` reports add `tracks[].speech_activity` for windows up to 60 seconds. When measured, `rms_dbfs` and Silero `voiced` decisions share a 32 ms timeline grid starting at `start_sec`. `end_sec` marks the end of the last full frame. A whole `voiced` column of `null` means the detector was unavailable. Use the measurements to locate a range for human audition. When DSP runs, every host detail level (`summary`, `full`, `visual`) also exposes `tracks[].acoustics` (`rms_level_db`, `peak_level_db`, `crest_factor`, `dynamic_range_db`, `hum_detected`, optional `hum_db`/`hum_prominence_db`, and `level_profile` `speech_db`/`room_db`/`audibility_floor_db`/`floor_margin_db`) without generating PNGs; `full` and `visual` add a text-native ~100 ms `energy_contour` (`step_sec`, `start_sec`, `levels_db`) and top-level `join_continuity[]` splice metrics (verdict, risk, click/48 kHz click spikes, `level_jump_db`, `noise_floor_db`, `join_in_mode`, fade lengths, `gate_fill_active`) for any clip join inside the window.
12. Each track carries a **`prosody`** window (pitch, rate, energy, voice quality, prominent words, phrase boundaries) read from the pipeline's cached profile (`analyze_prosody` step) — never recomputed here. `status: "fresh"` has `segments[]` (timeline-mapped, each with a one-line `line` summary); `"missing"`/`"stale"` carries a `hint` (run `pipeline_run(only_step="analyze_prosody")`, or the host's `podcast pipeline run --only analyze_prosody`, after reconcile/precorrect, the pipeline step never ran because `praat-parselmouth` is not installed, or the staged (written, not just viewed) Pipeline-tab / `pipeline_set_config_tool` `prosody.*` settings differ from the ones the profile was computed with). `"unavailable"` carries a redacted `error` (the cache file is unreadable; re-run `analyze_prosody`). Top-level `prosody_notes` has up to 8 one-line summaries across tracks — quote them for delivery feedback ("energy drops in the last third", "monotone stretch") instead of guessing from the transcript alone. See [pipeline.md § Prosody profile](../../../docs/pipeline.md#prosody-profile).

13. For a pending remove or mute, host `full` and `visual` include `edits.pending[].cut_edges`. Read each exact timeline range, the affected lanes, the measured quiet spans before and after each edge, and other dialogue lanes' `peer_voiced` decisions. `null` peer evidence means no measured detector decision there. If edges or quiet evidence are unavailable, pick another audition window or use the existing held and handoff tools. Use `audio_check` and play the current and suggested cut before approving.
14. In host `visual`, use `combined_waveform.waveform_png` to compare up to four labeled dialogue rows on the shared timeline. The lane metadata names fresh stem, fresh window render, raw source, or unavailable full-window audio. Purple `bleed_muted` spans mark saved off-speaker mute coverage on fresh stems and window renders, excluding saved Bleed Restore choices. Use the waveforms or human audition to check what actually sounds together.
15. If saved stems lag an edit, use host `audition_context_tool(fresh=true)` or `podcast play context --fresh`. To compare one pending remove or mute in a window that contains it, set `compare_edit_id` or `--compare <pending-id>`. Use the top-level fields for Current and `comparison.suggested` for Suggested. Read each side's own timeline and sample bounds. Captions and word boundaries follow the selected recordings. Sample peak describes the rendered dialogue window before mixing. Integrated LUFS is null when the window is shorter than 400 ms or no signal passes the gate. These reports do not apply the edit or replace saved stems.


Do not skip this step when reviewing multitrack join quality or when the user reports disparate dialogue in the mix. With explicit selected bleed lane and finite start/end, alignment can discover complete direct owner phrases even without copy words; otherwise it remains transcript-seeded. Both origins exclude explicit foreign attribution from owner seeds, even when a manual decision retains the text. The completed selected-source interval must also be free of explicit foreign attribution, including suppressed/ignored rows present in raw evidence. Every active unmuted placed peer must validate or the bounded planner abstains; an unknown peer may be excluded only by full-channel quiet evidence. An alignment preview reporting `no_retained_bleed_candidate` has neither a permitted transcript seed nor an eligible bounded owner phrase for that lane/window. It has not measured alignment or ruled out a delayed copy; review the actual mix and keep listener review pending.

**Use other tools for:** export loudness, fused join risk scores (`join_qa_sweep_tool`), per-word bleed maps (`audibility_map_tool`), premix PNGs, MOS, hypothetical FX without a project mutation, share-guest compose. Share agents use `guest_audition_context`, not this host tool.

**`--follow-transcript`** — attenuate only audio with a measured directed bleed path. The plan keeps the source speaker's speech and preserves uncertain or untranscribed audio. It does not silence every span without a non-suppressed word. The default source `premix` produces a gated mix of dialogue tracks. `processed:<id>` produces one gated track. `--compare` plays each gated track, then the gated mix. Each take applies the track's output gain. When FFmpeg measures a true peak above `mix.premix_peak_ceiling_db`, playback trims the output to that ceiling and never boosts it. If peak measurement fails, playback logs a warning and writes the untrimmed output. This is a peak limit, not loudness normalization.

**`play_compose_tool` / `podcast play compose`** — simultaneous mix of named `track_ids` (processed or raw) for a timeline window, written to `play_cache`. Use when `suggested_listen` has `track_ids`, or when diagnosing bleed/overlap without music or a third mic. Does **not** mutate mute/solo/FX. Each track plays at its output gain (staging `gain_db` + saved `fader_db`, minus whatever a segment render already baked in). The window is summed at unity and trimmed under `mix.premix_peak_ceiling_db` only when it would peak above it, so it never clips.

## Default: simultaneous full mix

**When the user asks to play a section, moment, or time range, default to all tracks playing at once — the `premix` (full mix), not one track at a time.** Multitrack podcasts have crosstalk and back-and-forth; hearing every speaker together is almost always what the user means by "play that part."

- **Play a section / time range / "that part"** → `play_audio_tool` with `source="premix"` and timeline `start_sec` / `end_sec` (simultaneous mix of all dialogue tracks).
- **Single-track** (`processed:<id>` / `track:<id>`) and **sequential `--compare`** are opt-in only — use them when the user explicitly asks to isolate a speaker or check alignment/bleed, never as the default for "play the section."
- `play_transcript_query_tool` auditions the matched speaker's track by design (topic on the person who said it); when the user wants the whole moment rather than just that speaker, prefer `play_audio_tool` on `premix` over the matched-track query.

## Shared DAW session (bidirectional)

Agent, CLI, and DAW tabs are clients of `SessionSyncService` (typed commands → sqlite log → snapshot / WebSocket). See `docs/session-sync.md`. The only store is `artifacts/session/sync.db`; read it with `get_session_state_tool`. See `docs/session-sync.md` § MCP / CLI "Process boundary" for how quickly a tab sees a command from this process versus host MCP.

| Tool | When |
|------|------|
| `get_session_state_tool` | Before “cut from here”, “what am I hearing?”, or any prompt that needs playhead/selection/region |
| `get_session_presence_tool` | Who is looking at what — cursor (time or chrome `anchor`), selection, viewport, transport, follow, and `ui` (tab, audition, mute/solo). Humans can follow the Agent avatar while it auditions. |
| `seek_session_tool` / `set_session_playing_tool` / `stop_session_tool` | Move or pause the DAW **without** OS `afplay` (`stop_session_tool` pauses in place; the GUI Stop button returns to the play start; K pauses and returns) |
| `set_session_mode_tool` | Switch Full mix / Edited stems / Original in the viewer |
| `set_session_region_tool` | Highlight a span; optional `playing=true` for browser-only audition |
| `play_*` tools | OS audio (`dry_run=false` → `PlayOsAudio`) **or** DAW browser (`dry_run=true` → `AuditionInViewer`); both seek/highlight. Real play does **not** start browser transport (avoids double audio). |

CLI: `podcast session status|seek|stop|mode|region`. Prefer real play (`dry_run=false`) when the user should hear speakers; the DAW follows visually. Use `set_session_playing` / `set_session_region(..., playing=true)` for browser-only audition.

## Workflow

1. Confirm `episode.sharecut` path and that transcripts exist (`transcribe_track` or `get_transcript` — if empty, transcribe first; while the host reviews agent edits `transcribe_track` replies `pending_host_approval`, so wait for the host).
2. **Section / time range** (default) → `play_audio_tool` with `source="premix"` and timeline `start_sec` / `end_sec` (run `render_preview` first if premix missing, or `rerender=true`). All tracks at once.
3. **Topic / quote request** → `play_transcript_query_tool(project_path, query="…")` when the user wants the speaker who said it; otherwise get `timeline_start`/`timeline_end` from `search_transcript_tool` and play that window on `premix`.
4. **Multiple matches** → `search_transcript_tool` → show snippets → `play_audio_tool` on the chosen `timeline_*` window (or `play_transcript_query_tool` with `match_index` for single-speaker audition).
5. Return the JSON `tier` field (`stem`, `segment_render`, `raw`, `premix`) so the user knows what they heard. If `render_busy` is true (only with tier `premix`), another render held the lock and the premix already on disk played: tell the user it may be the previous render and retry after that render finishes. A busy lock during a processed `--rerender` plays a `segment_render` of the current edits instead and does not set `render_busy`. After `history_restore_tool` or an undo without `--rerender`, expect `segment_render` for tracks the move changed until stems are reassembled (unchanged tracks keep playing their stem). If the DAW is open, it will already show the same span at once over host MCP (`http://127.0.0.1:8765/mcp`); from stdio MCP or the CLI, within about a second (the Studio process's cross-process watcher, #695). When the user refers to “here” / the playhead, call `get_session_state_tool` first. To play what a named person is hearing, call `get_session_presence_tool` then `seek_session_tool` / `set_session_region_tool` at their playhead.

## Rules

- **Clocks:** `play_audio_tool` `start_sec`/`end_sec` for `processed:<id>`, `premix`, and `export` are **timeline seconds** (the edited/deliverable clock). When you get times from `search_transcript_tool`, use the match's **`timeline_start`/`timeline_end`**, not `start`/`end` (those are source-media seconds for cut decisions). `play_transcript_query_tool` already resolves this for you. Raw `track:<id>` also accepts timeline seconds and maps that range to the untouched source file. A `null` `timeline_start` means the span was cut away.
- Query search is **substring** on transcript text, not semantic embeddings — pick distinctive words from what the user said.
- Without transcripts, search/play by topic will fail; transcribe or seed canned transcript first.
- NL play does not modify the project; cuts still use edit tools and, by default, the host approves them in Studio Review (when the host lets assistants apply directly, agent review `off`, an agent's cut applies at once, so audition with `audition_context_tool` before cutting).
- For listen-after-edit, prefer `processed:<track_id>` or `play_transcript_query_tool` over raw `track:<id>` unless checking alignment.
- Do **not** use `--compare` (sequential per-track then mix) unless the user explicitly asks to compare tracks — default section playback is the simultaneous `premix`.
- For **before/after history probes** (keep/tweak/undo loops), use `play_ab_tool` / `podcast play ab` — never `history_restore_tool` → play → undo → play (that inserts a long dead gap while stems rebuild). Default silence between A and B is **0.4s**. Replay cached extracts with `play_ab_wavs_tool` when you already have both WAVs.
- For a **pending remove or mute**, use `play_pending_preview_tool` / `podcast play pending-preview` (`suggested` default, or `current` / `ab`). Current renders the window as the project is now. Suggested approves the edit on a snapshot and renders the window, so you hear the ripple, the `replace_gap_sec` paced pad, the fades and any mute exactly as approving ships them. Both play at the premix's level without re-mixing it after a fader or mute change; with a pad longer than the cut, Suggested is longer than Current. `pad_sec` / `--padding` (0 to 10 s, default 0.5) sets the audio either side of the edit (the Review card uses 3) and the window clamps to the timeline ends. Current and Suggested compare to each other; neither has the master stage's loudness target or limiter, so do not say the level matches the exported file. Splits have no Suggested side. Full mix only. Does not mutate. Sharecut Studio's pending inspector footer and Tighten Preview play this same render.
- For a **staged record session** (insert or replace) not yet accepted, use `hear_session_suggestion_tool` / `podcast review preview-session-suggestion` (see the podcast-record-session skill): the same Current, Suggested and A/B, with 1.5 s around the change. Does not mutate.
- A session pause with missing, repeated, discontinuous or overlapped source placement has no Suggested render. Its snapshot approval holds the cut before mutation, with the same geometry check as saved approval. Use Current to inspect the present edit, then reject the stale suggestion or select the intended timeline part.
- **Share / remote MCP:** do **not** call `play_pending_preview_tool` or `audition_context_tool` (host speakers / host paths). Use `guest_pending_preview` (`play`+`view`, optional `pad_sec`) for a pending session remove, and `guest_audition_context` (`play`+`view`) for an arbitrary timeline window (captions + hum/clip codes in `warnings[]`, not `hypotheses[]`; optional wave/spec PNG). Stream the returned share HTTP URLs. Skill: **podcast-remote-mcp**.

## Pair with editing

Studio range Play uses selected lanes for the host and a fresh published full mix
for guests. Pending preview plays the full mix only, preserves punch gaps,
and invalidates cached Suggested audio after the edit or any contributing track changes.
An agent region is a preview until the user adopts explicit lanes; supported
agent range Cut/Mute submission creates pending edits for host review.

After proposing NL cuts, offer: *"Want to hear that section?"* → `play_pending_preview_tool` with the pending id (Suggested), or `play_transcript_query_tool` / `play_audio_tool` on the approved span. On a **review share**, use `guest_pending_preview` (pending cut) or `guest_audition_context` (arbitrary window) instead (HTTP URLs, not host speakers).

## Pair with cleanup analysis

After `analyze_cleanup_tool` or `gate_overreach_tool`, audition flagged spans:
- `play_audio_tool` with `source=processed:<track_id>` and `start_sec` / `end_sec` from the report
- Compare to `source=track:<track_id>` on the same range to hear raw vs processed

Authored segment renders select source intersections before source removes. Their
crossfade cap uses the first selected right piece, and ordinary fades apply only
when selected content reaches an actual clip edge. Do not infer that a fresh
segment render equals a cached stem slice. Connected native crossfades use the
saved predecessor; unrelated overlapping actors keep their own placement.

Whether an agent's edit waits for the host or applies at once depends on the host's setting; see **podcast-edit-natural-language** (Waiting or applied) and check `status` in each reply.
