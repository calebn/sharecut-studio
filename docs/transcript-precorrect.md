# Transcript precorrect

Offline transcript cleanup runs **after** `reconcile_transcript` and **before** interactive editing.

## Pipeline step

```
render_dialogue_stems
reconcile_transcript      # pass 1
precorrect_transcript     # glossary → cross-track → speaker (gated) → report
require_transcript_refine # agent refine-done / waive (or --unattended)
analyze_focus_cuts
...
```

Precorrect `--apply` resets `artifacts/transcript_refine_status.json` to **pending**.

See [transcript-workflow.md](transcript-workflow.md).

Or run manually:

```bash
podcast transcript precorrect --project episode.sharecut --dry-run
podcast transcript precorrect --project episode.sharecut --apply
```

Use `--json-progress` on long episodes; progress events use `task_id` values documented in [cli-progress.md](cli-progress.md). Parent contract: [progress.md](progress.md).

## Configuration

Three glossary layers plus pipeline `analysis.speaker_id` defaults (merged in order):

1. `.agents/defaults/transcript_glossary.yaml` — global filler denylist, thresholds
2. Effective `pipeline.yaml` `analysis.speaker_id` (`defaults` / `load_defaults()`) — speaker attribution gate and thresholds
3. `{workspace}/show_glossary.yaml` — show title, recurring terms, replacements, show overrides
4. `{workspace}/transcript_context.yaml` — guest names, skip spans, explicit per-episode overrides (win over `pipeline.yaml`)

Saving context writes only the episode layer: keys that differ from layers 1 to 3, plus
`vocabulary_revision`. Editing `show_glossary.yaml` by hand (adding or removing a rule, changing
the show title) therefore stays live after any later save. `replacements` merge by union across
layers, keyed by `match` (case-insensitive), the upper layer winning, so an older
`transcript_context.yaml` that holds a full copy of the show rules still picks up new show rules;
a show rule removed by hand stays in such a file until that episode's context is next saved.

```bash
podcast transcript context show --project episode.sharecut
podcast transcript context set --project episode.sharecut --show-title "My Show" --term "Guest Name"
podcast transcript context set --project episode.sharecut --file context.yaml
```

Remove entries with repeatable `--remove-term` / `--remove-guest-name` on
`context set`. A file merge precedes flag additions, then removals; names match
exactly after trimming spaces. Host MCP `get_transcript_vocabulary_tool` reads
both lists and their revision. `set_transcript_vocabulary_tool` replaces both
lists using that required `base_revision`, rejecting a stale save. Vocabulary
changes affect future ASR prompts, while glossary replacements below affect
existing words.

The glossary pass keeps a word's edge punctuation: with `wazoo` -> `Wazzu`,
`wazoo,` becomes `Wazzu,` (a replacement that carries its own punctuation on a
side is left as written). Punctuation a rule's own `match` covers is replaced,
not carried (`dr.` turns `Dr.` into `Doctor` and `Dr.,` into `Doctor,`), and a
punctuation-only token is never carried or matched loosely (`--` stays distinct
from `...`). `phrase` rules match across edge punctuation (`new york,` hits
`new york`; interior punctuation must still match), and
`preserve_tokens` compare case- and punctuation-insensitively. A hit whose text
already equals the replacement is not proposed, so a second run reports zero.

## Report

`artifacts/transcript_precorrect_report.json` contains:

- `glossary` — replacement candidates or applied fixes
- `speaker_attribution` — enrollment/attribution summary (skipped when gated off)
- `cross_track` — text sync fixes and deferred low-similarity pairs
- `deferred_queue` — items for interactive cleanup (`low_similarity`, `anomalous_word_duration`, …)
- `garble_hits` — regex pattern matches still present

