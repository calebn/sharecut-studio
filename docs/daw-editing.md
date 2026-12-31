# ShareCut Studio editability

Multi-pass plan that turned the host ShareCut Studio from a **read-only inspector** into a consistent **editor** for agent-mutable timeline/project concerns. Passes 0–8 shipped. Remaining polish lives in [ROADMAP.md § After the beta](../ROADMAP.md#after-the-beta).

Agents mutate via MCP/CLI; the GUI writes the same services through typed document commands (`POST /api/document/command`) plus comments, pipeline, bounce, and ingest. The web command flow keeps raw HTTP transport in `gui/web/src/api/documentTransport.ts` and durable queue, replay, conflict, and active-project result policy in `gui/web/src/services/commandQueue.ts` (with `commandQueueOutdated.ts` handling fresh `expected_file` attachment and reload-preserving-queue recovery on `409 client_outdated`); `gui/web/src/api.ts` remains the named export facade for callers, while `gui/web/src/api/` groups the request adapters by domain. Each command POST reads `documentAuthority.file` fresh at send time (after any prior pipelined send settles, never persisted in IndexedDB) and sends it as `expected_file`; if an out-of-band writer moved `episode.sharecut` on disk, the server returns `409 client_outdated` before mutating anything, and Studio calls `recoverDocument` without dropping queued commands or `pendingDrafts` before retrying once with the refreshed file stamp (a repeated `409 client_outdated` leaves the command queued and draft intact rather than looping or discarding user edits). Display-only document ops (`ReorderTrack`, `SetTrackMeta`) and the saved mix (`SetTrackFader`, `SetTrackMute`) apply optimistically in the DAW. Transport failures keep persisted commands queued for replay. A refused reorder or metadata change restores the previous view only while its originating project, optimistic snapshot, and document sequence remain current; mix changes revert only the failed field. See [gui-integration.md](gui-integration.md) and [session-sync.md](session-sync.md).

## Keyboard clip handles

Focused timeline fade and trim handles accept Left/Right arrows through the shared command bus. Fade steps are 1 ms (Shift 10 ms); trim steps are 10 ms (Shift 100 ms), without snapping. Right grows fade-in, Left grows fade-out; Right advances either source boundary. Holding a key previews repeated steps and releasing that arrow saves once, so one Undo restores the gesture. Normal blur also saves; Escape, pointer cancellation, unmount, or changed project/clip geometry discards the preview. An in-flight save blocks another handle gesture. Fades preserve the opposite edge and clamp to the clip length the opposite fade leaves (a fade you set has no join fade limit); trims preserve minimum span and neighbor bounds. A handle that retains native focus after a project reload edits the fresh clip. Removing the focused handle releases keyboard ownership. Arrow keys outside a focused handle retain playhead navigation. The timeline is one Tab stop per lane at a time: the active lane (the selected track's, else the first, following focus) lists its clips and suggestions in time order, every other lane's items are not Tab stops, and Up and Down on a focused clip or suggestion move to the item in the lane above or below that covers its start (else the nearest by start), make that lane active, and the opposite key returns to the item you left; an empty lane is never the Tab lane (the first lane with items is); PageDown and PageUp jump ten items later or earlier in the lane (stopping at the last or first), so a long lane is left in a few presses; Left, Right, Home and End keep their playhead meaning. A clip's trim and fade handles and a suggestion's two edges are not Tab stops: `]` and `[` on the focused clip or suggestion step through its handles (trim start, fade in, fade out, trim end; start edge, end edge), and Escape from a handle returns to the clip. Handle names are short ("Fade in, 0 ms", "Trim start", "Start edge") with the instructions in the description, and the Deselect all tracks bar is not a Tab stop (Escape and Commands and shortcuts still deselect). The phone inspector sheet has no nudge buttons; its fade and trim fields type, drag and step with the arrow keys (`edit/clipHandleSteps.ts`, `edit/clipEdgeSave.ts`; see [touch-editor-decisions.md § Compact inspector](touch-editor-decisions.md#compact-inspector-1051-round-3)). A pointer drag on a trim handle is also discarded by window blur, a hidden document, or pagehide; a held key is not.

Timeline handles and Clip Inspector fades send the saved fade pair
captured when the gesture began as `SetClipFade.expected`. The server compares
both saved values under the project transaction before creating history.
A stale pair returns `clip_fade_changed` and saves nothing. The editor sees
"This clip changed. Nothing was saved. Adjust the fade again." Repeat the gesture
against the current clip to save. A queue wait or offline replay keeps the
original baseline and never replaces it with newer values.

See the [editor interaction inventory](editor-interactions.md) for pointer and
keyboard alternatives, recovery checks and platform limits.

## Clip and marker drafts

Clip body moves keep their existing pointer selection behavior. Escape cancels
an active move from the current focus; owner pointer cancellation/capture loss,
focused-owner blur and unmount also discard it. Chapter and social markers cancel
on Escape, owner cancellation/capture loss, blur or unmount. Later held movement
and release cannot save a canceled draft. These previews do not write episode
state; a changed release uses the existing command and one Undo restores it.
Right mouse buttons and foreign pointer events do not replace a gesture owner.
Switching projects ends clip and marker ownership even when their values match.
An active lane range rejects another pointer pressing a clip body. Window blur,
a hidden document, pagehide or the lane surface losing pointer capture cancels
a lane range in progress and restores the previous selection. A release that
already ended the range keeps it. When a lane range cancels or a second finger
interrupts a Timeline press after a transcript update, the previous Script
selection follows the same words. It clears if those words are gone or the
transcript cannot yet confirm them. A saved Timeline interval is restored only
when it still selects the same audio. If its clip or media seal has changed,
the selection clears so you can select the intended interval again.

## Editor panel space

Desktop and tablet bottom panels resize from the separator's measured height.
Its accessible value reflects that height even when the responsive CSS default
is active and no preference is saved.
Dragging shows a bounded preview. Escape or pointer interruption restores the
prior explicit preference, or the CSS default when no preference existed.
Further held movement cannot restart a canceled gesture. Returning to the origin
leaves a default preference unset. Focus departure and unmount also cancel while
the preview still owns the height; a newer independent resize is preserved.
While a pointer owns the separator, its resize keys stay local and do not alter
the preview. After release, arrows, Home/End, Enter reset and double-click collapse
remain available. The phone Inspector sheet has a grip instead. These local view changes create no document
command or History action.

## Architecture rule

GUI never forks domain logic. Every durable mutation is:

1. A **typed document command** (handler registry + `document.db`), or a thin REST wrapper that calls the same path
2. Existing `*Service` / `edits/*` / `pipeline/*`
3. `ProjectWorkspace.mutate()` → history snapshots

MCP/CLI remain first-class agent paths to the **same** services. No OT/CRDT concurrent cut editing near term — single-writer `mutate` + project poll/reload.

## Mutation shapes (not one panel per MCP tool)

Map tools onto interaction **shapes**. Shared inspector chrome; specialized body.

| Shape | Examples (MCP / domain) | Project storage | DAW today |
|-------|-------------------------|-----------------|-----------|
| **A. Discrete edit events** | pending `EditDecision`, applied `edit_log`, approve/reject, restore one source mute | `editorial.edit_decisions`, `editorial.edit_log` | Pending Cut/Keep on the Action bar for a suggestion that removes audio (a guest's, an agent's and an exact range included), and Shorten, Lower or Leave beside Keep or Reject for those suggested actions, and Approve/Reject there for a split, a mute or a chapter, ducking, volume envelope or held agent command proposal (a `command` item that the host's Approve replays, #3125) + source MUTE Restore and History Undo; seam/edge ticks (projected through current clips); a pending edit scrolled out of view keeps its Action bar pinned at the edge with **Show edit** (`view.revealSelection`) |
| **B. Boundary / join properties** | fade in/out, `join_in_mode`, **clip edge trim** (`TrimClipEdge`) | `timeline.clips[].fade_*`, `join_in_mode`, `source_*` | Trim handles + ghost waveform; fade curves with top-corner fade handles; join mode |
| **C. Continuous processors** | cleanup / EQ / gate / compressor chains | `mix.processing_chains[]` | Track inspector per-effect bypass; FX vs Raw audition |
| **D. Content text** | word/phrase correct, suppress flags | `transcripts.per_track[].words[]` | Edit toggle → select word → inspector (correct / suppress) |
| **E. Automation curves** | volume envelopes | `mix.automation_envelopes[]` | Envelope drag on the Volume envelope layer + selected-point inspector |
| **F. Markers / review** | chapters, social clips, comments | `editorial.chapters`, `social`, `review.comments` | Comments + chapter/social CRUD via document commands |
| **G. History** | undo / redo / go back / snapshots | `history/` snapshots, `history/saved/` | History Undo/Redo, Go back to this, Save a snapshot; diff viewer |

Tool registration: `mcp/tools/` (`edits`, `timeline`, `transcript`, `pipeline`, `history`, `comments`, `review`). Domain: `edits/`, `services/document/edit.py`, and related services.

## Modifier UX (consistent interface)

One **modifier** metaphor for shapes A–E:

```text
Select on timeline or list
  → Inspector (typed Modifier panel)
  → Audition / bypass / dry-wet
  → Document command via mutate
```

**Shared inspector chrome (every type):**

- **Header:** type badge + short label + source (agent reason / tool). An agent's suggestion carries `author: agent:<slug>`, and the History panel names the agent on each step it wrote ("by Claude Code", "by Cursor", else "by AI assistant")
- **Held agent command:** a pending row of type `command` (inside the `proposal` kind) shows the command's summary, the time span it touches, a `Suggested by <agent>` chip (`agentDisplayName`), "The episode changed since this was proposed (N edits)." from `changes_since`, "Overrides audio checks." when set, and Approve / Reject. The Proposals group header adds `Approve all N from <agent>` per author. `Approve all N from <agent>` batches by agent slug, so two agents that share the generic name stay separate.
- **Primary actions:** Enable/bypass (or Include/exclude for pending cuts), Delete/remove, Reset
- **Secondary:** numeric params with units; scrubbers where time-based
- **Footer:** Audition around selection (session transport + Full mix / Edited stems / Original play modes)

**Per-shape body:**

| Shape | Selection | Inspector body | Preview |
|-------|-----------|----------------|---------|
| **A Edit point** | Drag handles on cut overlay; click pending/applied band (scroll it away and the Action bar stays pinned at the edge with Show edit; Show selection for other kinds); Undo of a Cut or Split brings back the range it consumed and reveals it on the Timeline and the Script | Range (source + timeline), reason, confidence; Cut / Keep on the Action bar (Approve / Reject there for a split, a mute or a proposal); source MUTE Restore or Open History; Ask thread | Hear before / Hear after on the Action bar (Current / Suggested / A/B on a sheet with no bar) rendered around the pending band |
| **B Join / fade** | Select a clip or Seam diamond | Fade in and Fade out Scrub fields, then the Start join and End join rows: join type, Length and Offset | Play across join |
| **C FX** | Track inspector FX chain list (the header carries no FX badge) | Per-effect bypass + params; reorder later | FX vs Raw audition; bypass honored in render |
| **D Transcript** | Enter on a selected word, F2 on a focused word, or touch double-tap → Fix text | Word text, confidence, suppressed chip | Play utterance |
| **E Envelope** | Drag points on the Volume envelope layer | Selected-point time/value | Live gain when cheap; else mark stale |

Implementation sketch: the Inspector sheet's section rows + selection in `dawStore`; each kind's content is a `use*Sections` hook under `gui/web/src/stage/edit/` that grows rows rather than becoming a one-off tools UI.

## Passes and acceptance criteria

### Pass 0 — Foundation

**Status: shipped.** Unblocks all later passes.

Shipped:

- Document command handler registry (`services/document_sync/handlers/`) beyond comments: `ApproveEdits`, `RejectEdits`, `UndoHistory`, `RedoHistory`, `SetClipFade`, `SetJoinMode`, `SetEffectBypass`, `CorrectTranscriptWord`, … Guest ``edit`` shares allow Pass 1–2 apply via `EDIT_COMMANDS` in `services/document_sync/capabilities.py` (includes `SetEffectBypass`); an Editor holds every document command that is not host-only, except comment commands, which follow comment capabilities; the host-only commands in `HOST_ONLY_DOCUMENT_COMMANDS` (`ApplyDucking`, `InsertSegment`, `PrecorrectTranscript`, `RestoreHistory` and `ProposeSocialClips` among them) are refused to an Editor ([share-tokens.md § Editor versus host](share-tokens.md#editor-versus-host)). Editor links edit volume envelopes (`SetEnvelope`, in `EDIT_COMMANDS` by owner decision, #1051), as the host does; `ApplyDucking` (volume envelopes on several tracks at once, [envelopes.md § Ducking](envelopes.md#ducking)) is no share role's (by default an agent's call is held for the host, unless the host lets assistants apply directly (agent review off)); Studio sends it from the track inspector's "Duck music under speech" row and the command `track.duckUnderSpeech` in Commands and shortcuts; Commenter and Viewer links see them view-only.
- Host GUI → `POST /api/document/command` → existing `*Service` (no parallel REST mappers for new ops); `gui/web/src/api.ts` helpers
- History panel: Undo / Redo buttons; steps in plain words ("Muted track Host", `Cut "uncle"`), how long ago, **Undone** for steps the head moved back past and **You are here** for the current step
- Shared inspector chrome (since replaced by the Inspector sheet); pending edit Cut / Keep (Leave / Reject for a suggestion to leave alone; Approve / Reject for a split, a mute or a proposal)

**Done when:** a host user can undo/redo from the History tab, and at least one non-comment document command round-trips GUI → mutate → poll refresh.

### Pass 1 — Edit points

**Status: shipped.**

Shipped:

- Pending Cut / Keep on the Action bar (Leave / Reject there for a suggestion to leave alone; Approve / Reject there for a split, a mute or a proposal; the timeline card shows the same words off the Edit stage) + the Review Queue's per-group **Cut all** and one-at-a-time Keep for the pending edits that need review (the Review stage card says Leave for a suggestion to leave alone, and its decided row and Undo read Left alone): Cut all names its count and one Undo restores the group, sends only the edits still waiting once answered, and announces the result with a toast Undo; a cut that cannot apply safely (another speaker is talking there) stays pending while the rest apply, as does a cut over a word the transcript is unsure about once the server honors the `skip_unsure` that Cut all sends (`ApproveEdits` `skip_unsure`, `analysis.unsure_word_confidence`; a single named cut still applies; the reply names it with reason `unsure_word`; [gui-integration.md § Unsure words](gui-integration.md#unsure-words)), and the toast reads "Applied N, held M" naming each held cut and why (`ApproveEdits` `hold_blocked`; `utils/pendingReviewPass.ts`, `useReviewQueue`; a send that is still queued shows "Still sending" instead and offers no Undo; Approve all is one history entry and one Undo, and a trusted human approval cuts another speaker's speech as the selected action instead of asking again)
- `UpdatePendingEdit` — on an origin-track pending cut, drag only the true outer start or end edge; the moving edge snaps to waveform ticks and stays inside its source clip while the opposite edge stays fixed. A pointer-up under `HANDLE_DRAG_MIN_PX` (3 px net) only selects the edit. Fine pointers keep the narrow edge targets. Touch shows 44px inline edge targets only when the drawn region is at least 44px wide and the lane can fit both targets; otherwise **Inspect** on the Action bar opens the inspector with the Source start field focused. The timeline writes the exact displayed range without optimizer snapping; changing a bound clears its previous optimizer boundary mode and confidence, so manually timed cuts need audition before approval. The inspector Start and End Scrub fields use inaudible snap unless Alt is held as the value commits; they take plain seconds or `m:ss.mmm`, each commit saves once, and an untouched field sends nothing. While a save is in flight, the timing fields and split track toggles stay unavailable with a shared wait explanation. Queued changes keep their specific Still sending notice until the queue settles. The Review queue selects all pending edits; bulk Approve/Reject still apply only to review-required edits. The inspector shows the reason once in words (codes in `edits/edit_reasons.py`, labels pinned by `tests/test_edit_reasons.py`), the type as a word (Cut / Mute / Split), and `crossfade_ms` as **Join fade** (approve applies it as fade lengths).
- The Action bar's Cut/Keep (Leave/Reject for a leave; Approve/Reject for a split, a mute or a proposal; Backspace on a leave applies it, as "Applied 1 leave.") uses the same permission policy and queued-review status as the inspector. A host approval stopped by the transcript-refine gate exposes the existing reasoned waiver recovery in the Inspector sheet; guests see the safe explanation without host-only waiver controls.
- `RestoreAppliedEdit` / `revert_applied_edit_tool` / `podcast edit restore-edit` take `{ids, dry_run}` and restore the listed applied edits together as one History step. A record is individually restorable only when it carries a typed `inverse`. `UnmuteSource` (`{kind: "unmute", spans: [{track_id, source_id, start, end}]}`), written by the source MUTE apply path and by an exact-range mute whose write is exact (no region in the list it wrote overlaps or touches the span; otherwise the record has no inverse), subtracts the spans from `Clip.mute_regions`, or removes the exact region from `Clip.off_speaker_mute_regions` when the record's `params.mute_ownership` is `off_speaker` (an off-speaker mute), except what a record that stays still claims (each record stores exactly the regions its apply wrote; a lower records only the part no hard mute already held); it inserts no clips and shifts no timeline time. `ReinsertClips` is written for every auto-applied ripple cut (a session removal, the Tighten and filler approvals, a timeline ripple range): one record per removed span, carrying the clip pieces removed on each track, the seam as source clocks (`pre`/`post`, not timeline time), the comments, chapters, saved social clips, camera shots, titles and b-roll the cut dropped, collapsed, shortened or moved, the fades it changed, and the replace-gap `pad` (`{kind: room_tone|silence, sec, clip_ids, offset_from_seam}`) that Tighten inserted. Restore finds the seam by those clocks: the left clip must still end at `pre`, the right clip start at `post`, and the two be adjacent apart from exactly the recorded pad. A part that was copied since, as for a teaser, has the seam more than once: Restore takes the place that the cut's second went to through the moves that History keeps, or without those the place that plays the recording in order, and refuses (`seam_copied`) rather than fill a copy. It then removes the pad, reopens the span (later clips move by the removed duration minus the pad), places the pieces, brings back archived transcript words whose audio is covered again, moves the anchors across the span and returns the dropped ones, and restores the edge fades. A chapter the collapse rule dropped outside the span records the dialogue audio it sat on (`track_id`, `source`) and returns to wherever that audio is now; when a later applied cut removed that audio, the chapter moves into that cut's record and returns when that cut is restored; a chapter that sat on no dialogue audio returns at its distance from the seam. A cut at a track start or end, or on a lane with no material in the span, anchors on the side that exists. A cut with silence on both sides of it on every track, such as one that took a whole line, is found by the moves that History keeps. Music that the cut did not touch but that plays across its place now is not torn: the restore is refused with `seam_misaligned`. There is no partial or best-effort mode. Removing a track takes its part out of the edits before it, so they restore on the tracks that are still there; one that has nothing to put back on any of them is `blocked` with `track_missing`. Clips that were dragged off it take its part of a cut, a mute or a split with them, so Restore puts it back on the track they went to (`edits/handed_restore.py`); when the clips beside a cut went to two tracks, it is `blocked`. The server computes `record.restore` (`{state: ready|blocked|history_only, code, message, blocked_by}`) in the applied-edits projection and every surface reads it. A `blocked` record, a `history_only` record (`local_restore_requires_history`) or an unknown id returns `RestoreResult{status: "conflict", conflicts[{code, record_id, track_id, blocked_by, message}]}` as data and writes nothing: no History step, no journal row, no `server_seq` advance. `dry_run` returns `status: "planned"` and writes nothing the same way. The reply also carries the conflicts at the top level as `restore_conflicts`, which a share guest's reply (its `command` is reduced to its type) needs. A mute is `blocked` with `track_missing`, `span_not_present` (the muted audio is gone) or `overlapped_by_later` (`blocked_by` the later mutes, and the later ripple cuts whose removed audio overlaps; restore those first or together) or `overlapped_by_unrestorable_mute` (a later mute with no inverse, or one whose span cannot be read, may cover the audio: empty `blocked_by`, undo it in History first; a guest's reply says to ask the host). A cut that later edits changed returns `blocked` with a code (`seam_gone`, `seam_not_adjacent`, `seam_misaligned`, `seam_copied`, `pad_changed`, `seam_not_found`, `track_missing`); `seam_gone` names `blocked_by` the applied edits that removed the audio, and restoring those first unblocks it. `RejoinSplit` (`{kind: "rejoin_split", pairs}`) is written by `split_clips_at` and `approve_split`: Restore verifies the track exists (`track_missing`), both halves are still present (`split_clip_missing`, with `blocked_by` naming any later `RejoinSplit` or `ReinsertClips` that split/removed the halves or cut across `split_source_sec`), adjacent (`split_not_adjacent`), and unchanged at the split seam, level, `bleed_restore`, `segment_ref`, sliced `timing`, and `original_clip_id` (`split_changed`), then rejoins them while preserving merged mutes and outer-edge fades/trims. Several ids restore in the order that works. A `history_only` record (trims, moves, `ripple_delete_clips`, a timeline range Cut that leaves a gap, an exact-range mute that overlapped or touched an existing region, a take replacement) is that conflict, before editable, disk, or history mutation. The Applied edit inspector shows Restore only when `rec.restore.state` is `ready` and the viewer has edit access. Other records show the whole-action History Undo guidance and an **Open History** control. Open History changes the tab and performs no Undo. `podcast edit applied` lists records with their restore state; `restore-edit` exits 0 on success, 2 on a conflict or history-only record, 3 when forbidden.
- Inspector Seek / Play around footers (buttons with seek / play icons) (Current / Suggested / A/B on pending, only where the sheet has no Action bar; with the bar, Hear before and Hear after are bar actions and Seek to start is a More row; a track, chapter or social clip sheet has no footer)

**Restore limits:** seam clocks identify numeric cut edges for display, not removed recordings or clip occurrences. Use History Undo to restore a cut's stored editable snapshot. History Undo also undoes other edits in that action. You may need to undo later actions first. A Local MUTE Restore that a later overlapping mute covers is blocked with `overlapped_by_later` (or `overlapped_by_unrestorable_mute` when that later mute has no inverse). Restoring a ripple cut returns the audio, words, comments, chapters, saved social clips and picture; it does not rejoin a clip the cut split (the pieces stay separate, source-contiguous clips) and does not bring back the pending suggestion the cut consumed.

**Done when:** a pending cut can be approved or rejected from the DAW, and an applied cut can be removed with history intact.

### Listen-first pending preview

**Status: shipped.**

Shipped:

- In the GUI, the Action bar's Hear before and Hear after (on a guest link with neither edit nor suggest capability (a Viewer link) the bar has a plain Hear that plays Suggested, or Current where there is no Suggested; a Commenter with suggest capability has Hear before and Hear after) and, on a sheet with no Action bar, the footer's Current / Suggested / A/B play the rendered pending preview below (`GET /api/pending-preview`, or the share route for a guest with `play`), as a source preview. Removes (session or track), mutes and exact ranges get Suggested; a split's Hear after is refused with its `suggest_reason` after the press (the footer, where it still shows, disables Suggested and A/B up front), and an edit off the current timeline cannot play. The single-press A/B render is reachable only from the footer, the Review Queue, the CLI and MCP. On a pinned Viewer or Commenter link this is refused with `frozen_review_view` (see [gui-viewer.md § Frozen review view](gui-viewer.md#frozen-review-view-for-guests-3605)); Editors, the host, play-only links and unpinned review links keep their live behavior.
- Applied mute-in-place (`Clip.mute_regions` from `tighten.edit_mode: mute`) is in the mix. The DAW paints those holes on clip blocks (`list_clips` / `ClipRow.mute_regions`) and lists them in Clip inspector — preview Current around the hole.
- A clip with a timing map (`ClipRow.timing`, which the project view and clip patches of the host and of a share guest carry through `include_timing_steps`; a plain `list_clips` call gets only `timing_steps` and `timing_summary`) shows a read-only **Timing** line in the Clip inspector (`timing_summary`: `N corrections, largest X ms`, or `1 correction`), has its timeline length (not `source_end - source_start`) drawn as its width, and draws its waveform per piece (see [gui-viewer.md § Waveforms](gui-viewer.md#waveforms-pyramid-tiles)). `utils/timebase.ts` maps seek and playhead points through the pieces for such clips, and snaps a point within `TIME_EPS_SEC` (1e-9 s) before a piece start onto it where Python returns none. The trim preview width is step-aware, and so are the limit mirrors: `trimEdgeLimits` stops an edge at the clip's first correction (in) or after its last correction and any span it skips (out), as `trim_edge_limits` does, and `rollJoinInterval` does the same for a roll, so a held nudge, the Source start/end fields and a ripple peer stop where the save would (`contracts/trim-edge-limits.json` and `contracts/roll-join-limits.json` carry timed cases). Browser preview scheduling (`audio/proxyMath.ts`) plays such a clip as the render's pieces (`audio/timedShells.ts` expands it as `expand_timed_pieces` does): each piece sits at its own timeline time with its own fades and mutes, a skipped span is not scheduled, and a hole plays as silence, without the room tone the export lays in ([gui-viewer.md § Audio transport](gui-viewer.md#audio-transport)). `join_borrow_sec` comes from the unexpanded row, and browser placement is not frame-gridded. A guest's trim limits and raw seek are step-aware for the same reason. A clip whose timing carries `drift_ppm` (#5589) is drawn at its rate: its pieces, width, waveforms, snap ticks and trim handles scale each source second to `1 + drift_ppm / 1e6` timeline seconds, and a trim preview ripples by the source cut times that rate, as `plan_trim` saves (`contracts/ripple-scope.json` carries drift cases). Browser preview playback plays a drifting clip at its rate too, as the render's `VarispeedAudio` does: `audio/proxyMath.ts` schedules each chunk where its source lands at the rate (a blending join's borrow is timeline seconds, read from the recording at the rate), the clip's edge fades and mutes run on its source clock, and `audio/chunkSupplier.ts` resamples each chunk onto its timeline frames with a band-limited interpolator (`audio/varispeed.ts`). Nothing writes `drift_ppm` yet.

  Before a timed clip's source start, the browser's single-clip projection
  (`sourceSecOnClipToTimeline` and `clipSourceToTimelineNearest`) extends
  the first piece backward. This gives waveform and display callers a position
  outside the clip. When a source point must lie on a displayed clip,
  `sourceSecInClipToTimeline` returns null outside its bounds. Python's
  track-level boundary lookup (`SessionTimeline.source_to_timeline_clamped`)
  uses the first surviving edge for a point before the track's first piece.
  These lookups answer different questions, so before-start results can differ.
- Review stays on the **current timeline + pending inspector** (no modal). Hear before, Hear after and the footer's Play around play rendered full-mix audio for every pending edit. While the footer's Play around renders past two seconds, its button reads "Preparing this preview… Ns" with a pulse. The mix headroom and each track's level profile are whole-episode passes: the host measures them once per mix and records them under `artifacts/` (`play_cache/mix_trim_*.json`, `level_profiles/`), and `POST /api/pending-preview/warm` runs them as soon as an edit is inspected (`usePendingEditWarm`, whether or not the sheet has a footer), and renders the edit's Current, Suggested and A/B windows, so the click plays a cached file at once. The host also measures the mix alone, before any edit is inspected: once a project with an edit awaiting review is open and its mix has settled for 3 s, the client posts `background=true`, and the host runs the passes at a lower CPU priority and does not hold the render lock for the passes (the true-peak and level passes only read the stems, which are replaced atomically); only each stale stem's own render takes the lock, waiting 2 s for it before the client asks again after 30 s (3 attempts in all). A render or playback started meanwhile waits at most for one stem render. A preview the warm has rendered is served as a file read, without the render lock, so a click is not queued behind a render or approve in progress. The mix warmer does nothing for a project with no edit awaiting review, while a render or pipeline job is busy, or for a guest. The separate host raw-profile warmer needs no pending edit (see [GUI integration](gui-integration.md)). Only a click that lands before that warm-up finishes still waits, and shows the pulse. The edit warm does not hold the render lock either (its renders read the sources and write content-addressed files atomically); only a stale stem's render waits for it, up to the 30 s request wait. It answers with each side's status, and the client asks again after a side that failed. Level-profile records keep the newest 256. Ask, mutation errors, and Current / Suggested / A/B stack in document flow; long threads scroll in the body and long mutation errors scroll in a capped error slot so the footer stays visible.
- One `TimelineComment` thread per pending decision (`edit_decision_id`, unique). First Ask creates the root; later notes are replies. Approve/Reject does **not** auto-resolve the thread. Find more re-proposes a generated hit under the same id, so its thread stays on the pending inspector ([timeline-comments.md § Ask threads](timeline-comments.md#ask-threads-pending-edits)).
- Mobile Listen **Pending** chip selects the first review-required pending (else first pending) and switches to Timeline (sheet opens from selection).
- MCP `play_pending_preview_tool` / CLI `podcast play pending-preview` (`current` | `suggested` | `ab`), the rendered pending preview behind `GET /api/pending-preview` and the share route: Current renders the window from the project as it is. Suggested approves the edit on a snapshot (`approve_edits`, so the same ripple, `replace_gap_sec` paced pad, fades and mute) and renders that window, so it plays the audio approval would ship. Suggested can reuse the cached WAV after a distant word correction on a source-backed session remove when timing, audibility and other audio inputs stay the same. The Current file's key holds no transcript words directly. Both go through the per-track segment mix at the headroom trim the premix gets for the current mix (`PlayService.mix_trim_db`: the trim `premix.hash` records while the premix is fresh, else measured from the current stems), so they play at the same level and neither waits on a premix re-mix. The window ends where the post-roll lands after the edit, so a cut with a pad longer than itself plays longer than Current. Removes (session or track), mutes and exact ranges all render; a split or an unmapped edit has no Suggested side. Full mix only. Does not mutate the project. Skill: **podcast-play-audition**. Host speakers only.
- Exact range pending previews: selected islands alone receive Cut/Mute; gaps and other lanes remain audible. Exact proposals show timeline islands and lanes, with source-bound timing controls omitted. Approve/Reject is enabled for the host and `edit` guests and disabled with a reason for other guests.
- The Action bar's More menu lists **Fill room tone** (`range.fillRoomTone`, #1136) for hosts and Editors: it sends `FillRoomTone` for each selected track and interval, laying the track's room tone only into the gaps between clips inside the range (clips untouched; each fill is its own Undo step, and the message says how many places were filled). It is disabled with a reason when the share cannot apply edits or the range holds no gap between clips, and a track with no usable room tone answers in plain words (`no_source`).
- Audition window: `pad_sec` (0 to 10 s, default 0.5; the Review Decision card asks for 3) is how much audio plays before and after the edit, on the route, MCP (`pad_sec`), CLI (`--padding`) and guest twin. The window clamps to the timeline ends, an edit shorter than the pad just plays more around it, and each pad caches its own files (warm the pad the card will play). A (`mode=current`) and B (`mode=suggested`) are two separate files whose `X-Preview-*` headers say where each sits and where the edit is, which is how the picture of a show with cameras moves with the sound (the Review card plays the whole window from its start); B applies only its own edit, never a neighbouring pending one. The preview matches what Approve ships and the premix level, not the master stage (loudness target and limiter), so A and B are comparable but their absolute level is not the exported file's. See [gui-integration.md § A/B audition window](gui-integration.md#ab-audition-window-pending-preview).
- Share HTTP / guest MCP: `GET /api/review/{token}/daw/pending-preview` (+ optional `-image`) and `guest_pending_preview` (`play`+`view`). Relative URLs; never `afplay` on the host. See [host-online-relay.md](host-online-relay.md) § Remote MCP. On a pinned Viewer or Commenter link this is refused with `frozen_review_view` (see [gui-viewer.md § Frozen review view](gui-viewer.md#frozen-review-view-for-guests-3605)); Editors, the host, play-only links and unpinned review links keep their live behavior.

**Done when:** an approver can hear Suggested (as approving ships it) vs Current on a pending edit (Hear before and Hear after on the Action bar), then Cut or Keep on the Action bar (Approve or Reject there for a split, a mute or a proposal), or Ask in that inspector thread.

### Tighten review

**Status: shipped.** Tighten proposals (`filler:`, `pause:`, `repetition:`, `restart:` and review-only `filler:acoustic`) are decided in the Review Queue (#2293), one group per server `kind` (filler, pause, repeat, false-start, sound). The Tighten tab is gone; an older client in a follow session that still sends the wire tab `tighten` lands on Queue.

- **Find more** (host only, the Queue header) starts a host pipeline job running only `analyze_fillers_pauses` with `tighten.enabled` forced on for that run only (not persisted), at the saved `tighten.intensity` (set with **How tight** in Prepare; the Queue has no intensity control). It is disabled while any pipeline-slot job runs. When the queue already has undecided hits it asks first, because the re-proposal replaces pending hits (including nudged ones). A missing model shows the inline Model need row with Get and resumes Find more when it lands, and a failed analyze job (for example the transcript refine gate) shows its error next to the button. See [filler-cut-quality.md § Intensity presets](filler-cut-quality.md#intensity-presets).
- **Cut all N** on a group header sends one `ApproveEdits` with `hold_blocked` and `skip_unsure`. Cuts with join risk, listen-one-by-one and repeat or restart cuts join the group; items with an unsure word or a blocked cut stay for a one-by-one decision, as do items whose action is Keep or Lower. A cut the server still holds at approve time returns to the queue as held. One Undo reverts the whole group. `Shift+Enter` cuts all of the item's group ([gui-viewer.md](gui-viewer.md#review-stage-find-more-and-cut-all)).
- Each pending edit carries a server `kind` (`filler`, `pause`, `repeat`, `false-start`, `sound`, or `other` for unrecognized reasons; `edits/cut_policy.py::review_kind`) and the raw `sound_kind` (for example `laugh` or `possible_word`); the Queue groups on `kind`, never on the reason text. Each also carries a plain `why` sentence derived from a recognized reason (`edits/tighten_hits.py`, for example "A 2.9 s gap"), or `null` for share-guest suggestions and reasons the server cannot interpret. Authorless agent and manual edits with recognized reasons can receive a line. See [Pending edit `why`](gui-integration.md#pending-edit-why) for provenance limits and pause-gap meaning. The label names the sound (Filler word, Long pause, Repeated words, False start, Unclear sound, Laugh, Possible missed word) and the action comes from one table (`edits/cut_policy.py`): cut and shorten cut, lower turns the sound down 12 dB (a `gain_db` on the clip mute region) when another speaker talks over it and otherwise leaves it, leave dismisses the hit and keeps the audio.
- **`ApplySuggestedActions`** (document command; the host uses Studio or `podcast edit apply-suggested`; an agent is refused with `actor_not_permitted`) gives each listed hit the one suggested action its kind of sound carries, as **one** undo step. A cut the speech guard would hold for another speaker (peer speech or bleed) is applied as the session ripple across every dialogue track, never a one-track punch. A pause trim whose join still needs review stays pending and is named as held (#1055: the server's `pending_edits[].listen_one_by_one`, `edits/tighten_hits.is_listen_one_by_one_hit`, says which, and Studio holds no rule of its own). It takes `skip_unsure`: with it, a cut or shorten over an unsure transcript word stays pending and is named in `held` and `held_unsure`, the rest applies as one step, and nothing is saved when all are held; the CLI sends it for the all-suggested path and for several ids (MCP has no route to this command) (not on revise), every guest apply is forced guarded, and naming one id still cuts. Studio's Review calls it for a single Lower. `overrides` (`--override ID=ACTION`) handle sounds differently, and `revise` (`--revise`) changes one sound of the batch just applied without undoing the others (it re-applies that batch from before it, as one undo step, while it is still the latest edit); Studio has no control for revise since the Just applied list was dropped.
- `ProjectView.pending_edits[].join_risk` is the propose-time assessment (`:risky` / `:join_review`) — not a live `join_quality` sweep on every snapshot. Live scoring stays MCP `join_quality_tool`.

**Done when:** a host can find more tighten proposals, cut a group of them with one Undo, and decide the rest one by one without leaving ShareCut Studio.

### Pass 2 — Transitions (joins / fades)

**Status: shipped.**

While a coupled join change is still saving, competing clip fade, trim, roll, and move gestures wait. The existing join save flag guards gesture starts and commits, including commits after an asynchronous boundary read. This prevents an older individual fade from overwriting one side of a coupled crossfade.

Shipped:

- Fades draw as straight SVG gain ramps over the waveform (render's `afade` / `acrossfade` `tri` curve) with the attenuated side dimmed (`timeline/FadeCurves.tsx`; path math in `timeline/fadeCurvePaths.ts`). Each non-cut edge has one fade handle at the clip's top corner, which slides inward with the length. A drag shows the length live in a readout under the handle and clamps to the clip length less what the other edge's fade takes; the Longest automatic join fade does not limit it. The render plays each fade as long as it is drawn. A clip that became too short for its two fades shares its length between them, at least half each (`engines/audio.py` `edge_fades`, `audio/gainCurve.ts` `edgeFadesSec`), and draws them that way. A change to the clip's length or its other fade while a drag or held key is live discards the preview and saves nothing. A pointer-up under `HANDLE_DRAG_MIN_PX` (3 px net) only selects. Each handle's accessible name carries its current length (the on-clip readout is visual only). A zero-length fade's handle shows only on hover (fine pointers only), keyboard focus or selection; while hidden it is transparent and click-through and is reached with `]` and `[` from the focused clip, not Tab, and touch users select the clip. The seam line selects the clip and supports a roll drag.
- One **Seam diamond** per seam sits on the lane's top edge, inside the top gutter above the clips (`--clip-inset-top`, 12 px, a px token shared with the `.clip-block` top inset, so it holds at any browser text size) (`timeline/SeamLayer.tsx`, the diamond form of `system/Seam.tsx`): 6 px, filled for a cut seam (`--color-mark-cut`) and hollow for a split seam (`--color-mark-split`). A seam is drawn where the clips abut within `JOIN_GAP_TOLERANCE_SEC` (0.05 s) and for every cut, from `edit/seam.ts` `seamsOnTrack`; a seam beside a clip under a move is hidden; during a roll the diamond follows the live roll geometry (`utils/clipEdgePreview.ts` `clipRowDuringRoll`). The diamond's name says what it is and where ("Split at 0:05.0, Fade join"; a cut adds its length and reason), so the join type reads from the name and the hover tip and from the Action bar, not from the mark. A crossfade keeps its real-scale overlap box (`joinVisual`, the one owner of drawn length = `join_crossfade_ms`) with the waveforms or sub-pixel hairline always at real scale (`edit/joinRender.ts` `joinTier`, exposed as `data-tier` on `.join-blend`). Diamonds are not folded into counts. The diamond is a button with a 24 px wide hit area as tall as the gutter (`.seam-mark .sys-seam-hit`, sized by the px token `--join-hit-min`, so it holds at any root font size) and 44 px square under a coarse pointer; the inspector's Seam sheet is the full-size equivalent for WCAG 2.5.8. A finger's tap that lands on no target, only a lane or a non-movable clip, goes to a diamond within 22 px beside it and 44 px down from its top (`HIT_KINDS` `surfaceTap`, `surfaceTapTarget`): never the lane above, never a tap that lands on a handle or a clip body. Pressing a diamond, or the Script's seam pill, selects the **seam** (`Selection` kind `seam`, id `eb:{left}:{right}`; cut seams and split seams alike). The diamond shows `aria-pressed` while its seam is selected. Dragging the diamond left or right (a touch long press arms it first) rolls the seam: both clips and the diamond follow the pointer, a readout chip shows the ms, Alt drags at a twelfth and a half of the pace, Escape drops it, and release sends one `RollClipJoin` through `commitSeamRoll` (`commands/seamRoll.ts`), the command path the sheet's Offset field and the Script pill share; Alt with an arrow key on the focused diamond rolls 1 ms. The Action bar then offers Hear (the two seconds either side of the join), a three-icon **Join type** segmented control (Hard edge, Fade, Crossfade; Crossfade is left out when the join cannot blend, and the whole control is left out when the clips are apart or the viewer cannot edit), Keep (cuts only; one `RestoreAppliedEdit` call restores every applied record at that seam, shown disabled with its reason when a record is blocked elsewhere or only History can undo it), Comment and Inspect. The seam sheet (`stage/edit/seamSections.tsx`) names the seam, says who applied the cut and when, and holds a **Length** Scrub field (from 0, or 1 ms for a crossfade, up to what the two clips leave: `edit/fadeLimits.ts` `joinLengthMaxMs`, the bound `set_clip_join` keeps; hidden for a hard edge), an **Offset** Scrub field and an **A/B** row, in that order so a short landscape sheet keeps Length reachable: a drag previews the draft overlap, release sends one `SetClipJoin`, and a successful commit replays Hear across unless the transport is playing or the sheet has closed. Offset is the roll since the sheet opened, in ms to one decimal (drag 1 px = 1 ms, Shift 10 ms, Alt 0.1 ms; the reset dot returns the seam to where it was when the sheet opened); its range is the room `rollJoinInterval` leaves, which honors timing steps as `roll_join_limits` does (`contracts/roll-join-limits.json`), and release sends one `RollClipJoin` through `rollSeam` (`commands/seamCommands.ts`), the same command the Script pill uses, with the geometry the gesture started on as `expected_geometry`. A/B compares the seam as it was when the sheet opened (A) with now (B) as rendered track windows 1.5 s either side (`auditionBoundary`, host only; a share link reads "A/B needs the host app", a seam at its opening position "Roll the seam to compare", a roll still saving "A/B is ready once the roll saves", and a reverse roll the server clamps "The seam can't return to where it was"). An audition refused as stale (restoring freed originals changes the preview token) reloads the boundary context once with the seam's original geometry and tries again, so a seam that moved is still refused. Both windows are fetched into blobs as soon as the audition returns, because the next edit to the track ends the server's URLs; the held windows are dropped on any saved edit to the project (its history head changes) and on any change to the seam's two clips (`stage/edit/useSeamAudition.ts`). `edit/seam.ts` is the one model (`Seam`, `keepPlan`, `seamById`). While a `SetClipJoin` is in flight (`joinMutationInFlight` in the DAW store) Join type and Length are disabled. The diamond rolls the join.
- A blending crossfade draws a centered X over the authored seam. Its exact span is the positive finite projected `join_crossfade_ms` times zoom; blocked joins draw no overlap, even when stored fades are positive. This describes the domain overlap on the authored clock. FFmpeg can clamp it further against rendered segments. Selecting the crossfade seam reveals a reserved row below the timeline scroll canvas. A leader connects its parked right-endpoint grip to the X. The drag draft previews no overlap when either recording's duration is unmeasured, as render borrows none then. While a draft is live the seam sheet's render note reads the same projected overlap (`edit/joinRender.ts` `projectJoinDraft`), while the Length slider keeps the requested length. A saved crossfade blocked by `no_headroom` or `not_abutting` keeps its blocked projection during a drag (the caption reads Effective overlap 0 ms, no X is drawn and the note says it will not blend), because a different length cannot cure those and the browser cannot see mutes. Across a cut in one recording (the right clip starts past the left's source end) the projected overlap is also capped at the removed source span, i.e. each side borrows at most half of it, so removed audio is never heard twice; contiguous splits are not capped. Dragging the grip changes twice the endpoint displacement in milliseconds, with one atomic `SetClipJoin` on release and one Undo for mode and affected fades. The native Length range supports keyboard editing. Clicks, canceled gestures, stale pairs, roll/move previews and project changes do not submit drafts. Stored asymmetric fades remain authoritative until an intentional coupled edit. A draft warns when the right outgoing fade will shrink. Saved paint returns during submission and queued sync; mutation errors stay in the editor, while the existing document queue and conflict UI own delayed failures.
- Clip labels lead with the track speaker name when present, then show the clip duration in readable units (for example, `Avery · 17m 26s`); narrow labels ellipsize and retain identity, timeline position, and full duration in their accessible name. Internal clip IDs stay in data attributes, never in the inspector. The Clip inspector title names the speaker and timeline bounds and puts Ripple delete in a More section after the editing controls. Fade in and Fade out are whole-millisecond Scrub fields (arrows ±1 ms, Shift ±10 ms). Arrow keys and drags stop at the clip length less the opposite fade; a typed value above it is refused with the range named. The note under the fades gives the clip's limit (`max N ms`) and says when a fade is as long as the clip allows. Cut on the Action bar leaves a gap and Ripple delete closes it on every dialogue track; a line under Ripple delete says so.
- Clip Inspector shows the clip's two seams as rows: **Start join** (the seam with the previous clip) and **End join** (the seam with the next clip), each with a three-icon join type segmented (Hard edge, Fade, Crossfade), a **Start join length** or **End join length** Scrub field and a **Start join offset** or **End join offset** Scrub field. They are the Seam sheet's own parts (`seamJoinFields.tsx`), so they send the same commands and show the same limits: a type click sends `SetClipJoin` (Crossfade starts at the length the join holds now, `appliedJoinLength`; Fade reseeds the default; Hard edge zeroes the fades), a Length value applies once to the current type, and an Offset value rolls the seam once from where the inspector opened it (a trim of the clip's own source end moves that origin with it, so it never reads as an Offset). A seam shows only where `seam.abuts` holds, the same rule as the Seam bar, and Length is hidden at a Hard edge. A join edit cancels a pending Move-clip placement, and the join controls, trim and fade fields are all locked while a clip or join save is running. A view-only link sees the type as text and the fields read-only. Track-wide recommendations live in the track Action bar's **More** menu as **Smooth all joins**.
- The suggestion sheet is one compact Decision card (`system/DecisionCard.tsx`, `layout="compact"`; `stage/edit/PendingEditBody.tsx`): kind, time, speaker, the reason, a five-dot **Confidence** meter (`system/DotMeter.tsx`; filled dots are the rounded confidence times five, the number is not shown), **Start** and **End** Scrub fields, and the Ask thread. Cut, Keep and Hear live on the Action bar; where no bar carries them (a comment's linked suggestion, the Inspector outside Edit) the card shows the same buttons itself (Cut and Keep, Leave and Reject, or Approve and Reject). Each Start or End commit sends one `UpdatePendingEdit` that snaps to silence while the Edit corner's Snap toggle is on; holding Alt while the value commits inverts the toggle for that commit (`snapActive` in `timeline/snapOverlay.ts`). There is no Snap checkbox and no separate suggested-bounds group. An exact-range proposal shows its timeline islands and no timing fields. A changed exact range clears the previous optimizer boundary mode and confidence, so audition before approval. Splits have no silence snapping. Comparisons retain submillisecond precision. Timing saves carry the saved track, type, clock, and bounds, so a changed decision is rejected rather than overwritten. While a timing save is queued, further timing and review actions wait; replay conflicts appear in **Needs attention**.
- Pending hatch regions cover the lane height and keep a body hit area of at least 24 px under a mouse and 44 px under touch, split at the midpoint between close neighbours. Applied cuts retain the seam notch above the clips.
- Document commands `SetClipFade`, `SetClipsFade` (several clips' fades, each with its own `expected` baseline, one undo step; the multi-clip Inspector), `SetJoinMode` (mode only), `SetClipJoin` (mode plus both fades, one undo step; the clip inspector's join type and Length rows and the Seam bar), `ApplyFadeRecommendations` (track-scoped recommend+apply; the track Action bar's **More** > **Smooth all joins**)
- Fade curves: `SetClipFade` and each `SetClipsFade` target take optional `fade_in_curve` / `fade_out_curve` (`linear` default, `equal_power`, `s`; left out keeps the clip's curve). The stale-edit `expected` always compares both curves, an omitted baseline curve reading as `linear`, so a peer's curve-only change refuses a stale client with `clip_fade_changed`. Undo restores the curve with the clip. The curve renders as the fade-in's ffmpeg `afade` shape (`tri`, `qsin`, `hsin`) and the fade-out mirrors it; a fade at a cut or blended join ignores it. Copy, cut, paste, range extraction and `duplicate_segment` carry both curves (a clipboard names a curve only when it is not linear, and an unknown one is refused with `paste_bad_extract`); a split keeps the original outer fades and curves and gives the two new inner edges only the linear micro fade, never the clip's far-edge fade (`split_clip_at`; the fade is `inaudible_cuts.micro_fade_ms` floored at 1 ms, so 0 or a negative setting still declicks, and clamped to the piece, so a piece shorter than it stays valid; `split_clip_tool` uses the same value; ripple, punch, range removal and slicing split the same way). A range end inside a clip follows the same rule wherever the range is cut or moved: `move_segment`, `duplicate_segment` and Studio range Cut give it that micro fade, linear, with a fade join (`clips_ops.RangeEdgeFade.cut`; the GUI clipboard uses the app default, `SPLIT_MICRO_FADE_MS` in `contracts/join-length-limits.json`). A plain copy keeps each clip's own fades and curves at those edges: `copy_segment` (`RangeEdgeFade.keep_clip_fades`) and Studio Copy (`extractClipsInRange` with `KEEP_CLIP_FADES`) agree. A ripple insert (Insert gap, ripple paste) splits the clip at the insert point, so audio that used to fade out over the clip's long fade-out into the new gap now stops on the micro fade. Saved projects keep the fades they already have; `strip_silence`, room-tone fill and a saved-segment insert create linear edges; a saved segment stores no curve. MCP `set_clip_fade_tool` / `set_clips_fade_tool` take the curves and `list_clips_tool` reports them while non-linear. The clip Inspector has a **Fade in shape** and **Fade out shape** picker (Linear, Equal power, S; one `SetClipFade`, or one `SetClipsFade` for several clips, whose absolute shape reads "Mixed" when they differ; disabled with the reason at a cut or blended join; read-only for a Viewer), and the GUI clipboard and exact-range target carry the curves. Share-link playback hears a curve at once; the host hears it after the mix rebuilds.
- Document command `SetJoinFadeLimit` (`ms`: 0 to 200, or null to return to the app default of 40) sets the episode's **Longest automatic join fade**. It is a limit, not an applied length: ShareCut picks each join's fade itself (`fade_joins`, Smooth all joins (`apply_fade_recommendations`) and approve-time join fades) up to that length, so joins can come out shorter (a limit of 120 gave 77 ms in the Mac lab). Without `--fade-ms` / `fade_ms`, `fade_joins` gives each join its own recommended fade up to the limit; with one, every join gets that length, still held to the limit, so raise the limit first for longer joins. It is saved in the episode file (`timeline.join_fade_max_ms`, left out while unset) and is undoable, rewrites no existing fade, and makes no stem stale. Fade joins, Smooth all joins and approve-time joins keep the longer of the fade already there and their capped one, so lowering the limit never shortens a fade; the pad, pause and trim-fringe writers replace a fade unless it is longer than the limit, their own request and the cut crossfade. `fade_joins` reports `fade_ms` (the length applied; the longest when joins differ), `requested_fade_ms`, `cap_ms` (the limit in force) and `kept_longer_joins` (joins that keep a longer fade). MCP `set_join_fade_limit_tool`, CLI `podcast episode set-join-fade-limit --ms N | --reset`; `list_clips_tool` and the CLIPS slice report the value in force as `join_fade_limit_ms` and the app default as `join_fade_limit_default_ms`. Split micro-fades and `crossfade_joins` do not read it. `crossfade_joins` is a manual edit that skips pairs separated by a timeline gap. Each eligible join edge gets the longer of its fade and the request (`fade_ms` above 0, else `out_of_range`; default `tighten.crossfade_ms`), then the clip bound of `clamp_clip_fades`. So a longer fade that overflows its clip is cut to the clip, the right clip's fade-out can shrink to what its new fade-in leaves, and, unlike `set_clip_join`, no fade is shortened to the request. A join where either edge would be 0 ms (a zero-length clip) is left as it is. The reply's `fade_ms` is the longest fade left on a join edge, `requested_fade_ms` the request and `clamped_joins` the joins whose shorter edge ends below the request; a dry run computes the same, join by join, without writing. In the GUI it is the Settings sheet row **Longest automatic join fade** (inside a project only): a Scrub field from 0 to 200 ms in 5 ms steps whose reset dot returns to the app default; setting it to the app default sends `ms: null`, so the episode stores no value of its own. A link that can only view sees it read-only with the reason.
- Document commands `SetClipGain` (`clip_id`, `gain_db`, `expected: {gain_db}`) and `SetClipsGain` (`gains: [{clip_id, gain_db, expected}]`, one undo step; `gain_db` is an absolute target per clip; a value outside `-60..+12` dB is refused). A stale `expected` gain returns `clip_gain_changed` and saves nothing. MCP `set_clip_gain_tool` and `set_clips_gain_tool` (`clip_ids` plus one absolute `gain_db`) send them; `list_clips_tool` reports a clip's `gain_db` while it is nonzero. Clip gain is applied inside the clip (also to room tone laid under its mutes), so it changes the stem and marks the track stale; the track fader and staging gain stay mix-time. Copy, cut and paste carry it (a pasted value outside the range is clamped); `strip_silence` rebuilds its clips at gain 0, and a saved segment bakes the gain into its audio. The clip Inspector Gain row sends them. With several clips selected, a gain, fade-length or shape save holds the available fields and shape buttons with one live wait note linked to each temporarily held control. The note clears after settlement; cut and blended-edge restrictions keep their own reasons. Mixed gains and mixed fade lengths both change by the entered delta.
- Document command `SetClipAutoReduction` (`clip_id`, `auto_reduction: boolean`, `expected: {auto_reduction}`), MCP `set_clip_auto_reduction_tool`, CLI `podcast edit set-clip-auto-reduction`, and the Clip inspector's **Auto reduction** switch (read-only "On"/"Off" text for a Viewer) control per-clip automatic track bleed reduction (`Clip.auto_reduction`, default `true` and omitted in JSON/`list_clips_tool` until set to `false`; a stale `expected` returns `clip_auto_reduction_changed`). Beside the switch, **Show regions** (on the host; disabled on editor share links, omitted for Viewers) keeps the Clip inspector open while toggling the clip's `OVL-BLEED` region bands on the timeline (selecting a band opens Automatic reduction in the Inspector, and changing selection or closing the Inspector hides those bands). When `false`, the clip bypasses track pre-compression de-bleed (and clip-level `bleed_restore`), renders and builds occurrence proxies from its raw source audio without disturbing sibling clips, marks the track stem stale, and preserves the flag across split, copy, cut, paste, range extract, and rejoin.
- MCP `set_clip_fade_tool` (also `podcast edit set-clip-fade --clip ID [--fade-in-ms N] [--fade-out-ms N] [--fade-in-curve linear|equal_power|s] [--fade-out-curve ...]`; a side left out keeps its current length) and `set_clips_fade_tool` (`clip_ids` plus `fade_in_delta_ms` / `fade_out_delta_ms`; a stale clip returns `clip_fade_changed` and no clip changes), `set_clip_join_tool` (also `podcast edit set-clip-join`) and `set_join_mode_tool`; `set_clip_fade`, `set_clips_fade` and `set_clip_join` are manual edits and are not capped by the Longest automatic join fade: they bound each fade to the clip length and limit fade-out to what fade-in leaves (`join_modes.clamp_clip_fades`), so a 400 ms dialogue fade is kept. `set_clip_fade` and `set_clips_fade` report the applied `fade_in_ms` / `fade_out_ms` and `clamped` (true when the clip bound shortened a request). The track view carries no fade limit; the GUI mirrors the rule (`edit/fadeLimits.ts` `clampClipFades` / `edgeFadeMaxMs`, pinned to the server by `contracts/join-length-limits.json`) so drags and inspector inputs clamp before sending
- Seek join / Play across join audition footer (rendered as buttons)
- Join type uses `SetClipJoin`: Hard edge / Fade / Crossfade, an optional length in ms (the Length Scrub field shows the applied length and is bounded like the Seam sheet's, and commits it once with the current type; a crossfade's minimum is 1 ms), and a crossfade is offered only where the clips can overlap. The seam rows are shown only for neighbours that touch, so a track's first clip has no Start join and its last clip no End join (a first clip has no join, so a leftover cut mode, e.g. after its left neighbour is deleted, keeps its fade-in editable and rendered). Render ignores the fades at a cut join (the left clip's fade-out and the right clip's fade-in), so the inspector makes the affected edge's Scrub field read-only and preserves that saved value when the other edge changes, `ClipBlock` draws no curve or handle for those fades, and proxy playback (`audio/proxyMath.ts`) skips them; trim handles and the roll diamond stay available. Choosing Hard edge zeroes the join's two fades; switching back to Fade reseeds `inaudible_cuts.micro_fade_ms` and Crossfade reseeds `tighten.crossfade_ms`, so undo is the way to get the earlier fades back.

**Done when:** changing fade ms or join mode from the inspector updates `timeline.clips` and is audible on next audition.

### Pass 3 — FX bypass / preview

**Status: shipped.**

Shipped:

- `ProcessingEffect.bypass` (default false); `build_track_filter` skips bypassed effects
- Document command `SetEffectBypass` (`track_id`, `effect_index`, `bypass`) + MCP `set_effect_bypass_tool`
- Document command `ChangeEffect` (`track_id`, `effect_index`, `effect`, `effect_params`, `params`, `to_index`) + MCP `change_effect_tool`: settings or place of one effect
- Track inspector per-effect on/off switches (off = bypassed); chain length unchanged
- FX transport: stale stems request `/api/audio?rerender=true` with cache-bust so A/B is audible

**Done when:** toggling bypass changes processed audition without removing the effect from the chain.

### Pass 4 — Transcript in DAW

Speaker labels in the transcript open a name editor for hosts and shares with the `edit` capability. Enter a new name or choose an existing speaker, then select **Save speaker** or press Enter. The change applies to every turn on that track through the same `SetTrackMeta` command as the Track inspector. It preserves source audio, word timing, and track identity. **Cancel** or Escape discards the draft. History Undo restores the previous speaker. The adjacent timecode seeks the turn. Queued saves close the editor and immediately update the track and transcript speaker labels; the shared status announcement reports pending delivery, and hosts also see the pending-edit banner. A rejected save restores the previous view only while the originating project and its optimistic snapshot remain active. Newer peer or external updates remain intact.

**Status: shipped.**

Shipped:

- The Script shows cut words as pills at the join they were cut from, low-confidence words with an underline and a `?` chip that walks to the next one, words flagged as possibly not spoken (unsuppressed and unignored only) with a dotted line under the word, a tooltip and a line in the word sheet, words whose suppression was set by hand (`audibility_locked`, muted or not) with a small lock in the word's top corner and the "Suppression locked" tooltip (the word sheet keeps the explanation and Return to automatic), and each clip join as a Seam in the text (`System/Seam`, from ProjectView `edit_boundaries`); dragging its pill rolls the join and Esc cancels. There is no Annotate toggle; the **Show cut text** toggle in the Script header lists the cut words (Commands and shortcuts runs it as **Show cut away**, `view.showCutAway`).
- The Script pane (`system/ScriptPane`, mounted by `stage/edit/script/ScriptHost`) has no mode toggles. A click seeks and places a caret before the word (it selects nothing, so the action bar stays down); when selection is available a double-click selects the word and a triple-click its sentence, and Shift-click, Shift-arrows and a drag extend the selection by word. Backspace with only a caret cuts the word before it (the Cut verb on that word: one undo step, the cut toast, the Tab chain, and a suggestion for a Commenter), and Backspace with a selection cuts the selection. Across speakers, the Script highlights the contiguous span in transcript order. The Timeline shades the corresponding time range on both tracks. Hosts and Editor links **press Enter or F2 on the selection, or double-tap a word, to fix its text** (the Fix text field; Enter commits via `CorrectTranscriptWord` = one undo step, sending the words as they read when the field opened as `expected_text` so a correction whose word index shifted under a remote edit is refused with a 409 conflict instead of changing another word (#650); Esc cancels; Tab fixes and jumps to the next unsure word; a phrase must sit on one speaker and hold no cut words). The selection is a `transcriptRange` for Mod+C/X/V clipboard and the Action bar. On touch, a tap places the caret and seeks, one finger moving scrolls and never selects; a long press on a word arms a range and moving on drags it over the words under the finger, with the list scrolling at its top and bottom edge. A second finger cancels the drag and puts the earlier selection back. Selection handles at both ends of the range, and Shift+Arrow (Alt+Shift+Arrow to shrink from the start), extend or shrink it by a word, so the gesture is never the only route (`transcript.extendRange`, `utils/rangeSelect.ts`; a range never drops below one word). There are no step buttons. Share guests can select words in `edit` or `suggest` mode, and Commenters can also select words on a pinned link's published copy (an unpinned Commenter is live and can suggest). An Editor's Cut applies as for the host and an Editor's Mute on words is the exact-range mute (`range.mute`, not the host-only Ignore). A live Commenter's Suggest cut / Suggest mute creates a pending edit. In the Review Script on a published copy, a Commenter can select words and comment. Cut and mute suggestions are unavailable there. Viewers read timed words and get no selection. A guest without Fix text selects a word with a double-click, a double-tap or a long press. Ignore stays host-only; Fix text, Replace and Replace all are open to an Editor. Ignore mutes audio at render without a cut; Fix text is text-only (audio and timing unchanged).

Word actions retain the exact source identity `(track_id, source_id, word_index)` through selection, presence, correction, ignore/restore and source-scoped timing. Two takes on the same lane may both have word zero at source time zero; actions on one take affect only that transcript. See [GUI integration](gui-integration.md) for the API identity and combined-projection lifecycle.

The one-word Inspector sheet has no text form: **Fix text** is the inline field in the Script (Enter or F2 on the selection). The sheet shows the word's Text and its confidence as a five-dot meter, then the timing editor (see Wordbar source timing), then Suppress/Unsuppress and, for a locked word, the lock note with Return to automatic. Ignore and Restore are the Action bar's More row (Mute), not a sheet button, and there is no seek or play footer. Word-action errors appear with those controls. The word sheet is a list of Inspector sheet sections (`stage/edit/wordSections.tsx`), so the desktop card and the phone sheet show the same fields.

Shift-click extends from the original word in transcript order, including backward selections and across speakers. A mouse drag stays on its starting track, ignores words on other tracks, and resumes extending when the pointer returns.

- **Keyboard word actions:** Enter on a focused, unselected word selects it and
seeks; Enter or F2 on a selected word opens Fix text for a hydrated host
project or an Editor link. F2 does nothing on a Commenter or Viewer link or while a correction is saving.
Enter in the Fix text field saves and Escape cancels. During an inline text or
name save, the read-only field and its unavailable Cancel fix (when present)
share the accessible “Saving this change…” description while the existing
project Saving ring reports progress. A refused save instead shows the
existing error and leaves the typed value editable.

- Tooltip / `aria-label` copy for GUI chrome lives on capability rows (`tooltip` / `tooltip_pressed`) in [`contracts/capabilities.manifest.json`](../contracts/capabilities.manifest.json); generated into `gui/web/src/capabilities/copy.generated.ts` via `make schema-export`
- Clip **trim strips** (full-height edges, shown only on hover with a fine pointer, keyboard focus or selection, like a zero-length fade's corner handle; hidden strips are reached with `]` and `[` from the focused clip, not Tab): front = `source_start`, back = `source_end` via `TrimClipEdge` (`mode: ripple` today; see [Edit modes](#edit-modes-ripple-and-gap)). The drag shows the ripple as it will land on every track the save moves ([trim mode](#decision-trim-drags-show-the-ripple-wave-and-flatline)): the grabbed edge follows the pointer, a trimmed start dims the span it cuts and outlines where the clip lands, arrows show whole followers on the edited and moving-peer lanes and surviving shifted pieces on lanes that use a time splice, each other lane dims the span a shortening trim takes from it, and the clips slide there once the trim saves (at once with reduced motion). A held strip nudge previews the same result in the project. The rippled lanes come from `rippleTrackIds` and the per-lane plan in `utils/ripplePreview.ts`, which mirror `ripple_track_ids`, `plan_trim` and `apply_trim_geometry` in `edits/ripple.py`; `contracts/ripple-scope.json`, read by `ripplePreview.test.ts` and `tests/test_ripple_scope_contract.py`, pins the two sides together (its `program_cases` row does the same for the Program: `edits/program_remap.py` and `utils/programRemap.ts` move stored shots and overlays for a cut, an insert and a replace, and a mute or a gap punch moves nothing), multi-take projects included: a peer's edge moves by the server's rule (any edge within 1 ms of the trimmed one, shrinking or growing) and stops where its own recording ends. The limits a trim edge may move to (a held nudge, a handle drag, the freshness check and that peer) all come from one mirror of `trim_edge_limits`, `utils/trimLimits.ts`, pinned by `contracts/trim-edge-limits.json` (`tests/test_trim_edge_limits_contract.py`, `trimLimits.test.ts`): an edge stops at a neighbour's source position only when the neighbour plays the same recording. A clip with a timing map also stops at its own corrections: the in edge may not reach the first correction, and the out edge may not go back past the last correction and the span it skips (`_first_step_clearance` and `_last_step_clearance` in `clips_ops.py`, `utils/stepClearance.ts`); the in edge stops `MIN_STEP_GAP_SEC` (1 microsecond) before the first correction, and the out edge stops `MIN_STEP_GAP_SEC` after the last correction's position plus the span it skips (never past the clip's own source end). The mirror returns the pair as the server does, so a neighbour past a correction can leave `lo > hi`: that is no legal range (`trim_no_legal_range`), and the held nudge, the inspector fields, a handle drag (it will not start) and the ripple preview then do not move that edge. A handle drag clamps to the dragged edge's full pair (both its low and high limit), and its freshness check compares both edges' full pairs, so a drag, a held key and a precision entry all stop at a correction where the save would. A share guest's row carries the timing steps, so the same limits apply to its preview and the server still enforces them on save. A gap trim (one `TRIM_MODE` value carries the mode from preview to save) moves nothing else and dims the gap it leaves. Mouse, keyboard, touch and strip trim gestures carry trusted manual intent; current source bounds and placement remain mandatory. A **Ripple** mark (a wave and the word, `ui/RippleMark.tsx`) and "later −0.1 s" sit on the drag readout and the touch sheet and drawer, and a lengthened end keeps its ghost waveform. A drag past a hard limit (source bounds, a neighbour's source) stops there with the strip's bump and the note "Trim end is at its limit". Held Left/Right arrows on a focused trim or fade handle stop at a soft boundary (the playhead, a chapter, a clip or pending edge) with the same bump and note as a held strip nudge, and a fresh press crosses it (#1115); trim/blade magnet to waveform snap ticks (quiet wash + `waveform-snap` API), and a trim drag also magnets, under the same Snap switch (Alt inverts it) and 8 px magnet, to the playhead and to the edges of other clips that stay put during the trim: every edge on a lane the trim does not ripple, and on a rippled lane the end of a clip that ends before the edited point (`clipEdgeTicks` in `timeline/useClipEdgeHandles.ts`; a ripple in edge keeps the clip's start, so it lands the saved end there, as the landing outline shows); ticks draw only while trimming or in blade mode; a pointer-up under 3 px net, or a trim the snap or clamp leaves on the committed edge, saves nothing
- The **Seam diamond** and the Script's in-text join marks (both neighbors): **roll** via `RollClipJoin` — left `source_end` and right `source_start` move together; clips stay timeline-flush; pair duration unchanged; a pointer-up under 4 px net only selects, and a touch drag rolls only after the long press arms the diamond. The seam is drawn only where the clips abut (`clipsAbut`, the same 0.05 s rule the diamond uses): across a gap there is no join to roll, and the server refuses it (`roll_join_limits`: a `CodedValueError`, code `roll_needs_abutting_clips`, sent as HTTP 400 with `X-Sharecut-Error-Code` by `/api/boundary/context` and `/api/document/command`, and as the `error_code` of the MCP tool, with `(code roll_needs_abutting_clips)` on the CLI), since keeping the pair flush would pull the right clip across the gap. The refusal reads "These clips have a gap between them, so there is no join to roll. Move one clip to touch the other, or trim an edge instead." The transcript mark explains that this gapped pair has no roll seam and that the mark trims the left clip's end; its precision dialog repeats the reason before the existing controls. The trim strips on a clip edge only trim; the diamond is the one roll target ([the decision](touch-editor-decisions.md#proposed-decision-the-seam-diamond-rolls-its-seam)). On touch, a long press at a seam opens the chooser, which offers the seam and each side's ripple trim
- Timeline seam and transcript boundary roll previews capture one lane snapshot at drag start. `edit/rollLimits.ts` resolves the adjacent pair and its signed interval, matching `clips_ops.roll_join_limits`. Positive movement uses the **left recording's duration**, with no positive expansion when duration is unknown. Both outer neighbors limit movement only when they share the **right recording**, including file aliases and primary media with a null source ID. Both clips retain at least 0.05 s. `contracts/roll-join-limits.json` pins intervals and clamped deltas in Python and Vitest. Preview and release use the captured interval; release still obtains a fresh boundary token and checks project path, epoch, and in-flight saves before mutation.
- Transcript boundary drag keeps the inline glyph size fixed and shows **ghost cutaway words** in a bounded body portal. The glyph follows raw pointer movement while the source offset stays within legal bounds; holding Alt slows the offset to 1 ms per CSS pixel, including when Alt changes during a drag. The preview uses the same expand-range math as timeline ghost waveform and identifies which side of the join restores words. It displays a 0.01-second delta (0.001 second in fine mode) and limit feedback. Escape, pointer cancellation, lost capture, blur, scroll, resize and unmount cancel without edits. Dragging past the activation threshold commits once on pointer up; a tap, Enter or Space opens a host-only precision dialog with an exact signed offset, 10 ms / 1 ms nudges, legal source bounds, full/partial word-span feedback and separately rendered **Listen current** / **Listen proposed** track audio. Apply checks its preview revision before saving, while Cancel and unchanged Apply leave project history untouched; an offline Apply reports queued sync without retrying the command. Long drag previews report abbreviated or omitted words. Real cuts retain removed words in a source-scoped transcript archive, so the preview can show restored words after a cut. When a cut crosses a timing correction that skips source audio, it archives words only from the source ranges the cut removes. A word returns with its original metadata when its entire source span plays again. A partial span or a span still skipped by a timing correction leaves it archived. Joins across unrelated recordings do not share word previews. Older cuts without an archive require History recovery
- Fade handles remain distinct from trim/roll
- Document commands `CorrectTranscriptWord`, `CorrectTranscriptPhrase`, `SetTranscriptWordSuppressed`, `SetTranscriptWordAutomatic`, `SetTranscriptWordsIgnored` → `TranscriptService`; `TrimClipEdge`, `RollClipJoin`, `MoveClips` → `TimelineService`; all five transcript commands carry `expected_text` (#650, #744, #824): corrections send the inline chip text captured when the editor opened, or the word Inspector's span text captured when the word was selected or End index last changed (when not every word in that range is loaded, or two loaded copies of one word disagree, the inspector sends none and says so under Apply); the inspector's Suppress action and the Action bar's Ignore/Restore, send the word or range's currently rendered text from the same store snapshot that resolved the target, or no guard when that text can't be confirmed, same as Apply; when that happens, the status announcement from the Action bar's Ignore/Restore says "text not verified". The inspector's draft is captured once per word — never re-seeded by a text change, including its own successful Apply. On success it re-captures its baseline from the words the host returned (none, with the hint under Apply, if they do not read as the applied text). It follows an Undo/Redo of its own Applies without a conflict. After a 409 it re-captures from the host's current words, which `correctTranscriptWord` / `correctTranscriptPhrase` load (`detail` phase, re-fetched if a live update lands meanwhile) before rethrowing, like `setEnvelope`. When the re-captured text differs from the refused text, its error says Apply again retries, so no re-read is needed; if the load failed and nothing newer arrived, it keeps the host's re-read wording (#746). A correction that lands, live or replayed from the offline queue after reconnect, removes earlier refused corrections of the same word (track + start index) from Needs attention. The inline chip editor keeps the text it opened with; after a refusal, reopen the word.
- Mapper emits suppressed words with `word_index`, `confidence`, `suppressed`, `ignored`, `suspect_hallucination`, `audibility_locked` chips (a locked word's chip carries a `.locked` inset box-shadow (not `outline`, which the native focus ring needs, #802) and a "Suppression locked" tooltip, #781), including a suppressed word `merge_transcripts` drops from the combined transcript because it falls outside every same-track utterance window (an utterance's first/last word, or a suppressed run between two utterances) — `_edge_suppressed_word_indices` attaches it to the nearest same-track utterance as a view-only chip, so it stays reachable from Correct/Unsuppress (a track whose words are all suppressed gets view-only `suppressed_only` rows instead, one per gap-run, rendered dimmed, #758); `edit_boundaries[]` for **joins only** (both neighbors) plus cutaway word refs — no trailing mark after the last clip on a track. The chip's `title` alone reaches only a mouse hover or a screen reader's accessible description, so the word sheet content (`stage/edit/wordSections.tsx`) also shows the lock as real text: a one-line note in the sheet repeats `TRANSCRIPT_AUDIBILITY_LOCKED_TIP` ("Suppression locked: set directly, not by a heuristic pass. Reconcile and auto-suppress leave it alone."), so sighted keyboard and touch users who select or tab to a locked word can read why it won't change (#813). A locked word's note is followed by a **Return to automatic** button (#824): it clears `audibility_locked` via `setTranscriptWordAutomatic` → `SetTranscriptWordAutomatic` → `TranscriptService.set_word_automatic`, leaving `suppressed` untouched until the next reconcile pass computes and writes its target. Hidden for guests, same as Suppress. After the button disappears on success, keyboard focus moves to the Inspector sheet (its focus anchor). Undo restores the lock and refetches word detail.
- MCP `set_word_suppressed_tool` / `set_word_automatic_tool` for agent parity (optional `expected_text` guard, #744, #824); listen-first audition stays MCP-only (`podcast-transcript-audition`)
- **A word fixed to several** ("alot" to "a lot") becomes that many words, by every route that corrects one. They share its time and its marks, so Find, Replace and cuts by words take each of them.
- **Ignore / Restore (#633):** non-destructive strikethrough-and-mute for review passes, no cut or pending edit. Ignored words render with a double strikethrough in `--color-transcript-ignored` (a neutral secondary-text ink, not the danger red; Suppress keeps a single dimmed strikethrough), so the two read differently without opening the inspector. `transcript.ignoreWords` command (`daw.transcript.ignore`) → `SetTranscriptWordsIgnored` → `TranscriptService.set_words_ignored`; entry points are the Action bar for the active `transcriptRange`, the More row Mute (Restore ignored words once ignored); the word sheet keeps only the text-only Suppress/Unsuppress, whose title says its audio is unchanged. The Script has no separate Restore control after an ignored run; Restore is the Action bar's. A second `transcript.ignoreWords` while one is in flight is dropped (one undo step per double click). Host-only — no keyboard shortcut (#649), not available to guests. MCP `set_words_ignored_tool` gives agents the same parity (optional `expected_text` guard, #744).
- **Low-confidence walkthrough (#634):** the Script's unsure chip steps through the low-confidence words; it is the Script's own walk (`useScriptUnsure`), with no store command or Commands and shortcuts entry. The stops are the underlined words (`confidence < 0.7`, the same threshold as `low_confidence_words_tool`), in transcript order, and the walk wraps at both ends. A step seeks to the word, scrolls to it, marks it (`aria-current`, dashed outline) and announces it. The chip selects the word. There is no keyboard shortcut (#649), and the controls work for guests too (seek and scroll only). A word-editor action still in flight when you step keeps its own result: the next word opens with a fresh editor, and a late failure shows once as an error toast (`useScriptLateFailure`, while the Script is mounted), not under the new word.
- **Prosody emphasis (#719):** with the eye popover's **Prosody** chip on (host only), the words `analyze_prosody` ranked prominent (top `prosody.top_prominent_words` per segment, matched to transcript `word_index` server-side by exact source timing, else the nearest same-text word starting within 0.25 s) render bold with a `--color-prosody-prominent` top rule; the rule is left off suppressed, ignored and suspect-hallucination words so their strike / dotted underline stays. They get a hover tip "Emphasized (prosody)" and an sr-only "emphasized". Stale profiles still mark words, including ones a re-alignment re-timed; the timeline overlay is in [gui-viewer.md § Timeline layers](gui-viewer.md#timeline-layers-bottom--top).

**Done when:** correcting a word in the Transcript tab persists to `transcripts.per_track` and survives reload.

### Pass 5 — Automation and markers

**Status: shipped.**

Shipped:

- Envelope point drag, arrow nudge and Delete (`LaneEnvelope` over `system/Envelope`, saves in `useEnvelopeEdits`) + point **Time** and **Level** in the Inspector (`envelopePointSections.tsx`, `setEnvelopePoint`) → `SetEnvelope` → `PipelineService.set_envelope` (full point-list replace). Each point carries an immutable `id`, preserved when its time changes or sorted position changes, so the GUI uses the ID as its React key. Every replacement includes the exact same-track `expected_points` baseline; the server rejects a stale baseline with a visible conflict instead of silently overwriting a peer. GUI edits and host MCP `set_envelope` both go through `DocumentSyncService.submit`, which runs inside `ProjectWorkspace.transaction()` (the cross-process project commit lock), so `SetEnvelope` is serialized across threads and processes (#213). While a point save waits, the Inspector holds Time and Level read-only and shows one live wait note with the same accessible description on both fields. The note clears after settlement; the existing hidden-envelope reason and save errors retain their own messages.
- On a short phone screen, drag or tap the inspector sheet's grip to raise it to full height and reach the envelope point's fields.
- Volume envelopes start hidden. Use **Show volume envelope** in the track inspector, or the **Volume envelope** checkbox in **Timeline layers**, to show the shared layer across all tracks. Selecting a point does not change visibility. Hiding the layer only hides its curves; it does not change saved points, history, track volume, or effects. While the layer is visible, dashed read-only dips mark where a clip's edge fades and mute spans pull the level away from the curve, as the render applies them; fades at cut joins and at crossfades that blend are not drawn. A visible empty envelope draws the unity-level guide without creating a point. Point edits stay disabled while the layer is hidden.
- Add a point from the create menu (long press, right click, or Shift+F10 on the lane): **Add volume point** (command: Add envelope point, `envelope.addPoint`) adds a point at the held time at the level the envelope already has there, selects it, and saves nothing else. An empty curve must be visible before this command can save a point; it creates anchors at the curve’s prior value, so lowering the first point later creates a dip without changing the prior curve. A point at an endpoint is that anchor. The command is refused while another save of that track's envelope is in flight ("Wait for the volume envelope to finish saving") and while the timeline has no length. On the lane itself, Delete and Backspace on a point are refused with the same message while a save of that envelope is in flight, and for up to about a second after a lane save (until the store holds the saved point) a drag, a nudge or a removal on the lane waits: a removal says "Wait for the volume envelope to update", a drag or nudge is ignored silently. The same hold refuses the Create menu add, a removal from the Inspector and a Scrub-field save (precision drag or typed value), with that message; a refused precision save announces "<field> not saved: Wait for the volume envelope to update" and its preview reverts. Inspect opens the point’s **Time** and **Level** Scrub fields in the Inspector. Each gesture (a drag, an arrow step, a typed value with Enter) submits one undoable replacement through `setEnvelopePoint` (`commands/envelopes.ts`), and **Remove point**, **Remove volume envelope** (the last point; automation returns to unity) and Delete or Backspace on the selected point share `removeEnvelopePoint`. One save per track runs at a time and the fields are read-only while it is in flight; an unchanged value submits nothing. A time must be finite and from 0 to the timeline end (#1336): `PipelineService.set_envelope` refuses a new or moved point outside that range for every caller (GUI, host MCP `set_envelope`, any `SetEnvelope` command), saves nothing, and says "Time must be from 0 to N seconds, the end of the timeline."; the Time field refuses a typed value outside its range inline and does not clamp, so the field keeps what was typed. A point left past a timeline that a cut later shortened keeps its saved time and does not block edits to other points; it can change level or be removed, but not move further out. On an empty timeline only 0 is accepted. GUI levels range from 0 to 1.50×. A new time collision is refused with an option to select the existing point. A stale envelope is refused, shown as an alert in the Inspector, and can be reloaded. Editor review links edit envelopes as the host does (owner decision in [touch-editor-decisions.md](touch-editor-decisions.md#decision-one-touch-input-grammar-for-timeline-editing); `SetEnvelope` is in the Editor command set). Commenter and Viewer links get point selection and read-only fields.
- Editable envelope drags have one pointer owner. Pointerdown records the owner but does not focus the point; after movement passes drag slop, the drag start selects the point and the leaf holds its position locally. The leaf draws only visible points, plus the held point if it moves offscreen. Other pointers and non-left mouse buttons cannot alter the preview. Escape, window blur, pagehide, the tab going hidden, owner pointercancel, lost capture, a change of zoom or scroll (`start` or `pxPerSecond`), or unmount cancels the drag; leaving focus within the page does not. Capture attempts that throw are ignored. Cancellation discards the preview and makes later release inert, but does not restore selection already changed at drag start. Escape does not move focus. A release without a drag selects the point and submits nothing. A changed owner release submits once through `SetEnvelope`; a submitted host preview and timeline geometry hold persist until the save settles, while the leaf-held point does not. A refused save preserves the current selection and the host announces the refusal only while the originating project is still active, even if the lane unmounted; it does not announce into another project. Enter selects outside an owned drag, and read-only point selection remains available. The leaf announces accepted add, removal and drag actions, but not refused ones; an accepted nudge is announced on key release before its save settles, and a refused nudge press arms no step or announcement. A refused removal returns focus to its point.
- Chapter CRUD: `AddChapter` / `UpdateChapter` / `DeleteChapter` (identity `(time, title)`); MarkerLane drag + the chapter sheet (`stage/edit/chapterSections.tsx`: Title is `system/InlineEdit` (saves on Enter or blur, Escape puts it back, empty refused) and a rename keeps the Inspector on the chapter (`followChapter`), Time is a Scrub field bounded to the episode that saves once per commit, a chapter is removed with Remove on the Action bar, a refused save stays as an alert); adding one from the GUI (desktop **Menu › Markers → Add chapter at playhead**, phone More's action, Shift+C, both `edit.addChapter`, host only) titles it "Chapter N" (markers are always drawn, so there is no layer to turn on). It is single-flight via the DAW store's `chapterAddPending` flag (not a module ref), so the item stays disabled across a menu unmount/remount while the add is in flight; a project switch resets the flag and drops the old project's result (guarded by `projectEpoch`). It announces the added chapter ("Added Chapter 3 at 0:12", with Undo) or a failed add in the status live region. One chapter per printed second: an add into a second another chapter starts in, or with a blank title, is refused before any request ("Intro already starts at 0:12", "A chapter needs a title") and selects the chapter that holds the second; a server refusal says the same. In Deliver, Shift+C runs the stage's own Add. The Inspector's Time is a clock (`0:12.3`) and a retime into a held second, or a blank title ("A chapter needs a title. Kept Intro"), shows that note and saves nothing; a pointer drag snaps past seconds held by another chapter, and a keyboard nudge or stale move into a held second announces it and the flag snaps back
- Social CRUD: `AddSocialClip` / `UpdateSocialClip` / `DeleteSocialClip` (by candidate `id`), plus batch MCP commands `ApproveSocialClips` / `RejectSocialClips` (`ids: list[str]`, one undo step); MarkerLane range drag + the social clip sheet (`stage/edit/socialSections.tsx`: Title (not a guest command, `UpdateSocialClipDetails`, empty clears), Start and End Scrub fields bounded by `MARKER_MIN_SPAN` that each save once per commit, Quality as a five-dot `system/DotMeter.tsx` when the score is above 0, Remove is the action bar's verb, host only, with an Undo toast; the bar's primary verb is Approve, host only, until the clip is approved, and an approved clip has none). `ProposeSocialClips` (not a guest command, and by default an agent's call is held for the host; Deliver's Find clips and `propose_social_clips_tool`) reruns proposals and keeps approved and manually added clips while it replaces the rest, as one undo step; `UpdateSocialClipDetails` (not a guest command; by default an agent's call is held for the host, and when the host lets assistants apply directly it applies at once) saves a clip's title and approval; the Deliver stage uses it
- `SuggestPendingEdit` → pending `EditDecision` with `review_required=true` (`edit_type`: `remove` default or `mute`); with no `reason` it is stored as `guest:suggest`, or `agent:suggest` when an agent sent it
- Guest: `POST /api/review/{token}/daw/document/command` + `authorize_document_command` allowlists by review role — Editor = Pass 1–2 apply set + `SetEnvelope` + structural apply; live Commenter = `SuggestPendingEdit` / `UpdatePendingEdit` + structural **propose** (`SplitAtTime` / `DeleteClip` in either edit mode via `policy.structural_mode`). On a published copy, a Commenter can comment through the review route; document commands are refused (see [Frozen review view](gui-viewer.md#frozen-review-view-for-guests-3605))

**Done when:** the host can move a chapter marker and edit an envelope point from the timeline without CLI. Live Commenters can propose or nudge edits, and Editors can approve via the document route.

### Pass 6 — Agent↔DAW parity

**Status: shipped.**

Shipped:

- Document commands diff their named projection (`SHELL`, `DETAIL`, `TRACKS`, `CLIPS`, `FX`, `ENVELOPES`, `MIX`, `COMMENTS`, `PROGRAM`, or `TRANSCRIPT_AUDIO`) into closed deltas; for the host, `DETAIL` and `TRANSCRIPT_AUDIO` widen to `SHELL` with its words. Word text correction and verify use `DETAIL`; suppression, automatic restore, phrase correction, cleanup, find and replace, word ignore and timing use `TRANSCRIPT_AUDIO` with audio freshness, since they can move a track render hash; extracting or clearing a room-tone bed uses `MIX` for the same reason, and only `ReorderTrack` uses `TRACKS`. The video commands use `PROGRAM`, which carries `video` alone. Hello and most external changes send replacement snapshots. Undo, Redo and `RestoreHistory` send a delta like other commands (a resync where one cannot be built), except that a step that changes a stored transcript sends a full view. One frontend authority checks predecessor sequence and state token, preserves compatible hydrated words, and recovers atomically when the basis is missing. Pending drag and fader drafts affect display only. See [session-sync.md](session-sync.md) for the protocol.
- Legacy MCP mutations still call `after_agent_mutation` / `notify_document_changed`, which journal a seq-advancing `ExternalMutate` row (default **shell**, #661) so agent cuts update open host DAW tabs without waiting on project poll; record landing, discard, recovery, track remapping, `ClipService.export`, and `PipelineService` runs, retries, renders, exports, and envelopes route through `submit_system_mutation` (`SystemMutation`, `projection="full"`)
- Agent selection: `SetSelection` + optional selection on seek/region/play; MCP `set_session_selection_tool`; `applyAgentSession` applies selection for agent snapshots
- `TunnelClient` reconnect with exponential backoff + share re-register after disconnect

**Done when:** an MCP cut appears in the DAW without full-page refresh beyond existing poll, and a GUI approve fans out to other connected viewers.

### Pass 7 — Editing tools (split / delete)

**Status: shipped.**

Shipped:

- **Capability policy** (`services/document_sync/policy.py`): structural commands (`SplitAtTime`, `DeleteClip` with its `mode`) share one type; host/Editor **applies**, Commenter **proposes** pending decisions (`shareMode.canApplyStructural` / `canSuggestStructural`)
- Multi-track `split_clips_at` + document `SplitAtTime`; pending `EditDecision` `type: split` (timeline clock, `start == end`); Approve → `split_clips_at`
- GUI multi-track `selectedTrackIds`, Alt-click split guide (`splitHoverSec`; the `toolMode` select|blade switch was removed in #2294), the pending sheet for pending splits
- Unarmed plain clip **body** drag (`MoveClips`) relocates one clip or a multi-selection chosen with Shift/Mod-click in session time and/or onto another track (gaps and overlap allowed; originating media is pinned via `source_id`). Comments on the clip go with it, and so does a social clip whose speaker's audio is all in the clips that moved. On another person's lane a clip keeps the words and the cleaned (de-bled) recording of the lane it was recorded on, and takes the gain, volume curve and effects of the lane it sits on; a lane whose last clip leaves is silent. Removing that lane, or giving it another recording, hands its words to the lanes that still play its clips, which then play the recording as it was made, with its bleed. A voice lane that then holds only that person's clips, and has no name of its own, takes their name. The move carries the History step that the drag began at (`times_head_id`), so when another window or an agent cuts or inserts something meanwhile, or the move waits in the offline queue, a clip on a dialogue track lands where that edit took the place it was dropped at ([video-editing.md § Times read before an edit](video-editing.md#times-read-before-an-edit)). This is **not** `MoveSegment` / `move_segment_tool` (range cut + insert on every dialogue lane). Alt-click on a lane or clip splits at that time instead of a drag. Fade/trim/roll handles are unchanged. Host and share `edit` apply immediately (`canApplyPass12`); suggest-guest propose is out of scope.
- Keyboard: **K** = Pause and return (returns the playhead to where playback last started; Space pauses in place; **J** = Play in reverse (`-1×`, `-2×`, `-4×` on repeats), **L** = Speed up (plays at `1×` / chosen speed, `2×`, `4×`); each is its own command and remaps independently, **Z** = zoom to the selection (Edit stage); any playhead move while stopped or paused (a seek, a seek link, following someone, or an agent seek) becomes the new start); **Mod+K** = Split at playhead; **Backspace/Delete** = the selection's Cut (a clip is deleted; a range or words are cut; **remove track** when the inspector has a track selected); **Mod+Backspace** = ripple delete; **Home** / **End** (also **Mod+←** / **Mod+→** on laptops) = go to session start/end; **Escape** = drop an armed range draft, else close an open Inspector, else clear the selection, else unfollow (it also clears Mod+A track targeting); **M** = Mute (a clip or range is muted; a track is muted; with a room open M mutes your mic; **R** starts a take, hold **R** stops it, **P** pauses, **C** drops a marker) and **Shift+S** = solo the selected track, **S** = Split; **Mod+A** / **Mod+Shift+A** = select/deselect all tracks (timeline focused); **=/−/\\** = zoom in/out/fit session width; **Alt+=/Alt+-** = track height +/− (72/104/144/192/240px; on macOS, Alt rows also match by physical `e.code` (letters, digits, punctuation, US positions) when `e.key` is not a printable ASCII character, so Option's `≠`/`–` and a remapped Alt row still fire; other platforms match `e.key` only, so a non-US layout never fires a row from the wrong key); **Shift+ArrowUp/Down** = waveform amplitude zoom; Refresh mix (`render.refreshMix`, host or Docs Editor, when stems/premix are stale), Export full mix (`export.bounce`) and New track (`track.add`) have no key and run from Commands and shortcuts; **Mod+E** = Export deliverables… (`export.deliverables`, host with a loaded project): with one range or words selected it exports that range in place (`export/bounces/`) and keeps the stage; otherwise it goes to Deliver and starts the export with the formats chosen there (progress with Cancel in Episode file (in the Deliver foot once the output list ships), then the written files) over the same `PipelineService.export_audio` as MCP; **Mod+C** = copy (`edit.copy`, with a loaded project); **Mod+X/V** = cut/paste (`edit.cut` / `edit.paste`, when `canApplyPass12`) for clip or transcript range — paste is **same-track at playhead** (Premiere/Logic default). Shortcut catalog: [`gui/web/src/keymap/`](../gui/web/src/keymap/) (`KEYMAP_COMMANDS` — also Space, focus `1`–`4`, arrow nudge, Mod+Z undo/redo, `?` cheatsheet). Generated docs: [daw-shortcuts.md](daw-shortcuts.md) + UX site [shortcuts](https://ux.sharecut.studio/#/shortcuts) (`make cheatsheet`).
- Keyboard layouts and held keys: a shortcut matches the character typed. Mod+1 to 5 match by key position when no shortcut names that character (AZERTY). `[`, `]` and `\` also work on a layout that types them with AltGr or Option, unless that press is a shortcut of its own; on a digit key they come before the Alt camera preview. A held key saves an edit once (`noRepeat`); nudges, seeks, zoom, Undo and Redo repeat.
- Typed numbers and times (`utils/typedNumber.ts`): time and offset fields and Scrub fields take a decimal comma, the minus sign and full-width digits, and a Scrub field its unit in any case. In a field that is not in seconds, "1,500" is refused, since the comma may group thousands.
- Keymap fall-through: when several rows share a key (Backspace clip vs track, Escape follow vs deselect), the listener tries each match in catalog order and runs the first whose `when` passes.
- **Mix out of date:** a hollow avatar ring marks a track whose stem is out of date. The track select button reports the stale stem in its tooltip and accessible description. With the automatic rebuild on the pill reads **Updating mix** while the rebuild is on its way and **Couldn't update mix** with **Retry** if it gave up; **Mix out of date** with **Refresh mix** shows when the automatic rebuild is paused. Run **Refresh mix** from Commands and shortcuts to rebuild (`POST /api/pipeline/render-preview` for the host or `POST …/daw/render-preview` for a Docs Editor). A project with no source audio and no clips is not rebuilt: `render.refreshMix` refuses with "Nothing to mix yet. Import audio first." before any request, silently for the automatic rebuild and as a plain status line for a manual refresh (Commands and shortcuts, Deliver, banner or share Refresh mix). Projects whose tracks are all muted, or that hold only clips without media, still reach the server and its own refusal. A stale transcript alone does not make the pill read **Mix out of date**: the render job returns at premix time and reconciles afterward, and the transcript is stale only until that finishes; if it fails, the project stays reconcile-stale: Deliver's Mix row keeps **Mix up to date** and reads **Transcript out of date**, the Studio export neither writes nor shows `export_qc.json` (only the pipeline step `export_deliverables`, CLI and MCP, does), so after a failed thread it succeeds silently, and the Deliver Mix row detail **Transcript out of date** and the host's Script header notice **Transcript out of date · Update** (its own full-width row under the tools, and neither it nor the Deliver row shows while a reconcile is pending; shown once, while the Script is open, the reconcile is stale with no background reconcile pending, `render_status.reconciliation.pending`, the mix fresh and no render, pipeline or activity job running have all held for 3 s; **Update** runs **Refresh mix**, whose job re-runs the deferred reconcile, and the Script stays editable while it shows; guests, Docs Editors on a share link included, never see it, and nothing shows when `analysis.reconcile_on_render` is false or `transcript_mode` is `off`, which `render_status.reconciliation.auto` reports beside the raw `stale`) are the GUI signals. Recovery is **Update**, the next audio edit, **Refresh mix**, or a CLI/MCP reconcile (#2362).
- **Bounce / export jobs:** host `POST /api/export/bounce` and `POST /api/export/deliverables` return `{ job_id, job }` immediately (400 on validation; 409 if a pipeline-slot job is running, with the host message "Another job is still running. Try again when it finishes."; `POST /api/export/deliverables` first waits, up to `EXPORT_PREVIEW_WAIT_S`, for a mix rebuild of the same project (the automatic refresh after Undo, Redo or an edit; at most 120 s, and it retakes the slot if another rebuild slips in first) and then runs, so an export started once the rebuild has begun succeeds; an export that starts before a burst's 1.5 s trailing auto-refresh debounce simply runs first and the refresh follows it (a single quiet edit starts rebuilding immediately on the leading edge, #2362). No job exists during the wait, so the Deliver page shows "Starting export…" with Cancel greyed; leaving the page does not stop the export. If the rebuild outlasts the wait the 409 says "The mix is still updating. Try again when it finishes."). The wait also covers a pending background transcript reconcile (the one a Studio render leaves running) up to the same deadline, and then the 409 says "The transcript is still updating. Try again when it finishes." The GUI seeds Activity chrome from the snapshot then polls; artifact paths land on the terminal snapshot `result.paths`, and an export also reports `result.edit_head_id`, the latest history entry that is not an automatic mix rebuild, so the page can tell whether the project changed after the files were written. The Prepare stage uses **Activity** copy; its badge opens Pipeline only for slot jobs (Run disabled + Cancel there). A guest `daw/render-preview` runs the same job runner, so it also returns at premix time and reconciles the transcript afterward.
- **Commands and shortcuts** (`CommandPalette`): the modal opened by **?** or **/**, the header's Commands and shortcuts button (magnifier), or a menu or Settings row of that name. It lists every runnable command in the catalog (`commands/catalog.ts`, keyed or not; argument-only commands stay out) under readable category names, with its shortcut from the keymap. **Search commands** filters by name, description, catalog `keywords` (synonyms such as mp3, wav or loudness for Export deliverables…), category or shortcut as you type (a plural word that no command contains is read as its singular; label prefixes first, then other label, keyword, category and shortcut matches, then rows only the description matches; runnable before unavailable within each). Search is a combobox over a listbox of commands: Focus follows the last pointer: Search starts focused after a mouse or pen, but on a touch-first screen before any pointer event, or after a touch, focus starts on Close, and a tap on Search moves it there; while Search has focus, typing makes the first runnable match the active option (`aria-activedescendant`, drawn with the focus ring), the arrow keys move it through every result, unavailable ones included (a query that is exactly the name of an unavailable top match, such as "undo" with nothing to undo, makes that row active, so Enter runs nothing else), Enter runs it, and the status line says "Enter runs …" or why the active command is unavailable. A command that cannot run here is marked unavailable (`aria-disabled`) with its `when` reason beside it, after the row's own description (one sentence per command in `commands/commandDescriptions.ts`, naming no key because keys can be remapped, and shown before any shared-key note), the reason in bolder ink, so a refusal never replaces the description; focus-only gates count as met, as a pointer click does. On a guest link Commands and shortcuts leaves out a command the link's role can never run (see [gui-viewer.md](gui-viewer.md), the guest list in Commands and shortcuts). On any link, host or guest, a range command (Select a range, and the range Play, Cut, Mute, Fill room tone, Comment, Bounce) is marked unavailable with the reason its press would give, such as "Choose a range". **Tab** on a keyed row, unavailable ones included, opens its key field in place (the status line says "Tab remaps"): Enter saves and Escape cancels. The field opens empty, and Enter on an untouched field changes nothing; type in it, clear it, and press Enter to restore the default key. On a touch-capable device a **Gestures** group lists the gestures that work here as reference rows: project gestures inside a project, Home gestures on Home. Running a command closes Commands and shortcuts first, so a dialog it opens never stacks; Fit and zoom, and the eye popover (layer chips, waveform scale, amplitude), live in the Edit corner; track height is Alt+= / Alt+- and theme under Project menu → Appearance; **Add chapter at playhead** (`edit.addChapter`, host only) is in the **+** menu under the last track header and in Commands and shortcuts. Remaps optional (a remap replaces the key only, and the command's Mod/Shift still apply, so menus show e.g. ⌘⇧X; Solo track and Playback speed are the exception, since their Shift belongs to the default key and a remap drops it; a typed chord such as Shift+Z is cut to its key, and the remap is refused when another command holds that key under those rules; some keys that the command's Shift rule may keep from firing, such as 1 on Redo or ? on Copy, do not replace the working keys: the command keeps them, also takes the typed one, the row shows each, and a status line says the added key may not fire on this keyboard. Another such key replaces only the added one. An ordinary remap, or restoring the default, replaces them all. Restoring is refused while another remapped command holds the default (keys two commands share by default, such as M, do not count; the refusal names that command, which you remap the same way, or says to open a project that lists it when this one does not), and a doubtful key never brings back a default another command holds. A chord typed with no key, such as "Shift+", changes nothing. The dialog says what was refused or added on a line under the list, since the status message is behind the dialog; ? on a single-key command such as Split is refused as taken by Commands and shortcuts; remaps saved for the old `focus.*` and `layout.*` commands are dropped). A row's shared-key note writes its chords in the platform's form, like the key caps. Menu rows show the platform shortcut (for example ⌘E / Ctrl+E on Export deliverables…) and expose it via `aria-keyshortcuts`. Prior art: Figma/Docs `?` and their shortcut search, VS Code's command palette for search-and-run.
- **Command bus:** [`gui/web/src/commands/`](../gui/web/src/commands/) — `execute(id)` is the single handler path for keys, toolbar, WebMCP (ShareCut Studio), and Split. `register.ts` remains the public entry point and composes domain registrars in command order; `execute.ts` owns their shared handler map. Track and clip mutations share `trackMutation.ts` so their project changes stay serialized. Keybindings are thin adapters (`keymap/listener.ts` is the only window shortcut listener; see `commands/governance.test.ts`). New shortcuts = keymap row + command handler — never a second `keydown` listener. Cross-surface registration (MCP/CLI/skills): [entry-points.md](entry-points.md) + `contracts/capabilities.manifest.json` (`make generated-check`).
- Frontend ids (`edit.bladeCut`) are **not** SyncCommand/DocumentCommand types. The Split command resolves the playhead (or the Alt-click time) and tracks then submits `SplitAtTime`. The Action bar's Split (`edit.split`, **S**) runs through `edit.bladeCut` with `extraAtTimes`, so a range or words selection splits at both of its edges in one history step (`SplitAtTime.extra_at_times`); **Shift+S** is track solo. **Cut** (`edit.delete`, Backspace) is kind-aware: a clip is deleted, a range or words are cut, and a suggestion is rejected. Undoing a range or words Cut or Split selects that range again, as Pro Tools and Logic do, unless something else was selected or a range is being drawn since (a Split's own pieces do not count; `commands/rangeUndo.ts`, #3505). The Inspector opens only on Inspect (**I**, the bar's Inspect verb, or a double-click on a clip); Esc drops an armed range draft first. With no draft, Esc closes the Inspector before it clears the selection. Host MCP `split_clip_tool` also submits `SplitAtTime` via `submit_host_document_command` in `services/document_sync/host_submit.py` (shared document journal; host CLI commands use the same helper).
- **Snap magnet** (`TimelineSnapToggle`) in the corner cell above the track headers on every shell, frame and share role (`view.toggleSnap`, a per-browser preference, on by default: clip moves, clip and pending-edge trims and the suggestion Start and End commit pull to nearby cut points; holding Alt inverts it for one gesture, and touch has the magnet alone). **Edit corner** (`EditCorner`) on every shell, with the touch-only Select range toggle (`range.arm`, 44 px); the Select/Blade tool strip, Comment mode and the Cut at playhead button were removed in #2294. Alt-click at the pointer splits with a mouse (touch gets the Split verb with the action bar); `edit.bladeCut` splits at once on every shell, with Undo on the toast. Zoom out and Zoom in (`view.zoomOut`, `view.zoomIn`); Undo and Redo are in the app header
- The Action bar's Cut and the Clip inspector's Ripple delete under the same policy
- MCP `split_clip_tool` accepts optional `track_ids`

**Residual holes:** remaps are localStorage-only (cheatsheet UI) — leave the stub until preferences-backed remaps are available; other host MCP mutators may still use `EditService` + ExternalMutate.

**Done when:** host can blade-cut selected tracks at a click or the playhead, Commenters create pending splits, and two blades + delete isolates a region.

### Pass 8 — Project, track, and audio ingest

**Status: shipped.**

Shipped:

- **Shared media/clip helper** (`engines/track_media.py`): probe → `MediaAsset` + one full-span `Clip`; reused by `EpisodeService` and ingest consolidate (no second GUI clip stack). Replacing a track's audio (`edits/audio_replacement.py`) with a file of the same length, give or take a second, takes it for a cleaned copy: it plays where the old file did. Cuts, places, mutes, fades and clock correction stay, so the track keeps in step with the others, and earlier cuts bring back the new file's audio. What a slightly longer file has at its end stays off the timeline. A mute whose room tone came from past the new end is silent instead. The track starts over with one full-span clip when the file is another length, when it lacks the audio beside a cut, or when the clips name several recordings of their own. The words of the old recording leave with it when the new file is of another length, so no export prints them over the new audio, and so do the social clips suggested from them (Undo brings all of it back). Whenever the track starts over, its other clips wait for approval again. The waiting cuts and mutes and the kept or lowered sounds found in the old recording leave with it, because their seconds hold something else in the new one, and a lane of a speaker split leaves its split. The track's cameras have to be synced again, as they do with a file of the same length whose sound isn't that of the old one ([video-editing.md](video-editing.md)). A waiting cut across several tracks stays. So do the offset that Align or you gave the old file and the room tone cut from it, and on a voice the level that Prepare gave it and its volume line (Balance reads "not measured" until Prepare runs again). The fader and the effects stay. A pickup that waits by this track's words is held by another track at the same place, or refused at Accept when no other track has that place (`edits/insert_anchor.py` `let_go_of_track`, also when a track is removed).
- **Voice to Music:** a track set to Music or SFX keeps its transcript, but its words leave the Script, captions, transcript files and clip suggestions until it is a voice again. Tighten and Shorten gaps look only at voices, so not at an Intro or Outro track either. The waiting cuts Tighten found in it leave the queue; Undo brings them back.
- **`EpisodeService`:** `add_track` (with media; refuses an ID that is taken, `track_exists`), `add_empty_track`, `set_track_media`, `set_track_meta`, `set_track_volume`, `set_track_mute`, `remove_track`, `reorder_track`; stale render via `record_invalidation` (not on reorder). Host MCP `track_add` (and `podcast episode add-track`) and `track_set_media_tool` import external audio via `submit_system_mutation` (`SystemMutation` + `CommandAudit`); `track_add_empty_tool`, `track_set_meta_tool`, `track_set_volume_tool`, `track_set_mute_tool`, `track_remove_tool`, and `track_reorder_tool` submit typed document commands through the document dispatcher. Removing a track also takes its waiting suggestions out of the Review Queue (`edits/track_removal.py`). A cut, mute, split or ducking over several tracks stays for the others; a held assistant command whose payload names the track or one of its clips by id goes whole. Undo brings them back.
- **Document commands** (`RenameProject`, `AddTrack`, `SetTrackMedia`, `SetTrackMeta`, `SetTrackFader`, `SetTrackMute`, `RemoveTrack`, `ReorderTrack`) in `EDIT_COMMANDS` — host and Editors only (not Commenters or Viewers), like every other non-comment document command. `RenameProject` is also an Editor command: it sets `meta.name` through `EpisodeService.rename_project` as one undo step, and moves no folder or file. The name is trimmed, must not be empty or longer than `PROJECT_NAME_MAX_CHARS` (120), and holds no control or hidden format characters (the joiners in emoji and Persian words are fine) (`invalid_project_name`). The Project menu's **Rename project** opens a card under the Project button (a text field cannot sit in `role="menu"`): Enter applies, Esc and a press outside cancel, and a refusal shows under the field.
- **Track Inspector writes.** Every track metadata change from the GUI goes through one optimistic `SetTrackMeta` writer (`sendTrackMeta`): the new value shows at once and is put back if the host refuses. A rename carries the names shown when it began (`expected: {label, speaker}`, optional for other clients); once the track has another name, the host refuses with 409 `track_names_changed`. The Inspector header holds the track's avatar and its name as an inline field (Enter or leaving the field renames; a refusal announces "Could not rename the track: <reason>" in the error tone; a view-only link sees plain text). **Kind** maps three icon segments onto the five roles: Voice is `dialogue`, Music is `music`, `intro` and `outro`, Other is `sfx`. Pressing the kind a track already has sends nothing, so an intro track stays an intro; pressing Voice or Other on it writes `dialogue` or `sfx` in one undo step. MCP `track_set_meta_tool` and `podcast doc submit` still set all five roles. On a lane of a speaker split, a new speaker name without a label also becomes the label, in the same undo step, while the lane is still called what its speaker was called (or the split's own "Speaker 2"); a label given by hand stays. **Person** (voice tracks only) lists the distinct speakers across voice tracks, matching names without regard to case (a person you picked another person over stays listed, after the people on tracks, until the project is closed), and a pick writes that speaker to this track; **Add person** takes a new name, or picks the existing person when the name matches one. There is no rename-everywhere in the Inspector (that is the Script speaker popover), because the server has no batch rename. While the Track Inspector save waits, the existing Kind and Person controls describe one live wait note beside Kind, without changing their current enablement or save guards. If Effects also hold, its separate visible note describes those switches without repeating the live announcement. Both clear after settlement.
- **Saved mix (#386):** each track's volume is `fader_db` on top of the staging `gain_db` (the mix plays `gain_db + fader_db`; balance never changes the fader), and M is the saved `muted` flag. Solo stays listen-only; while any track is soloed, **Solo on · Clear solo** (`track.clearSolo`) unsolos every track at once. Agent plays (`play_compose_tool` and every `--follow-transcript` take: single track, `--compare`, gated mix) play each track at its output gain too. A single or `--compare` take that the gain would push past full scale is pulled back to just under it instead of hard-clipping. The gated mix is then peak-normalised, so it keeps the premix's balance but not its loudness. Host MCP `track_set_volume_tool` / `track_set_mute_tool`, CLI `podcast episode set-track-volume` / `set-track-mute`. A change stales the premix (`artifacts/premix.hash`), not the stems, so Refresh only re-mixes. Export always ships the current mix: it re-mixes a stale premix and re-masters a `mastered.wav` that wasn't mastered from the current premix (#425). A muted track is still part of the timeline: cuts, approvals and restores ripple it, and analysis (the audio audit, the speech-energy guard) ignores the mix mute and volume. `dialogue_track_ids()` returns every dialogue track, and render status reports each one's stem; `mixed_dialogue_track_ids()` is the mix's subset.
- **Binary upload** (not in document JSON): host `POST /api/media/upload` (and `DELETE /api/media/upload/{batch_id}` to cancel uncommitted staging); guest `edit` `POST /api/review/{token}/daw/media/upload` (and `DELETE /api/review/{token}/daw/media/upload/{batch_id}`), chunked under the relay JSON body cap. Assembler + allowlist live in `services/media/media_store.py`; off-lock batch staging (`stage_only=true&batch_id=...`) lives in `services/media/import_staging.py`. A staged stereo file whose two sides cancel each other out becomes one side (`one_side` in the answer, [multitrack-ingest.md](multitrack-ingest.md)).
- **Host home:** optional `--project` on loopback; New/Open via `POST /api/project/create|open` then navigate into ShareCut Studio. GUI open/pick require the canonical `episode.sharecut` basename (directory resolve is fine); CLI/MCP `open_project` still accept any JSON path. Home's **Open other…** calls `POST /api/project/pick` (host OS dialog) then `open`, and Mod+O opens Home; Home shows a path field for headless / missing dialog tools. Guests never create/open host projects.
- **Arrange ingest UX:** one `ingestFiles` path for lane drop, empty-session drop target (its Import audio tile and a file drop; an empty Edit shows no `+ Track` row, so New track is Commands and shortcuts and File menu only), ghost `+ Track` on an Edit with tracks, File menu (Import / New Track / Remove / Move up / Move down), inspector Import/Replace / Remove (via `track.remove`), header drag-handle reorder (`track.reorder`), and `media.import` / `track.add` / `track.remove` / `track.moveUp` / `track.moveDown` / `project.new` / `project.open` commands (Mod+I, Backspace when track inspector selected, ArrowUp/Down when track selected, Mod+O; New track and New project are Commands and shortcuts only). Studio stages all selected files off-lock into a batch (`stage_only=true&batch_id=...`) with live byte-weighted progress and Cancel (Editor toast action; Home working Cancel button), then commits ONE atomic `ImportMediaBatch` command (one 1-step Undo/Redo entry for single-file, multi-file, or replacement + extra tracks). Transport **Importing…** pill; no full-page upload card.

**Out of scope (follow-ups):** full `ingest.yaml` consolidate UI, mix-music beds, video tracks, auto-transcribe on import.

**Done when:** host can New/Open a project and import audio onto new or existing lanes; share `edit` can add/replace/remove tracks without writing arbitrary host directories.

## Edit modes: ripple and gap

### Decision: Ripples move every dialogue track and preserve cut authority

<!-- decision
id: D-edit-modes-ripple-guard
status: accepted
date: 2026-10-06
decided-by: calebn
evidence:
- #1135 trim-mode design audit, #1137
- #1403 manual-cut-intent amendment: trusted gestures and explicit interactive approval bypass acoustic vetoes; programmatic callers cannot confirm them away
- #1208 built-GUI regression on edited and moving-peer lanes
- #1208 authoritative document and project changes cancel a held trim
- #1208 accepted Architect synthesis removes a detachable held-trim layer on foreign publication, including pending moves and unsequenced comments
- #1208 FFmpeg proof showed a newly negative follower rendered 19 seconds against an authored end of 18 seconds
- #1816 removed the held-trim layer; no production path ever set it, and timeline trims preview as gesture-local drafts
enforced-by:
- tests/test_edit_modes.py::test_ripple_trim_shortening_moves_every_dialogue_track_by_the_same_amount
- tests/test_edit_modes.py::test_ripple_trim_over_another_speakers_words_asks_first_and_changes_nothing
- tests/test_edit_modes.py::test_room_tone_and_suppressed_bleed_words_need_no_confirmation
- tests/test_edit_modes.py::test_gap_mode_leaves_an_exact_gap_and_moves_nothing_downstream
- tests/test_edit_modes.py::test_a_commenters_ripple_suggestion_records_that_approval_must_confirm
- tests/test_edit_modes.py::test_a_ripple_range_cut_naming_no_tracks_asks_before_cutting_anyones_speech
- tests/test_ripple_scope_contract.py::test_trim_lanes
- tests/test_trim_clip_edge.py::test_document_trim_refuses_a_follower_before_zero
- tests/test_trim_clip_edge.py::test_refused_trim_preserves_rendered_clock_and_source_audio
- gui/web/src/utils/ripplePreview.test.ts::a trim preview matches what the trim saves (contracts/ripple-scope.json)
- gui/web/src/utils/ripplePreview.test.ts::keeps the follower source and audio metadata while translating it
- gui/web/e2e/ripple-overlap-proof.spec.ts::refuses a large overlap trim on the edited lane and saves the last valid draft
- gui/web/src/timeline/ClipBlock.test.tsx::keeps the last valid %s %s drag through pointer release
-->

The manual-confirmation requirement in this decision is superseded by
[D-manual-cut-intent](filler-cut-quality.md#decision-manual-cut-intent-bypasses-acoustic-vetoes).
Trusted explicit human approval is an acoustic override, including peer speech.
Programmatic calls retain acoustic checks, and both paths retain structural checks.
Implementation of that distinction remains pending #1403; the tests above describe
current behavior, not completed enforcement of the amendment.


Trim, delete, cut and paste take one `mode` (`EditMode`, `ripple` | `gap`) on
their document commands (`TrimClipEdge`, `DeleteClip`, `CutRange`, `PasteSegment`).

- **Ripple** closes or opens the time on every track `edits/ripple.py`
  `ripple_track_ids` names: every dialogue track, each lane of inserted segments that
  has a place of its own between the talk, plus the edited track when it is not one.
  Speakers stay in sync, and an intro, ad or outro keeps its place in the show
  (#1449): see [what stays put](segments.md#insert). A ripple trim moves the grabbed clip's edge and
  shifts what follows by the duration change. On each other track, a clip edge at
  the same instant (a session-wide cut) moves by the same amount, revealing or
  hiding that track's own material; any other track loses the trimmed span, or gets
  the same length of silence when the trim lengthens. A ripple trim keeps the clip's
  timeline start, so trimming the front edge pulls the later material left. On an
  edge-moving lane, classify followers against the anchor's original bounds. A
  follower starts no earlier than the old end minus 1 ns, or starts more than
  1 ns after the old start and extends more than 1 ns beyond the old end. Move
  the whole follower by the trim delta and keep its source range, clip ID, and
  audio metadata. This
  applies to the edited lane and a lane with a moving peer. Nested clips,
  equal-start overlays, predecessors, and clips ending at the old edge stay put.
  Do not normalize overlaps by duration; the 1 ms peer-edge match does not set
  follower membership. If a candidate moves a previously nonnegative follower
  below timeline zero by more than 1 ns, refuse the whole trim with
  `ripple_before_zero` before changing any lane. Preserve source audio,
  project state, history, and the document journal. Drag, held keyboard, and
  held keyboard previews keep their last valid geometry and arrows and show the
  error. Release saves only the last valid value. A lane without a moving edge keeps the
  existing time-splice behavior.
- Writers read `projectEditBasis()`, the displayed project, before transforming
  it or capturing rollback inputs. Timeline trim and fade handles validate each
  step against that basis before publishing their gesture-local draft. A roll
  rechecks its captured join partners after loading the boundary context.
  Republishing the same project is a no-op.
- **Gap** moves nothing else. A gap trim moves only the grabbed edge (the front edge
  moves on the timeline too) and stops at the neighbouring clip. A gap delete or cut
  leaves silence on the edited tracks. A gap paste replaces the pasted span on the
  named dialogue, music or sound-effect tracks in place (paste-over). Copy a sound
  from its track and paste it at each offset to keep the surrounding dialogue in place.

Every rippling edit identifies its removal (`RippleRemoval`). The cut owner finishes
the candidate privately, then `cut_safety._peer_policy` combines mapped-lane evidence
and actual removed-unselected speech before publication. A
removal carries its merged `spans` (the geometry) and what the edit selected, each
`TrackExtent` on its own track and never merged across tracks: a deleted clip's own
extent, a named track's range, the trimmed span, a suggestion's span on its track.
Speech is any scope track's unsuppressed, unignored transcript words inside a removed
span but outside that track's own selected extents, or, where those parts have no
such words, its own sound at speech level in half-second windows: the
`tighten.speech_energy_guard` level and dominance rule, so a selecting speaker's bleed
on another mic does not count (`speech_energy_guard.measure_peer_speech`).
A word counts only where its own voice sounds inside the removed part, because ASR
stretches word times over the silence beside a voice
(`speech_energy_guard.speech_words_in`, via `word_voice_sounds_in`). Its own track is read in tighten's
20 ms frames every 10 ms. The word's loudest frame is its voice level, and a frame
in the part is that voice when it is within the speech range of that level
(`JoinSpeechConfig.speech_dynamic_db`, 25 dB). The selecting speaker's bleed on that
mic is not discounted: it is no louder than the word's own quiet start or end, so a
filter would hide real speech, and a false positive holds programmatic application. Audio that cannot be
read counts as voice. On the lab tape this drops two medium-intensity tighten cuts
that asked only because Whisper ran Lana's "Yes." and Audra's "And" into them while
both tracks were digitally silent (their voices start 40 ms and 270 ms after the
cut), and keeps the aggressive "you know" cut that clips the soft start of Lana's
"Okay," (her frames from 200.94 to the cut end at 200.99 are within 25 dB of her
voice). Deleting
Host's `h1` with a touching Guest clip `gB` therefore still asks about Host's words in
the unselected `h2` that the merged span closes over. Room tone
and suppressed bleed words supply no removed-speech evidence.

Both mapped-lane evidence and removed-unselected speech feed the one completed-effect
peer policy. Programmatic application holds when either requires review. Saved labels,
reason strings, capabilities and caller flags cannot authorize a cut. Trusted manual
gestures and explicit interactive Approve bypass acoustic vetoes, including peers;
the archive retains the observed `cut_speech`. This does not waive current source
placement, exact selected targets, pad hulls, finite bounds or receipt integrity.
One History Undo restores the complete action.

A generated filler, NL cut or pause with peer speech remains a session-ripple
suggestion, with `review_required`, its peer reason and observed speech. It never
silently becomes a one-track punch. Unreadable peer audio retains the existing
unsuppressed voiced-word fallback; failed assessment holds programmatic application.
Offers are assessed before display and application assesses current audio again.

When several removals are accepted together, `also_chosen` includes only the settled
survivors. A held removal chooses nothing for another cut. The operation owner
rebuilds the private candidate from its accepted mute base until no further removal
holds; provisional pads, fades and archives from rejected copies are discarded.
An ordinary selected approval is atomic. Explicit partial application reports each
held edit and keeps it pending; a dependent partial batch remains atomic.

Studio sends `ripple` for trims and ripple delete, and `gap` for Delete. The trusted
interactive adapter supplies manual intent directly for those gestures and explicit
approval. There is no second Cut anyway retry, confirmation payload flag, or offline
replay prompt. Structural refusal remains an error and cannot be acknowledged away.
Bulk approval still asks for the visible edit count before sending and reports its
actual affected count and exact Undo head afterward.

### Decision: Trim drags show the ripple (wave and flatline)

<!-- decision
id: D-trim-ripple-visible
status: accepted
date: 2026-10-06
decided-by: calebn
evidence:
- #1135 owner: "ripple trim sounds good, I just didn't know I was doing that"
- #1135 reproduction: the head-trim preview drew a gap while the commit rippled, and later clips jumped on release
- #1135 trim-mode design audit: the owner picked Option A, "wave and flatline" (relayed by the coordinator, 2026-10-06)
enforced-by:
- gui/web/src/timeline/clipBlockGeometry.test.ts::moves a grabbed start with the finger, outlining where the ripple lands it (#1135)
- gui/web/src/timeline/TrackLane.ripple.test.tsx::labels a ripple trim and draws how far the later clips will move, then lets them settle
- gui/web/src/timeline/TrackLane.ripple.test.tsx::stops a drag at a hard limit with the bump and a note
- gui/web/src/utils/ripplePreview.test.ts::a trim preview matches what the trim saves (contracts/ripple-scope.json)
- tests/test_ripple_scope_contract.py::test_trim_lanes
- gui/web/e2e-compat/touch-grammar.spec.ts::#1135: a long-press at a join offers the ripple trim, which shows where later clips go
-->

A trim ripples, and the editor must see that while dragging. The grabbed
edge follows the pointer; a trimmed start dims the span it cuts and outlines
where the clip lands; arrows show how far each later clip on the track will
move, on every track the save ripples ([Edit modes](#edit-modes-ripple-and-gap)),
and another lane dims the span it loses; the clips slide there when the trim
saves. One component draws the ripple mark (a
wave, sound carrying on, and the word "Ripple"), so the trim-mode icon set
(#1138) swaps in there. The Edges switch and the full icon set are #1138.

## Near-term non-goals

- Full OT/CRDT concurrent cut editing
- Pro Tools–class mixer rebuild
- One unique panel per MCP tool name

Guest/share agents use **capability-filtered remote MCP** and/or guest HTTP — same caps as that share’s human, not the full host editor MCP/CLI/skills surface. See [host-online-relay.md](host-online-relay.md) § Remote MCP.

## Related docs

- [gui-integration.md](gui-integration.md) — viewer layout, APIs, poll reload
- [session-sync.md](session-sync.md) — transport vs document planes
- [host-online-relay.md](host-online-relay.md) — share tokens + remote MCP
- [history.md](history.md) — undo snapshots
- [episode-format-v2.md](episode-format-v2.md) — `edit_decisions`, `edit_log`, clips, mix
- [inaudible-cuts.md](inaudible-cuts.md) / [filler-cut-quality.md](filler-cut-quality.md) — boundary and join quality
- [nl-editing.md](nl-editing.md) — agent NL cut workflows

### Transcript find and replace

Hosts and Editor links can open **Find and replace** from the Script's Find button or Commands and shortcuts. Enter a word or phrase and its replacement, choose **Match case** if needed, then select **Replace** to change only the current match (the Find bar's highlighted hit; it then moves on to the next hit) or **Replace all**. Search matches whole word tokens, ignores surrounding punctuation for matching, and keeps existing edge punctuation unless the replacement explicitly supplies that edge. Replace all stays focusable while it waits, and a line under the row says why (an empty search, no matches, or a replacement without a letter or a number, or a request in flight). Case matching is off by default; replacement case is exactly what the host enters. In Chinese, Japanese, Thai, Lao, Khmer and Burmese, which have no spaces between words, a phrase is found in any run of whole words that reads the same, with or without spaces and marks in the search. The Script, copied text and every transcript file join those words without spaces too (`util/word_spacing.py`, `gui/web/src/utils/wordSpacing.ts`). Regular expressions and partial-word replacement are not supported.

The preview lists before/after text with track, source recording, and source-media time. It searches every stored source transcript, including cut-away text. The exception is a record-room recording: a word that no clip or pending staged take plays more than half of (for example, speech recorded during a pause) is not matched, counted or changed, and keeps its old spelling if the audio is dragged back ([recording-session.md](recording-session.md#clock-and-landing-on-the-timeline)). Suppressed and ignored words are skipped and cannot bridge a phrase; the preview reports their count. Unchanged replacements do not create history. Preview rows load into the list in groups of 100; **Show more replacements** reveals the next group, while **Replace all** applies the complete counted set.

Equal word counts preserve each word's source timing and audibility flags. Different word counts use manual phrase correction's timing policy: replacement words share the seconds in which the original words were said, and none goes into a pause between them, so shortening that pause loses no word. The preview warns before applying this redistribution. Source audio, clip positions, and recording identities remain unchanged.

**Replace** and **Replace all** are each one undoable history action. **Replace** sends the current match's position in the preview as `only`, and the server applies just that match after checking the same preview token; a match that moved or no longer exists is refused with `replacement_match_out_of_range` and nothing changes. The server checks the complete source-keyed candidate set, exact words, timing, and flags under the project transaction before applying anything. A stale preview changes nothing and asks for a new preview. Queued commands keep their preview token and are checked again at replay; the form reports pending delivery. **Undo replacements** appears next to the result and is disabled after a newer view arrives; History remains available to review and undo changes.

When another session edits the transcript, Find keeps the current match if it can still identify the same words in the same recording. If the edit removes the match, Find shows the remaining count with no current match. **Next match** and **Previous match** go on from the place where it was. Choose one before replacing it.

Replacement tokens must each contain a letter or number; attach punctuation to the adjacent word. When word counts differ, an explicit audibility lock anywhere in the original phrase is preserved on every replacement word.

### Wordbar source timing

Hosts can select a word and press Inspect (I); the Adjust word timing command selects the word and opens the same Inspector. The word's Wordbar shows the raw recording waveform, nearby words, and **Start** and **End** Scrub fields in source seconds. Start and end handles share the waveform's local viewport; scrolling the main timeline does not move this view. Drag a handle and release, or commit a Scrub field (Enter, an arrow key or a release), to save one history action. There is no Apply or Cancel. Escape during a drag, pointer cancellation and lost capture before release discard that gesture. A zero-length imported word can be repaired to a positive span.

**Hear** auditions the exact raw recording around the draft boundaries and becomes **Stop** while it plays. The existing audio controller temporarily owns that source clock, shows local progress, and keeps the timeline playhead in place. Stop, closing the editor, changing project, or taking over with timeline playback cancels preview. Preview does not create renders or document edits. It intentionally hears raw audio, including ignored words. No new public play mode is introduced.

Inspect on a passage of two or more words times them as one **word run** when they are consecutive words of one stored transcript and span 10 seconds or less (`transcript/wordRun.ts`; past that the waveform is too coarse to place an edge). The run's Wordbar reads **Run start** and **Run end**: the start moves the first word's start and the end the last word's end, while the words inside keep their bounds, so a run's start must stay before its first word ends and its end after its last word starts (the handles and fields stop there, and also keep the run within 10 seconds so it is still offered after the save; the server refuses an edge that moves past its inner word with `word_run_timing_invalid`, and a run whose last word comes before its first with `word_run_reversed`). One release saves one history action. The command and its context take the run as the target's optional `end_word_index` (inclusive), read as one word: its words' text joined by spaces, the first start and the last end; a one-word target keeps its three-key wire shape. `set_word_timing_tool` and `podcast transcript set-word-timing --end-word-index` take the same run.

Words in repeated clips, cut-away words, and retained unplaced recordings edit their stored source word once, so all placements reflect the change. Words of a record-room recording that no clip plays are not listed, so they have no Wordbar until the audio is dragged back. The mapper supplies the exact stored transcript key, including a null primary source key; a primary recording alias does not turn that into a different transcript. The current transcript view still chooses its existing track transcript; this control does not add a recording browser or migrate text-correction APIs.

Overlaps with neighboring words produce a warning, without moving the neighbors or preventing a correction. Bounds must be finite, positive, and within the server's known recording duration (at least one sample when its rate is known). Missing duration disables saving until current waveform metadata is available and the editor is reloaded. Before saving, the server rechecks the raw word sequence, flags and recording identity under the project transaction. A stale draft changes nothing and requires a reload. If delivery queues, the editor says so and the same guard applies on replay.

A successful change marks the selected transcript user-edited and clears timing-derived acoustic evidence. Automatic suppression is cleared with that evidence; locked and ignored choices remain. Moving an ignored word changes its mute interval, and a transcript gate can change its rendered interval. Those audio consequences use the transcript/audio projection and normal render freshness bookkeeping. **Undo timing** is available only while that result is current, closes the draft, and restores both boundaries and evidence in one step. After newer work, use History.

## Exact selected ranges

### Superseded decision: Range actions edit exact, sealed targets

<!-- decision
id: D-exact-range-targets
status: superseded
date: 2026-10-03
decided-by: calebn
evidence:
- #532 contextual range actions, shipped in #932
enforced-by:
- tests/test_selected_range.py::test_exact_cut_keeps_repeated_source_unselected_tracks_and_gaps
superseded-by: D-script-cut-ripples-all-tracks
-->

Superseded on 2026-12-07 for Script cuts. This decision made every selected-track range Cut punch a hole in place. The owner approved that a Script cut ripples all tracks. What stays: a range target is sealed, Mute is local to the selected clip occurrences, and a Cut from the timeline range selection still punches a hole.

### Decision: A Script cut ripples every dialogue track, and a timeline range Cut punches

<!-- decision
id: D-script-cut-ripples-all-tracks
status: accepted
date: 2026-12-07
decided-by: calebn
supersedes: D-exact-range-targets
evidence:
- #5061 Journey F slice 9 finding 5-A: after a Script cut the ruler and the Player pill disagreed (the pill said 0.3 s removed, the ruler still read 1:00) and the other speaker's lane kept playing across the cut
- Owner approval, Caleb 2026-12-07 06:14Z, message cmsg_01JPrLKppEDPeYGwF77MLf6JTLUkwV7JMBvXkBgDC8YYRh, "Script cut ripples all tracks"
enforced-by:
- tests/test_selected_range.py::test_a_ripple_cut_closes_every_dialogue_lane_and_shortens_the_session
- tests/test_selected_range.py::test_a_ripple_cut_is_one_undo_that_restores_clips_comments_and_chapters
- tests/test_selected_range.py::test_a_ripple_record_carries_a_seam_inverse_and_restores_the_span_once
- tests/test_selected_range.py::test_a_ripple_counts_the_span_once_for_two_intervals_and_two_speakers
- tests/test_selected_range.py::test_a_proposed_ripple_is_pending_and_the_host_approval_ripples
- tests/test_selected_range.py::test_a_legacy_selected_tracks_pending_cut_still_punches
- tests/test_selected_range.py::test_a_timeline_range_cut_keeps_punching_a_hole
- tests/test_selected_range.py::test_exact_cut_keeps_repeated_source_unselected_tracks_and_gaps
- tests/test_selected_range.py::test_mute_is_local_to_occurrence
- tests/test_selected_range.py::test_exact_cut_uses_canonical_microfades_and_preserves_outer_edges
- tests/test_selected_range.py::test_bulk_exact_approval_composes_same_clip_baseline_and_one_undo
- tests/test_selected_range.py::test_media_change_invalidates_proposal
- tests/test_range_ripple_peer_speech.py::test_a_human_ripple_over_peer_speech_applies_and_records_what_it_cut
- docs-sync: decision-exact-ranges
-->

A range target is a timeline footprint plus explicit lanes, the clip
occurrences under it and seals on their media. A Script cut (selected words, of one speaker or several, or Find's **Cut all**) sends `EditSelectedRange` with `mode: ripple`. The decision is stored with `scope="session"`, so a proposal that a Commenter or an agent makes and the host later approves ripples as well. Applying it closes the span on every dialogue track, shortens the timeline and leaves a Seam, in one History step. A cut from the timeline range selection (`mode: gap`, the default) still punches holes in place, as does Script words of several speakers once the scope chip or the Range fields leave one of those speakers out (the chip's glyph shows which a Cut will do), and so does an older pending exact cut stored with `scope="selected_tracks"`. Mute adds silence only to the selected clip occurrences. Repeated copies of the same recording remain separate targets. A changed clip placement or media revision rejects the whole action and asks for reselection. A pending range moves with its audio when another edit ripples. The media seal covers every recording on a selected lane. A pending range is sealed again after every edit and pipeline step that left its own audio and recording as they were, so a pickup, a paste or a split elsewhere does not reject it. A selection that is not saved as a proposal yet can still need reselection when a recording is added to that lane.

A ripple cut renumbers the transcript's words, so the cut toast's **Cut all** and the Tab step after it (`stage/edit/script/cutToast.ts`, `afterCutNav.ts`) name the words just cut by recording (track and source), recording time and text, never by word index, and keep the place of the cut as its timeline time.

Drag empty lane space, Shift-drag a clip body, or arm **Select range** in the
Edit corner (touch). Ordinary unarmed clip drags still
move clips; trim, fade, join and envelope handles keep their own gestures.
Arming **Select range** (Commands and shortcuts, the Edit corner, or Inspect with nothing selected)
seeds a draft: In at the playhead, Out five seconds later, held inside the timeline,
on the selected tracks or on every track. The Range fields open for it on every shell,
and In, Out, Length and the lane toggles commit it as you type, so the first commit
makes the range selection with no Apply. Pressing Enter keeps focus in the same field after the first commit. Esc drops the draft
and changes nothing in History.
Selection does not seek or change follow mode.
A ripple Cut can be too large for its reply, which leaves the old transcript on
screen while the document is fetched again. From that reply the selected words
in the Edit stage's Script and a guest Editor's Review stage Script are struck
and named "(cut)", until the new transcript lands or the fetch fails; any Undo
or Go back clears every struck word. Nothing is struck before the reply, or for
a queued, refused or suggested cut, a timeline or clip cut, or **Cut all**. A
word under a suggestion keeps its suggestion look, a muted word keeps its muted
look, and a selection across speakers or takes does not strike.
The Action bar and Range fields have one home per shell. The desktop and tablet shells show the verbs in the floating Action bar beside the selection (below selected Script words, above the last visible line when it has no room below, moved to the Script's far edge when neither side has room, docked in the Timeline view corner's row only when no edge clears the selection or it has scrolled out of view, and never over the Script header, the selected words, their knobs, the corner's buttons or the touch hint "Drag the handles to adjust"); the phone docks them above the Player. The phone and tablet shells show the Range fields as the body of the
selection sheet (`Inspector` renders them for a timeline or transcript range;
the Range fields sit above any other selection once a range exists), so the bar never sits under the sheet's scrim and the
sheet is never empty.

Timeline and transcript ranges share **Play, Cut, Mute, Comment, Export**.
A range on exactly one speaker-split track also offers **Move to {speaker}**
for each sibling (host only).
Transcript passages retain pauses between selected words and map unique split
or moved fragments to their destination lanes. Choose an occurrence for repeated
recordings. Ambiguous repeated split fragments require timeline selection.
When selected Script words are still refreshing, the Edit range controls and
range commands ask you to try again in a moment. A range drawn on the timeline
stays usable while the words load.
An agent region stays a labelled preview until explicitly adopted with lanes.

Host Play renders selected lanes. On a live guest link, **Play range** in the
Commands and shortcuts plays the full mix for the selection and asks the host to refresh a
stale mix. On a published copy, **Play range** is unavailable and asks the guest
to get a live link from the host. The Player plays the published mix when it
can load the matching timeline. If the pinned version or timeline is unavailable,
the guest sees the published-version unavailable cover. Publish a new mix and
send a new link to restore access.
Disjoint islands preserve timeline distance as silence, and a range past a track's last clip
is as long as it was asked for. Export runs in place from the Edit action bar (range, selected tracks or, with nothing selected, the whole episode) and writes to `export/bounces/` without leaving the stage; the chevron beside Export (More on the phone) chooses Full mix, Selected tracks or Soloed, and available WAV (default), MP3 and M4A (AAC) formats. Comment carries exact islands and lanes into its draft.
Host and Editor Cut/Mute apply; Commenters create one pending action
(Suggest cut / Suggest mute). Offline guest range edits replay as proposals. A
guest MCP agent follows its share's role (Editor applies, Commenter proposes); host MCP
by default (`agent_review` `required`; the host switches it in Studio's Settings (AI assistants) or with `podcast episode set-agent-review --mode off|required`) agent edits wait for the host to approve (held or proposed, credited to the agent). Disabled controls explain missing capabilities. Export is
host-only; exact approval/rejection needs the host or an Editor, through trusted adapters. Owner credentials cannot tell the owner from an agent deliberately using the owner's credentials. Guest permissions follow [the share's capabilities](share-tokens.md#decision-guest-powers-follow-the-shares-capabilities). Manual ranges and exact-only approval do not require transcript
refinement; source and narrative workflows retain their existing gate.

Cut uses canonical microfades at new hole edges and preserves outer fades,
later placement, other copies and other lanes. One History Undo restores the
whole action. Bulk approval validates all exact targets against the starting
snapshot and composes effects per clip. Any stale target rejects the batch.
Fully removed lanes retain their timeline extent as silence.

Reviewed bleed targets reuse the exact occurrence-local MUTE workflow; they preserve gaps and do not affect another placement of the same recording. See [reviewed bleed ranges](transcript-reconcile.md#reviewed-bleed-ranges).

### Implementation notes

Exact selected ranges use `edits/range_target.py` (the sealed target and its checks) and `edits/range_edits.py` (the edit). The sealed target names timeline intervals, destination lanes, clip occurrences, and opaque media revisions. Studio sends the clip fields its rows show and a seal of the others (clock correction, bleed choices, segment; `edits/clip_range_seal.py`), and `selected_ranges` fills those in while the seal holds. When an edit ripples, a pending range moves with its audio (`edits/timeline_follow.py`): it is sealed again at the new place if the same audio plays there (source audio, gain, mutes, bleed choices, and the fades of clip edges inside it). Every saved edit and pipeline step ends by sealing the pending ranges again (`seal_waiting_ranges`, called from `project/history/session.py` and `pipeline/runner.py`), unless the file or revision of a recording the range plays changed. A range whose own audio an edit cut keeps its old clips, so approval refuses it until a Restore puts that audio back. A media revision is the file's stat identity, except for an original with a bucket copy ([`podcast storage`](setup.md)): while it is freed, or while its bytes hash to the recorded sha256, the revision is that sha256, so a range selected while originals were freed stays current after they are restored. A file with other bytes, or one missing without being freed, makes the target stale. The first check of each such original in a process reads the whole file (about 1 s for a 1.4 GB WAV on a 4-core VM); later checks reuse the hash while the file's stat stamp is unchanged. Approval and pending audition use that kernel. A `mode: gap` Cut leaves holes and later placements stay aligned. A `mode: ripple` Cut (a Script cut) is stored as a `scope="session"` decision, so the approval of a pending one ripples too: `_range_candidate` punches the gap cuts first, then `_ripple_ranges` closes the ripple spans on every dialogue lane through the same writer a Tighten cut uses. It writes one `edit_selected_range` record per merged span, with a typed `ReinsertClips` inverse, no `exact_range` (so the span counts once in the edit impact) and the `cut_speech` it cut. `edit_time_behavior` reads the scope, so a session exact cut follows the ripple peer-speech rules. A proposal over another speaker's speech is held as `peer_speech`; a host or Editor Script cut over it applies and records it. Music and bed tracks do not ripple. A whole range action uses one workspace mutation and one History Undo. `EditSelectedRange` takes `targets[]` (1 to 64, each up to 1000 intervals): one decision per target with ids `command_id`, `command_id:1`, and so on, all in that one mutation. Targets that cover the same time on a shared track are refused (`overlapping_targets`). The Script Find bar's Select all selects every match as one range, and Cut all sends one target per speaker track set in one command. `Track.timeline_empty` distinguishes a fully removed lane from implicit raw media.

Manual reviewed bleed targets submit a pending exact-range MUTE through the existing document command service (`propose_range_mute_tool`), and interactive host approval applies it through the same range mutation and history path.

Batch approval validates before mutation, combining mutes and canonical punches
per original clip with the existing microfade policy. Only lanes with validated
occurrences mutate. Clipless media with unknown duration rejects selection.
Stored duration retains fully removed lane extent, including moved media.
`services/media/range_audio.py`, exported by the media facade, owns FFmpeg
orchestration for islands and silence; domain code owns geometry and validation.
Selected segments bake staging gain, so their mix adds fader gain only. Full
Bounce stems retain the ordinary output-gain path.

#### Registry backup boundary

`services/collaboration/share_registry.py` owns the current main/WAL/SHM/journal privacy scope,
connection recovery, and durable secret. `util/registry_privacy.py` selects the
native operation-scoped admission check. Source and backup reuse the same native
ACL predicates and ancestry walk in `registry_backup_posix.py` and
`registry_backup_windows.py`. The publisher alone owns snapshot names, staging,
and no-replace publication. Backend workspace, created-file, and reader contexts
own acquisition and cleanup before metadata, validation, or CRT conversion.
The publisher borrows paths and descriptors without recapturing creation identity.
`util/registry_cleanup.py` preserves initiating errors and drains independent
releases, including snapshot SQLite close. Unknown creation identity permits
resource release but not name deletion. Completed final backups are never cleanup targets.
POSIX source admission of the main/WAL/SHM/journal files uses `lstat` and a path ACL
query, never a descriptor: closing any descriptor on a file releases every POSIX lock
the process holds on it, which lets a peer reset the WAL shared memory this process
still maps (SIGBUS). `tests/test_share_registry_wal_locks.py` pins this.

`services/collaboration/share_registry.py` owns the online SQLite snapshot and registry transaction
recovery. Its narrow `util/registry_backup.py` publisher creates a private disk
snapshot, then streams bytes into a new single-file backup. Platform helpers pin
and verify POSIX directory descriptors/ACLs or Windows NTFS handles/DACLs. SQLite
never opens a destination staging pathname. Publication is atomic no-replace on
the destination filesystem; the helper does not manage other stores or review
leases. See [backup/restore](share-tokens.md#backup--restore) for operator rules.

#### Applied Restore ownership

`edits/edit_log.py` owns Restore: `plan_restore`, `apply_restores`, `restore_state` and a registry of restorers keyed by the record's `inverse.kind`. `EditService.revert_applied(ids, dry_run)` plans every id under its workspace transaction, returns conflicts as data, and otherwise runs one `ws.mutate`. A record with no `inverse` plans a `local_restore_requires_history` conflict before any history step. History Undo remains the owner of whole-action editable restoration. No removed-material schema or recording-identity inference is added. Archive seam clocks still drive applied ticks. See [History](history.md#individual-restore-and-whole-action-undo).

#### Complete cut application

The cut application modules in `edits/` own the finite cut operations: source
(`cut_source_remove.py`), exact-range (`cut_ranges.py`), mute (`cut_mutes.py`), timeline delete
and trim (`cut_trim.py`), automatic (`cut_prefix.py`), selected (`cut_application.py`) and
suggested (`cut_suggested.py`). They run the existing writers
on copies, including room-tone tiles, mute ramps, late join fades and provisional
archives. `cut_safety.py` reads the completed source and envelope graph through the
same `placed_track_audio` and fade-duration rules as rendering. CUT suppression,
crossfade placement/curve and source identity therefore come from the actual graph.
The renderer reads published clips and mute regions; a decision's `applied` label
cannot remove audio during rendering. Live applied entries in an MCP edit plan go
through the same cut owner.

The native split kernel records child-to-parent clip IDs in the current edit batch.
Completed effects follow those links to the nearest BEFORE clip, then qualify its
recording, source and fill phase. This preserves occurrence identity when a range
cut gives both survivors new IDs while another play uses identical source bounds.
A surviving leaf binds only to a BEFORE leaf whose source span contains it, so two mute
fills of one clip that sit at the same lead from their holes stay two occurrences.
The links expire with the batch and are not project metadata. An untraced graph
with multiple possible BEFORE occurrences still refuses assessment.
Native pad insertion also records tile IDs and originating edits in that batch.
Archive checks follow those tiles through native splits and later ripples while
checking their archived source samples and original insertion window. Historical
archive timeline positions do not describe a tile's position after another cut.
Unattributed copies cannot use the pad exception to retain consumed source.
Mute deltas compare the native source-sample envelope (bounds, fade lengths and gain),
not its clip-local seconds. Splitting or shifting a clip therefore does not attribute
an unchanged inherited mute, or a surviving portion of its native recipe, to the new
cut; genuinely changed envelopes still receive
assessment on that physical occurrence.

Placement and archive integrity always apply. Only trusted interactive intent or the
logged `override_audio_checks` override bypasses acoustic edges and peers. Partial batches discard failed copies, exclude held IDs from
chosen speech, and rebuild survivors from the accepted mute base. Shared join fades
carry every contributing accepted ID. Temporary measurement audio may be rendered in
`TemporaryDirectory`; rejection publishes no render, export, source pool or history.
`ProjectWorkspace.mutate` still owns history and persistence.

## Move clips without dragging

Select a clip and open its inspector. Scrub **Start** to move it in time: the
drag previews the move on the timeline, a release or Enter saves it, and Escape
drops it. To move it to another track at the same time, tap that track in the
**Track** row. A selected group moves together, with each clip clamped at zero
and the outer tracks. A typed Start does not snap. A move is one existing move
History action. An unchanged value saves nothing. The preview stays visible while
the save waits for an earlier edit to finish.
A late load of transcript words, the hydration flags, or history groups keeps
the preview open. A change to any other project field (clips, tracks, duration,
name or other metadata, history head or cursor) or to the document authority
closes it.
A refused save leaves the clip where it was and shows an error. The
**Moved clips** feedback offers **Undo** for the saved move, including the whole
selected group. Queued or unchanged replies offer no Undo. Late move feedback
cannot replace the status after another episode opens or this one reopens.

The Script pane sits on the inline end of the Edit stage. Its divider
(`ScriptDivider`, `role="separator"`, "Resize Script") is dragged, or moved with
the arrow keys (1 rem, Shift 4 rem), Home and End (smallest and largest), and
Enter or double-click resets it. **T** shows or hides Script (in Script focus it closes
focus) and **Shift+T** focuses it. These controls do not change the episode or History. The old
Shorter, Taller and Reset panel size buttons and the bottom editor tabs were
removed (#2292). Phone uses the sheet's grip (tap or drag between dock, half and full)
and has no divider.

## Restore an automatic reduction in one occurrence

Select a clip and open **Automatic reduction**. The inspector distinguishes the
current reduction plan, rendered-audio freshness and saved Restore choice.
Select a listed region, or its timeline band, then choose **Restore original
audio**. The host saves that choice for this occurrence and recording. It does
not delete ordinary mute regions, ignored words, Lower choices or fill state,
and it does not change another occurrence of the recording.

**Refresh regions** clears the previous region selection. Select the region again
before restoring it. Changed recording bytes retain the saved choice for history
but deactivate its effect. A moved, trimmed, deleted, replaced or reopened
occurrence retires the old inspection target. The inspector reports changed or
unavailable evidence rather than silently choosing a new target.

**Undo Restore** appears only after this action acknowledges its own new History
head. It runs only while that exact head and project opening remain current.
A queued, unconfirmed or no-op response supplies no action-specific Undo.
The host-only Restore action has no default shortcut or Commands and shortcuts entry.

## Export an editable DAW session from Deliver

On a Linux or macOS host, open **Deliver**, then **Editable DAW session** (in the spec it moves under **Episode file**). Choose a
**DAW format**, then **Export DAW session**. Each export reads the saved episode
and creates a new ZIP. Download it in a browser or use **Reveal** in the desktop
app. Extract the ZIP before opening the session. Keep the WAV media folder
beside the RPP or SESX file. The AAF carries its audio inside the file.

These experimental formats transfer editable clip placements and source audio.
Every format leaves out the parts you muted, and words left out of the mix, by
splitting the clip there (`_audible_pieces` in `export/daw_timeline.py`), so after a
speaker split each track holds only its own turns. The full recording stays in the
package, so you can drag a clip's edge out to bring a muted part back. A mute's short
fades become fades of the split clips where the format carries fades. A fade longer than its
clip is cut to fit, as in the show (`edge_fades`), and a join set to cut has none. Where the
format carries fades, two clips that crossfade overlap and each fades over the overlap, with
the recording beside the join, as in the show; an AAF has them meet at the join. A mute or a
long fade that reaches into such an overlap shortens the fades there, which plays a decibel or
two louder than the show. A part that is
only turned down plays at full level, and room tone under a mute is left out.
ShareCut transcripts, comments, undo history, plugin settings and rendered
processing stay in ShareCut. Use the WAV in **Episode file** to keep the sound
of the rendered mix. The destination-specific sections below describe trims,
overlaps, fades and import evidence. The synthetic RPP opened, edited and
played in REAPER 7.86 on Linux. The AAF passed those checks in Logic Pro 12.4
and Ardour 8.12. Pro Tools remains unverified. An independent reader checked
the SESX, and a native Audition check remains outstanding.

The desktop sidecar includes the AAF writer. Other installations can enable it
with the `aaf` extra. Deliver shows a reason before export when the host or
writer is unavailable. Only the host can start the job or access DAW packages.
Guest links never list these archives.

## Experimental editable REAPER export

Use the saved episode to create a new portable session folder on Linux or macOS.

```sh
podcast episode export-reaper --project /path/to/episode.sharecut --output /path/to/new-session
```

Open `session.rpp` with its sibling `media/` directory. Keep them together when
moving the package. The export preserves ordered tracks and editable placements,
source trims, gaps and overlaps. It copies complete uncompressed WAVs and
converts other sources to WAV, as long as the file says it is: a compressed file can hold a
few milliseconds more or less. A failed export does not replace an existing
destination. The saved Sharecut project is read-only during export.

The editable package omits transcripts, comments, undo history, plugin and
effect settings, and render-only features such as room tone and ranges turned down in
place. A track's volume points, the music's dips under speech included, become its volume
envelope (`VOLENV2`), beside the fader; how REAPER plays it back hasn't been checked in the app.
Timing-mapped clips export as their
separate source pieces. A clip whose recorder's clock drifted (`drift_ppm` on its
timing map) keeps its rate as the item's `PLAYRATE`, with pitch preservation off,
as Sharecut renders it; its fades are stretched by the same rate. The exporter carries fade lengths using linear curves. Nonlinear fade shapes
and rendered mix parity are outside this experimental export. Use Sharecut's rendered WAV
exports when you need the rendered sound.

## Experimental editable AAF export

Install the optional AAF writer, then export a saved episode into a new folder:

```sh
pip install "podcast-mcp[aaf]"
podcast episode export-aaf --project /path/to/episode.sharecut --output /path/to/new-aaf
```

The folder contains one `session.aaf` file with the full audio sources embedded.
It can be moved without the ShareCut workspace or a companion media directory.
Track order and names, empty tracks, clip positions, source trims, gaps, and
overlaps are preserved. Overlapping items are assigned to adjacent named tracks
such as `Host (overlap 1)`; the original track order is retained. A position is
rounded once to the nearest source sample at that track's rate, with ties to an
even sample. Source trims and durations use integer source frames. Empty tracks
carry silence through the end of the exported composition.

Each populated AAF track uses one native sample rate for its edit units. Different
tracks can use different rates. A saved track whose clips reference more than
one sample rate is refused before the package is published. AAF source clips
express both source offsets and durations in the owning composition slot's edit
units; mixed-rate clips need a conversion policy and native-import proof before
they can be represented safely on one track.

16-bit and 24-bit PCM RIFF WAV files are embedded without changing their PCM
samples. Other supported audio is converted to 24-bit PCM at its original sample
rate and channel count. This conversion can reduce precision or clip values
outside the 24-bit integer range. Truncated, unsupported, and over-4-GB WAV
media are refused. RF64 source WAVs are converted to RIFF PCM when they fit the
writer's size limit. A failed export leaves no destination package and does
not change the saved episode.

A clip with a clock-drift rate (`drift_ppm != 0`) is explicitly refused
(`aaf_export_drift`), because AAF has no verified, portable non-destructive clip
varispeed representation: AMWA AAF Object Spec v1.1 defines
`AAFOperationDef_VideoSpeedControl` / `SpeedRatio` for picture slots rather than
standard sound varispeed, LibAAF (used by Ardour and the CI `aaftool` check)
ignores `SpeedRatio` and exposes no clip playback rate on `aafiAudioClip`, and
Pro Tools drops unrendered NLE audio timewarps on import. Per
[D-aaf-embedded-native-edit-units](#decision-aaf-embeds-source-audio-and-uses-per-track-native-edit-units),
the writer fails closed instead of silently flattening speed or altering embedded
PCM. Export a REAPER or Audition (SESX) session when clips carry `drift_ppm`, or
re-decide whether `_prepare_aaf_media` should pre-resample distinct
`(media, drift_ppm)` pairs via varispeed into extra embedded 24-bit WAVs before
embedding (which would trade away unbaked source PCM and multiply embedded WAV
size toward the 4 GB RIFF limit when one file plays at multiple rates; see `#5893`).

The AAF omits clip fades and gains, track gain, volume points and mute, effects, transcripts,
comments, history, and rendered-only processing. Fades are not baked into the
source audio. The AAF is an editable transfer of timeline geometry and source
audio, not the rendered mix; use ShareCut's rendered WAV export when you need the
saved mix. The corrected ShareCut CLI fixture was imported, edited, saved, and
played in Logic Pro 12.4 on macOS 26.7.1 and Ardour 8.12 on Debian 13.7 arm64.
Both applications showed the ordered named tracks and editable regions after
relocation with the original project unavailable. Logic preserved the 48 kHz
mono and 44.1 kHz stereo source PCM; Ardour opened a 44.1 kHz session and
resampled its mono source. In Ardour, moving the first Host region changed its
start from 0.500 s to 0.590476 s while preserving its 0.500 s length and 0.250 s
source offset; neighboring regions stayed put. Ardour's `ardour8-export`
reopened the saved relocated edit and produced non-silent stereo 44.1 kHz audio
with 88,200 frames. Its split Guest PCM matched the source, but the resampled
Host is not claimed bit-identical. These checks establish interoperability for
that synthetic fixture and those versions only. Pro Tools and Audition remain
unverified.

The regular Python tests exercise the real export command against a synthetic
project. The FFmpeg-backed `pytest-shard` job installs the `aaf` extra; shard 1
builds pinned LibAAF v1.0 and independently checks clip geometry and extracted
PCM after relocating the package and hiding the source workspace. To run that
interop check locally, build the reader in a new scratch directory and set
`SHARECUT_AAFTOOL`:

```sh
bash scripts/build_libaaf_test_tool.sh /tmp/sharecut-libaaf-aaf
SHARECUT_AAFTOOL=/tmp/sharecut-libaaf-aaf/build/bin/aaftool \
  uv run --extra aaf pytest -q --no-cov tests/test_aaf_export.py
```

The build script refuses to reuse its source or build directories. Native
application checks supplement LibAAF's structural parser and PCM extraction;
the tested versions and fixture are recorded above.

### Decision: AAF embeds source audio and uses per-track native edit units

<!-- decision
id: D-aaf-embedded-native-edit-units
status: accepted
date: 2026-11-21
decided-by: AAF implementation/review lane
evidence:
- An external pyaaf2 1.7.1 prototype showed LibAAF extraction of byte-equivalent 48 kHz PCM and an Ardour edit that preserved source offset and duration on a separate overlap track ([prototype evidence](https://github.com/calebn/sharecut-studio/issues/4045#issuecomment-7052570944))
- The #4045 AAF candidate review selected a writer-owned private stage, embedded media, and per-track native rates; the implementation checkpoint records that decision and the open mixed-rate constraint ([implementation checkpoint](https://github.com/calebn/sharecut-studio/issues/4045#issuecomment-7054443634))
- Corrected ShareCut CLI fixture imported and edited in Logic Pro 12.4/macOS 26.7.1 and Ardour 8.12/Debian 13.7 arm64; [issue proof checkpoint](https://github.com/calebn/sharecut-studio/issues/4045#issuecomment-7055080095) records the artifact digest and native tests
- [AAF Object Specification v1.1 §7.7](https://static.amwa.tv/ms-01-aaf-object-spec.pdf) defines SourceClip StartTime and Length in the owning MobSlot's edit units
- Independent LibAAF verification of the ShareCut CLI fixture checks ordered tracks, empty tracks, placement, trims, extracted PCM, and relocation
enforced-by:
- tests/test_aaf_export.py::test_cli_export_is_relocatable_and_matches_independent_aaf_reader
- tests/test_aaf_export.py::test_aaf_rejects_same_track_mixed_rates_before_publication
-->

The AAF writer is optional, embedded media is private to the AAF, and its
composition slots use each track's native rate. A track that mixes source rates
fails closed until a rate conversion has independent-reader and native importer
proof. This keeps same-rate source frame positions exact without committing to an
unverified mixed-rate conversion. A common copied-media package followed by an
AAF writer was rejected because the embedded AAF would duplicate deliverables;
the AAF writer instead owns temporary audio preparation and finishes inside the
shared atomic publication stage.

## Experimental editable Adobe Audition export

Export a saved episode to a new folder with its SESX file and sibling WAV media:

```sh
podcast episode export-audition --project /path/to/episode.sharecut --output /path/to/new-audition-session
```

Keep `session.sesx` and `media/` together when moving the package. Track order
and names, empty tracks, editable clip positions, source trims, gaps, and
overlaps are projected to one session sample rate. Overlapping clips are placed
on deterministic companion tracks such as `Host (overlap 1)`. If every source
has the same rate, the session keeps that rate and matching WAVs are copied byte
for byte. If source rates differ, media is converted to 48 kHz PCM WAV; mono and
stereo channel counts are retained. Source endpoints round to the nearest
session frame, with ties to even. The exporter checks the converted WAV against
those bounds before publish. Each file's `relativePath` and `absolutePath`
contain the same package-relative `media/NNNN.wav` reference. A failed export
does not replace an existing destination or change the saved project.

Linear clip fades are written as SESX fade fields, including their session-frame
lengths. Stepped timing maps expand into separate placed clips (`expand_timed_pieces`),
and muted ranges split at audible boundaries (`_audible_pieces`). A clip with a
clock-drift rate (`drift_ppm != 0`, `playrate != 1`) emits a `<clipStretch>` child
with `stretchType="varispeed"`, `stretchMode="realtime"`, `stretchQuality="high"`,
`pitchAdjustment="0"`, `preserveFormants="false"`, and `stretchRatio` set to
`1 / playrate` (`1 + drift_ppm / 1e6`). Because Audition measures stretched clip
`sourceInPoint`, `sourceOutPoint`, and fade spans in stretched session frames,
those fields scale by `stretchRatio` so `endPoint - startPoint == sourceOutPoint - sourceInPoint`
matches ShareCut's rendered timeline clock and REAPER's `PLAYRATE` direction;
untimed / unit-rate clips omit `<clipStretch>`. Clip rates outside Audition's
supported `[0.01, 100]` `stretchRatio` range (or non-finite / non-positive rates)
are explicitly refused (`sesx_export_drift`). Fade playback and varispeed
resampling have not yet been validated in Audition (`#5893`). The exporter refuses
nonlinear fades. Track and clip gain, volume points, track mute, effects, transcripts, comments,
history, and rendered-only processing are omitted. The SESX path spelling and
native media relinking, open, edit, playback, and save behavior remain
unverified; this is an experimental editable geometry transfer, not rendered
mix parity. Use ShareCut's rendered WAV exports when you need the saved mix.

The synthetic CLI test checks the package after relocation and after moving the
source project out of its original path. The FFmpeg-backed `pytest-shard` job
runs it through the [MIT SESX-to-REAPER converter pinned at
`18119aba6fe3ea7c9b6528a160cb3d2cc7c8c300`](https://github.com/atmosfar/audition_session_to_reaper_project_converter/tree/18119aba6fe3ea7c9b6528a160cb3d2cc7c8c300).
That converter does not read `<clipStretch>` and does not establish Audition
compatibility. To create a disposable native test package (both the non-drifting
relocation fixture and a drifting-clip fixture for `#5893`), use a new basetemp
directory and run:

```sh
reader_info="$(bash scripts/build_sesx_test_reader.sh /tmp/sharecut-sesx-reader)"
SHARECUT_SESX_READER="$(printf '%s\n' "$reader_info" | sed -n '1p')" \
SHARECUT_SESX_RPP_SITE="$(printf '%s\n' "$reader_info" | sed -n '2p')" \
  uv run pytest -q --no-cov --basetemp=/tmp/sharecut-sesx-native \
  tests/test_sesx_export.py::test_cli_export_is_relocatable_and_keeps_saved_project_unchanged \
  tests/test_daw_drift_export.py
find /tmp/sharecut-sesx-native -path '*/session.sesx' -print
```

Open the `relocated/session.sesx` created below the basetemp directory with
Audition. Confirm that every WAV loads without relinking, the named track order
and clip/source frame values match the fixture, and the 20 ms linear fade
appears. For the positive and negative `drift_ppm` (`+500` / `-500`) stepped
and muted packages (`sesx-pkg/session.sesx` and sibling `host_render.wav`
generated by `tests/test_daw_drift_export.py`), confirm in Audition that `<clipStretch>`
opens with Stretch Mode = Realtime, Type = Varispeed, the expected Stretch %
(`100 * stretchRatio`, longer for positive `drift_ppm`, shorter for negative
`drift_ppm`), aligned markers/transients against the sibling `host_render.wav`,
and preserved pitch coupling. Listen to both overlap
lanes, move one region, save, close, reopen the relocated session, then listen
again. Record the Audition version, operating system, package digest, and each
result under `#5893`. Until that run is completed, native Audition acceptance is
pending.

### Decision: SESX uses one session clock and portable media references

<!-- decision
id: D-sesx-one-session-clock-portable-media
status: accepted
date: 2026-11-20
decided-by: calebn
evidence:
- The SESX design arena synthesis for issue #4045 selected one session rate, exact same-rate WAV copies, 48 kHz conversion for mixed rates, relative media references, and named overlap lanes
- The pinned MIT converter at commit 18119aba6fe3ea7c9b6528a160cb3d2cc7c8c300 reads file references from absolutePath even when the value is relative; this is parser evidence, not native Audition evidence
- The real CLI synthetic test verifies relocated relative WAV references, frame geometry, same-rate bytes, converted media geometry, and converted stereo channel content
manual-review: the owner must verify open, relocation, edit/save/reopen, fade, and overlap playback in a licensed Audition installation before removing the experimental label
enforced-by:
- tests/test_sesx_export.py::test_cli_export_is_relocatable_and_keeps_saved_project_unchanged
- tests/test_sesx_export.py::test_uniform_session_rate_preserves_every_media_byte
- tests/test_sesx_export.py::test_packaging_failure_cleans_owned_stage
-->

The SESX writer uses a private frame projection and serializes portable package
references. It preserves uniform rates and normalizes mixed rates to 48 kHz.
Native Audition behavior has not been established by the independent converter.
