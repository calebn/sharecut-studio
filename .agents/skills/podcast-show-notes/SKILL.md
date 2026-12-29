---
name: podcast-show-notes
description: >-
  Propose transcript-grounded show-note bullets, explicit "link in the notes"
  callouts, and titles/short posts for approved social clips. Use when the user
  wants specific, timestamped show notes or clip copy verified against the
  episode transcript without overwriting pinned feed text. Not RSS show setup
  (use podcast-rss-feed) or finding/exporting clip audio (use
  podcast-social-clips).
---

# Grounded show notes and clip copy

Every proposed bullet links to a timeline timestamp and is checked against the audible timeline transcript. Proposals stay `pending` in `artifacts/deliver/grounded_copy.json` until the host accepts them, and accepted bullets feed the podcast listing (`feed_read(..., "notes_html")` / `feed_write`) without overwriting pinned `item.intro` or `item.notes`. A bullet's time follows its audio through later cuts, so read `at_sec` again after an edit; do not propose a moved bullet again. Each listing checks every row against the current transcript: an accepted row with `grounded: false` lost its words to a later edit, or was accepted without support, so tell the host.

## Tools

| Tool | CLI | Use |
|------|-----|-----|
| `list_grounded_copy_tool(project_path, status, detect_callouts)` | `podcast feed copy list -p P [--status pending\|accepted\|rejected]` | Read stored proposals, detected `"link in the notes"` callouts, approved clips ready for copy, and whether `item.notes` / `item.intro` are pinned |
| `propose_grounded_copy_tool(project_path, show_notes, clip_copy, include_detected_callouts, replace_pending)` | `podcast feed copy propose -p P [--from-file FILE] [--replace-pending]` | Validate and store pending show-note bullets, link callouts, and approved-clip copy (`title` + `post`) |
| `decide_grounded_copy_tool(project_path, accept_ids, reject_ids, allow_ungrounded)` | `podcast feed copy accept\|reject -p P ID...` | Host only (an agent call is refused): accept or reject pending proposals; refuses ungrounded items unless `allow_ungrounded=True` |
| | `podcast feed copy check -p P [--id ID]` | Re-run grounding checks against the current edited transcript |

## Workflow

1. **Inspect first:** Call `list_grounded_copy_tool(project_path)` and read the audible transcript (`get_transcript` or `search_transcript_tool`) plus chapters (`list_chapters_tool`).
2. **Ground every bullet:**
   - Draft specific, plain-text show-note bullets (`kind="bullet"`) with the exact timeline timestamp `at_sec` (seconds) and a short verbatim `source_quote` from that window.
   - Include every explicit `"link in the notes"` / `"in the show notes"` callout (`kind="link_callout"`, or keep `include_detected_callouts=True` so none are missed).
   - Never invent a person, company, URL, statistic, or claim not spoken in the transcript (or listed in the episode speakers/glossary).
3. **Draft copy for approved clips only:**
   - For each clip in `approved_clips`, draft a concise `title` (<= 120 chars) and short `post` (<= 500 chars) grounded specifically in that clip's `[start_sec, end_sec]` transcript span.
   - Unapproved clips are refused (`clip_not_approved`) — the host approves clips first, in Studio or with `podcast clips approve`.
4. **Propose and check:**
   - Call `propose_grounded_copy_tool(...)`. It is already a proposal, so it is not held again; `replace_pending=true` drops only agent-authored pending rows (all assistants share that author) and never a row the host wrote; an identical agent proposal leaves the host's row as it is.
   - Inspect `grounding_issues` (`unsupported_name`, `unsupported_number`, `unsupported_claim`, `timestamp_out_of_range`, `missing_evidence`). Fix any flagged draft before asking the host to accept.
5. **Host approval:**
   - Present the pending bullets (with timestamps) and clip copy to the user.
   - The host accepts or rejects, in Studio's grounded-copy tray or with `podcast feed copy accept|reject`; `decide_grounded_copy_tool` is host only and an agent call is refused.
   - If `notes_pinned` is `true`, remind the user that their pinned `item.notes` text was preserved untouched (`feed_read` will show `drifted: true` if they want to switch back to automatic notes via `feed_unset(project_path, "item.notes")`).

## Non-goals

- Do not post to social platforms.
- Do not overwrite pinned `item.notes` or `item.intro` without explicit user confirmation.
