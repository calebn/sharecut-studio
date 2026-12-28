---
name: podcast-social-clips
description: >-
  Find and export short social-media clip candidates from podcast transcripts.
  Exports audio, or video when the episode has cameras. Use for TikTok, Reels,
  Shorts, LinkedIn clips via MCP or CLI.
---

# Social clips

## Harness

**MCP:** `propose_social_clips_tool`, `list_social_clips_tool`, `social_clip_report_tool`, `approve_social_clips_tool`, `reject_social_clips_tool`, `export_social_clips_tool`, `export_video_tool`.

**CLI:** `podcast clips propose`, `podcast clips report`, `podcast clips approve`, `podcast clips export`, `podcast video clip`.

## Workflow

1. Episode should have `transcribe` + `merge_transcript` (or full pipeline through mix).
2. Prefer listenable audio: `artifacts/premix.wav` or `export/{name}.wav`. `{name}`
   is a portable sanitized export stem; e.g. `My Episode: Part 1/2` is
   `My_Episode_Part_1_2.wav` (never a nested export path).
3. `propose_social_clips_tool` with optional `platform` (`tiktok`, `reels`, `linkedin`, `youtube_shorts`) — adjusts max duration via `.agents/defaults/pipeline.yaml`. A rerun keeps approved and manually added clips and replaces the rest, so approve the ones you want before rerunning.
4. `social_clip_report_tool` — present top candidates with score, timestamps, title/caption suggestions.
5. The user picks clips and the host approves them in Studio or with `podcast clips approve`; approval is the host's decision, not an agent step.
6. Optional: draft transcript-grounded clip titles and short posts for approved clips via `podcast-show-notes` (`propose_grounded_copy_tool`, then the host accepts in Studio or with `podcast feed copy accept`); accepted copy updates clip titles and enriches exported JSON sidecars.
7. `export_social_clips_tool` → `export/clips/*.wav` + sidecar JSON per clip. After an edit it mixes the episode again first, which can take minutes on a long one. While `agent_review` is `required`, a call that would replace a file replies `pending_host_approval` and writes nothing: stop, do not retry, and tell the host it waits in Studio. Export clips that have no files yet in a separate call.

## Agent refinement

- Promote/demote candidates in conversation; use `reject_social_clips_tool` for bad picks.
- Narrow boundaries with `cut_time_range_tool` on the source track if a clip starts/ends late (re-propose optional).
- Use `search_transcript_tool` when user asks for clips about a topic (*"clips about pricing"*).

## Video

When the episode has cameras, `export_video_tool` with `clip_id` (CLI `podcast video clip ID`) writes the clip as an MP4 to `export/clips/`, on the clip's own range and with the current mix. `preset` picks the shape: `social_vertical` (9:16, the usual one), `social_square` or `social_portrait` (4:5). `burn_captions` draws the captions and marks the word being said. `all_clips` instead of `clip_id` (CLI `podcast video clip --all`) makes every approved clip in one go, named after their titles, with the same `preset` and captions; pass on `summary` and `warnings`, which say what wasn't exported and why. Crops come from the Reframe tab or `video_picture_tool`. Without cameras it answers `no_video`: export audio instead. At agent review `required`, if an MP4 it would write is already there the reply is `pending_host_approval` and nothing is rendered: stop, do not retry.

## Clocks

Candidates are picked from what is heard in the edited episode and store **timeline** `start`/`end`, because export cuts the master mix, which runs on the timeline clock. So candidate times line up with the listenable WAV, not the raw source. If you narrow a boundary with `cut_time_range_tool`, pass **source** seconds (re-propose to refresh candidate times). See [docs/social-clips.md](../../../docs/social-clips.md).

Audibility checks also use timeline-clock samples. When no rendered stem exists, the cache places raw samples through `SessionTimeline` before measuring them.

## Non-destructive

Clip export writes the mix and the clips; source `raw/` is untouched. Snapshots recorded on propose/approve.

Whether an agent's edit waits for the host or applies at once depends on the host's setting; see **podcast-edit-natural-language** (Waiting or applied) and check `status` in each reply.
