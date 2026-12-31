# Natural language editing

Podcast MCP supports agent-driven editing in any **MCP-capable client**. Editing is **non-destructive**: decisions live in `episode.sharecut`; raw audio in `raw/` is never overwritten.

## Editing MCP tools

The server publishes each tool's description and argument schema (`tools/list`; source in [mcp/tools/](../src/podcast_mcp/mcp/tools/)), and `podcast <command> --help` does the same for the CLI. This section only says which tool to reach for.

| To | Start with |
|----|------------|
| Find what was said | `build_edit_context`, `get_transcript`, `search_transcript_tool` |
| Cut by words or time (approval by default; transcript refine done or waived first) | `cut_text_match_tool`, `cut_utterance_tool`, `cut_words_tool`, `cut_time_range_tool`, `apply_edit_plan_tool` |
| Remove time from every dialogue track (transcript refine done or waived first) | `ripple_delete_tool`, `ripple_delete_text_tool`; `suggest_handoff_cut_tool` first at a narrative transition |
| Tighten fillers and pauses | `propose_edits`, then `apply_edits`; `shorten_gaps_tool` for pauses alone. Listen first; don't bulk-apply |
| Rearrange | `move_segment_tool`, `move_by_text_tool` (every dialogue track); `move_clips_tool` (only the named clips); `copy_segment_tool`, `paste_segment_tool` |
| Review what is pending | `list_edit_decisions_tool`, `triage_review_queue_tool`, `play_pending_preview_tool` |
| Check a cut you can't hear | `audition_context_tool`, `join_quality_tool`, `join_qa_sweep_tool` (join scores are advisory) |
| Correct the transcript | `correct_transcript_tool`, `correct_transcript_phrase_tool`; `apply_transcript_cleanup_tool` for a batch in one undo step; [transcript workflow](transcript-workflow.md) |
| Undo | `history_status_tool`, `history_undo` (host by default), `revert_applied_edit_tool` ([restore](#restore-an-applied-edit)), `reject_edits_tool` (your pending edits) |
| Reach a document command with no tool of its own | `document_command_schema_tool`, then `submit_document_command_tool`; prefer the named tool, which adds its own checks |

Agents compose NL requests: **search transcript → read timestamps → call primitive tool**.

A host agent's edits wait for the host's approval by default (`agent_review` `required`): a reply of `pending_host_approval` means stop and wait, not retry. The host approves in Studio or with `podcast edit approve`; a held pipeline run, audio or video export, or storage transfer needs Studio running. The host can switch review off (**Let AI assistants apply edits without asking** in Studio's Settings, or `podcast episode set-agent-review --mode off|required`), and an agent must never run that command itself. Which calls are held, proposed or refused is the decisions "Host agent edits wait for the host by default" and "The host chooses whether assistants wait for review" in [share tokens](share-tokens.md); `document_command_schema_tool` lists each command's outcome. An agent's CLI document commands are held the same way ([setup.md § Commands in a coding agent's terminal](setup.md#commands-in-a-coding-agents-terminal)).

## Reading audition evidence

`audition_context_tool` and `podcast play context` measure what a listener would hear. Run one on every applied join before export. Confirm an `echo_risk` by listening or from its per-pair evidence before gating with the `podcast-mute-bleed` skill.

- With `detail=visual`, a marker's or word's `t` is its timeline second and `x` its place on the plot, from 0 to 1. `visuals[].word_boundaries.entries` lists each placed word with `t`/`t_end` and `x`/`x_end`; cut-away and ignored words have none. `combined_waveform` stacks the first four dialogue lanes on one axis, and a lane whose audio doesn't cover the whole window is blank.
- When stems lag behind current edits, pass `fresh=true` (`--fresh`) to render the window on demand, or `compare_edit_id` (`--compare`) to see it before and after one pending remove or mute without applying it.
- `speech_activity` reports the speech detector, not the truth: use it and `edits.pending[].cut_edges` to choose what to listen to. Approval still goes by the audio checks, and a person's listening.
- A guest's share context leaves out acoustics, join continuity and cut edges.
- The transcript intervals that `play --follow-transcript` returns identify captions, not all the audio that survives processing.

## Cancelling a long tool

A host MCP call is cancelled by `notifications/cancelled`, or by the client dropping the request:

- `export_audio_tool` and `bounce_audio_tool` stop the running encode.
- `render_preview`: stops a wait for the render lock, and the render between steps and at some points inside the mix and reconcile. A running ffmpeg render finishes.
- `pipeline_run` without Studio running in the same process: checked before each step and inside steps that poll it, such as transcribe, prosody and conversation alignment. With Studio's job manager the run is a Studio job with its own **Cancel**; the request's cancel does not reach it.
- Other host tools stop at a render lock wait. A pipeline run nested in the call, such as `render_final`, checks between steps, and some long work (transcription, reconcile, fetching freed originals) checks between items.

A cancelled request may get no reply, so check the files or make the next call.

## Tool errors

An anticipated refusal returns `structured_content {ok: false, error, error_code}` with the message the CLI prints. `project_busy` means another writer holds the project or render lock: wait, then repeat the call. A bare `Error executing tool <name>` is a bug; the server log has the traceback. See [contributing.md § MCP tool errors](contributing.md#mcp-tool-errors).

## Skills

- Editing: `.agents/skills/podcast-edit-natural-language/SKILL.md`
- Narrative focus (tangents, target length, spine): `.agents/skills/podcast-focus-episode/SKILL.md`
- Cut boundaries: `.agents/skills/podcast-inaudible-cuts/SKILL.md`
- Tighten: `.agents/skills/podcast-tighten-dialogue/SKILL.md`
- Audio cleanup: `.agents/skills/podcast-audio-cleanup/SKILL.md`
- Transcript workflow (hub): [transcript-workflow.md](transcript-workflow.md), `.agents/skills/podcast-transcript-workflow/SKILL.md`
- Transcript refine (agent text fixes): `.agents/skills/podcast-transcript-refine/SKILL.md`
- Transcript reconciliation (bleed/audibility): `.agents/skills/podcast-transcript-reconcile/SKILL.md`
- Transcript precorrect (rules): `.agents/skills/podcast-transcript-precorrect/SKILL.md`
- Transcript correction (quick): `.agents/skills/podcast-transcript-correct/SKILL.md`
- Chapters: `.agents/skills/podcast-chapter-markers/SKILL.md`
- Timeline comments / review TODOs: `.agents/skills/podcast-timeline-comments/SKILL.md` — [timeline-comments.md](timeline-comments.md)
- Playback: `.agents/skills/podcast-play-audition/SKILL.md` — *"play where they talk about X"*

## Edits by text

`ripple_delete_text_tool`, `cut_text_match_tool` and `move_by_text_tool` take the words of the phrase. Case, the punctuation around a word and the kind of apostrophe do not count, in `search_transcript_tool` either. In these edits, when nobody says the phrase as whole words, its last word may go on: "coffee" finds "coffees", and "art" never finds "start". Chinese, Japanese, Thai, Lao, Khmer and Burmese are written without spaces, so there a phrase is found inside a word as well, and the edit takes the whole word. A pause of more than 2 seconds in the show ends a phrase. A phrase said more than once is the first one that the show plays. `match_all` on `cut_text_match_tool` cuts every one. To name one later occurrence, use `at` on `RippleDeleteText`, or `source_at`/`destination_at` on `MoveByText`, (timeline seconds) through `submit_document_command_tool`, or cut by time.

## Which clock does a tool use?

Stored transcript and edit times are **source-media seconds**; rendered audio (stems, premix, export) is **timeline seconds**, and `search_transcript_tool` returns both. `cut_time_range_tool` and `apply_edit_plan_tool` take source seconds, but `ripple_delete_tool` and `propose_range_cut_tool` take timeline seconds. Tool clocks are declared in [util/tool_timebase.py](../src/podcast_mcp/util/tool_timebase.py).

## Editing CLI

`podcast --help` and `podcast edit --help` list the editing commands; playback, comments and transcript fixes are under `podcast play`, `podcast comment` and `podcast transcript`.

## Audio checks and the owner override

The automatic audio-quality and cut-position checks hold cuts from the CLI, host MCP and share MCP whose edge lands mid-word, whose join would be audible, or that cut another speaker. In Studio, the host's and an Editor's own cuts, and their approvals of pending cuts, count as chosen boundaries, so these holds do not apply to them. Approving a held command (an agent's ripple delete, say) still runs the checks. The checks are not a permission: the owner can apply any edit they hold without Studio, with `--override-audio-checks` on the CLI, or `override_audio_checks` on an MCP tool or document command that offers it (when review is required, an agent's call still waits for the host or is refused). `podcast edit held` lists which pending cuts the checks would hold and why, changing nothing. It also covers held agent commands. It approves everything on an in-memory copy, in approval order, through the same gates and follow-up steps as a real approval, and writes nothing. A pending cut that approval refuses (the transcript refine sign-off is missing or out of date, for example after a held track removal) is `held` with that reason, and approving stops there. With `--all` or multiple IDs, approval also leaves a pending cut over an unsure word `held`. Each `--json` row has a `status`:

- `held`: approval would hold or refuse it.
- `dropped`: an earlier suggestion cuts its audio, so approving removes it without applying it.
- `not_checked`: the preview cannot run this agent command (an effect change, say), or it comes after one that it cannot run, or after a pending cut that approval refuses and stops at, so nothing is claimed about it.

Play context omits `audio_check` for dropped and unchecked items and for commands that skip or override the audio checks. Review triage keeps held, dropped and unchecked edits out of `auto_clearable`, including when the approval preview fails.

The ripple-delete and pending-edit tools keep the bounds exactly as given under the override (no snapping). The override does not skip project-integrity holds (source geometry, recording identity, pad placement), and each use is recorded in History and the edit log with who overrode and through which surface.

The CLI's bulk `approve` and `apply-suggested`, the Review Queue's **Cut all** and a guest's multi-edit approve leave pending any pending cut (held commands are not filtered) that covers a word the transcript is unsure about; check the word with `low_confidence_words_tool`, then approve that one cut by its id.

Cut boundary optimization is on by default: [inaudible-cuts.md](inaudible-cuts.md). For punchline→pivot or “leave a beat” transitions use `suggest_handoff_cut_tool`, not word→word absorb; see [inaudible-cuts.md § Narrative handoffs](inaudible-cuts.md#narrative-handoffs).

Staged NL cuts (`cut_*`, `apply_edit_plan_tool`) also get **filler pacing**, as auto-tighten does ([filler-cut-quality.md § Filler pacing floor](filler-cut-quality.md)). When another dialogue stem is speaking in the window, a filler or NL cut goes to review as a session ripple that records the speech it would cut. Programmatic approval holds it. Approval by the host or an Editor in Studio ripples every dialogue track, never a one-track punch. With `tighten.speech_energy_guard.on_conflict: skip`, the NL cut is refused and the tighten hit is dropped.

## Long raw sessions: content cut before tighten

On a long raw session, cut content before tightening:

1. Content-cut from the end of the episode toward the start with `ripple_delete_tool`. Off-topic runs and meta talk first (latest first): `suggest_handoff_cut_tool` → `ripple_delete_tool(use_inaudible_opt=false)`. The dead start (`start=0`) goes last, because it shifts everything after it. Name in `track_ids` every track whose speech you mean to cut; speech on any other track needs confirmation.
2. Then run `propose_edits`. A done or waived refine stays clear through the ripple, because cut words still count as reviewed text ([transcript-workflow.md § What stales a refine decision](transcript-workflow.md#what-stales-a-refine-decision)). `propose_edits` sees only the kept words, so reject any tighten proposal made before the cut.

`analyze_focus_cuts` writes an outline (its `focus:*` proposals are optional and often empty, not a cut list) and is skipped when `focus.enabled` is false. Full order, CLI commands and rationale: [pipeline.md § Long raw sessions](pipeline.md#long-raw-sessions-content-cut-before-tighten).

## Edit reasons

- `filler:` and `pause:` — auto-tighten (`apply_edits` or pipeline `tighten_from_transcript`) when they need no review.
- `repetition:` and `restart:` (including `restart:retake:`) — always pending for listen-first review; never auto-applied.
- `nl:` — natural language or manual cuts (approve before render).
- `agent:` — bulk plan from an agent.

To take the silences out of one whole track and close it up without moving the others, use `strip_silence_tool`.

## Restore an applied edit

Read each record's `restore.state` from `list_applied_edits_tool` (`podcast edit applied`) first, then call `revert_applied_edit_tool` (`podcast edit restore-edit`). `ready` can be restored. `blocked` names the reason. `history_only` (trims, moves, clip deletes and other edits with no saved inverse) needs `history_undo`, which also undoes the rest of that History step and may need later steps undone first.
