---
name: podcast-chapter-markers
description: >-
  Add chapter markers to an episode and export with metadata. Use when the user
  wants chapters for Apple Podcasts or show notes.
---

# Chapter markers

## Tools

- `add_chapter_tool(project_path, at_time, title, end=None, url=None, review_required=True)` — `at_time` is **timeline seconds** (position on the mastered export), not source-media time. By default (`review_required=True`), submits `ProposeChapter` to queue a pending proposal for `approve_edits_tool` or Studio Review; pass `review_required=False` to apply `AddChapter` directly (CLI `podcast edit add-chapter` applies directly by default, or queues with `--propose`).
- `update_chapter_tool(project_path, title, at_time=None, new_title=None, new_time=None)` — rename or retime one chapter (timeline seconds), found by title and by `at_time` when titles repeat; one history step, undo with `history_undo`. CLI: `podcast edit update-chapter --title T [--at-time S] [--new-title N] [--new-time S]`. Refuses `chapter_not_found` and `chapter_ambiguous` (two chapters share the title at different times and no `at_time` was given; the message lists their times). Exact duplicate rows (same title and time) update the first.
- `remove_chapter_tool(project_path, title)` — remove by title (all markers with that title)
- `list_chapters_tool`
- Sharecut Studio / guest document command `DeleteChapter` matches `(time, title)` when two chapters share a title
- `pipeline_run` / export (Studio Deliver, `export_audio_tool`, `podcast pipeline export-audio`) — chapters written to `export/<name>.chapters.json` in Podcasting 2.0 JSON chapters v1.2 shape (`{"version": "1.2.0", "chapters": [{"startTime", "title", "img"?}]}`, sorted by time; `img` only when the marker has an image URL); a project with no chapters writes none and removes an older file; MP3 gets title metadata
- Sharecut Studio GUI: `edit.addChapter` (host only) — desktop transport **Menu › Markers → Add chapter at playhead**, or the phone **More → Add chapter at playhead** action; titles it "Chapter N" (the first N from the count plus one that no chapter uses)

## One chapter per printed second

Show notes print chapter starts in whole seconds (`0:12`), so every writer (GUI, MCP, CLI, guest Editor links, propose and approve) keeps one chapter per printed second and refuses a blank title, with one message on every surface:

- `chapter_title_required` — `A chapter needs a title` (add, propose, approve), or `A chapter needs a title. Kept Intro` when an update would blank a titled chapter.
- `chapter_time_taken` — `Intro already starts at 0:12` when an add, propose, approve or retime lands in a second another chapter starts in. Moving a chapter inside its own second is allowed.

Legacy projects are never rewritten: delete, undo, redo, history, restore and unrelated edits are never refused, a blank chapter can keep its blank title while it moves, and naming it is allowed. Pick another second (or retime the holder) and try again. Approving a proposal whose second was taken since it was proposed leaves it pending with that message (Approve all applies the others).

Cuts and replace keep the rule too: when a cut or a session replace squeezes two or more chapters into one printed second, only the latest stays at its new time. A legacy group that already shared the second is left alone unless the edit squeezes another chapter into that second (then only the later chapter is kept), and a cut or insert that only shifts chapters never drops one. History Undo brings the dropped ones back exactly. Restore (`revert_applied_edit_tool`) does too for ripple cuts, putting each one back on the audio it sat on; replace, trim, move segment and ripple-deleting selected clips come back through History only. A segment insert adds its chapter (title stripped of edge spaces; a blank title adds none) unless another chapter starts in that second once the insert is done; the audio still goes in and the result's `chapter_skipped` says which chapter holds it. A chapter time over 1e12 seconds is refused with `invalid_chapter`.

## NL workflow

1. `search_transcript_tool("interview starts")` → use match **`timeline_start`** (the mapped deliverable clock), not `start` (source clock). If `timeline_start` is `null`, that span was cut — pick another anchor.
2. `add_chapter_tool(project_path, at_time=timeline_start, title="Interview")` (then `approve_edits_tool` if `review_required=True`, or pass `review_required=False` when explicit direct application was requested)
3. `render_final` or full pipeline to refresh export

Using `start` (source seconds) here would place chapters at the wrong point on the edited audio whenever cuts precede the anchor.

Chapter positions always use the timeline clock. Raw-media audibility checks project samples through `SessionTimeline` when rendered stems are absent.
