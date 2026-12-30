---
name: podcast-transcript-refine
description: >-
  Agent transcript text refinement after precorrect: whole-episode context pass,
  deferred queue, low-confidence batches, user confirmation. Marks
  require_transcript_refine done. Use after reconcile + precorrect and before
  focus/tighten/NL edits. Does not handle bleed suppression (podcast-transcript-reconcile)
  or listen-first one-span decisions (podcast-transcript-audition). Hub:
  podcast-transcript-workflow.
---

# Transcript refine (agent layer)

Text fixes **without changing audio**. Hard pipeline gate: **`require_transcript_refine`**
after **`precorrect_transcript`**, before **focus / tighten / NL editing**.

Hub: [podcast-transcript-workflow](../podcast-transcript-workflow/SKILL.md). Bleed: [podcast-transcript-reconcile](../podcast-transcript-reconcile/SKILL.md) only.

## Gate (required)

Interactive / MCP sessions **must** clear the gate before narrative edits:

| Command / tool | Purpose |
|----------------|---------|
| `transcript refine-status` / `transcript_refine_status_tool` | pending / done / waived + fingerprint |
| `transcript refine-brief` / `transcript_refine_brief_tool` | Context pack for the episode pass |
| `transcript refine-done` / `transcript_refine_done_tool` | Mark complete after refine (notes up to 2000 characters). Pass the `fingerprint` you reviewed, from `refine-status` (`--expected-fingerprint` / `expected_fingerprint`) to refuse with `transcript_changed` if the transcript changed since |
| `transcript refine-waive --reason …` / `transcript_refine_waive_tool` | Explicit skip (user/agent); the reason may be up to 2000 characters |

An agent's `transcript_refine_done_tool` or `transcript_refine_waive_tool` returns `pending_host_approval` while agent review is `required` (the default); at `off` it applies as one History step the host can undo. While it waits the gate stays closed, and focus, tighten and NL edits keep answering `transcript_refine_required` until the host approves. Never clear a gate another way. Never set `PODCAST_ACTOR=host` or unset your agent's variables to get past a refusal. From your terminal, the CLI `refine-done`, `refine-waive`, `align done` and `align waive` wait for the host the same way (`Held for host review:` at `required`; at `off` they apply); at `required`, `pipeline_run` and `pipeline_set_config_tool` refuse `unattended`. Stop, do not retry, and read `transcript_refine_status_tool` after approval. A held cut approved before the stamp stays pending; the host re-approves it.

