---
name: podcast-transcript-precorrect
description: >-
  Offline transcript precorrect: glossary replacements, optional speaker
  attribution, cross-track text sync, unified report. Layer 2 — after reconcile,
  before podcast-transcript-refine. Use for rule-based cleanup, not agent grammar
  passes (refine) or single-word fixes (podcast-transcript-correct). Hub:
  podcast-transcript-workflow.
---

# Transcript precorrect

Hub: [podcast-transcript-workflow](../podcast-transcript-workflow/SKILL.md). **Layer 2 (rules)** — no agent judgment.

Learned rows (`apply` and the learned part of precorrect) skip a word a person or agent wrote, or one an older project saved with confidence 1.0 (`held_back`, and `held_back_unknown` for the older ones); hand rules in `show_glossary.yaml` still apply and leave the word marked as it was.

Prerequisite: `{workspace}/show_glossary.yaml` for show-specific replacements. For a single mishearing an agent calls `add_glossary_entry_tool` (after `suggest` and the person's yes) instead of hand-editing; `podcast transcript glossary add` is its CLI form, which from your terminal waits for the host while agent review is `required` and applies at once at `off`; keep hand edits for show-wide lists. Never set `PODCAST_ACTOR=host` or unset your agent's variables to get past a refusal. `podcast transcript glossary apply --dry-run` then `apply` (or `apply_glossary_entries_tool`) fixes the words already in the transcript with the learned rows, without waiting for a precorrect run.

## When to run

After pass 1 `reconcile_transcript` (stems from `render_dialogue_stems` exist). Before **podcast-transcript-refine** agent gate.

Host CLI (an agent uses `set_transcript_vocabulary_tool`; while agent review is `required` `context set` waits for the host from your terminal; at either setting it is refused if it would change more than terms and guest names, `--show-title` included. Put all the terms in one `context set`: approving one waiting update makes another refuse as changed):

```bash
podcast transcript context set --project PATH --show-title "..." --term "..." --guest-name "..."
podcast transcript precorrect --project PATH --dry-run
podcast transcript precorrect --project PATH --apply
```

Progress is automatic on MCP/CLI (relay tool headlines; do not invent status). Spec: [docs/progress.md](../../../docs/progress.md). Long CLI runs: `--json-progress` ([cli-progress.md](../../../docs/cli-progress.md)).

Vocabulary edits are available through the host's CLI `context set --remove-term NAME`
(and `--remove-guest-name NAME`, which from your terminal wait for the host while agent review is `required`) or MCP `get_transcript_vocabulary_tool` /
`set_transcript_vocabulary_tool`. Read first and pass its exact revision as the
required `base_revision`; null is valid only when the read revision is null.
The MCP setter replaces both lists and preserves other context. An agent's call is
held for the host while agent review is `required` (`pending_host_approval`; nothing is saved until the
host approves, so stop and wait, do not retry), then read the vocabulary again for
its new revision. At `off` it applies at once. Either way it is one History step. Reload and review after a revision conflict. With CLI `--file`, flags add to merged values
and removals apply last; absent removals are harmless. These edits affect future
ASR prompts and leave existing words unchanged.

## Pipeline

`precorrect_transcript` runs once in full pipeline — after pass 1 `reconcile_transcript`, before `require_transcript_refine`. Apply resets refine status to **pending**.

## MCP

`precorrect_transcript_tool(project_path, dry_run=True)`

## Cross-track sync (after reconcile)

Runs after glossary and before the gated speaker pass, using unprocessed pre-gate RMS caches (`build_reconciliation_caches`, matching `reconcile_transcript`). Any `low_similarity` deferrals feed directly into the `speaker_id.mode: auto` trigger. `run_cross_track_sync` copies text from the audibility winner to the loser when:

- Words overlap in time (`min_overlap_sec`, default 0.2 s)
- Text similarity ≥ `min_similarity` (default 0.55) — identical tokens or high `SequenceMatcher` ratio; substring floor does **not** apply to short tokens inside longer ones (e.g. `"I"` / `"talking"`)
- Durations are compatible (`max_duration_ratio` / `max_word_duration_sec`) unless overlap covers most of both words
- Winner is unambiguous: audibility score + confidence margin ≥ `confidence_margin` (default 0.15)

**Common blockers:** the word to rewrite was written by a person or agent (`text_source` is `person`, `agent` or `unknown`; deferred with reason `deliberate`, never rewritten); the pair's mics have no measured bleed path (`echo_risk`; two people talking, skipped without a deferral, #774); all overlap pairs are `text_match` (nothing to fix); similarity too low (deferred); duration mismatch (deferred, unless one word is a stretched token already queued as `anomalous_word_duration`); both tracks `audible` with tied confidence (`ambiguous_audibility`). For CI gold, `synthetic_bleed_60s` includes a deliberate `todae`/`today` pair at 10 s with lower host confidence so cross-track applies once.

See [docs/transcript-precorrect.md](../../../docs/transcript-precorrect.md#cross-track-sync).

## Output

`artifacts/transcript_precorrect_report.json` — hand off `deferred_queue` to [podcast-transcript-refine](../podcast-transcript-refine/SKILL.md).

Optional speaker detail: [podcast-speaker-attribution](../podcast-speaker-attribution/SKILL.md).

For explicit apply, the result includes `command_id`; use `precorrect_report_tool`
or `podcast transcript precorrect-report --project P --command-id ID` to read the
full saved report again without repeating the edit.
