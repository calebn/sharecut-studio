# ShareCut Studio editability

Agents mutate via MCP/CLI; the GUI writes the same services through typed document commands (`POST /api/document/command`) plus comments, pipeline, bounce, and ingest. See [gui-integration.md](gui-integration.md) and [session-sync.md](session-sync.md). Remaining polish lives in [ROADMAP.md § After the beta](../ROADMAP.md#after-the-beta).

## Architecture rule

GUI never forks domain logic. Every durable mutation is:

1. A **typed document command** (handler registry + `document.db`), or a thin REST wrapper that calls the same path
2. Existing `*Service` / `edits/*` / `pipeline/*`
3. `ProjectWorkspace.mutate()` → history snapshots

MCP/CLI remain first-class agent paths to the **same** services. No OT/CRDT concurrent cut editing near term — single-writer `mutate`.

**Command bus:** [`gui/web/src/commands/`](../gui/web/src/commands/) — `execute(id)` is the single handler path for keys, toolbar, WebMCP (ShareCut Studio), and Split. Keybindings are thin adapters (`keymap/listener.ts` is the only window shortcut listener; see `commands/governance.test.ts`). New shortcuts = keymap row + command handler — never a second `keydown` listener. Frontend ids (`edit.bladeCut`) are **not** SyncCommand/DocumentCommand types.

## Move clips without dragging

Select a clip and open its inspector: scrub **Start** to move it in time, or tap another track in the **Track** row.

Comments on a moved clip go with it, and so does a social clip whose speaker's audio is all in the clips that moved. On another person's lane a clip keeps the words and the cleaned (de-bled) recording of the lane it was recorded on, and takes the gain, volume curve and effects of the lane it sits on; a lane whose last clip leaves is silent.

### Decision: Intro and outro segments are quick to insert and reuse

<!-- decision
id: D-show-kit-intro-outro
status: accepted
date: 2026-10-19
decided-by: calebn
evidence:
- #1777
- Owner: "One tap works"
enforced-by:
- tests/test_kits.py::test_cli_applies_two_saved_start_entries_in_order
- tests/test_kits.py::test_export_import_round_trip_and_reimport_is_a_no_op
manual-review: a change to the show kit is checked to keep the one-tap offer on a new episode
-->

Inserting an intro or outro at the start moves the existing audio later by
default. A new episode offers the show kit in one tap, and recurring segments
can be exported and imported.

## Known cut limits

**Restore limits:** Restore puts back one applied edit only for some kinds of edit ([history.md § Individual Restore](history.md#individual-restore-and-whole-action-undo)). For any other, use History Undo, which also undoes the other edits in that action; you may need to undo later actions first. Seam clocks identify numeric cut edges for display, not removed recordings or clip occurrences. A Local MUTE Restore that a later overlapping mute covers is blocked with `overlapped_by_later` (or `overlapped_by_unrestorable_mute` when that later mute has no inverse). Restoring a ripple cut returns the audio, words, comments, chapters, saved social clips and picture; it does not rejoin a clip the cut split (the pieces stay separate, source-contiguous clips) and does not bring back the pending suggestion the cut consumed.

A ripple insert (Insert gap, ripple paste) splits the clip at the insert point, so audio that used to fade out over the clip's long fade-out into the new gap now stops on the micro fade.

### Decision: Replacing over another speaker's words warns first

<!-- decision
id: D-replace-warns-other-speakers
status: accepted
date: 2026-10-26
decided-by: calebn
evidence:
- Owner: "The warning sounds good if it says which track(s) the word belongs to"
enforced-by:
- tests/test_record_replace_accept.py::test_another_speakers_words_in_the_range_hold_the_accept_until_it_is_confirmed
- tests/test_record_replace_accept.py::test_replace_hold_names_one_track_and_quotes_its_words
-->

Accepting a replacement recording that would remove another speaker's words
warns first, with before and after playback on the review card. The warning
should say the speaker and the words; Studio names only the speakers so far,
while the command-line reply quotes the words too.

## Listen-first pending preview

Current is the window of `premix.wav` while the premix is what the mix plays now; otherwise it renders from the project as it is. Suggested approves the edit on a snapshot (`approve_edits`, so the same ripple, `replace_gap_sec` paced pad, fades and mute) and renders that window, so it plays the audio approval would ship. Rendered sides mix per-track segments at the headroom trim the premix gets for the current mix (`PlayService.mix_trim_db`: the trim `premix.hash` records while the premix is fresh, else measured from the current stems), so the sides play at the same level and neither waits on a premix re-mix. Does not mutate the project. See [gui-integration.md § A/B audition window](gui-integration.md#ab-audition-window-pending-preview).

### Decision: Approve on a "leave" suggestion keeps the audio

<!-- decision
id: D-approve-leave-keeps-audio
status: accepted
date: 2026-11-24
decided-by: calebn
evidence:
- Owner: "do the best practice/UX"
enforced-by:
- gui/web/src/review/reviewQueueModel.test.ts::words a kept leave as left alone and any other kept as kept
-->

Approving a suggestion to leave a sound keeps the audio, the same as
Backspace.

## Transcript in DAW

### Decision: After a Script words cut, Tab steps to the next occurrence without extra after-cut seam chrome

<!-- decision
id: D-script-after-cut-tab-next-occurrence
status: accepted
date: 2026-12-03
decided-by: calebn
evidence:
- #3608 (2026-12-03): approved keeping the shipped after-cut next-occurrence Tab / Shift+Tab walk (`ScriptHost.aftercut.test.tsx`, `afterCutNav.test.ts`) and selection/focus at the cut seam without extra after-cut seam-caret chrome (click-to-place-caret is governed separately by `D-script-caret-click`)
enforced-by:
- gui/web/src/stage/edit/script/ScriptHost.aftercut.test.tsx::steps through the other occurrences and ends when none are left
- gui/web/src/stage/edit/script/ScriptHost.aftercut.test.tsx::goes back with Shift+Tab and wraps past the first
- gui/web/src/stage/edit/script/afterCutNav.test.ts::picks the next hit in script order, skipping cut words and words already cut away
-->

Word actions retain the exact source identity `(track_id, source_id, word_index)` through selection, presence, correction, ignore/restore and source-scoped timing. Two takes on the same lane may both have word zero at source time zero; actions on one take affect only that transcript. Ignore mutes audio at render without a cut; Fix text is text-only (audio and timing unchanged).

### Decision: Fixing script text starts only on purpose

<!-- decision
id: D-script-fix-text-explicit-entry
status: accepted
date: 2026-10-27
decided-by: calebn
evidence:
- #2294
- Owner approved the proposed defaults: "go"
enforced-by:
- gui/web/src/system/ScriptPane.gestures.test.tsx::F2 starts Fix text on the selection when the word is in it, else on that word, and is the pane's key
-->

Editing words in the script starts only with Enter, F2, or a double click or
tap. Typing alone never edits, so every letter stays a shortcut.

## Tighten review

Each pending edit carries a server `kind`; the Queue groups on `kind`, never on the reason text. `ProjectView.pending_edits[].join_risk` is the propose-time assessment (`:risky` / `:join_review`) — not a live `join_quality` sweep on every snapshot. Live scoring stays MCP `join_quality_tool`. See [gui-viewer.md § Find more and Cut all](gui-viewer.md#review-stage-find-more-and-cut-all).

### Decision: Needing review is not harshness, and groups can always be approved

<!-- decision
id: D-tighten-group-approve-any-quality
status: accepted
date: 2026-11-02
decided-by: calebn
evidence:
- #2575
- Owner: "we should always have the option to group approve, no matter the cut quality"
enforced-by:
- gui/web/src/review/reviewQueueModel.test.ts::batches the clean cuts of every kind in time order
- gui/web/src/stage/hosts/ReviewHost.test.tsx::offers Cut all for harsh, listen-one-by-one and join-risk fillers alike, and sends skip_unsure
-->

An edit that needs review is not the same as a harsh one. Group approval is
offered whatever the cut quality, because editing is non-destructive, and
clean low-risk edits can be approved in one step.

### Decision: Tighten edits are reviewed in the Review queue

<!-- decision
id: D-tighten-review-queue
status: accepted
date: 2026-11-05
decided-by: calebn
evidence:
- #2650
- #2279
- Owner: "Don't we want a way to review tightens?"
enforced-by:
- gui/web/src/review/ReviewStage.test.tsx::calls onHold once with the group count for Cut all N
- gui/web/src/review/ReviewQueue.test.tsx::filters by speaker only when two people have edits
-->

The Review queue has speaker filter chips, a low-risk batch approve and "Cut
all N" for a group, which is one Undo step.

### Decision: There is no "Just applied" list

<!-- decision
id: D-no-just-applied-list
status: accepted
date: 2026-11-05
decided-by: calebn
evidence:
- #2650
- Owner: "the history can serve that function"
manual-review: the reviewer of a Review queue change checks that no second list of applied edits is added
-->

History and each edit's Restore serve this need.

## Transcript find and replace

Find matches whole words, ignores the punctuation around them and keeps it unless the replacement brings its own. Case matching is off by default. Chinese, Japanese, Thai, Lao, Khmer and Burmese are written without spaces, so there a phrase is found in any run of whole words that reads the same. Search covers every stored source transcript, cut-away words included, except record-room words that no take plays ([recording-session.md](recording-session.md#clock-and-landing-on-the-timeline)). Regular expressions and partial-word replacement are not supported. Suppressed and ignored words are skipped and cannot bridge a phrase; the preview reports their count.

A replacement with a different word count shares the original words' time among the new words, and the preview marks each such match (`retimes_words`). **Replace** and **Replace all** are each one undo step. A preview that no longer matches the transcript changes nothing, including when a queued command is replayed.

## Wordbar source timing

**Hear** on the Wordbar auditions the raw recording, ignored words included, and creates no render or document edit.

A time that overlaps a neighboring word saves with a warning; the neighbor does not move.

A saved timing change marks that transcript user-edited and clears the word's timing-derived acoustic evidence. Automatic suppression is cleared with that evidence; locked and ignored words keep their choices.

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

### Decision: A trim made offline stays where you put it

<!-- decision
id: D-offline-trim-stays
status: accepted
date: 2026-11-24
decided-by: calebn
evidence:
- Owner: "do the best practice/UX"
enforced-by:
- gui/web/src/timeline/useClipEdgeHandles.queuedTrim.test.tsx::a trim that queues offline stays where the handle left it
-->

A clip trim made offline stays where the handle left it until it syncs.

### Decision: Crossfades keep one clock and show their real overlap

<!-- decision
id: D-crossfade-one-clock
status: accepted
date: 2026-11-30
decided-by: calebn
evidence:
- #1888
- #2014
- #4876
- #4885
- Owner: "It makes no sense to skip tracks with crossfades, those will be very common"
enforced-by:
- tests/test_timeline_render.py::test_a_400_ms_crossfade_join_keeps_the_stem_length
- tests/test_guest_proxy_mask.py::test_crossfade_keeps_the_audio_it_borrows_past_a_cut_edge
manual-review: a crossfade change is checked for a matching preview and export, overlapping waveforms, and no check that skips the track
-->

A crossfade moves no later clip; it borrows audio from past each clip edge.
The preview plays it as the export does, it draws as two overlapping
translucent waveforms, and checks never skip a track because it has one.

## Near-term non-goals

- Full OT/CRDT concurrent cut editing
- Pro Tools–class mixer rebuild
- One unique panel per MCP tool name

Guest/share agents use **capability-filtered remote MCP** and/or guest HTTP — same caps as that share’s human, not the full host editor MCP/CLI/skills surface. See [host-online-relay.md](host-online-relay.md) § Remote MCP.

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

Superseded on 2026-12-07 for Script cuts. This decision made every selected-track range Cut punch a hole in place. The owner approved that a Script cut ripples all tracks. What stays: a range target is sealed, Mute is local to the selected clip occurrences (for Script words on a speaker split, see below), and a Cut from the timeline range selection still punches a hole.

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
occurrences under it and seals on their media. A Script cut (selected words, of one speaker or several, or Find's **Cut all**) sends `EditSelectedRange` with `mode: ripple`. The decision is stored with `scope="session"`, so a proposal that a Commenter or an agent makes and the host later approves ripples as well. Applying it closes the span on every dialogue track, shortens the timeline and leaves a Seam, in one History step. A cut from the timeline range selection (`mode: gap`, the default) still punches holes in place, as does Script words of several speakers once the scope chip or the Range fields leave one of those speakers out (the chip's glyph shows which a Cut will do), and so does an older pending exact cut stored with `scope="selected_tracks"`. Mute adds silence only to the selected clip occurrences, except that muting Script words also silences what the other lanes of a speaker split play of them, never another speaker's words. Repeated copies of the same recording remain separate targets. A changed clip placement or media revision rejects the whole action and asks for reselection. A pending range moves with its audio when another edit ripples. The media seal covers every recording on a selected lane. A pending range is sealed again after every edit and pipeline step that left its own audio and recording as they were, so a pickup, a paste or a split elsewhere does not reject it. A selection that is not saved as a proposal yet can still need reselection when a recording is added to that lane.

Host and Editor Cut/Mute apply; Commenters create one pending action
(Suggest cut / Suggest mute). Offline guest range edits replay as proposals. A
guest MCP agent follows its share's role (Editor applies, Commenter proposes); host MCP
by default (`agent_review` `required`; the host switches it in Studio's Settings (AI assistants) or with `podcast episode set-agent-review --mode off|required`) agent edits wait for the host to approve (held or proposed, credited to the agent). Export is
host-only; exact approval/rejection needs the host or an Editor, through trusted adapters. Guest permissions follow [the share's capabilities](share-tokens.md#decision-guest-powers-follow-the-shares-capabilities). Manual ranges and exact-only approval do not require transcript
refinement; source and narrative workflows retain their existing gate.

Cut uses canonical microfades at new hole edges and preserves outer fades,
later placement, other copies and other lanes. One History Undo restores the
whole action. Bulk approval validates all exact targets against the starting
snapshot and composes effects per clip. Any stale target rejects the batch.
Fully removed lanes retain their timeline extent as silence.

### Implementation notes

Exact selected ranges use `edits/range_target.py` (the sealed target and its checks) and `edits/range_edits.py` (the edit). A media revision is the file's stat identity, except for an original with a bucket copy ([`podcast storage`](setup.md)): while it is freed, or while its bytes hash to the recorded sha256, the revision is that sha256, so a range selected while originals were freed stays current after they are restored. A file with other bytes, or one missing without being freed, makes the target stale. The first check of each such original in a process reads the whole file (about 1 s for a 1.4 GB WAV on a 4-core VM); later checks reuse the hash while the file's stat stamp is unchanged.

The renderer reads published clips and mute regions; a decision's `applied` label
cannot remove audio during rendering. Placement and archive integrity always apply. Only trusted interactive intent or the
logged `override_audio_checks` override bypasses acoustic edges and peers. A rejected cut publishes no render, export, source pool or history.

## Export an editable DAW session from Deliver

The experimental REAPER, AAF and SESX formats transfer editable clip placements and source audio. Every format leaves out the parts you muted, and words left out of the mix, by
splitting the clip there, so after a
speaker split each track holds only its own turns. The full recording stays in the
package, so you can drag a clip's edge out to bring a muted part back. Where the
format carries fades, two clips that crossfade overlap and each fades over the overlap, with
the recording beside the join, as in the show (a shorter fade where a speaker split hands over to
another track inside it); an AAF has them meet at the join. A mute or a
long fade that reaches into such an overlap shortens the fades there, which plays a decibel or
two louder than the show. A part that is
only turned down plays at full level, and room tone under a mute is left out.
ShareCut transcripts, comments, undo history, plugin settings and rendered
processing stay in ShareCut. Use the WAV in **Episode file** to keep the sound
of the rendered mix. The synthetic RPP opened, edited and
played in REAPER 7.86 on Linux. An independent reader checked
the SESX, and a native Audition check remains outstanding.

Packages can be created only on a Linux or macOS host, and AAF also needs the `aaf` extra ([setup.md](setup.md)); Deliver shows why a format is unavailable.
Only the host can start the job or access DAW packages.
Guest links never list these archives.

## Experimental editable REAPER export

The REAPER export copies complete uncompressed WAVs and
converts other sources to WAV, as long as the file says it is: a compressed file can hold a
few milliseconds more or less.

The editable package omits transcripts, comments, undo history, plugin and
effect settings, and render-only features such as room tone and ranges turned down in
place. A track's volume points, the music's dips under speech included, become its volume
envelope (`VOLENV2`), beside the fader; how REAPER plays it back hasn't been checked in the app.

The exporter carries fade lengths using linear curves. Nonlinear fade shapes
and rendered mix parity are outside this experimental export. Use Sharecut's rendered WAV
exports when you need the rendered sound.

## Experimental editable AAF export

16-bit and 24-bit PCM RIFF WAV files are embedded without changing their PCM
samples. Other supported audio is converted to 24-bit PCM at its original sample
rate and channel count. This conversion can reduce precision or clip values
outside the 24-bit integer range.

A clip with a clock-drift rate (`drift_ppm != 0`) is explicitly refused
(`aaf_export_drift`).

The AAF omits clip fades and gains, track gain, volume points and mute, effects, transcripts,
comments, history, and rendered-only processing. Fades are not baked into the
source audio. The AAF is an editable transfer of timeline geometry and source
audio, not the rendered mix; use ShareCut's rendered WAV export when you need the
saved mix. The corrected ShareCut CLI fixture was imported, edited, saved, and
played in Logic Pro 12.4 on macOS 26.7.1 and Ardour 8.12 on Debian 13.7 arm64. These checks establish interoperability for
that synthetic fixture and those versions only. Pro Tools and Audition remain
unverified.

The local LibAAF interop check is described in the docstring of `tests/test_aaf_export.py`.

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

A clip-drift rate exports as a varispeed `<clipStretch>`. Drift rates outside Audition's
supported `[0.01, 100]` `stretchRatio` range (or non-finite / non-positive rates)
are explicitly refused (`sesx_export_drift`). Fade playback and varispeed
resampling have not yet been validated in Audition (`#5893`). The exporter refuses
nonlinear fades. Track and clip gain, volume points, track mute, effects, transcripts, comments,
history, and rendered-only processing are omitted. The SESX path spelling and
native media relinking, open, edit, playback, and save behavior remain
unverified; this is an experimental editable geometry transfer, not rendered
mix parity. Use ShareCut's rendered WAV exports when you need the saved mix.

The native Audition test procedure (`#5893`) is in the docstring of `tests/test_sesx_export.py`.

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

## Related docs

- [gui-integration.md](gui-integration.md) — viewer layout, APIs, poll reload
- [session-sync.md](session-sync.md) — transport vs document planes
- [host-online-relay.md](host-online-relay.md) — share tokens + remote MCP
- [history.md](history.md) — undo snapshots
- [episode-format-v2.md](episode-format-v2.md) — `edit_decisions`, `edit_log`, clips, mix
- [inaudible-cuts.md](inaudible-cuts.md) / [filler-cut-quality.md](filler-cut-quality.md) — boundary and join quality
- [nl-editing.md](nl-editing.md) — agent NL cut workflows
