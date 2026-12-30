# Social clips

Propose short highlight clips from what each speaker says without a long pause (0.8 s) in the episode as it's edited now, and export WAV + JSON sidecars to `export/clips/`.

## MCP and CLI

- `propose_social_clips_tool` (also `podcast clips propose` and the Deliver stage's Find clips, the `ProposeSocialClips` command, not a guest command; at `agent_review` `required`, an agent's call applies directly when it replaces nothing—only approved or manual clips exist—and is held for the host when any unapproved candidate would be dropped) — a rerun keeps approved and manually added clips and replaces the other candidates; new proposals skip what a kept clip on the same track plays, also where it plays again as a teaser, and `max_clips` counts new proposals only. Heuristic ranking (hooks, energy, duration, sentence-like starts; mid-utterance chunks are demoted). Energy comes from each track's own waveform pyramid (`track:<id>`), which is built inline first when missing, so the first propose call on large, freshly imported media can take a few seconds.
- `social_clip_report_tool` — markdown summary
- `approve_social_clips_tool` (also `podcast clips approve`) / `reject_social_clips_tool` — batch approve/reject in one undo step via `ApproveSocialClips` (host only; an agent is refused at every `agent_review` setting) and `RejectSocialClips` (held for host at `required`; at `off`, an agent may reject or delete only unapproved clips it created).
- At `agent_review` `off`, an agent may retime (`UpdateSocialClip`), retitle (`UpdateSocialClipDetails` with `title` only), reject (`RejectSocialClips`), or delete (`DeleteSocialClip`) only unapproved social clip candidates it created; approving or unapproving via `UpdateSocialClipDetails.approved` is refused for agents at `off` (and held at `required`).
- `export_video_tool` with `clip_id` (also `podcast video clip ID`) — the clip as an MP4 in `export/clips/`, with optional burned-in captions; see [video editing](video-editing.md). `all_clips` (also `podcast video clip --all`, and **All approved clips** in the Video studio's Export tab) makes every approved clip in one go, each named after its title. A clip shows the crops of the shots in it, so for upright clips press **Auto-frame all shots** in 9:16 once (`podcast video framing auto --all-shots`)
- `export_social_clips_tool` (also `podcast clips export`) — audio only. Clips are cut from the master mix of the episode as it is edited now: a missing or older mix is made again first, which can take minutes on a long episode, and a mix that is current is used as it is. Each file gets a declick fade of `inaudible_cuts.micro_fade_ms` at its start and end, as a Part does. A clip that is retimed, retitled or moved by an edit while its file is written stays out of date. The clip's file is recorded through `submit_system_mutation` with `mode="save"`, `client_id="system:clips"`, `projection="full"`, journaling `SystemMutation` + `CommandAudit` with no history entry. Each export renders its clips in a private staging folder inside `export/clips/` and replaces each WAV and its JSON sidecar atomically, so a download or listing never sees a half-written clip, and a failed render keeps the previous file. The export records which recording spans each WAV holds, and a guest Editor link downloads the clip only while all of them are still shared, so removing or retiming the candidate does not take the file away, while cutting or muting its audio does ([share tokens](share-tokens.md)). A clip exported from a mix that did not match the edit has no record, and guests cannot download it. While it writes, the export holds its own lock file under `artifacts/exporting/`, so a Studio server in another process answers downloads with 409 `export_running` and shows guests "Exporting now." until it ends (#2806). The next export removes a staging folder a killed export left behind once it is a day old (only folders named like the ones an export makes). A clip id is reduced to letters, digits, `_` and `-` in the file name, and two clips whose titles and ids reduce to the same file name stop the export before any clip is written (`social_clip_filename_conflict`; invalid clip ranges raise `range_end_before_start` and unknown tracks raise `track_not_found`). At either `agent_review` setting, an assistant's call writes new files at once. If any WAV or sidecar it would write is already there, the whole call waits for the host as `ExportSocialClips` ([share tokens](share-tokens.md#decision-host-agent-edits-wait-for-the-host-by-default)). Approval cuts from the episode as it is then and replaces only files the request named (`export_names_changed` otherwise; a missing clip stops with `social_clip_not_found`). In Studio, approval starts an `export` background job (`"Export clips"`) that settles the item on admission and mixes and extracts off the project lock so other saves do not wait for the mix; from the CLI, it makes the mix current before taking the project lock and keeps the item pending (`pending_edit_changed`) if the project changes meanwhile.

The shortest and longest length count what plays: a cut inside an answer makes it shorter, and an ad or a pause
put into it ends it there. Title, caption and excerpt leave out words that are cut or muted (`clips/answers.py`). They follow later
cuts, mutes and corrections too: every list, page, feed and sidecar reads them through `clips_as_heard`
(`clips/heard.py`), so a word cut after the clip was found is not published. A title you wrote stays as written, unless it is just the clip's own first words, which follow it.
A split by speaker gives each found clip to the lane that says most of it (`edits/social_clip_lanes.py`). When a track is removed, its clips go to whoever else speaks in them and wait for approval again, and one that nobody else speaks in is removed with it. When a track gets another recording, its suggested clips leave with the old words, and the clips you approved or made wait for approval again. Undo brings all of it back.

`podcast clips propose --platform PLATFORM --max N` and `podcast clips approve --ids ID,ID` write the same named document commands as the MCP tools, with one history step per change. Omit `--max` or pass zero for the configured limit; positive values cap new proposals, and negative values are rejected. List, report and audio export retain their existing paths.

The Deliver stage saves a clip's title and approval with the host-only `update_social_clip_details` document command (one undo step): a title is trimmed, capped at 200 characters and refused if it holds control or hidden format characters (the joiners in emoji and Persian words are fine), an empty title clears it, and approving or unapproving sets `approved` and `review_required` together. A title that really changes also clears the clip's saved export reference (see the exported-files note below); approval alone does not. It is not an MCP tool.

On a Deliver clip card, Escape cancels an active touch drag on the In or Out
field even when the field lacks keyboard focus. The preview returns to the saved
bound and lifting the finger does not commit that drag.

Keyboard focus on either waveform trim slider outlines its visible grip. The full
slider remains available for mouse and touch input.

A clip follows its audio through cuts, opened time and moves (see
[Remap after ripple deletes](timeline-comments.md#remap-after-ripple-deletes)). A cut that takes all of a clip takes
the clip, and one that takes a part of it shortens it. Restoring that cut brings the clip back as it was, unless
someone changed its start or end since. The cut's record in `editorial.edit_log` keeps it (`edits/seam_clips.py`).

The exported-files listing marks saved clip audio current when a candidate's
`exported_path` names that file using the workspace-relative path recorded by the
export writer. Changing a clip's start, end or title clears that reference, so an
edited clip's earlier file lists as out of date until the clip is exported again;
approving, unapproving and saves that change nothing keep it. Projects edited
before this change keep their old reference. An older or unreferenced clip remains
listed and downloadable.

The export also notes what the file plays (`export/clip_audio.py`, kept in
`artifacts/export_held_audio.json`): the pieces in the clip's window with their mutes,
fades and volume, and each track's effects and fader. A mute, a volume change or a
piece dragged away inside the clip makes its file out of date, an edit elsewhere in
the episode doesn't, and Undo brings it back. A file from before this note goes by the
reference alone.

Titles/captions truncate at word boundaries. Platform presets: `.agents/defaults/pipeline.yaml` → `social_clips.platforms`. The merged config type (`EffectiveConfig`) lives in `podcast_mcp.config.defaults`. For transcript-grounded titles and short posts for approved clips (validated strictly against each clip's timeline span and merged into exported `.json` sidecars upon host approval; one that no longer holds is marked there with the reason, and the caption comes from what is heard), use `propose_grounded_copy_tool` / `decide_grounded_copy_tool` (an agent may propose, and `decide_grounded_copy_tool` is refused for an agent; `podcast feed copy ...`, skill `podcast-show-notes`).

## Timebase

`SocialClipCandidate.start`/`end` are **timeline** (deliverable) seconds. They are
picked on that clock too, because export cuts the current master mix, which lives on the edited
timeline. Only a project that has turns but no words is picked from on the recordings' clock, and its
candidates are mapped through `SessionTimeline`; turns that fall entirely inside removed material are dropped. See [docs/episode-format-v2.md](episode-format-v2.md) for the two clocks.

For a host spot check around a candidate's In or Out time, use
`audition_context_tool` with `detail="full"` to get measured levels and detected
speech from the fresh dialogue stems. Listen to the export preview before approving.
If you stage a cut while preparing the clip, inspect its `cut_edges` in the same
host report to find where to listen around the selected timeline edges.
Use `detail="visual"` to see where the placed transcript words begin and end in
the candidate window, including when only part of a word survives a cut (on a record-room recording, more than half of it must play). The
combined waveform lets you inspect dialogue overlap in that same window.

For an edited or stale window, request host `fresh=true` to inspect the rendered dialogue around the candidate without rebuilding the export.

## Skill

`.agents/skills/podcast-social-clips/SKILL.md`

## Video (planned)

See [ROADMAP.md § Video milestone](../ROADMAP.md#video-milestone). Timestamps on `SocialClipCandidate` are canonical for future video work.
