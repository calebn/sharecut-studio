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

Precorrect `--apply` resets the refine sign-off in the project (`setup.sign_offs.refine`) to **pending**.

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

The app reads these files and never writes them. A setting changed in Studio, by CLI or by an
MCP tool is kept in the project (`setup.context` in `episode.sharecut`) as one History step, and
only the settings that changed are kept. It applies over `transcript_context.yaml` while that
file still says what it said at the time; a later hand edit of that setting wins (the word list
and `vocabulary_revision` belong to the app and stay). A hand edit of `show_glossary.yaml`,
such as a new show title, stays live until the app sets that setting; rules added or removed
there stay live either way. `replacements` merge by union across layers, keyed by `match`
(case-insensitive), the upper layer winning.

```bash
podcast transcript context show --project episode.sharecut
podcast transcript context set --project episode.sharecut --show-title "My Show" --term "Guest Name"
podcast transcript context set --project episode.sharecut --file context.yaml
```

Remove entries with repeatable `--remove-term` / `--remove-guest-name` on
`context set`. A file merge precedes flag additions, then removals; names match
exactly after trimming spaces. Host MCP `get_transcript_vocabulary_tool` reads
both lists and their revision. `set_transcript_vocabulary_tool` replaces both
lists using that required `base_revision`, rejecting a stale save unless both lists are already the ones sent. An agent's
call is held for the host while agent review is `required` (`pending_host_approval`); each save is one History step. Vocabulary
changes affect future ASR prompts, while glossary replacements below affect
existing words.

The glossary pass keeps a word's edge punctuation: with `wazoo` -> `Wazzu`,
`wazoo,` becomes `Wazzu,` (a replacement that carries its own punctuation on a
side is left as written). Punctuation a rule's own `match` covers is replaced,
not carried (`dr.` turns `Dr.` into `Doctor` and `Dr.,` into `Doctor,`), and a
punctuation-only token is never carried. A `phrase` rule only matches a
punctuation-only token as written (`--` stays distinct from `...`), but `word`
and `homophone` rules compare normalised text, so a hand-written one whose
`match` has no letters or digits (`--`) matches every punctuation-only token
(`...` too). Write such a rule as `phrase`; the learned word list refuses
them. `phrase` rules match across edge punctuation (`new york,` hits
`new york`; interior punctuation must still match), and
`preserve_tokens` compare case- and punctuation-insensitively. A rule also matches when the
last word has an `'s` or `’s` more, and keeps it: `jonn` -> `John` turns `Jonn's` into `John's`.
In `it's`, `that's` and the like the `'s` is short for `is`, so a rule for `it` leaves those alone.
A rule whose `match` ends with `'s` itself matches only that. A hit whose text
already equals the replacement is not proposed, so a second run reports zero.

A fix of several words matches only words said as one phrase: not across the end of a
sentence (initials such as `D.C.` end none), nor a pause of more than a second. The punctuation around a match stays, and a
lowercase fix gets a capital where the word it replaces starts a sentence with one, unless
the rule only changes capitals or spells the words heard as capitals (`N P M` becomes `npm`).

## Learned words

A fixed word can be kept for the next run. After correcting a name, call
`suggest`, ask the person, then `add`; the rule joins the episode's word list
and the glossary pass applies it to future runs. To fix the words already in the
transcript, run `apply` (below); `add` never rewrites existing words.

```bash
podcast transcript glossary suggest --project episode.sharecut --heard wazoo --corrected Wazzu
podcast transcript glossary add --project episode.sharecut --heard wazoo --corrected Wazzu
podcast transcript glossary list --project episode.sharecut
podcast transcript glossary remove --project episode.sharecut --id <id>
podcast transcript glossary apply --project episode.sharecut --dry-run
podcast transcript glossary apply --project episode.sharecut [--plan-token <token>]
```

Host MCP twins: `suggest_glossary_entry_tool`, `add_glossary_entry_tool`,
`remove_glossary_entry_tool`, `list_glossary_entries_tool`, and (full profile only)
`apply_glossary_entries_tool`. An agent's add and remove are held for the host while agent review is
`required` (`pending_host_approval`, no entry id until the host approves; list the entries
afterwards); at `off` each applies at once as one History step. Host HTTP:
`POST /api/transcript/glossary/suggest`, `POST /api/transcript/glossary`,
`DELETE /api/transcript/glossary/{entry_id}?path=`, `GET /api/transcript/glossary?path=`.
None is available to guests, relayed callers or remote MCP.

