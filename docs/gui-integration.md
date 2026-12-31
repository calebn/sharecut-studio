# GUI integration

Guide for building a desktop or web editor on top of Podcast MCP services and MCP tools.

## Architecture

- **State:** `episode.sharecut` is the source of truth for clips, pending edits, FX chains, and `editorial.edit_log`.
- **Mutations:** Route all timeline changes through `EditService` / MCP tools or typed document commands (`POST /api/document/command` — never bare domain calls). Each mutation creates history snapshots. On the web client, `api.ts` exposes `submitDocumentCommand`; `services/commandQueue.ts` persists and orders host/guest edits, handles replay and conflicts, and applies successful results only for the active project. `api/documentTransport.ts` posts the command to the host or guest endpoint.
- **ShareCut Studio today:** comments (incl. Ask threads on pending edits), pipeline, History Undo/Redo, pending Cut/Keep (the Action bar says Approve/Reject for a split, a mute or a proposal; incl. Review Queue Cut all + tighten hits (grouped by the server `kind`; reasons `filler:`/`pause:`/`repetition:`/`restart:`) with Find more at the saved intensity (pipeline `analyze_fillers_pauses` only)), pending nudge, Hear before/Hear after audition (Current/Suggested/A/B footer on a sheet with no Action bar), applied source MUTE Restore and Open History for cuts, clip fades / join mode, Track FX bypass, Transcript Edit-mode correct/suppress/ignore, chapter/social marker CRUD, blade/delete, project/track/audio ingest via document commands, host **Menu → Share…** (live links, mint, revoke), the host **Record** stage (lobby/consent/Start + full-quality recording + mix-minus), and host **Menu → Connect agent…** (local Streamable HTTP MCP URL) — [daw-editing.md](daw-editing.md), [share-tokens.md](share-tokens.md), [recording-session.md](recording-session.md).
- **Host MCP (local Streamable HTTP):** `gui/host_mcp.py` mounts the same `MCPServer` as stdio at `http://127.0.0.1:8765/mcp` (official `mcp` SDK). Tools apply to the open episode (`app.state.served_project`). See § Local host MCP.
- **Remote MCP (share tokens):** `gui/routes/remote_mcp.py` + `services/remote_mcp/` — capability-scoped guest tools over JSON-RPC; mutations still go through `ShareService` / `DocumentSyncService` (no forked domain logic). See [host-online-relay.md](host-online-relay.md) § Remote MCP.
- **Audio:** Rendered stems and premix live under `artifacts/`; undo restores project JSON only — call `render_preview` or, as the host, `history_undo(rerender=true)` after undo (an agent cannot undo by default; at `agent_review: off` it may undo only its own head step).

## Clocks

| Clock | Use for | Tools |
|-------|---------|-------|
| **Source** | Cut decisions, transcript words | `cut_*`, `search_transcript` `start`/`end` |
| **Timeline** | Play, chapters, ripple by time | `play_audio_tool`, `play_compose_tool`, `ripple_delete_tool`, `list_applied_edits_tool`, `update_chapter_tool` (rename or retime a chapter by title) |

`search_transcript_tool` returns both clocks on each match.

### Ripple trim previews

`gui/web/src/utils/ripplePreview.ts` mirrors `edits/ripple.py` for trim drafts
and drag arrows. An edge-moving lane identifies one anchor and classifies each
whole follower against that anchor's original bounds. The edited lane and a lane
with a moving peer use the same rule. A lane without a moving edge uses the
existing time-splice preview. The shared cases in
`contracts/ripple-scope.json` check saved geometry, clip and recording identity,
source ranges, arrows, cuts, and atomic refusal in Python and Vitest.
The geometry constants both sides share (minimum clip span, time epsilon, join
gap tolerance, split micro fade, ripple edge epsilon) sit in the `constants` block of
`contracts/trim-edge-limits.json`, `join-length-limits.json` and
`ripple-scope.json`. Python reads them through `util/contracts.py`; the GUI reads
`gui/web/src/types/limits.generated.ts`, written by
`scripts/export_limit_contracts.py` (`make schema-export`).
The same file carries the render plan's format name and semantics revision from
`contracts/video-plan.json`, which `gui/web/src/video/renderPlan.ts` checks
before it reads a plan.
A trim that newly moves a whole follower below timeline zero by more than 1 ns
raises `ripple_before_zero` before any lane changes. This preserves the rendered
source clock without cutting source audio or clamping one follower. Drag,
keyboard, and nudge candidates validate through the same client draft
operation before publication. Invalid input shows the existing error feedback
and keeps the last valid draft and arrows. Release saves only that accepted
value. `ripple-overlap-proof.spec.ts` checks the built GUI's large-overlap refusal,
last-valid save, and Undo on edited and moving-peer lanes, alongside the 0.4 ms
preview/save regression.

## Undo / history