For an explicit `--apply`, the `PrecorrectTranscript` command journals a compact
report reference and one undoable history step. The detailed outcome is stored
as `artifacts/precorrect/reports/v1/<report_id>.json`; its identifier remains
linked to that step across Undo/Redo, later edits and restart. The CLI/MCP apply
response includes the complete report and `command_id`. Read again without
reapplying using `podcast transcript precorrect-report --project episode.sharecut
--command-id ID` or `precorrect_report_tool`. In Studio, select the correction
step in History and choose **Show correction report**. Details are only loaded
on request; if missing or unreadable, retry the read rather than the edit.
Pipeline runs and dry runs retain the latest report file above; those do not
create named correction-report references.

## Cross-track sync

Runs after glossary and **before** the optional speaker pass so `low_similarity` deferrals can automatically trigger speaker attribution when `analysis.speaker_id.mode` is `auto`. Builds unprocessed, pre-transcript-gate RMS caches (`build_reconciliation_caches`, matching `reconcile_transcript`) so FX chains and `transcript_gate` mutes never distort audibility comparisons. Uses `overlap_duplicate_report(..., include_suppressed_bleed=True)` pairs where text **does not** already match, **on mic pairs with a measured bleed path** only (`TrackRmsCacheSet.echo_pairs`, the `echo_risk` pairs reconcile uses): unlocked reconciled `"bleed"` words stay visible even when `reconcile_transcript` suppressed them, while `ignored`, `audibility_locked`, and non-bleed suppressed words remain excluded. Two mics carry one utterance only across such a path, so a text mismatch on any other pair is two people talking and is neither rewritten nor deferred (#774). On the lab tape that removed the 20 deferrals on pairs with the remote participant (17 `duration_mismatch`, 3 `ambiguous_audibility`).

| Setting (`transcript_context.yaml` → `cross_track`) | Default | Effect |
|-----------------------------------------------------|---------|--------|
| `min_overlap_sec` | 0.2 | Minimum temporal overlap |
| `min_similarity` | 0.55 | Token match or SequenceMatcher ratio; character-substring floor of 0.55 only when token length ratio ≥ `min_substring_len_ratio` (blocks `"i"` ⊂ `"talking"`) |
| `min_substring_len_ratio` | 0.6 | Required `min(len)/max(len)` for substring boost |
| `max_duration_ratio` | 4.0 | Skip rewrite when one word is much longer than the other (unless overlap covers ≥ `min_overlap_of_both_frac` of **both**) |
| `max_word_duration_sec` | 2.0 | Skip rewrite when either word exceeds this unless both are well-covered by overlap (same default as `max_word_audibility_sec`) |
| `min_overlap_of_both_frac` | 0.5 | Overlap-as-fraction-of-each-word escape hatch for the duration gates |
| `confidence_margin` | 0.15 | Winner = higher audibility score + word confidence |

Winner audibility scores: `audible` (3) &gt; `deferred` (2) &gt; `bleed` (1) &gt; `inaudible` (0). Tied totals → deferred as `ambiguous_audibility`. Duration mismatches → deferred as `duration_mismatch` (refine can still review), except when either word is a stretched ASR token (`end - start` &gt; `max_word_audibility_sec`): that word is enqueued once as `anomalous_word_duration` without rewriting timestamps, and its overlap pairs add nothing to review (#774: the lab's 2–5 s host tokens over the co-host's speech made most of the queue, which went from 70 items to 19: 6 `duration_mismatch` between normal-length words on the flagged pair plus the 13 stretched tokens).

**Prerequisites:** `reconcile_transcript` with `transcript_mode: reconcile` so bleed/audibility metadata exists. Overlap alone is not enough — similar but mismatched text (e.g. ASR `todae` vs `today`) is the typical fix target.

Regression: `tests/e2e/test_synthetic_bleed_precorrect.py` on `synthetic_bleed_60s`.

## Interactive follow-up

Start [podcast-transcript-refine](../.agents/skills/podcast-transcript-refine/SKILL.md) from the deferred queue, not a full-episode scan.

Reconcile tuning (bleed before precorrect): [transcript-reconcile.md](transcript-reconcile.md).

Optional speaker debugging: [speaker-attribution.md](speaker-attribution.md).