Studio offers this itself. After Fix text in the Script or a changed unsure word in Review,
the host's fix toast gains **Add to word list** when `suggest` says yes; it is never added
automatically, and an Editor on a review link never sees the offer. The Added toast's Undo
removes the word. The add is its own History step after the fix, so Undo takes the word off
before it takes back the fix. The list applies at the next cleanup, or at once with Apply to transcript (below).
Prepare's Help the transcriber lists the words and removes them; a removed word can be offered
again when you fix it again.

- **Apply now.** `apply` runs the learned rules over the words already in every transcript,
  through the `ApplyWordList` document command (host only; never sent by guests or relayed
  callers). `--dry-run` (the MCP tool defaults to `dry_run=true`) writes nothing and returns
  `changed` (places; a phrase counts once), `transcripts` (`track_id`, `source_id`, `name`,
  `changed`), `bleed_copies`, `held_back` (places left alone because a person or agent wrote the word, or
  an older version saved it and cannot tell), `held_back_unknown` (the part of `held_back` where
  every held word was saved by an older version: no person or agent word is in the span; data
  only, Studio does not show it), `refine_stale` (a finished refine needs a new pass; true also if it already
  did) and a `plan_token`. Pass that token as `--plan-token` /
  `expected_plan_token` to apply exactly the previewed plan; a changed transcript or word list
  refuses with `word_list_plan_stale` (409). It applies learned rows only (hand rules run in
  precorrect, where they still apply over a word a person wrote and leave it marked as the
  person's), skips suppressed and ignored words and words of a record-room recording that no clip plays ([recording-session.md](recording-session.md#clock-and-landing-on-the-timeline)), keeps each word's timing (a phrase's new words
  share the old phrase's span, as in cleanup), alignment scores and hallucination flags, and
  leaves `user_edited` alone. A suppressed bleed copy of a changed word on another mic gets the
  same spelling, so the pair stays matched (`bleed_copies`); it is not counted in `changed`.
  Words in removed (cut) audio change with them, so a restored cut has the new spelling. They are
  not in `changed`, and change only where some word that still plays does. A change is one History entry
  (`apply_word_list`); with nothing to change nothing is recorded. Undo restores the words and
  keeps the rows; removing a row never reverts applied words. It changes word text, so a
  finished transcript refine goes stale and needs a new pass (Undo clears that again). It
  refuses with `job_running` while a pipeline run or export is writing. When agent review is
  on, an agent's `dry_run=false` is held for the host to approve: the reply has `status`
  `pending_host_approval` and `proposal_ids`, not `changed`; the preview is never held.
- **Storage.** Rows live in `setup.context.learned_replacements` of `episode.sharecut`
  (`id`, `match`, `replace`, `match_type`, `added_at`); rows an older version wrote to
  `transcript_context.yaml` are read until the first change. Only these verbs write them
  (`context set --file` ignores a `learned_replacements` key), so no YAML is rewritten. Each
  `add` or `remove` is one History step, and Undo takes the word off or puts it back. They do not
  change `vocabulary_revision`, so they never prompt a re-transcribe.
- **Precedence.** A hand `replacements` rule with the same match wins over a
  learned row. Rules run longest first, hand before learned on ties. A word
  already claimed by an earlier rule is left alone. A learned row that chains
  or cycles with a hand rule is inactive (`list` still returns it, with
  `active: false`). Learned rules skip a
  word at full confidence with no aligner score, which a person's fix (and an
  earlier automatic fix) leaves.
- **Judgement.** `suggest` trims the pair to the words that differ
  (`pie torch is` to `PyTorch is` learns `pie torch` -> `PyTorch`), then refuses
  with a `reason`: `unchanged`, `case_or_punctuation_only`, `no_letters`
  (nothing to match or nothing to write, punctuation alone included),
  `too_long` (over 4 words or 100 characters, or either text over 200
  characters before trimming), `expands_itself` (`Sam` ->
  `Sam Altman`), `common_word` (a short word (under 3 letters in English, 4 in other languages,
  under 2 characters in CJK), a frequent English word, or a filler token),
  `preserved`, `already` and `conflict`. A pair already stored (hand or learned)
  answers `already` even if a later check would now refuse it. One word learns as a
  `word` rule and two to four as `homophone`; never `phrase`. `occurrences`
  counts the hits still left in the episode, for the offer only.
- **Results.** `already` and `removed: false` are normal answers (exit 0, HTTP
  200). `add` raises `glossary_not_learnable` (422, HTTP `detail` is `{ detail, reason }`), `glossary_conflict` (409)
  or `glossary_full` (409, 200 rows); a busy project is 503 `project_busy`.
  `remove` takes the `id` from `add` or `list`, and an id hashes the match and
  replacement, so it can never delete a row someone changed.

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

On a record-room recording, the glossary pass, cross-track sync, the stretched-word queue, the garble hits and the bleed counts leave out words that no clip or pending staged take plays more than half of. Runs after glossary and **before** the optional speaker pass so `low_similarity` deferrals can automatically trigger speaker attribution when `analysis.speaker_id.mode` is `auto`. Builds unprocessed, pre-transcript-gate RMS caches (`build_reconciliation_caches`, matching `reconcile_transcript`) so FX chains and `transcript_gate` mutes never distort audibility comparisons. Uses `overlap_duplicate_report(..., include_suppressed_bleed=True)` pairs where text **does not** already match, **on mic pairs with a measured bleed path** only (`TrackRmsCacheSet.echo_pairs`, the `echo_risk` pairs reconcile uses): unlocked reconciled `"bleed"` words stay visible even when `reconcile_transcript` suppressed them, while `ignored`, `audibility_locked`, and non-bleed suppressed words remain excluded. Two mics carry one utterance only across such a path, so a text mismatch on any other pair is two people talking and is neither rewritten nor deferred (#774). On the lab tape that removed the 20 deferrals on pairs with the remote participant (17 `duration_mismatch`, 3 `ambiguous_audibility`).

| Setting (`transcript_context.yaml` → `cross_track`) | Default | Effect |
|-----------------------------------------------------|---------|--------|
| `min_overlap_sec` | 0.2 | Minimum temporal overlap |
| `min_similarity` | 0.55 | Token match or SequenceMatcher ratio; character-substring floor of 0.55 only when token length ratio ≥ `min_substring_len_ratio` (blocks `"i"` ⊂ `"talking"`) |
| `min_substring_len_ratio` | 0.6 | Required `min(len)/max(len)` for substring boost |
| `max_duration_ratio` | 4.0 | Skip rewrite when one word is much longer than the other (unless overlap covers ≥ `min_overlap_of_both_frac` of **both**) |
| `max_word_duration_sec` | 2.0 | Skip rewrite when either word exceeds this unless both are well-covered by overlap (same default as `max_word_audibility_sec`) |
| `min_overlap_of_both_frac` | 0.5 | Overlap-as-fraction-of-each-word escape hatch for the duration gates |
| `confidence_margin` | 0.15 | Winner = higher audibility score + word confidence |

A loser word that a person or agent wrote (`text_source` `person`, `agent` or `unknown`) is never rewritten: its pair is deferred with reason `deliberate`.

Winner audibility scores: `audible` (3) &gt; `deferred` (2) &gt; `bleed` (1) &gt; `inaudible` (0). Tied totals → deferred as `ambiguous_audibility`. Duration mismatches → deferred as `duration_mismatch` (refine can still review), except when either word is a stretched ASR token (`end - start` &gt; `max_word_audibility_sec`): that word is enqueued once as `anomalous_word_duration` without rewriting timestamps, and its overlap pairs add nothing to review (#774: the lab's 2–5 s host tokens over the co-host's speech made most of the queue, which went from 70 items to 19: 6 `duration_mismatch` between normal-length words on the flagged pair plus the 13 stretched tokens).

**Prerequisites:** `reconcile_transcript` with `transcript_mode: reconcile` so bleed/audibility metadata exists. Overlap alone is not enough — similar but mismatched text (e.g. ASR `todae` vs `today`) is the typical fix target.

Regression: `tests/e2e/test_synthetic_bleed_precorrect.py` on `synthetic_bleed_60s`.

## Interactive follow-up

Start [podcast-transcript-refine](../.agents/skills/podcast-transcript-refine/SKILL.md) from the deferred queue, not a full-episode scan.

Reconcile tuning (bleed before precorrect): [transcript-reconcile.md](transcript-reconcile.md).

Optional speaker debugging: [speaker-attribution.md](speaker-attribution.md).