- Interactive edits: two snapshots per action (`before …` / `after …`).
- `history_list` returns flat `entries` plus grouped `groups` for mutation pairs. Each says which `agent` made it, and for a step made through a share link which `guest`.
- `history_diff_tool` / `podcast history diff` — structured clip/decision/mix delta between indices.
- `history_restore_tool` / `podcast history restore` — go back to a step or a saved snapshot as one new undoable step (Studio: press a History row, then **Go back to this**). Render the preview afterwards; there is no `rerender` option.
- `history_snapshot_save_tool` / `podcast history snapshot save` — name the current state; snapshots add no step and survive tail cuts.
- A history snapshot names the transcript words by reference (`objects/<sha256>`, see [history.md](history.md)), so an edit adds kilobytes, not a copy of the words.
- Pipeline steps record one snapshot per changed editable state (`after {step}`). Progress alone adds no History row. The shared comparison ignores `render_last_completed_step`; snapshots still store that cursor for undo and redo.
- Studio Undo and Redo use the [project-opening history policy](history.md#decision-history-intents-belong-to-a-project-opening). They require a connection and supported browser ownership, never replay, and wait behind active history moves across tabs.
- **ShareCut Studio History tab:** Undo / Redo buttons call document commands `UndoHistory` / `RedoHistory` → `HistoryService` (same as MCP/CLI). Applied snapshots carry `history.groups` so the list stays current after targeted TRACKS/COMMENTS patches. With `rerender: true`, a failed render or a merge clash after the move is saved answers **409** (`conflict: true`; a WS `Error`) with the message that says to re-render the preview instead of repeating the move.

After undo, check `render_status_tool` — `needs_rerender` when stems or premix are stale; only stems whose track the undo changed go stale, a mix-only undo stales just the premix.

The `PasteSegment` command creates one Undo step per paste. Its gap mode accepts
dialogue, music and sound-effect clips and overwrites time on the named tracks. Its ripple mode
makes room for speakers, and for the music and effects pasted with them. Studio copies selected
words with the speakers' clips only, as Duplicate does, takes the tracks in scope when a range is
cut, and pastes a music or effect clip on its own over the playhead (gap).

## Applied-edit provenance

Committed cuts are archived in `editorial.edit_log` (not deleted with `edit_decisions`).

- `list_applied_edits_tool` / `podcast edit list-applied` — filter by track or timeline window.
- Each record includes `reason`, source/timeline ranges, and tool `params`.
- `ripple_delete_clips` / `delete_clips` records carry no clip ranges after the clips are gone, so they store `params.cut_spans` (`{track_id: [[start, end], ...]}`, timeline seconds) for `edit_impact_report`.

## Read APIs for inspectors

| API | Purpose |
|-----|---------|
| `list_clips_tool` | Full clip rows incl. `join_in_mode`, `source_id`, required `source_duration_sec` (`number | null`) and `recording_key` (`string | null`) for the clip's own recording, which the DAW's `trim_edge_limits` mirror stops at (`recording_key` is an opaque identity, `rec_` plus a hash, shared by clips that play the same file; it names no file, so a share guest learns no file name), `origin_track_id` and the effective join render (`join_left_clip_id`, `join_render_mode`, `join_crossfade_ms`, `join_crossfade_blocked`, `join_borrow_sec` while the join blends; computed by the same functions render uses). A clip with a timing map (`Clip.timing`) also carries `timing_steps` (count) and `timing_summary` (`N corrections, largest X ms`, or `1 correction`); untimed rows have neither key. The host's project view and clip patches pass `include_timing_steps=True`, adding `timing` (`steps[{at, delta_sec}]` in source seconds, `method`, `micro_fade_ms`, and `drift_ppm` when the recorder's clock drifted (#5589), so each source second lasts `1 + drift_ppm / 1e6` timeline seconds; no quiet spans or evidence), which a plain `list_clips` call leaves out (it still gets the count and summary); a share guest's view carries it too, since the browser preview expands the steps into pieces. Those views also add `range_seal`, a hash that a selected range sends for the clip fields it leaves out (`edits/clip_range_seal.py`), on a clip that has any. The web app ports the pieces and the source/timeline maps in `utils/clipTiming.ts` (the inspector shows the server's `timing_summary`), pinned to `tests/fixtures/timing_map/cases.json` shared with `tests/test_clip_timing.py` |
| `list_edit_decisions_tool` / `podcast edit list --pending` | Pending cuts, each with `kind`, `sound_kind`, `label` and `suggested_action` (see [Pending edit `kind`](#pending-edit-kind)) |
| `list_applied_edits_tool` | Committed cut provenance |
| `edit_impact_report_tool` | Net seconds shortened (cut span minus the kept `replace_gap_sec` pad, clamped at 0; once per cut, per track in `by_track_sec`) and applied-edit count, from approved edits in `editorial.edit_log` plus any applied decisions still in `edit_decisions`; mutes and cuts that leave a gap count as applied but remove no time, and an accepted re-recorded line removes only what it is shorter by; segment `start`/`end` stay the gross span |
| `render_status_tool` | Stem freshness, premix, reconciliation stale, `auto`, and `pending` (true only inside the Studio process; stdio MCP and the CLI read false) |
| `reconciliation_status_tool` | Transcript/audio drift flag |
| `GET /api/project/topology?path=&start=&end=` | Host-only (`_HOST_GATE`, no guest twin) thin adapter over `TrackTopologyService.report` returning `TrackTopologyReport` (`api.generated.ts` / `ApiRouteResponses`); optional `start`/`end` timeline seconds, HTTP 400 (`invalid_arguments`, `topology_invalid`, `invalid_audio`) / 404 (`audio_file_missing`). Findings carry timeline `preview.clips[]` on `preview.track_id`; GUI playback reuses existing `POST /api/range-audio` or `GET /api/audio` endpoints rather than adding a new audio route |

Mutation tools return **JSON** with `operation`, echoed input params, and summary fields (`clip_count`, `affected_tracks`, …).

### Pending edit `kind`

Every `pending_edits[]` row in the ProjectView carries `kind`, the Review queue group, and `sound_kind`, the raw detector kind behind it. Both come from one table in `edits/cut_policy.py`, read through `review_fields(reason)`, which also gives `label` and `suggested_action`, so the web groups on the field and never parses `reason`. `propose_edits`, `list_edit_decisions_tool` and `podcast edit list` rows carry the same four fields.

A pending row of type `command` is a held agent command (#3125): it sits in the `proposal` kind, its `label` is the command's summary, and it adds `command_type`, `overrides_audio_checks` and `changes_since` (edits since the proposal; previews, comments, saved snapshots and the hold itself excluded). `changes_since` is `null` when the base step is pruned or undone past; the card then says the episode changed without a count. A guest's projection and deltas drop every row of type `command` and every row authored `agent:<slug>`, so a guest never sees one, and a guest decide that names one answers `host_decides_agent_proposals`.

`ProjectView.session_suggestions[]` lists the staged record sessions (insert or replace targets) still waiting for a decision: only `status == "pending"` rows, each as `{id, kind, session_id, session_number, at_sec, from_sec, to_sec, track_ids, take_count, take_indexes, selected_take}` (`gui/mapper.session_suggestions_for_view`); `take_indexes` is the sorted distinct `take_index` set (the takes Accept and `SelectSessionTake` validate against) and `take_count` is its length, not the number of staged segments. It is the host's view only: `sanitize_guest_project_view` strips it from every share-guest payload and patch. The host decides one with the document commands `AcceptSessionSuggestion {suggestion_id, take_index?, override_audio_checks?}`, `SkipSessionSuggestion {suggestion_id}` and `SelectSessionTake {suggestion_id, take_index}` (host only, one undo step each, `api/documentEdits.ts`); a held replace comes back as `needs_confirmation` in the accept reply instead of an error. The field is optional in `types/project.ts`.

`ProjectView.video` is the camera Program, `null` on an audio-only project and host only: `sanitize_guest_project_view` strips it from every share-guest payload and patch, and the assembler builds it for the host audience alone. It is one `ProgramView` that `program_view(project)` builds for the GUI, `video_program_tool` and `podcast video program show` alike: `mode`, `director`, `switch_count`, `summary`, `cameras[]` (`id`, `label`, `follows_track_id`, `wide`, `synced`, `framing`, in the order keys 1 to 9 index), `shots[]` (`id`, `start`, `end`, `cam`, `also`, `layout`, `source`, `reviewed`, `reason`, `locked_by`, `held_by_comment`, `framing`, one box per aspect), `overlays[]` (`id`, `kind`, `label`, `start`, `end`, `row`, `source_start`, what the timeline draws), `unreviewed_ids`, `captions` and `outputs`. `locked_by` is the server's word for a pin, review or open comment, so the client never re-derives it, and `held_by_comment` is the id of the first open comment over the shot, which the Shot inspector names and opens. The Program commands project through `?phase=program`, a patch holding `video` and nothing else, and the `comments` snapshot carries `patch.video` on a project with cameras, because an open comment locks a shot. Shots travel in a delta as the keyed `program_shots` collection, so one pin is one small `rows` operation. `types/documentCommands.generated.ts` also holds a payload type for every command and `DocumentCommandPayloads`, emitted by `scripts/export_project_types.py`; `video/programPayloads.ts` narrows the Program ones (non-empty id lists, the unpin range or ids union). The Video studio Program panel and the Program bar render `ProjectView.video` and keep only transient state in the `programSession` slice of the DAW store (the live pin, the preview camera, the grid cycle, the review cursor, the in-flight send and whether the Video studio is open); the selected shot or overlay is a `Selection` of kind `shot` or `overlay`, local to the client and not on the wire; the Program keys are global keymap rows; the dismissed Direct the show card stays device-local by path; it sends `SetProgramMode`, `PinShot`, `SetShotAngle`, `UnpinShots` and `MarkShotsReviewed` through `submitDocumentCommand`, reads each reply's `changed`, `summary`, `still_locked`, `queued` and `history_head_id` (the Undo target), and waits for the next `PROGRAM` patch to show the result. A pin from the panel may omit `end`, and a paused key sends it that way: the server pins from the playhead to the next cut. `MarkShotsReviewed` from **Mark all reviewed** carries no ids. The five overlay commands also project through `?phase=program`. `overlays[]` has only what the timeline draws; the Overlays panel, which needs their text, files and crops, sends the commands through `video/overlayCommands.ts` and reads `GET /api/video/overlays` again after each send and whenever `history.head_id` moves.

### Unsure words

One server-owned line decides which transcript words are unsure: the config key `analysis.unsure_word_confidence` (default 0.7, `.agents/defaults/pipeline.yaml`; a word below it that is neither suppressed nor muted). `config.defaults.unsure_word_confidence` reads it and `edits/unsure_words.is_unsure_word` applies it, so the mapped `unsure` flag, `low_confidence_words_tool` / `podcast transcript review`, the refine brief's `low_confidence_open_words`, the refine status route's `low_confidence_words` and the bulk-approve guard below always agree. The Studio client reads the flag (`transcript/lowConfidence.ts`) for the walkthrough, the word inspector, Deliver's count and Review, so a suppressed word or a configured threshold follows the server.

Review lists every unsure word as its own item, whether or not the transcript check is open, once per `(track_id, source_id, word_index)`. Looks right on a word is `CorrectTranscriptWord` with the same text, which stores confidence 1.0, sets `user_edited` and records the writer in the word's `text_source` (`person` for the host and guests, `agent` for an agent), so an automatic pass never rewrites it; Fix text sends the new text. The decision that closes the last listed word then calls the mark-checked route, so a failed correction never marks the check. A Fix whose text changed re-marks a done check and re-waives a waived one, because the fingerprint is the word text.

- **Per word.** A listed word carries an `unsure` flag next to `confidence` except for a Viewer (below) (the app holds it as `transcript.utterances[].words[].unsure`; see [Words on the wire](gui-viewer.md#words-on-the-wire)). Commenter and Editor words (`GuestWords.SELECTABLE`) carry `unsure` and `confidence`; a Viewer's (`GuestWords.READING`) do not. A guest's pending rows keep `unsure_words` only for `SELECTABLE` (`guest_selects_transcript_words`); otherwise the sanitizer drops the list and keeps `unsure_count`; they see it, and the host-only mark-checked route (above) is the only way to record "checked".
- **Per pending cut.** Every `pending_edits[]` row carries `unsure_words` (`[{track_id, source_id, word_index, text, confidence}]`, in word order) and `unsure_count` (`len`). They list the unsure words whose span overlaps the cut's source range (half-open, a zero-length word padded like the transcript view); `TranscriptService.unsure_words_for` builds them from one index per transcript, so the cost is linear in the words plus a lookup per cut. A cut on the timeline clock (a blade or an exact range) names no transcript words and carries `[]` / `0`. Both fields are optional in `types/project.ts`, like `why`.
- **Bulk guard.** `ApproveEdits` takes `skip_unsure` (default `false`). When true, a pending cut that covers an unsure word is not applied: it stays pending and comes back in `held` as `{id, label, reason: "unsure_word"}` (the same reply shape as an acoustic hold, so `approved_ids`, `held` and the toast need no new path); every other edit applies as one history entry, and when nothing is left to apply nothing is saved and no history step is added. The server reads the saved words at approval time (under the project lock), never a list from the client, so a stale card that showed a clean cut cannot cut an unsure word in bulk. Bulk verbs send it or imply it: `podcast edit approve --all` and a guest's multi-edit approve. The Studio client sends it for the Review Queue's Cut all; approving one cut by name does not, so "Cut it anyway" on a single card still cuts. A guest's `ApproveEdits` of more than one edit in one request is always guarded whatever the payload says (`document_sync/policy.must_skip_unsure`); an Editor guest can still cut an unsure word by approving that cut on its own, like the host. `skip_unsure` without `hold_blocked` still reports `held`.

  `ApplySuggestedActions` takes the same `skip_unsure` (default `false`, `ApplySuggestedActionsPayload`). When true, a `cut` or `shorten` over an unsure word is not applied: it stays pending and its id comes back in the reply's existing `held` list and in `held_unsure` (the ids held for this reason, a subset of `held`; `summary` counts them, "2 still pending (1 over an unsure word)"), the other sounds, including lowers and leaves, apply as one history step, and when every cut is held nothing is saved and no history step is added. The reply has no `{id, label, reason}` rows here: that call has always reported held sounds as ids, and the label of a pending cut is in the `pending_edits` row. Same rule as above: the server reads the saved words under the project lock, never a client list. `podcast edit apply-suggested` sends it for the all-suggested path and for several ids (not on revise); naming one id applies that cut, and a revise never sets it. Every guest `ApplySuggestedActions` is forced guarded, one id or many, whatever the payload says (`document_sync/policy.must_skip_unsure_suggested`); a guest who wants one such cut approves it on its own with `ApproveEdits` (an Editor may). The Studio client does not send `skip_unsure` for Apply suggested actions (the Review Queue's one-at-a-time Lower sends one id); its Cut all sends it on `ApproveEdits`. `apply_edit_plan` is not guarded: it is the host MCP tool `apply_edit_plan_tool` submitting the `ApplyEditPlan` document command, which only the Editor role holds (Commenters and Viewers get `share_capability_required`), and the guest MCP allowlist (`remote_mcp/allowlist.py`) offers no tool of that name (`tests/test_apply_suggested_unsure.py` pins both).

| `kind` | `sound_kind` values |
|--------|---------------------|
| `filler` | `filler` |
| `pause` | `pause` |
| `repeat` | `repetition` |
| `false-start` | `restart` |
| `sound` | `acoustic`, `laugh`, `possible_word` |
| `proposal` | `null` (`add_chapter`, `apply_ducking`, `set_envelope` proposals from `services/document/pending_mapper.py`) |
| `other` | `null` (missing or unrecognized reason) |

`types/project.ts` types the union as `PendingKind`. The Review stage maps `PendingKind` to its `DecisionKind` vocabulary (`proposal` maps to the non-bulk `Proposals` group with `Approve` / `Reject` and `0` saved seconds). Every row of the sound table in `cut_policy.py` has a reason code that produces it, so `sound_kind` is one of `filler`, `pause`, `repetition`, `restart`, `acoustic`, `laugh` or `possible_word`.

### Timeline-clock pending proposals (`add_chapter`, `apply_ducking`, `set_envelope`)

`services/document/pending_mapper.py::map_pending_edits_to_timeline` (re-exported by `services/document`, `gui/mapper.py`, and `gui/__init__.py`) maps timeline-clock proposal operations without source-clock bounds (`source_start: null`, `source_end: null`, `source_start_timeline: null`, `source_end_timeline: null`, `timebase: "timeline"`, `mappable: true`, `kind: "proposal"`, `suggested_action: null`) and attaches proposal metadata onto each `PendingEditView` row:

- `add_chapter`: `track_id: ""`, `track_ids: []`, `label: "Chapter"`, `chapter_title`, `chapter_url`.
- `apply_ducking`: `track_ids` (from `decision.track_ids` / `target_track_ids` / `proposal.track_ids`), `track_id: track_ids[0] ?? ""`, `label: "Music ducking"`, `ducking_depth_db`, `ducking_region_count`, `point_count`.
- `set_envelope`: `track_id`, `track_ids: [track_id]`, `label: "Volume envelope"`, `point_count`.

Studio renders these rows as read-only timeline overlays (for track-scoped proposals) and non-retimeable `PendingEditBody` / Review Queue `Proposals` cards with `Approve` / `Reject`.

### A/B audition window (pending preview)

The Studio plays the A and B sides separately from the Action bar (Hear before, Hear after) and, on a sheet with no bar, from the footer's Current / Suggested / A/B; the one-press A/B render is the footer's, the Review Queue's, the CLI's and MCP's.

The host also prepares raw-recording level profiles independently of pending edits. While a project is open, after three idle seconds, `useLevelProfileWarm` posts `/api/document/level-profile/warm?path` with a dialogue track ID, one exact sample rate (16 or 8 kHz), and a request UUID. It sends one unit at a time and stops scheduling while playback, source preview, recording or pipeline/activity jobs are active, or the project closes. The host requests cancellation of the matching active UUID through `/api/document/level-profile/cancel?path` on Pause, foreground activity, or a project or source change. On desktop, an unshared cold decoder can stop and returns `cancelled`; an already-shared decode or an in-process native decoder finishes its unit. No partial PCM or profile is kept. The client waits for the warm response before starting another unit; a cancelled check does not count as complete or consume retries. A changed media hint (path or range media seal) schedules a fresh unit; the backend checks the actual file revision at measurement time. The host route takes a workspace admission lease and a nonblocking slot reserved for speculative profile preparation, not the foreground render lock. It uses the existing exact profile reader with `record=True` and normal finite-record policy; `ready` means the profile was measured or read, not that its record was necessarily persisted. Silent and nonfinite profiles are not persisted. It measures no mix or stem, writes no project or history state, and does not gate foreground playback or edits. Child processes run at low CPU priority where supported. A busy request defers and the client retries on a bounded schedule. This preparation is advisory; a cold dependent edit still uses its existing exact measurement path when a profile is not ready. Prepare shows Checking recordings for edits separately from Getting ready and the hand-off. Its count advances only for successful exact check responses, not elapsed decode time or failed/deferred checks; unsuccessful work can be retried without repeating successful checks. Pause requests a stop without starting another check; the current check may finish if it cannot safely stop. Resume waits for the normal idle condition. A manual pause survives stage and media changes but resets when another project opens. The row disappears once every check succeeds. This does not guarantee immediate cancellation on every host or a hard recording-performance bound.

The Review Decision card's A (original) and B (edited) are two files from one service function, `PlayService.play_pending_preview`, behind `GET /api/pending-preview?path&edit_id&mode=current|suggested&pad_sec` (guest twin `GET /api/review/{token}/daw/pending-preview`, MCP `play_pending_preview_tool`, CLI `podcast play pending-preview --padding`, guest MCP `guest_pending_preview`). On a published copy (a pinned Viewer or Commenter link; unpinned links are live), `GET /api/review/{token}/daw/pending-preview` and `guest_pending_preview` are refused with `403` `frozen_review_view`; Editors, the host, play-only links and unpinned links remain live (see [gui-viewer.md § Frozen review view](gui-viewer.md#frozen-review-view-for-guests-3605)). The route, MCP tool and CLI only parse arguments. `mode=current` is A and `mode=suggested` is B; `mode=ab` (one WAV with a gap) stays for the agent and the inspector footer.

- `pad_sec` is the audio either side of the edit, 0 to 10 seconds (default 0.5, the inspector footer's window; the Review card asks for 3). Out of range is HTTP 422 on the routes and `pending_preview_pad_out_of_range` from the service. The window is clamped to the timeline: it never starts before 0 or ends after the last audio, so an edit near either end, or one shorter than the pad, plays what exists.
- Each cached file is keyed by its window, pad and edit, so two pads never share a file. `POST /api/pending-preview/warm?edit_id&pad_sec` renders the pad the card will play; a warm at another pad does not make the first press cached.
- If a rendering child exits unsuccessfully, the host `GET /api/pending-preview` returns HTTP 500 with `X-Sharecut-Error-Code: pending_preview_render_failed` and `Cache-Control: no-store`. Its JSON detail is `The preview could not be rendered. Try playing it again.` Child commands, stderr, and host paths stay out of the response.
- The response carries `X-Preview-Edit-Id`, `-Mode`, `-Pad-Sec`, `-Start-Sec`, `-End-Sec`, `-Edit-Start-Sec`, `-Edit-End-Sec`, `-Suggested-At-Sec` and `-Shift-Sec` (seconds). `Start` / `End` bound the file on its own timeline: the current timeline for A, the timeline after the edit for B (B ends later or earlier than A by what the edit removed or paced in). For `mode=ab` the headers describe the first (Current) side's placement and the file is both sides joined with the gap, so the second half starts at `Suggested-At`, the second of the file from which it plays the Suggested side (0 for B, the file's end for A). `Shift` is how much later than now that side plays what follows the edit: less than 0 when the edit takes time out, more when its paced pause is longer than the cut. `Edit-Start` / `Edit-End` are the edit on the current timeline, so A's edit playhead is `Edit-Start - Start` into the file and B's join is at the same offset. Numbers are fixed to three decimals. The CORS middleware exposes the names (`PENDING_PREVIEW_HEADER_NAMES`), so cross-origin guest and relay pages can read them. `PlayResult.start_sec` / `end_sec` from `play_pending_preview` (MCP and CLI JSON `start_sec` / `end_sec`) mean the same thing: for `suggested` the end is now the real end of the Suggested file, not the Current window end. A cached hit (`pending_preview_cached_wav`) re-hashes the edit and mix state without approving or rendering. The Current file's key holds no transcript words directly, so a transcript edit can reuse it when the mix state stays the same. For an ordinary source-backed session remove with supported clip geometry, Suggested keys text and recognition scores near the cut and relevant fades on each recording's source clock. It still keys timing and audibility across the project. A distant word correction can reuse the WAV when it leaves those inputs unchanged. Other edits use the full transcript key. The client is `gui/web/src/audio/pendingPreview.ts` (`playPendingPreview`, `warmPendingPreview`). The sound needs no offset, because the file begins `pad_sec` before the edit (less when the window is clamped at the timeline start), which is the 3 s lead-in the A/B design asks for. The picture does: `audio/previewPicture.ts` turns the headers into the second of the show each part of the file is about, so on a show with cameras the picture moves with Hear before and after, skips what the edit takes out, and stands still for the pause it puts there (`video/pictureClock.ts`). An older relay leaves the two newest headers out, and the picture then stays at the playhead. MCP and CLI report the same numbers as `start_sec` / `end_sec` in their JSON.
- B applies only the target edit, on a private snapshot, the way Approve does, so a neighbouring pending edit is not in it. B does not exist for a split, an edit off the timeline, or a cut that leaves nothing to play (`pending_preview_unavailable` with the reason); the card shows the reason and disables B.
- A and B are comparable to each other, and B is the edit as Approve ships it (same ripple, paced pad, fades, mute and the premix headroom trim of the mix as it is now), pinned by `test_suggested_remove_preview_matches_the_approved_mix`. One limit: approving re-measures the premix trim, so a cut that removes the mix's loudest peak makes the real premix (and export) sit at a different gain than the preview mixed at; the cut itself is the same. A track whose FX chain has an adaptive effect (`loudnorm`, `afftdn`, `arnndn`, `acompressor`, `agate`, `deesser`) depends on the audio before the window, so its window renders with a 15 s lead-in that is dropped (`PENDING_WARMUP_SEC`); measured on a 4 minute loudnorm track the window then matches the whole-episode stem to about -50 dB (cold: about -16 dB), not sample for sample. A track with `arnndn` (a recurrent network that does not settle in seconds) renders from up to 600 s back (`PENDING_HISTORY_SEC`), exact when the window is within that of the start. An adaptive track also renders 0.5 s past the window (`PENDING_TAIL_SEC`), because noise reduction ends a render differently from the same point mid-stem. While `premix.wav` is fresh, the Current side is that window of the premix itself; with a stale premix, a fresh whole-episode stem of an adaptive track is cut instead of rendered and mixed at the track's staging gain plus fader, as the premix mixes it. This includes a stem rebuilt on that request while measuring the mix's headroom. Tracks without an adaptive effect match exactly. The window starts and ends on whole milliseconds, so every reader of the timeline maps it to the same first sample. A Suggested render is dominated by approving the edit on a snapshot, not by the segment renders (synthetic split: 2.0 s approve, 0.5 s renders). Neither passes the master stage (the loudness target and limiter that make `mastered.wav`), so their absolute level can differ from the exported file by one global gain. Copy says "what this edit sounds like", never that the audition matches the export's loudness.

### Pending edit `why`

Every `pending_edits[]` row also carries `why`, one plain sentence saying why the edit is suggested, or `null` when the card should show no line. `edits/tighten_hits.py::why_line` first returns `null` for a guest's author (`share:<id>`, `is_guest_author`) and for no other, so an agent's cut (`agent:<slug>`) and an authorless manual edit both keep their line. For every other row, it interprets the reason and uses the track's optional `speaker` for named copy. Reasons it cannot interpret produce `null`. It states only what the reason records. A pause line states the full timeline gap recorded in the reason, not the cut or retained duration. No line says whether another speaker talks over the cut, because the decision does not record a clear result. It is derived from the facts recorded when the edit was proposed, so it can go stale until the next proposal. The mapper builds it per row without touching audio, so the list stays linear in the number of edits. Malformed or nonfinite pause gaps, and gaps of 3600 seconds or longer, produce `null`. The copy table is in [communication-philosophy.md](communication-philosophy.md#why-lines-on-suggestions). `types/project.ts` types it as `why?: string | null`.

A share guest chooses the `reason` of their own suggestion. Share-guest commands stamp `author` as `share:<id>`, so even a forged reason such as `filler:um` or `repetition:word:fake` gets no line. Classification uses only the reason, so an authored row can still have a recognized `kind` and `sound_kind` with `why: null`. Agent edits (`agent:<slug>`) and authorless manual edits with readable, recognized tighten-shaped reasons can receive a line. No provenance marker distinguishes them from engine rows, so a line does not prove engine origin. Shared-link guests and the remote MCP's `guest_list_pending_edits` retain `why` on the pending rows they receive. Guest readership does not suppress a line.

## Generated TypeScript types

`gui/web/src/types/project.generated.ts` is emitted from the Pydantic models in `gui/schemas.py`, and `types/documentCommands.generated.ts` from the document-command schema (`DocumentCommandType`, plus the `DocumentCommand` name table that call sites use instead of string literals). `scripts/export_project_types.py` writes both, Biome-formatted, from `make schema-export`; `--check` (run by `make generated-check` and the `frontend` CI job) fails on drift. `types/project.ts` re-exports the generated shapes and narrows the loose `dict[str, Any]` view fields. The generated types are optional for fields with a Pydantic default, so the server's always-sent fields are re-required in `project.ts`.

Hosts can export the saved, editable timeline from Deliver. The DAW job shares the single pipeline slot, reads the episode without adoption, and publishes its ZIP to the host file inventory. [Deliver formats and native import evidence](daw-editing.md#export-an-editable-daw-session-from-deliver).

## Part export

The host `POST /api/export/deliverables` route takes an optional `range` (`{start_s, end_s, name?, overwrite?}`, timeline seconds) and exports that range as a Part, named `<Episode> - Part <N>` unless `name` (the stem, no extension) is given, beside the episode files. The job keeps kind `export`, so it shares the one pipeline slot. A range that is not finite, is under 1 s long or leaves the timeline answers 400 `export_range_invalid`; a range with `target` answers 400 `export_range_target_conflict`. A bad name answers 400 `export_part_name_invalid`; a name that already has files answers 409 `export_part_name_exists` unless `overwrite` is true, and the episode's own names answer 409 `export_part_name_reserved` whatever `overwrite` says. None of these starts a job. Deliver prompts for **Replace files** only on `export_part_name_exists`. **Keep files** sends no second request. **Replace files** retries the same range, name, and formats once with `overwrite: true`. Once the job runs, a name another writer took meanwhile fails it with `export_part_name_taken`, a file the system will not let go of with `export_part_replace_failed` (the earlier export is unchanged), and an interrupted earlier overwrite that cannot be put back with `export_part_recovery_failed`; each is the job's `error_code`. The job result adds `part: {number, name, replaced, start_s, end_s, master}` and `file_ids` (the listing ids of the Part files). Rendering, naming, sidecars and staleness are in [pipeline.md § Export a Part](pipeline.md#export-a-part-of-the-episode).

`GET /api/export/files` lists Part files as kind `part` for the host only (guest listings and downloads never include them), outside the archive. In Deliver, **Part…** uses **In**, **Out**, and an optional **Part name**. A Part uses **Project default**. The host can export it from Episode file or the phone dock. Part completion refreshes the Parts list. The whole-episode export keeps its own status and file actions.

## One-off export variants

The host `POST /api/export/deliverables` route forwards an optional `target` to the export job.
`broadcast`, `podcast` and `streaming` select fixed -23, -16 and -14 LUFS targets;
omitted or null preserves the canonical export behavior and configured default. The
job result carries the target, measured QC, admitted edit head and file IDs. Variant
jobs open a non-adopting workspace and do not save project state or rewrite the shared
master artifacts. The job reads the edit head under the project lock that checks the
mix and normalized request at publication or cache reuse. The export can finish after
a guest comment advances the head if both inputs match and the saved changes are
limited to new comments, their retry records, and history. The saved receipt keeps
its original generation head. Malformed receipts are excluded without
hiding canonical downloads. Missing or unsafe encoder output produces a path-free
coded refusal. QC refusals retain requested and measured LUFS and peak within the
host job's 200-character message.

Named requests reject malformed `master` and `export` section containers and container-valued
`export.wav` before mastering, cache reuse and the final publication check. These refusals use
`pipeline_config_value_invalid`; malformed audio format records use `export_variant_format_invalid`.
Missing sections, null and empty mappings retain their defaults, as do accepted falsy scalar sections.
Numeric scalar conversions and scalar WAV truth semantics stay unchanged. A non-null request
`formats` replaces configured formats, including an empty list, and leaves `export.wav` in effect.
An explicit format list does not consume configured formats or the legacy MP3 bitrate.
Request-only mastering settings do not affect a saved variant's source-currentness flag.

Output-error translation covers production and validation of staged audio. Programming faults
in the publication transaction or result construction follow the job's unexpected-error path,
with a null error code. A fault after publication retains the completed saved bundle and does
not report that no variant was published. Stage descriptors close on both success and failure.

A finished `kind=bounce` job's `result` carries `paths` and `file_ids`, the `bounces/<name>` ids of the
same files. The host export-files routes (`GET /api/export/files`, the download and `POST /api/export/files/reveal`)
list, serve and reveal them as `kind: "bounce"` (label "Unmastered export"); the guest Editor routes never list or open
`export/bounces/`. The Download all archive (`GET /api/export/archive`) never includes bounces or DAW packages. Deliver's Exported files lists the `bounce` kind under Exports of a selection. The tracks an explicit `track_ids` or
`exact_range.track_ids` names are bounced as sent, muted ones included; only an unscoped bounce skips muted tracks.

This is a partial backend implementation, part of #2455. It does not add UI controls,
CLI/MCP target support, time-range or folder selection, or guest target generation.
Completed variant audio is exposed through the existing export-file list, open, download
ticket and reveal paths. The inventory admits only registered audio files from complete
valid bundles. Saved files remain available when current mix evidence or pipeline defaults
cannot be read. Variants and transcripts report not current when their currentness cannot
be established; canonical audio is judged against the head recorded at its export (docs/gui-viewer.md). Generation still requires
valid working configuration, checked again before publication. Listing selects one private
working-config snapshot, including staged settings. Source and transcript comparisons are
independent, so an invalid mix setting does not mark transcripts stale and an invalid caption
setting does not mark audio stale. Downloads and reveal use only immutable file admission;
they do not load current configuration or render transcripts. Existing host and guest read
permissions continue to apply.
Guest routes do not create variant jobs. Isolated generation requires Linux or macOS directory
descriptors. Unsupported hosts, including Windows, return
`export_variant_storage_invalid` before staging or rendering. Default exports remain
available. The existing Windows commit-lock CI job checks this refusal.

### Export settings evidence

Host-only `POST /api/export/deliverables/settings` accepts the same
`ExportDeliverablesRequest` as export submission: `path`, optional/null `formats`,
and optional/null `target`. It reads effective settings once without creating a
working set, job, source certificate, or render. Responses use `Cache-Control:
no-store`. The response is either `{status: "available", settings}` or
`{status: "unavailable", code: "export_settings_unavailable"}`. Authentication
and request-admission failures retain their HTTP status handling.

`settings` is the generated `ExportSettingsEvidence` shape. It contains
`version: 1`, a SHA-256 `basis`, nullable `target`, finite `master_target`
(`integrated_lufs`, `true_peak_db`, `lra`), finite `qc_limits`
(`lufs_tolerance_lu`, `true_peak_tolerance_db`), and ordered `audio_formats`.
The format vocabulary is `mp3`, `m4a`, `aac`, `opus`, `ogg`, `flac`, `wav`,
or `other`. Order and duplicates reflect the producer plan.

Successful canonical and named export jobs add `result.applied_settings` with
this shape when evidence is available. Existing result fields remain unchanged.
Legacy results may omit it. Error and cancellation do not certify settings.
If cancellation wins after the producer returns, the terminal result retains
its legacy fields and removes `applied_settings`. Unrepresentable optional
evidence never turns a completed export into a failure.

The basis compares the private normalized recipe, including encoder options,
with type distinctions and order preserved. It excludes project metadata,
output paths, source identity, edit heads, and job IDs. Raw options, credentials,
configuration, and receipt details are not exposed. The basis is neither
authentication nor concealment of guessable inputs. Guest projections omit
the evidence.

For a retry or comparison, retain the submitted target and a deep snapshot of
the explicit ordered formats. Omitted/null formats resolve current defaults
again; an explicit empty list remains distinct. A read compares settings only
at read time and gives no compare-and-swap or later-export guarantee. Correlate
reads to project, submitted intent, and read generation. Invalidate the previous
read when starting another; failed, missing, superseded, or unsupported evidence
means unknown. This API does not implement that consumer state management.
Settings comparison does not change file inventory, tickets, or currentness.
Saved files remain accessible when settings cannot be read.

## Progress

Shared contract: [progress.md](progress.md). CLI adapter flags: [cli-progress.md](cli-progress.md).

The Prepare stage (Getting ready rows and the Advanced steps sheet) replaced the
Pipeline panel. Browser coverage lives in `e2e/prepare.spec.ts`, and
`e2e-compat/reachability-sweep.spec.ts` sweeps the Prepare stage for reachable
controls.

After Split speakers, each Prepare source card shows how much of the split
recording the current clip edits leave audible on that lane. Track views carry
this value as `speaker_audio_sec`, including zero for a fully muted or empty lane. The
calculation uses current clip placements, hard mutes and saved Restore ranges.
A lowered span still counts as audio. `duration_sec` gives the primary file
length. Guest track views can carry the same numeric value with media paths
removed. Add audio counts a shared split recording once in both the regular
and rerun rows.

`POST /api/pipeline/retry` accepts only `path` and the original `job_id` from the host. It resumes a retained `model_needed` pipeline failure with its original resolved configuration, step selection and one-run overwrite or re-time consent. The retained request stays in process memory, outside job snapshots and guest payloads. Host snapshots and SSE include only the successor’s `retry_of` job reference, so repeated-refusal handling does not depend on the order of its POST reply and activity frames; guest projections omit that reference. Duplicate requests return the accepted successor, even after it finishes; an evicted successor cannot start a duplicate run. Busy admission leaves the original request retryable. A saved-project revision check runs again under the workspace commit lock before the retry's first write. A concurrent transcript correction accepted by a destructive original run invalidates its retained overwrite consent. Unavailable requests return `pipeline_retry_unavailable` (404), changed content returns `pipeline_retry_stale` (409), and a busy job slot returns `pipeline_busy` (409). The person must review and start a new run after a stale or unavailable request. No model download itself starts a run without the waiting action.

`POST /api/pipeline/run` accepts a run-only `force_transcribe` (Studio **Re-transcribe** sends it) that re-runs ASR over existing transcripts without persisting `transcribe.overwrite`; Re-transcribe also sends `overwrite_edited` (replace hand-edited transcripts even in Batch mode; warned and counted as "N edited overwritten"; the run's "before pipeline run" undo entry restores them) only after the user accepts a prompt naming the tracks in `edited_tracks` from `GET /api/transcript/vocabulary`; declining starts no run, and with no edited tracks it sends `false`; ordinary runs reuse stored transcripts whose audio and language are unchanged. `GET /api/transcript/language-status?path=&language=` (read-only, host only) tells Prepare which tracks a language change would redo: it returns `language` (the requested code normalized by `normalize_language`, `null` for auto or empty), `stale_tracks` (`{ track_id, name, recorded }` for every track whose transcript was made in another explicit language, judged by `language_changed` against `asr_language` or, for a legacy transcript, `Transcript.language`) and `edited_stale_tracks` (the stale tracks with hand fixes, which a run keeps unless replacing them is confirmed). The client sends the language staged in Advanced and never compares codes itself. A run-only `retime_words` (Studio **Re-time words** next to the Pipeline tab's Precise word boundaries field) re-times reused transcripts from their ASR cache without re-running Whisper — it also turns on `transcribe.forced_alignment.enabled` for that run — and sends the same `overwrite_edited` confirmation for any edited tracks before starting. The DAW viewer runs the pipeline in-process via `POST /api/pipeline/run` and streams progress over SSE (`GET /api/pipeline/events`) using the same `ProgressReporter` protocol (step `current/total`, live `message` headline, per-step elapsed, `fail`/`cancel`). A failed job's snapshot carries `error_code` and, for `model_needed`, `error_model` (the 409 `model` fields); their `error`, `message` and failed step `error` read as the plain `{label} is not downloaded.` (`{label} needs an update.`), the install command stays in `error_model.command`; host routes only, guests keep the fixed copy. During quiet steps the SSE stream also emits ~1s `status` snapshots (fresh `elapsed_sec`). Those keepalives **do not** bump `last_progress_at` — only domain events (`start` / `update` / `message` / `heartbeat`) and the job reporter’s `ElapsedProgressMixin` heartbeat (one event on the innermost open task after 5 s of silence) do. The viewer keeps a session-wide subscription (`usePipelineJob`) so Prepare's progress and stage badge, workflow-specific progress views, and the shared status announcements follow the current job — there is **no separate progress log panel**. Job SSE is the progress plane only: the project changes a run saved reach the tabs as an `ExternalMutate` document event emitted by `PipelineService.run` when the run ends ([session-sync.md](session-sync.md)), so the Review Queue updates at job done without a refetch. `usePipelineJob` runs no status poll while its attached job's SSE stream is open, falls back to a 1s `GET /api/pipeline/status` poll only while that stream is down (from `onerror`, or 5s without any frame since the server sends a 1s keepalive, until a reconnected stream delivers a frame; a status result (down poll, stream-down re-check, or the refetch after a `done` frame) or pending reconnect that lands after any stream has attached is dropped, so it never replaces the live stream), and separately runs a 5s discover poll that keeps `activityJob` and the running count current for jobs started elsewhere. A frame on the attached stream updates `activityJob` only when no other job is the live primary, so while another job (for example an agent job) is primary, the selected activity snapshot, including its move to `ok` / `error`, refreshes at that 5s discover cadence rather than every second. Starting render preview, bounce, export or **Analyze** from Studio seeds `activityJob` with the job's start snapshot, so that new foreground work becomes the primary even over a live agent job; later stream frames follow the rule above. Chrome follows the progress rubric:

- **Headline / phase** from `message` (primary when a bar would be dishonest)
- **Determinate bar** only when `total` is set (`role="progressbar"` + `aria-valuenow` / `aria-valuemax`); otherwise a pulse + `role="status"` live summary (no `n/?` fake units)
- **Elapsed** as a companion; Cancel remains on the Prepare stage
- **Failed** vs **cancelled** are distinct status labels
- **Stale:** if `now − last_progress_at > 15s` while running, the Deliver export row shows “last update Ns ago” next to the headline (dim companion, not accent). The pulse stays; elapsed still ticks as a companion; no determinate bar movement. A new domain event or job-reporter heartbeat clears the copy. Deliver and Edit Bounce each announce stall transitions for the job their workflow tracks: `stage/hosts/useStallAnnouncement` calls `announceStatus(msg, { toast: false })` into the shell's one live region, saying "Progress stalled" when a running job goes stale and "Progress resumed" when updates return, never on mount and never while the state holds. A run speaks a stall only after it was seen running and fresh at least once (a skewed or never-fresh run stays silent), \"resumed\" only if a stall was spoken, and a cancelling run counts as not running. Each workflow tracks its own stall transitions. A job that ends clears its stall state silently. The frame announces the end of its selected activity job, falling back to the pipeline job. A workflow can also own and announce its verified result. If another job takes the single activity slot the state is unknown and nothing is said. A heartbeat flapping around the 15s threshold speaks on each transition. `last_progress_at` is wall-clock `time.time()` on the Studio host vs client `Date.now()` — same-machine Studio is fine; a remote client clock ahead by more than 15s can show a false visual stale (never a spoken one).

A successful preview render publishes the saved project through the document
plane. An open guest's **Mix out of date** status (not shown on a pinned Viewer or Commenter link) updates from that projection
without reloading the share.

Export (Deliver) and Bounce (the Edit action bar's Export) reserve result feedback before their start POST. The returned
job ID binds to their owned follow record for the current project lifetime.
Prepare uses the separate known-ID expectation. Generic successes that might
belong to an unresolved start wait. Errors, cancellations, and other known job
kinds keep their ordinary feedback.
The announcement hook retains unmatched success copy after the selected activity changes and
releases it when its original possible owners resolve. Later starts do not extend
that wait. Ready generic and verified copies share one live-region write, while
the toast contains verified copy only. Abort releases a hung start immediately;
late responses and cleanup cannot affect a newer project or Bounce attempt.
A running Bounce shows a toast, "Exporting <subject>…" with **Cancel**, since it has no Status row; the frame does not speak its chip lines meanwhile. A finished Bounce toasts its result in that toast's place with a **Download** action in the browser lane and **Show in folder** on the desktop; it opens no stage. A job that ends in error toasts "Couldn't export <subject>. Try Export again." and a cancel that wrote nothing toasts "Export cancelled." (#5225).

Fan-out of in-process **host MCP** onto this job/SSE plane uses `compose_progress`. Studio `create_app` registers a wrap-level **agent job** sink next to the publish-only SSE sink: the first `update` / `message` / heartbeat or elapsed ≥ 1s creates a `kind=agent` job (`tool_id`, headline) so the frame can announce its status without a prior `POST /api/pipeline/run`. Tools that finish before a qualifying progress event do not create an agent job. Host MCP `pipeline_run` in the Studio process goes through `JobManager.start()` (same single-flight lock as `POST /api/pipeline/run`; busy is an error). Other agent jobs do not take that lock; the manager may hold one pipeline-slot job (`pipeline` / `render_preview` / `bounce` / `export` / `analyze` / `split_speakers`) plus N agent jobs. The frame’s shared status region announces the selected activity job, falling back to the pipeline job, except `render_preview`, which the frame speaks through one settled mix-update session (`useMixUpdateAnnouncement`; see [progress.md](progress.md)) instead of per-snapshot copy. When several activities are running, it includes their count. The Pipeline tab lists pipeline jobs in the summary; while bounce/export/`render_preview` occupy the slot it disables Run, shows Cancel, and a slot-busy notice (no Cancel surface for agent jobs); while **Analyze** (`kind=analyze`) runs it disables Run and shows Cancel plus Analyze's own progress (phase headline, `n/N tracks` bar, elapsed) instead of the notice. `fail` shows a short first-line headline (no stack traces or host paths). Typer `install_cli_progress` is not installed by the GUI — **cross-process CLI adopt remains ROADMAP**; GUI-started pipeline/bootstrap jobs are live today.

Guest-initiated long work (remote MCP / guest tools) does **not** use host `/api/pipeline/events`. `install_guest_tool_progress` composes MCP `notifications/progress` (when `params._meta.progressToken` is set — Streamable HTTP SSE, then the JSON-RPC result) with a live guest-WS sink keyed by **that** share token. ShareCut Studio share mode demuxes `plane: "progress"` on `daw/ws` into the guest activity snapshot. The shared status region can announce that progress in the guest frame, including phone Listen. Prepare controls are host-only. Payloads are whitelisted and omit host paths. Updates coalesce at up to four per second.

Model downloads (`/api/bootstrap/*`) use the same job plane and one client owner: `ModelsProvider` (`gui/web/src/models/`). The job snapshot's `download` (`component`, `bytes`, `total`) fills the byte bar on that model's row (`total: null` draws an indeterminate bar), the other components of the run show as queued, and the terminal snapshot's `result.results[id]` supplies each failed row's typed `failure`. The server has one download slot: a second run answers 409 `bootstrap_job_running`, and the UI disables every other **Download** with a reason instead of queueing. The wizard, the **Models** dialog and the Pipeline, Whisper and Split speakers download buttons all call the provider's `download`; none starts a bootstrap job of its own.

Deliver's Export provider and the Bounce runner apply a failed Cancel reply only when its
job ID still matches the running job. The current job keeps its pending
cancellation when an older reply fails; its own failure shows the error and
permits another attempt.

Deliver renders the whole asynchronous Transcript section after Chapters
and Clips: inside the existing left column on desktop, and after the phone's
outside-column Chapters and Clips. This moves Transcript later than the earlier
shipped order so its loading and preview growth no longer inserts content above
those controls. The section keeps its existing state, files and compact preview.
With Project default selected, Episode file explains that canonical export
includes available captions and transcript. It points to more formats below
when the host includes a Transcript section, independent of the preview state.
A named loudness choice says the export includes audio only.
Application qualification holds the real Transcript dry-run response until
after that insertion, then checks Cancel and its startup reason against both
the page clip and viewport, and checks reading position after deliberate departure.

## MCP progress

Host MCP installs a choke-point wrap on `add_tool` / `call_tool` so every tool opens `progress_task` and binds a reporter (best-effort `notifications/progress` when MCP Context is available). When Studio is in-process, that wrap also fans into the job manager as above. Guest remote MCP (`/mcp/{token}/mcp`) reads `params._meta.progressToken` and, when set, streams `notifications/progress` over Streamable HTTP SSE before the JSON-RPC result, plus the token-scoped guest WS plane — not host SSE. Domain code uses `resolve_progress()` / `progress_task` — do not hardcode `NullProgress()` at MCP edges. See [progress.md](progress.md).

## Local host MCP

`gui/host_mcp.py` mounts the official SDK Streamable HTTP server at `POST http://127.0.0.1:8765/mcp` (loopback-only, DNS-rebinding protected, stateless without `Mcp-Session-Id`; `GET`/`HEAD` return `405 Allow: POST`). Tools run against `app.state.served_project` and respect `?profile=<name>` tool filtering; see [mcp-setup.md](mcp-setup.md) for client configuration.

- **Modern cancellation (`MCP-Protocol-Version: 2026-07-28`):** clients cancel by closing the active `POST /mcp` request stream (`watch_disconnect` cancels the handler and cooperative `current_cancel_check()` renders). Separate `notifications/cancelled` POSTs under `2026-07-28` are rejected explicitly with HTTP `400` (`mcp_cancel_unsupported_protocol`).
- **Legacy cancellation (`notifications/cancelled` POST):** `gui/host_mcp_cancel.py` tracks in-flight legacy requests in a per-app bounded registry (`HostMcpCancelRegistry`, `max_entries=256`, `ttl_seconds=3600`; saturated requests fail closed with `429` `mcp_cancel_capacity_exceeded`) keyed by `(served_project, profile, client_scope, request_id)` and cleans entries on completion, client disconnect, TTL expiry, and shutdown. Clients isolate reused `requestId` values with `?client=<id>` or `X-MCP-Client-Id` / `X-Sharecut-Client`.
- **Explicit outcomes:** a unique match returns `202 Accepted` and cancels the original `tools/call` with JSON-RPC error `-32800` (`Request cancelled`); unmatched or completed IDs return `404` (`mcp_cancel_not_found`), ambiguous concurrent shared IDs return `409` (`mcp_cancel_ambiguous`) without touching any call, and missing/invalid IDs return `400` (`mcp_cancel_invalid_request_id`). Stdio MCP and guest `/mcp/{token}/mcp` stay unchanged.

## Render preview and history

`render_preview` records history snapshots (`operation: render_preview`) so envelope changes from `mix_with_music` are undoable.

## Suggested GUI flows

1. **Load project** → `list_clips` + `render_status` + `history_list`.
2. **Edit** → mutation MCP tool → refresh clips + history groups.
3. **Inspect step** → `history_diff` on selected group indices.
4. **Undo** (host only by default; an agent is refused unless agent review is off, and then only for its own head step) → `history_undo(rerender=true)` → `render_status`.
5. **Why was this cut?** → `list_applied_edits` at playhead time.

## Read-only DAW viewer

The viewer, its launch, routes, decisions, timeline layers and frontend internals are in [gui-viewer.md](gui-viewer.md).

## Static assets and guest surfaces

- `GET /favicon.svg` is served from the built `gui/web/dist` root (not only `/assets`).
- Hashed files under `/assets/*` use `Cache-Control: public, max-age=31536000, immutable`; HTML (`/`, `/r/{token}`, `/rec/{token}`) stays `no-cache`.
- `GET /r/{token}` and `GET /rec/{token}` for an unknown, revoked, ended or wrong-kind token still return 200 with the app shell (no share hooks; only a fixed title, `noindex` meta and `<base href="/">` are injected, so the body is the same for every dead token). The guest app then shows its invalid-link cover ("Ask the host for a new link."); the `/api/review/{token}/*` and `/api/rec/{token}/*` endpoints keep their coded 4xx JSON.
- JSON responses (project, waveform status, …) are gzip-compressed when the client accepts encoding (`GZipMiddleware`). Document `/api/host/ws` (and guest dual-plane WS) negotiate permessage-deflate.
- Guest ShareCut Studio (`share:{token}`) does **not** poll `/api/pipeline/*` — pipeline status is host-only.
- Guest `daw/project` keeps a zeroed `edit_impact` stub (safe for the Stage bar badges), empties
  `social_clips`, and strips transcript `words[]`; guest waveforms are the host's raw-media pyramid tiles (no stems, no PCM). On a published copy (a pinned Viewer or Commenter link; unpinned links are live), `daw/project`, `daw/document/state`, and `guest_get_project` serve the frozen review timeline snapshot (with live comments and the live history head), `daw/audio?kind=premix` plays the published review MP3 (the WAV when it has none), and live-timeline routes (`daw/waveform-snap`, `daw/range-audio`, `daw/pending-preview`, `daw/audition-context`, `daw/proxy/*`, and document commands) are refused with `403` `frozen_review_view` (see [gui-viewer.md § Frozen review view](gui-viewer.md#frozen-review-view-for-guests-3605)).
- Record lobby (`/rec/{token}`) fetches `GET /api/rec/{token}/bootstrap` then
  connects `WS /api/rec/{token}/ws` (Join / Consent / roster / WebRTC Signal)
  and, with `join`, `GET`/`POST /api/rec/{token}/upload` for full-quality recording resume
  plus `DELETE` to revoke an ACK'd room-tone bed.
  Host DAW subscribes to the record plane on `WS /api/host/ws` and exposes
  `GET /api/record/state` + `POST /api/record/command` plus
  `GET`/`POST`/`DELETE /api/record/upload`. Mix-minus plays remote
  tracks only (`gui/web/src/audio/mixMinus.ts`). It never loads `/api/review/`.
Transcript utterance mapping batches source-to-timeline word spans once per
track and indexes the words for repeated utterance overlap queries. The API
retains original transcript word order and indexes, including suppressed and
zero-duration words; views that omit words skip this work. Word spans map
through `SessionTimeline.map_word_spans`, the same helper export/doctor
timebase QC uses, so a zero-length word at a kept clip's source end is
mappable in both. Edit-boundary `cutaway_word_ids` ask the same helper and
leave out a zero-length word it maps onto the left clip, so they cannot drift
from the word views. Each preview names the resolved transcript's source, so a
clip alias for primary media emits a null source unless an explicit transcript
exists for that alias. Clip source IDs still govern placement mapping. Script
reconciles a preview with its utterance copy by track, transcript source, decoded
word index, and exact text. Equal-index words in other recordings stay separate.
When a word-free snapshot changes a candidate recording's clip mapping, the
client discards retained word detail and fetches authoritative mapping again.
The comparison covers complete placements, including overlapping words whose
ends extend beyond the combined utterance. Candidate placements are indexed
once per snapshot and compared once per recording identity.
Unchanged placements and uniform timeline translations can retain that detail.
While Detail is pending or failed, Review retains the last committed target in
the same project and epoch. It disables word corrections, Hear, and exact-word
Open in Edit until Detail is ready. Proposal Open in Edit remains available.
The Fix draft follows the word's recording, source bounds, and original text.
The active word index still addresses the command. When restoration gives that
index to a different source word, Review drops the old draft. A target without
indexed source detail keeps its draft only while Review retains that target.
If a refresh removes the last Fix word, an armed approval keeps its note and
focus while the same undecided proposal stays selected. Review disables
confirmation and shows the reason when none of the requested suggestions can
be applied. Review exposes the normal Detail retry without replacing the card
and labels the prompt's check action **Check words** until the count is known.
When the count is zero, **Check the transcript** opens the transcript check.
Deliver keeps the unsure check actionable with an unknown count until Detail
succeeds. This does not block export.

### Transcript check routes

Both routes are host-only; a guest or an unauthorized remote client gets the usual `authz_denied` refusal (403) and nothing is written. Both answer with the same `TranscriptRefineStatusView`: `status` (`pending` for open, `done` or `waived`), `fingerprint` (the current transcript fingerprint, for `expected_fingerprint`), `clear`, `stale` (a record whose transcript text changed since), `mode`, `source`, `notes` (the waiver reason when `waived`), `updated_at`, `low_confidence_words` (words below `low_confidence_threshold`, the project's one unsure-word line, 0.7) and `hint`.

- `GET /api/transcript/refine/status?path=` reads the gate without writing.
- `POST /api/transcript/refine/done {path, notes?, expected_fingerprint?}` records refine-done for the human through `TranscriptRefineService.mark_checked` with source `user` (CLI `refine-done` calls `mark_done` directly and returns the raw record; a repeat that would change only `updated_at` writes nothing and returns the record already held, and a stale sent `expected_fingerprint` is refused; a coding agent's is held like the MCP tool's while agent review is `required`. MCP `transcript_refine_done_tool` submits `StampReviewGate`: an agent's call is held while agent review is `required` and writes nothing until approved, and a host's call returns the same record). It is idempotent: while the record is `done` and current, a repeat writes nothing and returns the same `updated_at`, and a `notes` value sent with the repeat is ignored (not recorded). `notes` over 2000 characters is refused with a 400 (code `gate_text_too_long`) even on a repeat. When `expected_fingerprint` (the `fingerprint` of the status view) is sent and is not the transcript's current fingerprint, the call is refused with a 409 (code `transcript_changed`, "The transcript changed after you reviewed it. Review it again, then mark it checked.") and nothing is written, even on a repeat; the server compares it inside the transaction that writes the record. Omitted, behaviour is unchanged. Review sends it on the closing mark and on a re-mark after a Fix, and shows the review-again message on a 409. After a waiver or a stale record it writes `done`.
- `POST /api/transcript/refine/waive {path, reason}` takes a `reason` of up to 2000 characters (longer is a 400, code `gate_text_too_long`). "Cut anyway" sends the reason "Approved after listening in Review" and is recorded as `waived`, not `done`.
- Both POST routes add `history_head_id`, the History step the call recorded (null when it changed nothing; guest routes never send it). Studio's Undo takes that step back with `history.undo`: after a Fix it takes back the check and then the word, and after "Cut anyway" the cut and then the waiver, each pinned to its head.

The web client is `loadTranscriptCheck` / `markTranscriptChecked` in `api/transcriptCheck.ts`.

### Transcript find and replace

The host Transcript toolbar and Commands and shortcuts open a form to review literal replacements across source recordings. `POST /api/transcript/replacement-preview` delegates to `TranscriptService`; the `ReplaceTranscriptMatches` document command revalidates the preview and applies the complete set as one Undo action. See [the find-and-replace guide](daw-editing.md#transcript-find-and-replace) for matching rules, source scope, timing warnings, and queued delivery.

### Exact-source word timing adapters

The app gives each of a host's words a `timing_target` with the stored transcript's
`track_id`, nullable `source_id`, and `word_index`, taken from the recording the
server listed the word under ([Words on the wire](gui-viewer.md#words-on-the-wire)).
This target identifies the transcript that supplied the word, including
suppressed-only rows. It does not infer a recording from clip placement or word time.

`POST /api/transcript/word-timing-context` accepts `{path, target, expected_word}`.
`expected_word` contains the displayed `text`, `start`, and `end`. The host-only
route delegates to `TranscriptService.word_timing_context` and returns authoritative raw
media, neighboring words, a source-clock window, and a stale dependency token.
A changed word returns 409. Missing raw media returns 404. Existing finite import
timings may be negative or reversed so the host can open their repair context.

`SetTranscriptWordTiming` accepts `{target, expected_token, start, end}` and saves
through `TranscriptService.set_word_timing`. Its Applied delta includes changes to transcript words,
tracks, clip rows (an ignored word is a mute on them), and render status through `TRANSCRIPT_AUDIO`. Stale timing dependencies
become document conflicts. Guest shares cannot submit this command.

`GET /api/audio` accepts optional `source_id` only for `kind=raw` or `kind=track`.
`PlayService.resolve_transport_path` resolves that exact recording through
`recording_audio_path`, with workspace containment. Omitting `source_id` selects
the track's primary media. Host authorization and HTTP Range streaming remain
part of the existing route.

### GUI audit refinements

Shared dialogs mount outside inert app chrome. On phones, Pipeline parameters
use the shared modal and suspend while model-download confirmation is open.
Guest status summaries for Pipeline remain readable without offering
unavailable host panels. Editable chapter and reply fields have persistent
accessible names; long comments, vocabulary terms, and inspector metadata wrap
within their panes. The guest review reading column stays within its shell;
native comment fields shrink within that column even when the browser gives
them a larger preferred width. Status pills and muted/resolved metadata use
readable text roles rather than reducing the opacity of the entire surface. See the
[GUI surface audit](gui-surface-audit.md) for tested states and limitations.

Transcript edit-boundary gestures freeze the starting source bounds and button
rectangle. The glyph retains its inline size and follows the raw horizontal
pointer movement. Hold Shift for fine motion of 1 ms per CSS pixel; switching
Shift during a drag keeps the accumulated source offset continuous. Legal source
bounds clamp the proposed offset and show limit feedback without pulling the
glyph away from the pointer.
A gapped pair's mark explains that this gap has no roll seam and that the mark
trims the left clip's end. The host precision dialog repeats this reason;
opening it only reads boundary context and does not change the project.
A bounded body portal displays roll/trim intent, precise delta, restored-word
side, legal limits, and cancellation instructions without changing transcript
flow. Focus departure, ancestor scroll, or resize cancels stale placement.
Dragging past the activation threshold commits on pointer up; a tap or native
keyboard activation opens the host-only precision dialog instead. The window
keymap leaves bare Space/Enter on a focused native button to that button, and
holding Enter on any button or link presses it once (`ui/pressOnce.ts`);
Space on the timeline canvas still controls transport. It edits a
signed offset with 10 ms and 1 ms nudges and shows source positions, legal
bounds, and full versus partial archived-word restoration. Its **Listen current**
and **Listen proposed** controls play separately rendered windows of the affected
track through the existing transport. Changing the draft or closing the dialog
stops that local audio. Apply carries the audition revision so an intervening
change conflicts before save; an offline command is labelled queued for sync.
Cancel and an unchanged Apply create no project history. Pointer cancellation,
lost capture, window blur, Escape, and unmount discard a drag preview and
release capture, listeners, and drag locks.
Pending commits block another gesture on that handle and hold Cut and Keep until they settle.
A rejected commit is announced in the status line.
Focused component tests and live-project touch and geometry tests cover these
behaviors at desktop and phone widths.

Pending edit review actions keep one state and command owner, and the Action bar carries
them: the timeline overlay draws only a pending edit's edge handles and its label, never a
card of verbs, and the Inspector card keeps clear of the floating Action bar alone. Inspect on
the bar opens the Inspector with Source start focused; the timing fields sit in the Inspector
body, and a split has no field to focus. The sheet's own Approve and Reject buttons appear for
a comment-linked pending edit and on a phone sheet with no bar dock (the compact drawer, the
full sheet at a tight height). The bar's primary verb is Cut, Shorten or Lower only for a cut, shorten or lower suggestion that is neither a split nor an exact range (`pendingOffersCut`); a leave suggestion, split and exact range included, gets Leave and Reject, and Leave runs `ApplySuggestedActions` (the audio stays and Undo restores the suggestion); every other pending edit, including a split or exact range that carries another accept action, gets Approve and Reject, which run `ApproveEdits` and `RejectEdits`. The bar's Cut runs `ApproveEdits` for a cut action and `ApplySuggestedActions` for shorten or lower. An exact range's Approve and Reject are disabled for anyone but the host or an Editor, with the reason in visible text.
Busy, queued and refused-by-the-refine-gate notices reach the status line and the Inspector's
recovery form. A pending edit's edge drag keeps the drag settling while the save is in flight. When the host refuses it
with a permanent 4xx (400, 404, 409, 422 and the like), the status line and error toast say one plain sentence that the edge was
not saved and is back where it was (`pendingRetimeRefusal`, chosen by error code), and the edge returns to its saved place. The
refusal is answered there, so it adds no Needs attention row (`refusalInline` on `updatePendingEdit`); a missing or damaged project file keeps its own blocking item. A project-level 400 or 404
(`project_version_newer`, `project_version_unsupported`, `project_not_found`, `project_unreadable`) names that cause instead of
"move the edge again"; only the missing and damaged file cases also keep a Needs attention row, while `project_version_newer` and
`project_version_unsupported` only announce (status line and toast, no row). A refusal because the range changed after the
suggestion was made (`cut_scope_changed`) says it needs review again, and a 401, a 403 or a dead share link says the viewer can no
longer change the edit and should sign in again or ask the host for access. A 408 or 429 (retry later), a 5xx or a transport error with the save kept in the offline queue stays silent
and retries; the same failure when the save could not be kept says plainly that it could not be saved right now. None of these
sentences contain the server's own text. The drag stays silent only when the project changed meanwhile. Keyboard nudges of a pending
edit's bounds are not covered by this.

### Provisional recording timeline

A dedicated timeline leaf shows an aggregate current-take band and recording
needle while recording/paused, independent of the Record stage and saved
track lanes. It uses the server's Land-compatible take origin and a monotonic
recording clock. Pause freezes it; Stop clears it; Land supplies real clips through
the existing document refresh. Its overflow is visual scroll extent only: the
ruler and seek bounds continue to describe saved media. On fixed-playhead
phones, users can pan to the provisional needle beyond the saved-media end;
that visual-only pan does not seek or recenter playback. See [Recording
session](recording-session.md#live-take-monitoring-on-the-timeline).

## Selected ranges in the GUI

Owner: [daw-editing.md § Exact selected ranges](daw-editing.md#exact-selected-ranges). This section keeps only the selected ranges in the GUI facet.

Exact selected range pending edits expose their canonical disjoint timeline footprint. Source timing controls do not retime them. Pending Suggested audio renders an ephemeral project through the exact range kernel; a `gap` cut preserves timeline gaps and unselected lanes, and a session-scope (Script cut) proposal plays as the ripple it will apply.

`rangeSelection.ts` resolves timeline/transcript selections into sealed targets.
`rangeActions.ts` supplies the same five action descriptors, permission reasons
and live execution guards to the desktop bar and phone sheet. Numeric bounds and
explicit lanes share this path. Failed/stale actions retain selection with a
readable reason; in-flight mutations block duplicates. Play uses the owned
transport preview; Bounce captures a detached target with ordinary configuration.

Selecting an object does not open the Inspector; Inspect (I, the Inspect verb or a double-click) or a press on a track's select button does (on the phone the first press only selects; a press on the track already selected alone opens it). Pending edits with no place on the timeline (cut-away audio) get no mark on the timeline; a
review-required one appears in the Review Queue as the last row of its group, and every
review-required pending item remains selectable there. The Player bar's mix status holds the single mix freshness
cue (**Mix out of date**; the host sees **Updating mix** while the rebuild is on its way and **Couldn't update mix** with **Retry** if it gave up).

Exact pending GUI previews use the same rendered pending preview as every other pending edit, preserving each island and the gaps between them. Target comparison ignores JSON object property order from the server while preserving every sealed value and ordered array. The adapter discards prepared audio, and says so inline, if the edit (exact target, or an ordinary edit's bounds), mix, project, or playback permission changes before it arrives, or the edit is approved or rejected meanwhile. Exact pending titles carry Cut/Mute without a duplicate Type fact, keeping the timeline intervals and selected track value above the phone preview footer. Review reasons for guests without `edit` remain readable beside the disabled controls on desktop and phone; pending labels wrap so their full identity and status stay visible. Exact proposal review controls are enabled for the host and `edit` guests and remain visible with a disabled reason for other guests; source timing and snap controls are absent. Applied exact Cut/Mute ticks retain every recorded timeline edge, including holes and repeated-source occurrences, rather than falling back to the first matching source clock.

On a live guest link (any unpinned link, or a version without a published review snapshot), while a guest owns a rendered source preview, the loaded proxy transport pauses
and yields playback, clock, and meter ownership to the existing HTML audio
transport. The proxy remains loaded and can resume after preview release. Preview
position stays local and does not move or publish the session playhead. Pinned Viewer and Commenter links play only the published review MP3 and do not load proxy transport or source previews.

Exact pending Current/Suggested/A-B supports the full mix (`premix`); isolated
source requests reject before playback. Suggested cache identity includes every
track's current render and mix state. Guest range Play never renders stems and
requires a fresh published mix (on a published copy, Viewer and Commenter links are refused `403` `frozen_review_view` on `daw/range-audio` and play the published review mix from the Player instead). Host isolated and guest full-mix extracts use
separate private paths and atomic publication.

Reviewed exact MUTE proposals require interactive host approval. Rendered pending previews, host processed timeline playback, and published review mixes (for approved mutes) honor clip-local mute envelopes. Live guest source-proxy timeline playback (unpinned links and links without a published review version) is silent over them too, because the guest chunks are zero there. See [reviewed bleed ranges](transcript-reconcile.md#reviewed-bleed-ranges).

### Applied edit recovery

The Applied edit inspector offers **Restore** only when the server reports `rec.restore.state === "ready"` for the record (a typed `inverse`: source MUTE archives, exact-range and off-speaker mutes that restore exactly, and auto-applied ripple cuts; a cut a later cut touched is `blocked` and names the cut to restore first) and the viewer has edit access. Trims, moves, clip deletes, timeline range cuts (`gap` mode; a Script cut records a typed inverse and restores) and range mutes that overlapped an existing mute report `history_only` and show the whole-action History Undo guidance, including other edits in the action and the need to undo later actions first. **Open History** opens the current History tab without running Undo. Numeric source and timeline seam displays remain unchanged. A `history_only` record returns a `local_restore_requires_history` conflict without changing the saved project, history entries, transcript caches, or render artifacts. Normal document-session setup can initialize journal and lock files before Restore runs. See [History](history.md#individual-restore-and-whole-action-undo).

### Completed cut publication

Studio's trusted interactive adapter supplies manual intent for cut gestures and
explicit approval. This bypasses acoustic vetoes, including peer speech, while
current placement, source identity, pad hulls, bounds and receipts remain mandatory.
There is no confirmation-flag retry. Programmatic document commands, CLI and MCP
retain fresh acoustic assessment. The domain completes cuts privately; the existing
workspace mutation owns their single publication and History entry.

Moving a clip without dragging, and the panel size controls, are described in [daw-editing.md § Move clips without dragging](daw-editing.md#move-clips-without-dragging).

## Current-occurrence automatic reduction

`GET /api/clips/{clip_id}/bleed` is an explicit host inspection with project path
and track identity. The adapter validates its DTO and keeps the exact returned
opaque Restore target. Timeline spans are already editorial seconds; source
bounds are shown separately. Inspection is scoped to one active occurrence,
project opening and dependency snapshot. It is not an all-visible-clip cache.

`clipBleedSession` owns read generations, selected region, action state and exact
acknowledged Undo. Both `stage/edit/ClipAutoReductionRow.tsx` (`Show regions`, keeping the Clip inspector open) and `stage/edit/bleedSections.tsx` (`bleedAttenuation`) open and retire
the session with the selection, on desktop and phone. Local `bleedAttenuation` selections carry occurrence and region keys,
never the target, and are omitted from session wire state. Refresh, reopening or
changed occurrence inputs retire old targets. Restore uses the existing command
bus and track mutation queue, rechecks admission inside that queue, and sends the
unchanged target through `RestoreClipBleed`.

Proxy manifests now pair complete legacy and occurrence artifact descriptors
with the exact displayed project basis. A nonempty occurrence choice always
binds its artifact, including inactive or unity choices. The atomic client
snapshot owns fetch, decode and scheduling identities. A mismatched variant pair
holds timeline audio instead of falling back to stale premix audio. Source
preview retains its existing explicit transport ownership. A compatible snapshot
with unchanged schedule identity avoids restarting sources unnecessarily.

Derived manifest publication changes the project file certificate without
advancing editable History. Existing document recovery admits that certificate;
it must not trigger an endless manifest refresh or proxy save cycle.

Host share preparation publishes the complete manifest after all track upload
attempts, including their metadata mutations. After successful publication, an
unchanged guest manifest read reuses that generation without saving or rendering.
Proxy manifests serve live links (Editors and unpinned links). Pinned Viewer and Commenter links play the published review MP3 and receive `403` `frozen_review_view` from `daw/proxy/manifest` when their published version is available.
Failed preparation remains best-effort and logs a host warning. A later edit can
require a new generation.

## Settings sheet

The Settings sheet (`settings/SettingsSheet.tsx`, wired in `SettingsHost.tsx`) lists Appearance, Saved in, Longest automatic join fade, Collaboration (other people's pointers), AI assistants, the video rows, and the rows that open Storage (with an episode open), Models, Segment library and Commands and shortcuts. AI assistants is host only: its switch, "Let AI assistants apply edits without asking", sends `SetAgentReview` with `off` or `required` (`setAgentReviewCommand`). It shows how many edits assistants left waiting in the Review Queue with a way to open it, and where the last change came from, from the host view's `meta.agent_review_changed` (`{at, actor_kind, surface}`; the surface is the role the client sent, and a value no journal row explains reads "Last changed outside ShareCut"). The Review Queue shows "Assistants apply edits directly" while the value is `off`. Studio toasts a change it sees arrive from elsewhere (the command line, another window or app, or a project-file write); a change undone before Studio sees it shows no toast. A guest's view carries neither field.