Precorrect `--apply` resets status to **pending**. After that, a done or waived status goes stale only when word text changes (a correction or re-transcription). Approved cuts, apply-all, and premix renders never stale it. See [docs/transcript-workflow.md § What stales a refine decision](../../../docs/transcript-workflow.md#what-stales-a-refine-decision). Unattended pipelines (`PODCAST_BATCH=1` or `podcast pipeline run --unattended`) auto-waive when `analysis.transcript_refine.mode` is `waive_unattended` (default); an agent's `pipeline_run` never waives while the host reviews agent edits. Agents must **not** set unattended flags — do the episode pass, then `refine-done`.

## Non-destructive / undo

| Apply path | Undo steps |
|------------|------------|
| `apply_transcript_cleanup_tool` | **1 per batch** (preferred); a held call replies `status: pending_host_approval` and applies when the host approves in Studio Review; otherwise it applied at once, as when the host lets assistants apply directly (agent review `off`) |
| `verify_transcript_tool` | 1 per batch (words only) |
| `correct_transcript_phrase_tool` | 1 per phrase |
| `correct_transcript_tool` | 1 per word (avoid many) |

**CLI:** `podcast transcript cleanup-batch --track T --corrections-json '{"words": [...], "phrases": [...]}'` (same batch path as `apply_transcript_cleanup_tool`), `podcast transcript correct-phrase`, `podcast transcript correct`.

Never call `correct_word` / `correct_phrase` outside `ProjectWorkspace.mutate`.

## Tools

| Tool | Use |
|------|-----|
| `transcript_refine_brief_tool` | Start here — glossary, deferred/garble counts, low-confidence and `suspect_hallucination` counts (with a sample to review / suppress; each sample word carries `text_source`), combined path |
| `triage_review_queue_tool` / `resolve_triage_item_tool` (resolving is host only; an agent is refused) | Single-call ranked bundle combining `deferred_queue`, `low_confidence` / suspect words, and pending edit holds with surrounding cross-track audible + suppressed bleed captions, acoustic `floor_margin_db`, and optional bounded `AudioContent` clips; `resolve_triage_item_tool` records word/edit pre-resolutions and is host only (an agent reads the queue and proposes); resolve word items by passing the listing's `item_ref` as `item_id` (or `expected_text` with a bare id) so a moved or changed word refuses with `triage_item_stale`; `audio_item_ids` accepts an `item_ref` too |
| `low_confidence_words_tool` | Work queue (`threshold` is any float; the default is the one unsure line, config `analysis.unsure_word_confidence`, 0.7 as shipped, which is also the brief's count; suppressed words are not listed) |
| `search_transcript_tool` | Find garbled patterns before fixing |
| `apply_transcript_cleanup_tool` | Batch words + phrases (one undo step) |
| `play_audio_tool` / `play_transcript_query_tool` | Audition before proposing |
| host undo (Studio or CLI) | Revert last batch; an agent cannot call `history_undo` by default (at agent review `off` it may undo only its own head step) |
| `transcript_refine_done_tool` | Clear the hard gate |

Bleed triage belongs in **reconcile**, not here. Do not reopen ownership of suppressed bleed words.

## Phase 0 — Brief + context

```bash
podcast transcript refine-brief --project PATH
podcast transcript refine-status --project PATH
```

Ensure `show_glossary.yaml` / `transcript_context.yaml` exist (see [docs/transcript-workflow.md](../../../docs/transcript-workflow.md)).

## Phase 1 — Whole-episode pass (required)

Read combined dialogue (or timestamps). Infer theme, speakers, recurring names, Spanglish, show terms. Batch **high-confidence** glossary/context fixes first (show title, guest names, episode titles, verified public facts).

**Never auto-fix:** homophones without context, unknown person names, intentional Spanglish/slang.

## Phase 2 — Precorrect report queues

Read `artifacts/transcript_precorrect_report.json`:

- Work `deferred_queue` and `garble_hits`
- Do not rescan the whole episode for cross-track fixes precorrect already attempted

## Phase 3 — Batched user review

Present **5–15 items**:

```markdown
### Batch N

| # | Track | Time | Heard | Proposed | Why |
|---|-------|------|-------|----------|-----|
| 1 | vicky | 104s | Budapest Party | Puro Pinché Party | show_glossary / guided baseline |
```

Stop and wait for flagged rows before `apply_transcript_cleanup_tool`.

## Phase 4 — Escalate to audition

For bleed-overlap homophones or both tracks garble differently, hand off to [podcast-transcript-audition](../podcast-transcript-audition/SKILL.md) — **one issue per turn**.

## Apply, verify, clear gate

1. One `apply_transcript_cleanup_tool` per track per approved batch
2. Once the corrections have applied (the host approved them, or no `status: pending_host_approval` came back), `search_transcript_tool` for old garbled strings — zero hits
3. Spot-check the combined transcript with `get_transcript`
4. **`transcript_refine_done_tool`** with a short notes summary and, as `expected_fingerprint`, the status `fingerprint` read after your last fix and before your final read-through. Without it, an edit the host made after you read is marked checked unread

## Common patterns (Shot of Truth–style)

| ASR error | Likely fix |
|-----------|------------|
| Charter Truth / shot shoot podcast | Shot of Truth Podcast |
| Budapest Party | Puro Pinché Party |
| port de Vanda / port the weather | port de verdad |
| in sight fear | inciting fear |
| wazoo | Wazzu |
| Deferred `anomalous_word_duration` (multi-second token) | Listen to the full `[start,end)` span; restore missing words — do **not** invent tighter ASR ends |
| Word with `trimmed_from` (span trimmed as implausible, #979) | Its span now sits on its own voice; the old `trimmed_from` span was mostly silence |
| Word with `snapped_from` (start moved by `align_tracks` onto its track's opening, #1059) | A gate opened partway into it, so its start is only on another mic; see the `Align tracks` comment there. A word that is whole but plays late on its own track is never moved. Re-timing it by hand (`set_word_timing_tool`) keeps your start: later `align_tracks` runs leave a word you timed alone, and correcting its text or phrase (`correct_transcript_phrase_tool`, find-replace) keeps both your timing and a snap |
| Word with `overlong` (queued as `anomalous_word_duration`, #979) | Its span holds more of the speaker's voice than one token can; listen across it and transcribe the missing words |

Add show-wide entries to `show_glossary.yaml`. For one mishearing you just fixed, call `suggest_glossary_entry_tool`, ask the person, then `add_glossary_entry_tool`. While agent review is `required` the host approves the add first: the reply is `pending_host_approval` with no entry id, so list the entries after approval instead of reading an id from the reply. At `off` the add applies at once as one History step. With `--profile transcript` only `add_glossary_entry_tool` is loaded. Ask the person first; it refuses the same pairs `suggest` would. Use the `full` profile for the rest; `podcast transcript glossary suggest|list` are read-only, and `add|remove` from your terminal wait for the host or apply at once, as the tools do.

## Pair with

- **Before:** podcast-transcript-workflow, podcast-transcript-precorrect
- **After:** podcast-focus-episode, podcast-tighten-dialogue, podcast-edit-natural-language
- **Escalation:** podcast-transcript-audition

If reviewing a specific explicit precorrect edit, read its report by `command_id`
through `precorrect_report_tool`; the latest report file may have changed since then.

Whether an agent's edit waits for the host or applies at once depends on the host's setting; see **podcast-edit-natural-language** (Waiting or applied) and check `status` in each reply.
