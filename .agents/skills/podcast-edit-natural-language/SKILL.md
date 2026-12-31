---
name: podcast-edit-natural-language
description: >-
  Edit podcast episodes by what was said: search transcript, cut by text or time,
  propose edits, preview audio. Use when removing a line or topic, trimming
  dialogue, cleaning up a transition, leaving a beat, or punchline-to-pivot
  handoffs (suggest_handoff_cut_tool — not word-edge cuts + default absorb).
  Not filler/pause density (podcast-tighten-dialogue) or theme/spine cuts
  (podcast-focus-episode).
---

# Edit podcast by natural language

## Harness

Use **podcast-mcp** tools (stdio MCP). Raw files in `raw/` are never modified; only `episode.sharecut` and rendered artifacts change.

1. `build_edit_context` — start here for transcript + pending edits.
2. `get_transcript` — readable lines for the model. A long episode comes in parts: call again with `start_sec` set to the `next_start_sec` on the last line. For one passage, give `start_sec` and `end_sec`.
3. Mutations: `search_transcript_tool`, `cut_text_match_tool`, `cut_time_range_tool`, `cut_utterance_tool`, `cut_words_tool`, `apply_edit_plan_tool`.
   - For inspection before committing, use `preview_inaudible_cut_tool`.
   - For narrative handoffs (“leave a beat”, “clean transition”), use `suggest_handoff_cut_tool` — **not** word-edge cuts with default absorb.
   - For splice QA, use `join_quality_tool` / `join_qa_sweep_tool` (advisory; not a human-ear guarantee).
4. Timeline (search → time → tool): `ripple_delete_tool`, `move_segment_tool` (range shuffle on **all dialogue tracks**), `move_clips_tool` (reposition specific clips in time or onto another track — same as GUI body drag), `insert_gap_tool`, `split_clip_tool`, `delete_clips_tool` (whole clips by id; `mode="ripple"` closes the span on every dialogue track and asks before cutting speech outside the clips, `mode="gap"` leaves silence), `roll_clip_join_tool` (move a join between two clips that abut, touching within the join tolerance; the pair keeps its length; across a gap it is refused with `roll_needs_abutting_clips`, so move a clip to touch the other or use `trim_clip_edge_tool`), `duplicate_segment_tool`, `strip_silence_tool`, `shorten_gaps_tool`, `fade_joins_tool`, `crossfade_joins_tool`, `list_clips_tool` (a row with `timing_steps` has timing corrections: its timeline length is not `source_end - source_start`; pass `include_timing_steps` for the steps).
   - `propose_range_cut_tool` cuts a hole across chosen lanes (later clips keep their places); pass `mode="ripple"` to close the span on every dialogue lane instead, as a Script cut does. Agents only propose it; the host approves it.
   - Copy and paste like Studio: `copy_segment_tool` (read-only clipboard for a range, all tracks or `track_ids`), then `paste_segment_tool` at `insert_at` (`mode="ripple"`, the default, opens the time on every dialogue lane; `mode="gap"` pastes over the pasted lanes in place; paste again to repeat; an unknown track/source or bad range is rejected with a `paste_*` code and nothing is written). To cut and paste, copy before you cut. Use `move_segment_tool` instead when the source range should close up.
