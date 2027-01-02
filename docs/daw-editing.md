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

Comments on a moved clip go with it, and so does a social clip whose speaker's audio is all in the clips that moved. On another person's lane a clip keeps its words, clip gain (`clip.gain_db`), user-drawn volume points over the clip (generated `mix:` auto-fades and `duck:` / `mix:duck:` speech-ducking dips stay behind), and the cleaned (de-bled) recording of the lane it was recorded on, while taking the target lane's staging gain (`gain_db`), track fader (`fader_db`, combined as `output_gain_db`), and effects; a lane whose last clip leaves is silent.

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

A new episode offers the show kit in one tap, and recurring segments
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

## Tighten review

Each pending edit carries a server `kind`; the Queue groups on `kind`, never on the reason text. `ProjectView.pending_edits[].join_risk` is the propose-time assessment (`:risky` / `:join_review`) — not a live `join_quality` sweep on every snapshot. Live scoring stays MCP `join_quality_tool`. See [gui-viewer.md § Find more and Cut all](gui-viewer.md#review-stage-find-more-and-cut-all).

### Decision: Tighten edits are reviewed in the Review queue, with group approval at any quality

<!-- decision
id: D-tighten-review-queue
status: accepted
date: 2026-11-05
decided-by: calebn
evidence:
- #2650
- #2279
- Owner: "Don't we want a way to review tightens?"
- #2575
- Owner: "we should always have the option to group approve, no matter the cut quality"
- decided 2026-11-02: tighten group approve any quality
- Owner: "the history can serve that function"
enforced-by:
- gui/web/src/review/ReviewStage.test.tsx::calls onHold once with the group count for Cut all N
- gui/web/src/review/ReviewQueue.test.tsx::filters by speaker only when two people have edits
- gui/web/src/review/reviewQueueModel.test.ts::batches the clean cuts of every kind in time order
- gui/web/src/stage/hosts/ReviewHost.test.tsx::offers Cut all for harsh, listen-one-by-one and join-risk fillers alike, and sends skip_unsure
manual-review: the reviewer of a Review queue change checks that no second list of applied edits is added
-->

The Review queue has speaker filter chips, a low-risk batch approve and "Cut
all N" for a group, which is one Undo step. An edit that needs review is not
the same as a harsh one: group approval is offered whatever the cut quality,
because editing is non-destructive. There is no "Just applied" list; History and
each edit's Restore serve that need.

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
[D-manual-cut-intent](filler-cut-quality.md#decision-manual-cut-intent-bypasses-acoustic-vetoes):
trusted interactive gestures and explicit human approval bypass acoustic vetoes (including peer speech),
while programmatic calls (`agent`, `cli`, guest MCP) retain acoustic checks; both paths retain structural checks.

Trim, delete, cut and paste take `mode` (`EditMode`, `ripple` | `gap`) on
`TrimClipEdge`, `DeleteClip`, `CutRange`, and `PasteSegment`.

- **Ripple** closes or opens time across every track `edits/ripple.py` `ripple_track_ids` names: all dialogue tracks, inserted-segment lanes sitting between dialogue ([what stays put](segments.md#insert)), and the edited track. Ripple front-edge (`in`) trims keep `timeline_start` fixed and shift followers; on moving-edge lanes (edited track plus peer edges within 1 ms — which selects moving peer lanes, not follower membership), whole followers (`start >= old_end - 1 ns`, or `start > old_start + 1 ns` and `end > old_end + 1 ns`) shift while preserving source range, clip ID, and audio metadata, whereas nested clips, equal-start overlays, predecessors, and clips ending at the anchor edge stay put; non-edge lanes time-splice (or insert silence when extending). Any candidate moving a non-negative follower below zero (>1 ns) atomically refuses the whole trim with `ripple_before_zero` without altering source audio, project state, history, or the document journal; drag and held-key previews keep the last valid value and show the error.
- **Edit basis:** writers read `projectEditBasis()` (the displayed project) before transforming or capturing rollback inputs. Timeline trim and fade handles validate each step against that basis before publishing gesture-local drafts, rolls recheck captured join partners after loading boundary context, and republishing the same project is a no-op.
- **Gap** moves nothing else: a gap `in`-trim moves `timeline_start` and stops at the neighboring clip, a gap delete or cut leaves silence on the edited tracks, and a gap paste replaces the pasted span in place on the named dialogue, music, or sfx tracks.

Every rippling edit builds a `RippleRemoval` (`spans` plus unmerged per-track `TrackExtent` selections) and finishes on a private copy before `cut_safety._peer_policy` combines mapped-lane evidence with removed-unselected speech: unsuppressed, unignored transcript words whose own track sounds within `JoinSpeechConfig.speech_dynamic_db` (25 dB) of the word's loudest frame (`speech_energy_guard.speech_words_in` / `word_voice_sounds_in`; unreadable audio falls back to voice), or `tighten.speech_energy_guard` (`measure_peer_speech`) own-sound windows where no words exist; room tone and suppressed bleed words supply no evidence.

Programmatic calls hold on peer speech or failed/unreadable acoustic assessment (confirm with `override_audio_checks=true` or `--override-audio-checks`); generated suggestions with peer speech remain `review_required` session-ripple proposals rather than one-track punches. Trusted manual gestures and interactive Approve bypass acoustic vetoes and archive `cut_speech` (`CutIntent.HUMAN_BOUNDARIES` / `INTERACTIVE_COMMAND`), while placement, exact targets, pad hulls, finite bounds, and receipt integrity still apply in one History Undo step. Ordinary selected batch approvals are atomic, as are dependent partial batches; in batch approvals, `also_chosen` includes only settled survivors and discards held copies' provisional effects, while explicit partial application reports each held edit and keeps it pending. Studio sends `ripple` for trims and ripple delete and `gap` for Delete with no second confirmation prompt; structural refusals remain errors.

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

A range target is a timeline footprint plus explicit lanes, sealed to the clip occurrences and lane recordings underneath. Script cuts (selected words or Find's **Cut all**) send `EditSelectedRange` with `mode: ripple` and store `scope="session"`, so approving a Commenter or agent proposal ripples all dialogue tracks, shortens the timeline, and leaves a Seam in one History step. Timeline range cuts (`mode: gap`, default), multi-speaker Script selections whose scope chip omits a speaker, and legacy `scope="selected_tracks"` proposals punch holes in place with canonical microfades while preserving outer fades, later placement, other copies, and other lanes.

Mute adds silence only to selected clip occurrences, except muting Script words also silences sibling speaker-split lanes for those words (never another speaker). Repeated copies of a recording remain separate targets; a changed clip placement or media revision rejects the whole batch and asks for reselection. Pending ranges shift with their audio across ripples and re-seal after edits or pipeline steps that leave their own audio and recording unchanged, whereas an unsaved lane selection still requires reselection when a recording is added to that lane.

Host and Editor Cut/Mute apply immediately in one History Undo step, and bulk exact approval validates all targets against the starting snapshot and composes effects per clip (any stale target rejects the batch). Commenters propose (`Suggest cut` / `Suggest mute`), and offline guest range edits replay as proposals. Guest MCP agents follow their share's role (`Editor` applies, `Commenter` proposes), while host MCP edits wait for review by default (`agent_review` `required`; toggled in Studio Settings under AI assistants or via `podcast episode set-agent-review --mode off|required`; see [share-tokens.md](share-tokens.md#decision-guest-powers-follow-the-shares-capabilities)). Export is host-only; exact approval/rejection needs the host or an Editor through trusted adapters. Manual ranges and exact-only approval bypass the transcript-refinement gate, while source and narrative workflows keep it. Fully removed lanes retain their timeline extent as silence.

### Implementation notes

`edits/range_target.py` owns the sealed target and checks; `edits/range_edits.py` owns the mutation. A media revision is the file's stat identity—or, for an original with a bucket copy ([`podcast storage`](setup.md)), `sha256:<digest>` while freed or matching that hash—so freed and restored originals keep one seal, while changed bytes or unfreed missing files invalidate the target.

The renderer reads published clips and mute regions (never a decision's `applied` label). Placement and archive integrity always apply; only trusted interactive intent or `override_audio_checks` bypasses acoustic checks, and a rejected cut publishes no render, export, source pool, or history.

## Export an editable DAW session from Deliver

The experimental REAPER (`RPP`), `AAF`, and `SESX` formats export editable clip placements and source audio, splitting clips around muted spans and words left out of the mix while keeping full recordings in the package so edges can be dragged back out. Every format omits transcripts, comments, undo history, effects/plugins, and rendered-only processing (room tone under mutes, in-place volume reductions); use the WAV in **Episode file** for rendered mix parity.

Where a format carries fades, crossfading clips overlap and fade over the join (shorter fades inside speaker-split handovers; AAF clips instead abut at the join), and a mute or long fade reaching into an overlap shortens the overlap fades there (playing 1–2 dB louder than the show). Packages build only on Linux or macOS (`owned_stage_supported()`), `AAF` also requires the `aaf` extra ([setup.md](setup.md)), and exports are host-only (hidden from guest links).

## Experimental editable REAPER export

The REAPER exporter copies uncompressed WAVs and converts other sources to WAV (compressed sources can vary by a few milliseconds). It keeps track mute (`MUTESOLO`), track gain (`output_gain_db`) and clip gain (`item.gain_db`) as `VOLPAN`, clip clock-drift varispeed (`item.playrate != 1`) as `PLAYRATE` without pitch preservation, volume points—including speech-ducking dips—as `VOLENV2`, and linear fade lengths (nonlinear curves are omitted). Verified in REAPER 7.86 on Linux with a synthetic RPP; `VOLENV2` playback has not been checked in the app.

## Experimental editable AAF export

16-bit and 24-bit PCM RIFF WAVs embed byte-for-byte; other supported audio converts to 24-bit PCM at its native sample rate and channel count (which can clip or quantize outside 24-bit integer range). Clips with clock drift (`drift_ppm != 0`) are refused (`aaf_export_drift`), and track/clip gain, volume points, track mute, and clip fades are omitted. Verified by importing, editing, saving, and playing the CLI fixture in Logic Pro 12.4 (macOS 26.7.1) and Ardour 8.12 (Debian 13.7 arm64) plus LibAAF checks (`tests/test_aaf_export.py`); Pro Tools and Audition remain unverified.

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

Clip clock drift exports as varispeed `<clipStretch>`, refusing non-finite/non-positive or out-of-range `[0.01, 100]` `stretchRatio` values (`sesx_export_drift`). Nonlinear fades are refused, and track/clip gain, volume points, and track mute are omitted. Only an independent parser has checked SESX (`tests/test_sesx_export.py`); native Adobe Audition open/relink/fade/varispeed/save behavior remains unverified (`#5893`).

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
