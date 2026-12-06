---
name: podcast-chapter-markers
description: >-
  Add chapter markers to an episode and export with metadata. Use when the user
  wants chapters for Apple Podcasts or show notes.
---

# Chapter markers

## Tools

- `add_chapter_tool(project_path, at_time, title, end=None, url=None, review_required=True)` — `at_time` is **timeline seconds** (position on the mastered export), not source-media time. By default (`review_required=True`), submits `ProposeChapter` to queue a pending proposal for `approve_edits_tool` or Studio Review; pass `review_required=False` to apply `AddChapter` directly (CLI `podcast edit add-chapter` applies directly by default, or queues with `--propose`).
- `remove_chapter_tool(project_path, title)` — remove by title (all markers with that title)
- `list_chapters_tool`
- Sharecut Studio / guest document command `DeleteChapter` matches `(time, title)` when two chapters share a title
- `pipeline_run` / export (Studio Deliver, `export_audio_tool`, `podcast pipeline export-audio`) — chapters written to `export/<name>.chapters.json` in Podcasting 2.0 JSON chapters v1.2 shape (`{"version": "1.2.0", "chapters": [{"startTime", "title", "img"?}]}`, sorted by time; `img` only when the marker has an image URL); a project with no chapters writes none and removes an older file; MP3 gets title metadata
- Sharecut Studio GUI: `edit.addChapter` (host only) — desktop transport **Menu › Markers → Add chapter at playhead**, or the phone **More → Add chapter at playhead** action; titles the chapter from the playhead time

## NL workflow

1. `search_transcript_tool("interview starts")` → use match **`timeline_start`** (the mapped deliverable clock), not `start` (source clock). If `timeline_start` is `null`, that span was cut — pick another anchor.
2. `add_chapter_tool(project_path, at_time=timeline_start, title="Interview")` (then `approve_edits_tool` if `review_required=True`, or pass `review_required=False` when explicit direct application was requested)
3. `render_final` or full pipeline to refresh export

Using `start` (source seconds) here would place chapters at the wrong point on the edited audio whenever cuts precede the anchor.

Chapter positions always use the timeline clock. Raw-media audibility checks project samples through `SessionTimeline` when rendered stems are absent.
