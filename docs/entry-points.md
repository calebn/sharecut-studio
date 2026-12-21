# Entry points (capability registration)

Product capabilities are registered in [`contracts/capabilities.manifest.json`](../contracts/capabilities.manifest.json).
That file is the contract for **which host surfaces** exist (ShareCut Studio command / GUI / keyboard / **host** MCP / CLI / skill). Adapters stay thin; business logic stays in `services/`.

It is **not** the share ACL. Token bits live in [`share_capabilities.py`](../src/podcast_mcp/services/collaboration/share_capabilities.py); guest MCP tools in [`remote_mcp/allowlist.py`](../src/podcast_mcp/services/remote_mcp/allowlist.py); share HTTP in the guest OpenAPI export. The capabilities catalog MCP column lists **host stdio / local GUI Streamable HTTP** names (`split_clip_tool`, `play_audio_tool`) — the same `MCPServer` on `podcast-mcp` stdio and on `http://127.0.0.1:8765/mcp` (and optionally scoped at registration via `mcp_profiles` in the manifest and [`util/mcp_profiles.py`](../src/podcast_mcp/util/mcp_profiles.py)). Share agents call guest HTTP / `guest_submit_document_command`, never those host names. `omit.guest` is a documentation Host-only annotation — not `has_capability`. Do not add `guest_*` to `surfaces.mcp`.

## Architecture

```text
Capability Manifest  →  make generated-check (CI / pre-commit)
        │
        ├─ ShareCut Studio: COMMANDS + keymap → execute(id) → services / document sync
        ├─ MCP / CLI: thin wrappers → same services
        └─ Skills: instruct agents which MCP/CLI to call (no FFmpeg forks)
```

Rules:

