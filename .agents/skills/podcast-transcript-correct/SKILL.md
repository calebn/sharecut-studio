---
name: podcast-transcript-correct
description: >-
  Quick single-word transcript fixes and low-confidence listing. Use for one-off
  typos. For batches, grammar, or post-precorrect cleanup use
  podcast-transcript-refine; for listen-first ambiguous spans use
  podcast-transcript-audition. Hub: podcast-transcript-workflow.
---

# Transcript correction (quick)

Hub: [podcast-transcript-workflow](../podcast-transcript-workflow/SKILL.md).

For **batches**, grammar review, or post-precorrect work, use **[podcast-transcript-refine](../podcast-transcript-refine/SKILL.md)** (`apply_transcript_cleanup_tool`).

## Tools

- `low_confidence_words_tool(project_path, threshold=None)` (default: the config key `analysis.unsure_word_confidence`, 0.7 as shipped; suppressed words are not listed)
- `correct_transcript_tool` / `correct_transcript_phrase_tool` — single fix (one undo step each; a held call replies `status: pending_host_approval` and waits for the host by default; otherwise it applied, as when the host lets assistants apply directly, agent review `off`); pass `expected_text` (the word or phrase text you just read) to refuse the fix if it changed meanwhile (#650)
- `set_word_suppressed_tool` — toggle suppress on one per-track word (same path as Sharecut Studio Suppress/Unsuppress); text only, drops the word from the combined transcript, audio unchanged; pass `expected_text` to refuse the toggle if the word changed meanwhile (#744)
- `set_words_ignored_tool(project_path, track_id, start_word_index, end_word_index, ignored, expected_text=None, source_id=None)` — strike through and mute a word range at render, non-destructively (#633; same path as Sharecut Studio Ignore/Restore). Unlike suppress, ignored words stay in the transcript text; only their audio is muted, computed from the transcript at render and never written to `Clip.mute_regions`. No cut, pending edit, or `EditDecision` is created. Host-only — not available to guests. Pass `expected_text` (the space-joined words you read for this range) to refuse the toggle if those words changed meanwhile (#744).
- `find_replace_transcript_tool(project_path, search, replacement, match_case=False, dry_run=False, only=None)` — replace a literal word or phrase everywhere (whole words, every track and recording) in one undo step, or pass `only` (0-based position in the dry-run `matches`, not combinable with `dry_run`) to replace just that one match; same path as Sharecut Studio **Find and replace transcript**. Run `dry_run=true` first and read `matches`; the apply refuses if the transcript changed after its own preview.
- **Several takes on one track (#1476).** Every word command above takes an optional `source_id`, the recording whose words `word_index` counts. Left out, it means the track's primary (source-less) transcript. On a track recorded as several takes with no primary transcript it is required: a bare index is refused with `word_source_required` rather than landing on the first take (the `transcript_review` / reconcile rows carry each word's `source_id`). Only the named take changes.
- `set_word_timing_tool(project_path, track_id, word_index, start, end, source_id=None, expected_text=None)` — set one word's start and end in source seconds (Sharecut Studio **Adjust word timing**); bounds come from the recording, overlap with neighbours returns `context.warnings`
- `apply_transcript_cleanup_tool` — prefer via refine skill for multi-word batches
- To revert a correction, the host undoes it in Studio or the CLI; an agent cannot call `history_undo` by default (at agent review `off` it may undo only its own head step)
- **After fixing a name or term:** call `suggest_glossary_entry_tool(project_path, heard, corrected)` (read-only; `heard` is the text before the fix). When `suggest` is true, **ask the person** whether to keep it in the episode word list (say `occurrences` if above 0), and only then call `add_glossary_entry_tool` with the same pair. It changes future precorrect runs, not existing words. `already` is fine; `reason` says why not otherwise. `remove_glossary_entry_tool(entry_id)` undoes an add and `list_glossary_entries_tool` shows the list. To fix the words already in the transcript, call `apply_glossary_entries_tool(project_path)` (full profile; it previews by default), tell the person `changed` and `held_back` (words a person or agent wrote are left alone; `held_back_unknown` is the part saved by an older version, which cannot tell; to change one of those words, fix it directly with `correct_transcript_tool` or `correct_transcript_phrase_tool` after the person agrees — that writes it as yours, and the word list never overwrites it; Looks right on a word with the same text records the person too), and only then call it again with `dry_run=false` and the preview's `plan_token`; it is one undoable History entry and `refine_stale` true means a finished refine needs a new pass (true also if it already did). By default (agent review `required`) an agent's `dry_run=false` is held for the host to approve: the reply has status `pending_host_approval` and `proposal_ids`, not `changed`; at agent review `off` it applies at once; the preview is never held. `job_running` means wait for the run or export. An agent's add or remove is held for the host by default: the reply is `pending_host_approval` with `proposal_ids` and no `entry` (so no `entry.id`), nothing is written until the host approves, and you stop and wait, do not retry. After approval, call `list_glossary_entries_tool` to read the entry id before a remove. At agent review `off` the call applies at once and replies the entry. Ask the person first either way. With `--profile transcript` only `add_glossary_entry_tool` is loaded. Ask the person first; it refuses the same pairs `suggest` would. Use the `full` profile for the rest; `podcast transcript glossary suggest|list` are read-only, and `add|remove` are the host's and are not held.

**CLI:** `podcast transcript correct` (one word), `podcast transcript correct-phrase` (one word range), `podcast transcript suppress-word --suppressed/--unsuppressed` (toggle, adds a CLI twin of `set_word_suppressed_tool`), `podcast transcript cleanup-batch --corrections-json '...'` (batch, one undo step — prefer via **podcast-transcript-refine** for multi-word review). `correct` / `correct-phrase` / `suppress-word` take `--expected-text` (the word or phrase text you just read) to refuse the change if it changed meanwhile (#650, #744); `cleanup-batch` does not — it's the same unguarded batch path as `apply_transcript_cleanup_tool`. `podcast transcript find-replace --search --replace [--match-case] [--dry-run] [--only N]` and `podcast transcript set-word-timing --track --word-index --start --end [--source] [--expected-text]` twin the two tools above. Also `podcast transcript review`. The word list twins are `podcast transcript glossary suggest|add|remove|list|apply` (`apply --dry-run` previews).

**Host Sharecut Studio:** Edit stage Script → double-click a word, type, Enter (inline; Esc cancels), or select a word or range and use the action bar (Suppress / Ignore / Restore; text only for Suppress, audio+text for Ignore, timing unchanged either way). Low-confidence words carry the Script's unsure chip. Agent listen-first audition stays MCP-only (`podcast-transcript-audition`).

## NL workflow

1. “Show uncertain words” → `low_confidence_words_tool`
2. One word → `search_transcript_tool` → `correct_transcript_tool`, passing `expected_text` set to the matched word; on a "changed since you read it" error (`error_code` `transcript_changed`), search again and retry with the current text
3. More than one word → switch to **podcast-transcript-refine**

Corrections update `episode.sharecut` only; audio is unchanged.