5. Cleanup analysis: `analyze_cleanup_tool`, `recommend_fades_tool`, `gate_overreach_tool`, `low_audibility_words_tool` (see **podcast-audio-cleanup**).
6. Review: `list_edit_decisions_tool`, `edit_impact_report_tool`, `reject_edits_tool` (your own proposals only; at agent review `required` you cannot approve, the host does in Studio Review; at agent review `off` you approve only items you staged yourself), `update_pending_edit_tool` (nudge + snap; `expected` is required: the edit's `track_id`, `type`, `timebase`, `start`, `end` as `list_edit_decisions_tool` returned them, and a changed edit answers `pending_edit_changed`; at agent review `required` an agent's call is held for the host and the baseline is checked when the host approves, so a changed edit then stays in the Review Queue with `pending_edit_changed` for the host to reject; at agent review `off` it is checked at once, and an agent may change only its own pending edit), `revert_applied_edit_tool` (an agent's call is held for the host at agent review `required`, so verify after the host approves; at agent review `off` it applies at once and covers only edits that agent applied; `record_ids`, `dry_run`; restore applied edits whose `restore.state` from `list_applied_edits_tool` is `ready` (source MUTE archives, exact-range and off-speaker mutes that restore exactly, and auto-applied ripple cuts; a cut a later cut touched is `blocked` with `blocked_by`, restore that first); returns a `RestoreResult`). `history_only` records (clip removals, timeline range cuts that leave a gap, range mutes that overlapped an existing mute) refuse with `local_restore_requires_history`; a mute a later no-inverse mute covers returns `overlapped_by_unrestorable_mute`. Use `history_status`, then the host runs `history_undo` with the current `expected_head_id` for the whole action (an agent is refused at agent review `required`; at agent review `off` it may undo only its own head step). History Undo also undoes the other edits in that action. You may need to undo later actions first.
7. Audio: `render_preview`, then **`audition_context_tool` on every applied join** (a ±3 s window around each `timeline_start` of a spliced clip, or `join_qa_sweep_tool` for all of them) before `render_final`. It is your ears: fix every `speech_crosses_cut` with the call in its `evidence.fix` (`trim_clip_edge_tool`, `mode=ripple` on a session-wide cut so every track moves with it, `mode=gap` on a punch; or re-cut to a handoff silence) and confirm every `echo_risk` by listening or from its per-pair evidence before gating with **podcast-mute-bleed**; a `clip_skew` means the host should undo the last single-track trim (an agent is refused undo at agent review `required`; at agent review `off` it may undo only its own head step). Then audition with `play_transcript_query_tool` or `play_audio_tool`. For a pending session remove, `play_pending_preview_tool` (Suggested / Current / A/B) before approve (see `podcast-play-audition`).
8. Safety: the host undoes with `rerender=true` if needed; an agent withdraws its own pending proposal with `reject_edits_tool`.

When the user names a collaborator’s selection (“cut the clip Alice has selected”), call `get_session_presence_tool` and use that client’s `selection` id.

CLI equivalents: `podcast edit-context`, `podcast edit search`, `podcast edit cut-text`, etc.

All cut commands are globally optimized for inaudibility by default (`docs/inaudible-cuts.md`). That optimizer is **local snap + ~0.4s breath absorb**, not a transition planner. Use `--no-inaudible-opt` / `use_inaudible_opt=false` when locking silence-island handoff bounds (or for debugging edge cases).

Filler / hesitation pacing (`tighten.min_gap_after_filler_sec`, `filler_room_tone_replace`, `filler_pad_mode`) also applies to NL removes — see `docs/filler-cut-quality.md`. After approve, decisions with `replace_gap_sec` insert a paced pad at the join (default **room_tone**: the track's recorded bed, else a steady stretch of its own audio at its noise floor; `silence` opts out). The pad is sized from the span the remove finally removes, after boundary optimization, with the same `PacedPad` rule as auto-tighten: `clamp(min_gap_after_filler_sec, max(gap, span) × filler_gap_retain_fraction, filler_replace_gap_max_sec)` (#1074). Completed peer-speech evidence makes the cut a session-ripple review item that records the speech it would cut; programmatic approval holds; trusted interactive approval ripples every dialogue track. Unreadable peer media uses unsuppressed voiced words as evidence. If assessment itself raises `OSError` or `ValueError`, the manual proposal raises `cut_scope_changed` before publishing a decision. Saved session approval reassesses its actual span and holds unavailable assessment or a fresh scope conflict that recorded no speech context. Saved track scope (an explicit gap edit) executes the selected track operation.

Tighten preserves confirmed complete breaths at both final edges and suppresses relevant uncertain crossings. See [filler cut quality](../../../docs/filler-cut-quality.md#policy) for quiet onset/tail completion and limits.

Pause proposal preparation uses current complete word images and original placements to try bounded left, right, or bilateral contraction. Each preparation attempt reruns the operation and safety gates. Application measures the fixed proposed operation and current retained air; it never repeats preparation or resnaps the stored edges. A pause holds when required original quiet or evidence is insufficient. Pause trims never add room-tone or silence padding, regardless of configured modes or stale saved pad values. A trim qualifies only when its final actual net loss is positive and meets the timing JND. Saved REMOVE pauses remain session ripples, regardless of the current proposal mode. Fresh join review holds automatic application. Trusted human GUI approval supplies a transient acoustic override, preserving programmatic proposal origin. Agent approval and a GUI-started pipeline do not establish manual intent; structural/source/pad integrity still applies to both. Keep manual and nonpause room-tone workflows separate; unresolved or suspect pad sources remain on hold pending owner listening.

## Workflow

Ordinary source cuts prove the original request before optimization and the final window in both clocks. All origin placements must belong to the operation's canonical lanes: a parked MUSIC placement holds as `operation_scope`; geometric validity does not waive fresh speech checks. The returned cut is the actual compatible ordinary survivor after coalescing. Saved unchanged-batch assurances require complete history and editable/render recovery; an uncertified failure retains the original error and needs authoritative reload. Suggested checks its own preview copy.

1. Ensure project path and dialogue tracks exist.
2. `transcribe_track` if transcripts are empty (it runs ASR even over existing transcripts, reusing the ASR disk cache when the audio and transcription settings are unchanged, and replaces edited transcripts with a warning; while the host reviews agent edits an agent's call replies `pending_host_approval`, so stop and wait, and one that would replace an edited transcript is refused, at the call or, when its original was freed, at approval; prefer the pipeline's reuse otherwise).
3. If transcripts are raw ASR, run **podcast-transcript-workflow** through the
   refine gate before searching for cuts (reconcile → precorrect → refine →
   `transcript_refine_done_tool`). Focus/tighten/NL tools raise while refine is pending.
4. Read `build_edit_context` or `get_transcript`.
5. Map user intent to cuts:
   - *Long raw session / "cut it down to the show"* → **content cut before tighten** (below), then tighten.
   - *Focus episode / cut tangents / target length* → skill **podcast-focus-episode** (phased spine + review loop).
   - *Remove topic X* → `search_transcript_tool` → confirm span → `cut_time_range_tool` or `cut_text_match_tool`; it queues a pending proposal for the host at agent review `required` (applied at once at agent review `off`; read `status`).
   - *Delete utterance N* → `cut_utterance_tool`, with its text as `expected_text`: every applied cut shifts the indexes after it.
   - *Tighten fillers* → skill **podcast-tighten-dialogue** (`propose_edits`, then
     listen-first review after the host approves the run in Studio (or at once at agent review `off`, the default); optional `intensity=light|medium|aggressive` (the GUI working-set tier is not read here; pass it explicitly), optional `edit_mode=mute` to silence
     in place; do not bulk `apply_edits` on a production episode). Tighten may
     also propose `filler:acoustic` hits (voiced audio the ASR missed inside a
     word gap); they are always review-only — play each before approving. A `pause:`
     trim is proposed only when a listener would hear the pause shorten (`imperceptible`
     otherwise) and waits for review only when it fails a check a filler fails; an
     approval that finds a peer speaking over a session cut applies nothing
     (`cut_scope_changed`).
   Every ordinary SOURCE REMOVE, including NL and Focus, requires complete unique continuous origin-media geometry before publication and at the actual final consumed window. Replay, source holes and unselected overlaps hold. Finite implicit primary media is materialized; unknown extent and intentionally empty lanes hold. Stored track pauses cannot punch. The hold identifies the cut; saved selected approval restores the batch before promising no selected change. Automatic holds and Suggested preview snapshots retain their distinct behavior. Reject it or select the intended timeline part; speech confirmation does not resolve ambiguous geometry.
6. `edit_impact_report_tool` (markdown=true) — show seconds removed and pending review.
7. `play_pending_preview_tool` (Suggested) so the user hears the result before deciding; the host then approves in Studio Review or `podcast edit approve --ids` (at agent review `required` an agent cannot approve and its other edits answer `pending_host_approval` until then; at agent review `off` they apply at once and an agent may approve only its own staged items).
8. `render_preview` — then `audition_context_tool` on each applied join (step 7 of the harness list; no `speech_crosses_cut` / `echo_risk` left unaddressed), then `play_transcript_query_tool` or `play_audio_tool` on the span so the user can hear it (not only the premix path).
9. `render_final` or `pipeline_run(from_step=assemble_timeline)` when approved and every join has passed the context check.

## Content cut before tighten (long raw sessions)

Omit track and speaker for session handoffs; explicit selectors analyze one lane. Use the [handoff evidence contract](../../../docs/inaudible-cuts.md#narrative-handoffs). Re-clear refinement after word removal; pause-only trims preserve clearance. See the [refinement gate](../../../docs/transcript-workflow.md#agent-gate-require_transcript_refine).

On a raw session, remove the dead start, off-topic runs and meta talk **before** any `propose_edits`. Otherwise tighten proposes dozens of hits in material that is about to go.

1. Read the whole transcript (`get_transcript`, again from each `next_start_sec` until none is given) and agree the kept ranges with the user. This usually exceeds the 15% rule, so get explicit approval.
2. Cut on every dialogue track, from the end of the episode toward the start (earlier timeline times stay valid; otherwise re-search after each ripple):
   - Off-topic run or meta talk (latest first): `suggest_handoff_cut_tool(keep_left_end, keep_right_start)` → `ripple_delete_tool(cut_start, cut_end, use_inaudible_opt=false)` (CLI `podcast edit suggest-handoff-cut` then `podcast edit ripple-delete … --no-inaudible-opt`).
   - Dead start, last (it is the leftmost cut and shifts everything after it): `search_transcript_tool` → first kept line's `timeline_start` → `ripple_delete_tool(start=0, end=timeline_start-0.5)` (CLI `podcast edit ripple-delete --start 0 --end …`).
   - Not `cut_time_range_tool` / `apply_edit_plan_tool`: with peer speech in the window they become a track-local punch.
3. Then `propose_edits` (**podcast-tighten-dialogue**). The removed words are gone, so proposals fall only in the kept range; there is no range argument. Reject tighten proposals made before the cut (`reject_edits_tool`). The refine waive stays clear: cuts and renders never stale it, only a change to word text does.

`analyze_focus_cuts` (pipeline) writes an outline, not a cut list, and is skipped when `focus.enabled` is false. See [docs/pipeline.md § Long raw sessions](../../../docs/pipeline.md#long-raw-sessions-content-cut-before-tighten).

## NL composition patterns

| User intent | Steps |
|-------------|--------|
| Remove topic X | `search_transcript_tool` → `ripple_delete_tool(start, end, track_ids=["<speaker track>"])`; on an acoustic hold, preserve the proposal for trusted interactive approval; MCP has no confirmation flag; textual consent does not create human application intent |
| Cut a raw session down to the show | Content cut before tighten (section above): `suggest_handoff_cut_tool` → `ripple_delete_tool(use_inaudible_opt=false)` per off-topic run (latest first), then `ripple_delete_tool` for the dead start last, `transcript_refine_waive_tool` after word removal, then `propose_edits` |
| Remove false-start restart | Include trailing dead air through the pause before the kept line (or rely on `inaudible_cuts.absorb_trailing_silence`); leave ~0.4s breath |
| Narrative handoff / “clean up the transition” / “need a beat” | **Not** word→word + default inaudible opt. `search_transcript` keep-left end + keep-right start (timeline) → `suggest_handoff_cut_tool` → ripple mid-silence→mid-silence with `use_inaudible_opt=false` → audition ~10–15s around the join. Prefer existing room tone; do not `insert_gap` silence unless asked. Default `retain_sec`/`--retain-sec` is `1.0` on *each* side (~2s of air total) — tune down to `0.3`–`0.6` for a tight conversational join; nothing tunes it automatically. See **podcast-inaudible-cuts** § Narrative handoffs |
| Move section to after Y | search source + dest → `move_by_text_tool` (exact phrase + timeline clocks; dest outside source; transcript words stay) or `move_segment_tool` (range cut+insert on every dialogue lane — not clip body drag / `move_clips_tool`) |
| Insert pause after sponsor | search → `insert_gap_tool(at_time, duration_sec)` |
| Strip silence on speaker | `strip_silence_tool(speaker=…)` |
| Declick cut joins | `fade_joins_tool` or `recommend_fades_tool` → `apply_fade_recommendations_tool` |
| Overlap blend at joins (music) | `crossfade_joins_tool` |
| One join's mode + fades (fade / crossfade / cut) | `set_clip_join_tool` (not `set_join_mode_tool`, which leaves the fades unset) |
| Check if gate ruined words | `gate_overreach_tool(speaker=…)` after `add_effect_tool(preset="gate")` |
| Add chapter | search → `add_chapter_tool(at_time, title)` (queues a proposal for Studio Review at agent review `required`; applied at once at agent review `off` (the default)) |
| Remove chapter | `remove_chapter_tool(title)` |
| Leave / work review comments | skill **podcast-timeline-comments** — `add_comment_tool` / `list_comments_tool` / `resolve_comment_tool` (timeline clock) |

## Clocks (source vs timeline)

- `search_transcript_tool` returns each match with **both** clocks: `start`/`end` (source-media seconds, feed cut tools) and `timeline_start`/`timeline_end` (edited clock, feed play/chapter/comment/ripple). A `null` `timeline_start` means the span is already cut.
- Cut tools (`cut_time_range_tool`, `cut_text_match_tool`, `cut_words_tool`) take **source** seconds. Play, chapters, comments, and ripple-by-time take **timeline** seconds.
- Ripple delete / tighten **do not rewrite word times** — clips move, words stay in source seconds, fully-cut words are dropped. Do not assume timestamps "shifted" after an edit; re-search to get fresh mapped `timeline_*` values.
- Audibility and directed bleed-path checks use timeline-clock audio; when stems are absent, raw samples are placed through `SessionTimeline` before measurement.
- **Whisper-only word times** — when `audition_context_tool` lists `whisper_word_times` in `limits` (a track's `word_aligner` is `null`, no forced aligner ran), word `start`/`end` are Whisper's own and can sit ~100 ms off the voice (measured 120 ms early at a lab cut, #775). Audition the boundary (`play_pending_preview_tool`) before approving a cut at a word edge, or have the user download the word aligner (`podcast bootstrap --component word-aligner`) and re-time; with it installed, alignment is on by default (#780).

## Waiting or applied

The default is agent review `off`: your edits apply at once, credited to you and undoable, and a call replies its normal result. The host can turn review on (`required`); then a held call replies `status: pending_host_approval` (`pending_review` for a chapter, envelope or ducking proposal) and nothing has changed yet. At either setting, what Undo can't reverse, such as replacing an export or writing the feed, still asks the host or is refused. The cut tools, `apply_edit_plan_tool`, `add_chapter_tool`, `set_envelope` and `apply_ducking_tool` then say `status: applied`, and other tools reply with no `status`. Treat a call as waiting only when `status` is `pending_host_approval` or `pending_review`.

`speaker_gate_track_tool`, `speaker_attribute_tool`, `speaker_split_tool`, `speaker_move_lane_span_tool` and `speaker_merge_lane_tool` are gated: at `required` an apply replies `pending_host_approval` and no word or lane changes until the host approves (the gate, attribute and split dry runs still answer; the move and the merge have none), and at `off` they apply at once. `debleed_tracks_tool` and `set_track_debleed_tool` are gated: at `required` they reply `pending_host_approval` and the audio stays as it is until the host approves (after approval the item stays listed while the de-bleed runs, then leaves as one History step; if it stays, the host approves it again and you do not propose it again), and at `off` they apply at once. `speaker_enroll_tool` (a voiceprint cache) and `propose_grounded_copy_tool` (already a pending proposal the host decides) act at once by design. `set_transcript_vocabulary_tool`, `add_glossary_entry_tool`, `remove_glossary_entry_tool` and `speaker_set_count_tool` are gated: at `required` they reply `pending_host_approval` and change nothing until the host approves, and at `off` each applies at once as one History step. `transcript_refine_done_tool`, `transcript_refine_waive_tool`, `align_done_tool` and `align_waive_tool` are gated: at `required` they reply `pending_host_approval` and the gate stays closed until the host approves, and at `off` each applies at once as one History step. Share links and the record room are not gated either. Among jobs, at `required` `pipeline_run`, `transcribe_track`, `storage_sync_tool` and `storage_restore_tool` wait for the host (the storage tools answer at once with `verify_only`, and so does `storage_restore_tool` when there is nothing to fetch); most exports do not.

- Only the host changes this setting, with the Settings switch in Studio or `podcast episode set-agent-review --mode off|required`. No MCP tool changes it. Studio shows the host where the last change came from and flags a value written straight into the project file. Never run that command or edit `meta.agent_review` yourself, even when the host asks you to stop waiting; give the host the command to run instead. The CLI refuses it from a coding agent's terminal it detects, but detection is cooperative, so this rule still applies. Never set `PODCAST_ACTOR=host` or unset your agent's variables to get past a refusal.
- At `required` every agent edit already waits and an agent cannot approve. At `off`, to audition before an edit takes effect, stage it with `review_required: true`: an `apply_edit_plan_tool` entry key, or `submit_document_command_tool` with a `Stage*Cut` payload. `add_chapter_tool`, `set_envelope` and `apply_ducking_tool` have no such argument. Listen, then approve your own item (`ApproveEdits` through `submit_document_command_tool`).
- At `off` an agent may approve only items it staged itself at `off` (items staged while edits waited stay for the host), restore only edits it applied or track de-bleed it applied, undo or redo only its own head step (`history_undo` with the current `expected_head_id`), and update, reject, or delete only unapproved social clips it created (approving or unapproving social clips stays the host's). It cannot approve, reject, change, restore or undo the host's or a guest's items, approved social clips, bleed restorations or History steps.
- Never ask the host to turn waiting off. If a call waits, tell the host it is waiting for approval.

## Rules

- Do not remove >15% of duration without explicit user approval.
- NL cuts queue for the host at agent review `required`; ask the host to approve in Studio Review before final export. At agent review `off` they apply at once: read `status` first (see **Waiting or applied**).
- Every applied join gets an `audition_context_tool` check (or one `join_qa_sweep_tool`) before export; a `speech_crosses_cut` or `clip_skew` you did not act on is a defect you shipped blind. An `echo_risk` is confirmed by listening or by its per-pair evidence before you gate anything.
- Never hand-edit `episode.sharecut`; use MCP tools only.
- After the host's undo, use `rerender=true` or `render_preview` to refresh premix.

## Bulk plan from agent

Pass the plan as the `edits` list of `apply_edit_plan_tool` (a list value, not JSON text):

```json
[
  {"track_id": "host", "start": 120.5, "end": 145.0, "reason": "agent:removed tangent"}
]
```

Application consumes held bounds without resnapping. The cut-domain owner finishes
actual source, mute, pad and fade effects on a private project copy, assesses them,
and publishes once through the existing workspace mutation. Programmatic calls
cannot grant acoustic override with flags, text consent or saved labels. Trusted
manual gestures and explicit interactive approval override acoustics only; source
placement, pad hulls and archive integrity still hold. A refusal publishes no
provisional archives, history or render artifacts.