1. **Service first** — never put mix/encode/edit logic in GUI, skill markdown, or MCP adapters.
2. **Command bus for ShareCut Studio** — if the capability has GUI chrome, it must have a `surfaces.command` and call `execute(id)`.
3. **Keyboard** — required when `industry_standard_key: true`; otherwise set `omit.keyboard_reason`.
4. **Agent (enforced)** — every row declares `effect`. `project` means the action changes the saved episode project, review state, transcripts or artifacts (record take state in `artifacts/session/sync.db` counts, so record start, pause, resume and stop are `project`); `session` means live, unsaved working state (transport, playhead, selection, solo, presence, clipboard); `view` means only how this client shows things (layout, zoom, panels, modes, dialogs). An `effect: project` row must list `surfaces.mcp` or `surfaces.cli`, or carry an owner-approved `omit.agent_reason`; `make generated-check` fails otherwise, and also fails a reason left beside an agent surface. Every `surfaces.mcp` name must be a registered tool, and every `surfaces.cli` entry (a string or a list, one command per entry, such as `podcast edit delete-clips --mode ripple`) must resolve in the real Typer tree, options included. An agent twin calls the same service as the GUI; where the GUI sends a document command, the twin submits that command with `submit_host_document_command` (`services/document_sync`), so open tabs see it and History can undo it. One tool may serve several rows (`cut_time_range_tool` covers several cut rows through the same `edits/cut_application` rules the Review Queue reads). Add `skill` only for multi-step procedures.

   **Per document command.** Rows only see edits that have a catalog command, and the Inspector, marker lanes, Deliver and header call `gui/web/src/api/documentEdits.ts` directly. So `services/document_sync/registry.py` holds one `CommandSpec` per document command type, and each spec carries a required decision for the `gui`, `mcp` and `cli` surfaces: `named(...)` (the registered tools or `podcast ...` commands that perform the edit, resolved like a row's `surfaces.cli`), `exempt(reason)` (the surface deliberately has no twin) or `gap(reason, ...)` (a twin is missing; `partial=True` with the covering names when it covers only some actions). A `gui` decision is `named` exactly when the non-test, non-generated, non-story sources under `gui/web/src` send the type (`DocumentCommand.<Type>` or `type: "<Type>"`); otherwise it is `exempt`. A spec that omits a decision does not construct, and a type with no spec fails at import, so a new command cannot land without all three. `make generated-check` fails when the registry and `schemas/document-commands.schema.json` disagree, when the GUI sends a type whose `gui` is not `named` (or the reverse), when a name or command does not resolve, when a spec has no twin and no gap, when a gap sits on a type that now has both surfaces (so the gaps only shrink), and when a type is not in the schema. [`contracts/edit-surface.json`](../contracts/edit-surface.json) (schema `schemas/edit-surface.schema.json`) no longer lists commands: the checker builds that view from the registry and validates it against the schema. Types the GUI never sends are `exempt` for `gui` (a scan of `gui/web/src` finds no sender) and every one of them carries a real `mcp` and `cli` decision, checked like the GUI-sent ones: the view the checker validates lists every registered document command type. The contract file still holds `manifest_rows_without_cli` and `manifest_rows_without_mcp`: an `effect: project` row with a `gui` surface needs both `surfaces.mcp` and `surfaces.cli` unless the row is listed there, and a listed row that gained the surface fails until you remove it. **Generic reach.** Every spec without a `generic_refusal` is reachable by type through `submit_document_command_tool` (MCP, with `document_command_schema_tool` to discover types and payload schemas) and `podcast doc submit TYPE --project P --payload JSON|@file` (with `podcast doc list` and `podcast doc schema TYPE`), both on `services/document_sync/generic.py`. They validate the payload with the registry's model (an unknown top-level field is refused, not dropped; nested objects keep pydantic's default of ignoring extras), then submit through `submit_host_document_command`, so the edit is a typed journal row, one history step and undoable, and neither tool is on a guest allowlist (by default an agent's call is held for the host). A spec whose named tool does work a bare submit cannot sets `generic_refusal` with the tool to use (for `InsertSegment`, it pins the segment version and previews; for `SetFeedShow`, it resolves or creates the show before linking the episode). `ExtractRoomToneBed` and its pair `ClearExtractedRoomToneBed` (not guest commands; by default an agent's call is held for the host, and when the host lets assistants apply directly it applies at once) show all three surfaces: the track inspector's **Room tone** row (`track.extractRoomTone`, `track.clearRoomTone`), `extract_room_tone_bed_tool` / `clear_extracted_room_tone_bed_tool` and `podcast track room-tone extract|clear`, with no gap. `ReplaceRoomToneBed` (by default held for the host when an agent calls it; applied at once when the host lets assistants apply directly) completes the set: the inspector's **Use room tone from…** picker (`track.replaceRoomTone`), `replace_room_tone_bed_tool` and `podcast track room-tone replace --session S --participant P [--track T]`. `KeepRoomToneBed` (by default held for the host when an agent calls it; applied at once when the host lets assistants apply directly) answers the ask a later session's bed raises: the **Keep current** button (`track.keepRoomTone`), `keep_room_tone_bed_tool` and `podcast track room-tone keep --session S --participant P`, with no project change. A command a named tool does not cover is `named(GENERIC_MCP)` / `named(GENERIC_CLI)` in its spec, never a gap. `SetAgentReview` is the host's switch for whether assistants wait for review: it is set from the Studio Settings switch (**Let AI assistants apply edits without asking**) and `podcast episode set-agent-review --mode off|required` (`exempt` for MCP, because an assistant never changes it, and both generic submits refuse it). The generic path submits as an agent, so it can propose but not host-apply an `EditSelectedRange` (`daw.range.mute` keeps a partial CLI gap: an agent cannot approve the proposal either), and `SetTrackMedia` takes audio already in the workspace `raw/` folder, not an upload (`daw.media.import` keeps a partial CLI gap). A generic closure is real only when the payload's baseline is readable on that surface: `podcast edit list-envelope` prints the `SetEnvelope` baseline and `podcast clips list` the social clip ids. The named social clip MCP tools (`approve_social_clips_tool`, `reject_social_clips_tool`, and `propose_social_clips_tool`) and CLI commands (`podcast clips propose`, `podcast clips approve`) write typed rows directly through the same command dispatcher; their rows also name the generic MCP and CLI submit commands. To add an edit, add its payload model in `payloads.py` and its handler and the type's `CommandSpec` in `registry.py`: the generic tool and CLI then reach it with no further code, and a named tool or `podcast` command is sugar you add only for a better interface. Do not record a gap on your own: a new `gap`, `exempt` or `manifest_rows_without_*` entry needs owner approval (Caleb) and a change to the pinned lists in `tests/test_capabilities_manifest.py`, which fails on any addition and on any closed gap left in the list. When you close a gap, replace its `gap(...)` with `named(...)` and delete its pinned name.
5. **Guest** — share/remote MCP stays on the guest allowlist (`allowlist.py`). Host capabilities with `omit.guest: true` are documented as host-only; runtime share gates use `has_capability` + document-command allowlists.
6. **Presence** — every GUI surface declares `presence` (Look / Hear / Do rubric in [`docs/session-sync.md`](session-sync.md) § Follow scope); `cursor: anchor` surfaces must render `data-presence-anchor` via `presenceAnchorProps`.

**Focused clip handles:** `edit.setClipFade` and `edit.trimClipEdge` route Left/Right nudges through the sole keymap listener before playhead navigation. Their focused-handle predicates describe focus ownership; handlers separately require `canApplyPass12`, so a denied edit still consumes the focused arrow. Clip-local previews share pointer clamping and save once through the existing document commands on key release or normal blur. Escape cancels locally. The manifest keeps the canonical first key (`ArrowLeft`); generated shortcut notes name both Left/Right directions.

**Touch column:** `surfaces.touch` names the touch gestures that run a command: `long-press-arm-drag`, `long-press-empty` (the create menu), `hold-nudge`, `double-tap`, `swipe-left`, `pinch` and `two-finger-tap`. The vocabulary is `TOUCH_GESTURES` in [`gui/web/src/timeline/inputContract.ts`](../gui/web/src/timeline/inputContract.ts), the touch grammar's single source; `make generated-check` keeps the schema's enum equal to it and refuses a touch value on a row without a command. Which commands carry which gesture is derived, not hand-kept: `inputContract.manifest.test.ts` fails unless each row's column equals what the create menu, each hit kind's `command` and the Commands and shortcuts dialog's Gestures rows say runs it. The docs catalog shows it as the Touch column.

**Playback speed exemption:** the player's speed button and Shift+. (`transport.cyclePlaybackSpeed`, capability `daw.transport.playbackSpeed`, effect `view`) set a listening preference kept on one device. It has no MCP tool or CLI command because an agent has no ears and the speed is never saved in the episode; chosen speed also applies to timeline playback and play-until auditions; source-preview Hear, seam Hear and selected-range Hear stay at 1×.

**Long-press exemption:** the mobile Long-press gesture opens different existing selection or correction actions according to its target (clip, comment, or transcript word). It has no single command ID. The Commands and shortcuts dialog's Gestures group keeps that behavior as a documented exception; comment resolution has the command ID `comment.resolve` and capability `daw.review.resolveComment`.

## Adding a new capability

1. Implement / extend the **service** (with tests).
2. Add or update a row in `contracts/capabilities.manifest.json`, with its `effect`. A `project` row lists the MCP tool or CLI command that makes the same change.
   - For a command surface, include its default `COMMANDS[id].when` predicate in manifest `gates`. The manifest `gates` equal `[COMMANDS[id].when]`; a handler prerequisite the predicate lacks belongs in the catalog `when`, not the manifest. List every GUI surface that renders the command in `surfaces.gui`: `commands/manifestSurfaces.test.ts` scans the controls and fails a surface it cannot find in the row. Keep the governance tests free of per-command exceptions.
   - GUI chrome must set `surfaces.gui` **and** a non-empty `tooltip` (toggles also need `tooltip_pressed` + `"toggle": true`).
   - Copy is generated to `gui/web/src/capabilities/copy.ts` (`capabilityTooltip`) — do not hardcode toolbar/handle strings in React.
3. Add only the declared adapters:
   - ShareCut Studio: `gui/web/src/commands/catalog.ts` + `register.ts` + chrome → `execute`
   - Keyboard: `gui/web/src/keymap/registry.ts` (if industry / product wants it)
   - MCP: `mcp/tools/` + `register_all`
   - CLI: `cli/` twin
   - Skill: `.agents/skills/` only if agents need a workflow
4. Run `make generated-check` and `make schema-export` (and `make cheatsheet` when keys change). New MCP/CLI/pipeline ids also appear on `make generated-check` automatically ([progress.md](progress.md)).

`agent.transcript` includes host vocabulary read/write tools. CLI removal flags
and MCP replacement writes use `TranscriptPrecorrectService`; revision checks
and prompt limits stay in the service rather than adapters.
Explicit correction applies the named `PrecorrectTranscript` command through
`precorrect_transcript_tool` or `podcast transcript precorrect --apply`; the
read-only `precorrect_report_tool` and `podcast transcript precorrect-report`
read a saved step. Studio History displays the detailed result on request; it
does not send the correction command.

## Governance

| Gate | Command |
|------|---------|
| Local | pre-commit hook `capabilities-manifest` (adapters + docs catalog) |
| CI / `make ci` | `make generated-check` |
| Frontend | `gui/web/src/commands/governance.test.ts` (single keydown listener), `gui/web/src/commands/manifestSurfaces.test.ts` (gui rows and gates), `gui/web/src/keymap/sharedKeys.test.ts` (shared key order), `gui/web/src/timeline/gestureGovernance.test.ts` (one gesture router, and the surfaces that keep their own gesture across `src/`), `gui/web/src/commands/controlSetters.test.ts` (controls use `execute`), `gui/web/src/ui/dialogSheet.test.ts` (sheet opt-out reason), `gui/web/src/timeline/inputContract.manifest.test.ts` (touch column) |
| Unit | `tests/test_capabilities_manifest.py` |

Hard fail when a `COMMANDS` / keymap / registered MCP tool / skill is missing from the manifest (hubs/deprecated skills live under `hub_skills`), when an `effect: project` row has no MCP or CLI surface and no `omit.agent_reason`, when a `surfaces.cli` entry names a command or option the `podcast` CLI does not have, or when the published docs catalog is stale. The catalog shows each row's effect; an approved agent reason appears in its CLI column.

Repo automation skills such as `sharecut-poteto` and the upstream UI design skill `impeccable` also live under `hub_skills`: they guide contributors but do not add a ShareCut Studio product command or MCP tool.

## Matrix

Phone Editor links offer the same Undo and Redo commands in the Player and
History. The tap targets, shortcuts and Commands and shortcuts use the existing
history actions for the Editor's own steps.
Going back to an earlier point is host only (an agent is refused) and saving a
snapshot is the host's or an agent's, in the
GUI, `history_restore_tool` and `history_snapshot_save_tool`, and
`podcast history restore` and `podcast history snapshot save`.

Live browsable matrix: [docs.sharecut.studio/#/capabilities](https://docs.sharecut.studio/#/capabilities)
(auto-generated from the manifest via `make schema-export`). High-level product view:

| Area | Typical GUI | Keyboard | Agent |
|------|-------------|----------|-------|
| Transport / tools / edit / history | ShareCut Studio chrome | See `make cheatsheet` | session / edit / history MCP |
| Presence / follow | Avatar stack, ghosts, Following pill | Escape unfollows | `get_session_presence_tool` / `guest_get_session_presence` |
| Bounce / export | Deliver stage | Mod+E (a range selected: exports it in place from Edit; otherwise opens Deliver) | `podcast-bounce-export` / `podcast-master-export` |
| Pipeline / transcript / NL / clips | Pipeline tab / inspectors | F2: inline correction on a focused Navigate word; native Enter seeks | matching skills + MCP |
| Guest review | Share SPA | — | guest remote MCP allowlist |

Shortcut cheatsheet: [daw-shortcuts.md](daw-shortcuts.md) / [ux shortcuts](https://ux.sharecut.studio/#/shortcuts).
Contributor recipe stays in this file; the JSON contract is [`contracts/capabilities.manifest.json`](../contracts/capabilities.manifest.json).

### Pre-compression acoustic de-bleed

`debleed_tracks_tool` (`podcast edit debleed`) runs the pre-compression hybrid Dugan + lag-compensated expander + spectral de-bleed engine across aligned dialogue tracks and persists `Track.debleed` metadata and `artifacts/debleed/<track_id>.wav` artifacts. `set_track_debleed_tool` (`podcast edit set-debleed`) enables or bypasses per-track de-bleed (`Track.debleed_disabled`). Both run under the render lock via `run_audio_edit` and journal one `ExternalMutate` row per apply. See [audio engineering](audio-engineering.md#decision-pre-compression-hybrid-acoustic-de-bleed) and [session sync](session-sync.md).

Studio **Find and replace transcript** is a toolbar and Commands and shortcuts action for the host and for an Editor link (`transcript.findReplace`, capability `daw.transcript.findReplace`). It previews literal source-keyed replacements through `POST /api/transcript/replacement-preview` (an Editor link uses `/api/review/{token}/daw/transcript/replacement-preview`) and applies them through `ReplaceTranscriptMatches`. Both delegate to `TranscriptService`; a Commenter or Viewer link cannot reach either. Host agents use `find_replace_transcript_tool` or `podcast transcript find-replace` (preview, then the same command with its preview token; pass `only` / `--only N`, the 0-based position in the preview's `matches`, to replace just that one match, which cannot be combined with `dry_run`).

The host **Adjust word timing** capability (`daw.transcript.adjustTiming`, command `transcript.adjustTiming`) opens the selected word's inline Wordbar from its inspector or Commands and shortcuts. It uses native keyboard range controls and exact numeric fields; no global shortcut is registered. Saving uses `SetTranscriptWordTiming` (not a guest command) through `TranscriptService.set_word_timing`; host agents submit the same command with `set_word_timing_tool` or `podcast transcript set-word-timing`. See [Wordbar source timing](daw-editing.md#wordbar-source-timing).

`daw.range.mute` exposes registered `propose_range_mute_tool` for agent proposals with a serialized exact target and explicit retry command ID. It submits pending state through the existing document service; interactive host approval remains separate. `daw.range.cut` has the twin `propose_range_cut_tool` (and `podcast edit propose-range-cut`), which seals a timeline interval on chosen lanes and proposes an exact cut the same way (`mode` `gap` by default, or `ripple` to close the span on every dialogue lane when the host approves it). `EditSelectedRange` takes `targets`, one exact target per speaker (track set), and applies or proposes them together as one history step; the Script's Find bar "Cut all" sends one target per speaker, and `podcast doc submit EditSelectedRange` or `submit_document_command_tool` reaches the same multi-target payload. See [reviewed bleed ranges](transcript-reconcile.md#reviewed-bleed-ranges).

Studio **Copy** and **Paste** (`daw.edit.copy`, `daw.edit.paste`) have the twins `copy_segment_tool` / `podcast edit copy-segment`, which return the clipboard (`{duration, extracts}`), and `paste_segment_tool` / `podcast edit paste-segment`, which submit it as `PasteSegment` with the GUI's payload; a clipboard the project cannot take fails with a coded `paste_*` error and writes nothing. Both adapters build that payload only in `submit_paste_segment` (`services/document_sync/host_submit.py`). `move_segment_tool` is not a Paste twin: it closes the source range instead of keeping it and opening a gap.

The Clip inspector's **Start** Scrub field and **Move to track** toggles use the existing `edit.moveClips`
capability. Its local preview shares `computeClipMoves` and `laneMovePreview` with
dragging. Committing the field submits `MoveClips`; Escape and a no-op submit nothing.
The local owner token is checked again inside the existing track mutation queue.
This adds an inspector GUI entry without a new server command or MCP name.

The host Clip inspector opens **Automatic reduction**. Its **Restore original
audio** action is `edit.restoreClipBleed` and capability
`daw.edit.restoreClipBleed`, with the distinct `restoreClipBleed` GUI surface.
The existing `clipInspector` surface remains mapped to `daw.edit.moveClips`.
Restore has a host-project gate, no guest mutation surface, no default keyboard
shortcut and no Commands and shortcuts entry. Host agents use `inspect_clip_bleed_tool`
and `restore_clip_bleed_tool` through the same inspection and document service.
The explicit inspection returns an opaque current-occurrence target; ordinary
project and session selection payloads do not carry it.

Video has one read-only probe, capability `daw.video.frame`: `podcast video frame --project P --camera C --at SEC [--json]` and `camera_frame_tool`. Neither is a guest tool, and both are read-only. The tool takes `project_path`, `camera_id` and `at_sec` (timeline seconds). Errors: `project_has_no_video` (no cameras), `invalid_time` (`at_sec` negative or not finite), `camera_not_found` (unknown camera id), `project_unreadable` (damaged project file or history index).

The camera Program has one MCP tool and one CLI group, capabilities `daw.video.program`, `daw.video.programMode`, `daw.video.directorParams`, `daw.video.pinShot`, `daw.video.unpinShots`, `daw.video.shotAngle` and `daw.video.reviewShots`. `video_program_tool(project_path, action, mode?, director?, shot_ids?, shot_id?, cam?, also?, start?, end?)` takes `action` `show` (read-only: mode, director settings, switch count, each shot with its reason, layout and `locked_by`, the unreviewed ids and unsynced cameras), `mode` (`mode` `auto` or `manual`, document command `SetProgramMode`) or `params` (`director`, a dict of `min_shot_sec`, `max_shot_sec`, `interjection_sec`, `lead_in_sec`, `recut_window_sec`, document command `SetDirectorParams`), `pin` (`cam`, `start`, optional `end`, optional `also` for a split or grid, document command `PinShot`; with no `end` the pin runs to the next cut: the end of the shot under `start`, else the next shot's start, else the episode end), `unpin` (`shot_ids`, or `start` and `end`, document command `UnpinShots`; it frees pinned or reviewed shots and clears the review; the reply adds `still_locked`, the shots an open comment still holds), `angle` (`shot_id`, `cam`, optional `also`, document command `SetShotAngle`; the shot becomes pinned) or `review` (`shot_ids`, or none for every unreviewed director shot, document command `MarkShotsReviewed`). The CLI is `podcast video program show|mode auto|manual|params --project P [--min-shot S] [--max-shot S] [--interjection S] [--lead-in S] [--recut-window S] [--json]`, `pin CAM --start S [--end S] [--also CAM]`, `unpin [--shot ID]... [--start S --end S]`, `angle SHOT CAM [--also CAM]` and `review [--shot ID]...`, each with `--project P [--json]`. All six commands are host-only and a share role is refused. The agent rule is `HOLD` (an agent's call is held for the host by default, and applies at once when the host lets assistants apply directly) except `MarkShotsReviewed`, which an agent is refused (reviewed means a person watched the shot). A pin overwrites whatever lies under its range, and the director never re-cuts pinned, reviewed or open-comment shots. In auto a pin or an unpin re-cuts the window around it, so no auto shot beside it is left under the shortest shot; in manual the fragments stay. A command that changes nothing (the same pin twice, unpinning an auto shot, reviewing a reviewed shot) replies `changed: false` and records no step. Each change is one History step and replies `changed`, `switch_count`, `summary`, `shot_id` (the shot a pin made or an angle changed, else null), `history_head_id` and `edit_head_id`. Errors: `project_has_no_video` (`auto`, `params`, or `show`, with no cameras), `director_params_empty` (no setting named), `invalid_director_params` (`max_shot_sec` under twice `min_shot_sec`), `invalid_payload` (an unknown or non-finite field), `invalid_arguments` (the tool's `mode`, `params`, `pin` or `angle` action without its argument, an unknown action, or a pin outside the episode), `camera_not_found`, `camera_unsynced` and `camera_has_no_media_here` (a camera that is unknown, has no sync, or does not have media across the whole range, so the message names the part it covers), `shot_not_found` (any named shot is missing, and then none is changed), `invalid_payload` (`unpin` with ids and a range, or neither, or an empty id or camera).

The Studio newer-segment notice is the GUI sender for `UpdateSegment`: a user selects one copied clip, explicitly reviews the exact newer version, then confirms using that read-only preview revision. The named CLI/MCP methods remain unchanged.
