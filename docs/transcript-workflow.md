# Transcript workflow

Canonical guide for transcript quality: when each layer runs, what it changes, and the gate, vocabulary, and export contracts.

Deep dives: [transcript-reconcile.md](transcript-reconcile.md), [transcript-precorrect.md](transcript-precorrect.md).
Agent skill hub: [podcast-transcript-workflow](../.agents/skills/podcast-transcript-workflow/SKILL.md).

## Four layers

| Layer | What it does | Changes text | Changes audio | Skill |
| --- | --- | --- | --- | --- |
| **1. Acoustic** | Word-level RMS; tag bleed (along a measured bleed path) or inaudible; omit in the combined transcript | No | No | `podcast-transcript-reconcile` |
| **2. Rules** | Glossary, homophones, cross-track sync | Yes (rules) | No | `podcast-transcript-precorrect` |
| **3. Refine** | Agent context and grammar fixes from `deferred_queue` | Yes (reviewed) | No | `podcast-transcript-refine` |
| **4. Escalate** | Listen-first single-span decisions | Yes (one span) | No | `podcast-transcript-audition` |

## Pipeline order

Transcript quality runs before `analyze_focus_cuts` and `analyze_fillers_pauses` so search and narrative edits read reconciled, precorrected, refined text. For the full default step sequence, see [pipeline.md](pipeline.md). The transcript-related steps run in this order:

1. `transcribe_tracks` (ASR, optional CTC forced alignment, word-span plausibility trim, and silence/loop flags)
2. `align_tracks` and `require_align_accept`
3. `merge_transcript` and `render_dialogue_stems` (pass-1 dialogue stems for audibility)
4. `reconcile_transcript` (pass 1: suppress bleed and inaudible words; run full aligner-evidence gate)
5. `precorrect_transcript` (runs once; resets `setup.sign_offs.refine` in `episode.sharecut` to `pending`)
6. `require_transcript_refine` (agent gate: `refine-done` or `refine-waive`; `--unattended` auto-waives when `analysis.transcript_refine.mode` is `waive_unattended`)
7. Focus, tighten, and audio steps (`analyze_focus_cuts` through `assemble_timeline`)
8. `reconcile_transcript` (pass 2: post-FX audibility refresh; updates suppression flags only and never stales refine)
9. `mix_with_music`, `master_loudness`, and `export_deliverables`

Resume examples:

```bash
podcast pipeline run --project episode.sharecut --from precorrect_transcript
podcast pipeline run --project episode.sharecut --from assemble_timeline   # includes pass 2 reconcile
podcast pipeline run --project episode.sharecut --unattended              # auto-waives gates in waive_unattended mode
```

## What reconcile fixes (and does not)

**Fixes:** Words tagged `bleed` or `inaudible` get `suppressed: true` and are omitted from the combined transcript (`transcripts.combined` in `episode.sharecut`), transcript search, and caption/reading exports. Per-track transcripts still keep every word. Reconcile is idempotent on an unchanged project; see [transcript-reconcile.md](transcript-reconcile.md) for the scoring rules.

**Does not overwrite manual locks:** `set_word_suppressed_tool`, explicit-list `apply_bleed_suppression_tool` or `apply_low_audibility_suppression_tool`, and Studio's Suppress toggle set `audibility_locked: true`. Neither reconcile (pass 1 or pass 2) nor speaker attribution overwrites a locked word or an `ignored` word. Clear the lock with `set_word_automatic_tool`, `podcast transcript suppress-word --automatic`, or `SetTranscriptWordAutomatic` so the next reconcile pass recomputes it.

**Does not fix:**

- ASR mishearings on words marked `audible`
- Wrong attribution when both tracks are equally loud (difference under `analysis.heuristics.bleed_dominance_db`, default 6.0 dB)
- Grammar or proper nouns (use precorrect and refine)

**Timebase invariant:** Word times stay in source-media seconds across every transcript layer. Audibility maps word spans onto the session clock through `SessionTimeline`.

**Word-span plausibility and ASR timing flags (#979, #715):** Whisper and the forced aligner can stretch one token across digital silence on a gated track. Once word times settle at the end of `transcribe_tracks` and `transcribe_track` / `podcast transcribe`, stretched spans are trimmed onto voiced runs near the span end (up to `analysis.heuristics.word_span_end_slack_sec` = 0.3 s past the old end, never past the next word):

- Tokens in `tighten.filler_words`, `tighten.backchannels`, and `tighten.discourse_markers` are capped at `analysis.heuristics.max_short_token_sec` (1.0 s).
- All other words are capped at `analysis.heuristics.max_word_audibility_sec` (2.0 s).
- Words whose voiced span exceeds the cap cover missing words rather than one stretched token. They keep their times, are marked `overlong: true`, and enter `artifacts/transcript_timing.json` plus precorrect's `deferred_queue` (`anomalous_word_duration`).
- `ignored` words and person-retimed (`timing_edited`) words are never trimmed.

**Threshold (#715):** `DEFAULT_MAX_WORD_DURATION_SEC` in `src/podcast_mcp/engines/asr_timing.py` sets the default `max_word_audibility_sec` (2.0 s). Fixed rule before measuring: let `L` be the longest word placed by the shipped forced aligner on the scored LibriSpeech clips plus the worst absolute duration error against MFA gold (`0.76 + 0.22 = 0.98 s`). Keep 2.0 s while `L + 0.5 <= DEFAULT_MAX_WORD_DURATION_SEC` (`1.48 <= 2.0`), and never lower it because real long words run 1 to 1.5 s and the same cap gates unaligned audio. See [test-results.md § Shipped pass results (#715)](test-results.md#shipped-pass-results-715).

**Word-boundary benchmarks:** `scripts/benchmark_word_boundaries.py` and `scripts/benchmark_forced_aligners.py` evaluate Whisper and CTC forced-aligner timestamps against MFA reference alignments in `tests/fixtures/word_boundary/`. See [test-results.md § Word-boundary benchmark](test-results.md#word-boundary-benchmark).

## Workspace files and transcription rules

| File | Purpose |
| --- | --- |
| `{workspace}/show_glossary.yaml` | Show title, recurring terms, replacements, `garble_patterns` |
| `{workspace}/transcript_context.yaml` | Episode overrides written by hand (guest names, terms, `skip_spans`, cross-track/speaker-ID config); app-edited overrides and learned entries live in `setup.context` of `episode.sharecut` |
| `artifacts/transcript_timing.json` | Anomalous duration flags, `asr_loops`, `forced_alignment` outcomes, `punctuation_flags` |
| `artifacts/transcript_precorrect_report.json` | Latest precorrect summary (`deferred_queue`, `garble_hits`, glossary/cross-track counts) |
| `setup.sign_offs.refine` in `episode.sharecut` | Refine gate status (`pending`, `done`, `waived`) and `transcript_fingerprint` (legacy projects without it fall back to `artifacts/transcript_refine_status.json`) |

**Transcription reuse and hand-edit protection (`user_edited`):** `transcribe_tracks` reuses stored transcripts when `audio_sha256` and language match, and re-runs when media changes, `--force` / `force_transcribe` is set, or `transcribe.language` changes to another explicit language (`en` by default; `null` or `"auto"` auto-detects, and YAML `no` must be quoted as `"no"`). Unattended runs refuse to replace `user_edited` transcripts (`transcript_overwrite_refused`). Manual word edits (`correct_word`, `correct_phrase`, `set_word_timing`, `find-replace`, `set_word_suppressed`, `set_word_automatic`, `set_words_ignored`, `verify_transcript`, word actions in `resolve_triage_item_tool`, and cleanup) set `user_edited: true`; automated passes (`precorrect`, `reconcile`, speaker attribution) do not. Each word also records `text_source` (`"asr"`, `"person"`, `"agent"`, `"auto"`, `"unknown"`): automatic passes cannot replace deliberate wording (`text_is_deliberate`: `"person"`, `"agent"`, or `"unknown"`), whereas hand-authored glossary rules keep the existing deliberate source (`next_text_source`).

**Vocabulary and prompt priming (#769, #804):** `TranscriptContext.initial_prompt_text()` prepends `DEFAULT_PROMPT_PRIMER` (`"Podcast episode transcript."`, 27 characters) before show title, terms, and guest names unless `transcribe.initial_prompt` is `false`. Without a punctuated first window, `condition_on_previous_text` can lock ambiguous tracks into unpunctuated lowercase text. The default budget `transcribe.initial_prompt_max_chars` is 400 characters; vocabulary truncates at comma boundaries without splitting the primer or any term mid-word. Manage episode vocabulary with:

```bash
podcast transcript context set --project episode.sharecut \
  --show-title "Shot of Truth Podcast" --guest-name "Olga Araceli" --term "Puro Pinché Party"
```

`context set` merges `--file` first, appends `--term` and `--guest-name`, applies `--show-title`, then removes `--remove-term` and `--remove-guest-name` (case-sensitive after trimming). Host agents use `get_transcript_vocabulary_tool` and `set_transcript_vocabulary_tool` with `base_revision` optimistic concurrency. Both take effect on future ASR runs, not existing words.

**Forced alignment (`transcribe.forced_alignment.enabled`):** Tri-state resolved at run start (`null` = on when `podcast bootstrap --component word-aligner` is installed, `false` = keep Whisper times, `true` = require the aligner and fail before modifying transcripts if missing). `retime_words` (`--retime-words` / Studio **Re-time words** / `pipeline_run(retime_words=true)`) aligns cached ASR words without re-running Whisper; it skips tracks with no matching ASR cache or unconfirmed `user_edited` transcripts.

**Hallucination and aligner-evidence flags (#521, #780, #195):** `suspect_hallucination` is informational only and never deletes words. A word is flagged when its loudest 10 ms frame is below its track's audibility floor or digital silence, or when `alignment_score < transcribe.forced_alignment.min_word_score` (default 0.01; 0 disables) and either the word's own track lacks voice there or another dialogue lane is `evidence_bleed_margin_db` (3.0 dB) louder. Score alone never flags because 1 to 4 frame words ("um", "to") score low by construction. Review flagged words via `transcript_refine_brief_tool` and suppress real hallucinations with `set_word_suppressed_tool`.

**Stale-index guard and multi-take identity (#650, #744, #1486):** Word indices are keyed by `(track_id, source_id, word_index)`; multi-take tracks require `source_id` (`word_source_required`). Correction, suppression, unlock, and ignore commands accept `expected_text` (`--expected-text`) and refuse the mutation with `transcript_changed` (HTTP 409) when the current words differ.

**Ignore vs. suppress (#633):** `set_words_ignored_tool` (and Studio Mute/Restore ignored words) hides words in the script and mutes their audio at render time without creating `Clip.mute_regions` or `EditDecision` rows. `set_word_suppressed_tool` hides a word from the combined transcript only and leaves audio untouched.

### Example `show_glossary.yaml`

```yaml
show_title: Shot of Truth Podcast
replacements:
  - match: Budapest Party
    replace: Puro Pinché Party
  - match: wazoo
    replace: Wazzu
garble_patterns:
  - Buddha Pachan
```

Show-specific rules belong in `{workspace}/show_glossary.yaml`, not in `.agents/defaults/transcript_glossary.yaml`. Replacements preserve edge punctuation on single words, and `phrase` rules match across it. For single-episode learned terms, use `suggest_glossary_entry_tool` (`podcast transcript glossary suggest`), `add_glossary_entry_tool`, `remove_glossary_entry_tool`, `list_glossary_entries_tool`, and `apply_glossary_entries_tool` (`podcast transcript glossary apply`); see [transcript-precorrect.md#learned-words](transcript-precorrect.md#learned-words).

## Agent gate (`require_transcript_refine`)

After `precorrect_transcript`, `require_transcript_refine` blocks focus, tighten, and natural-language edit entry points until status is `done` or `waived` and `transcript_fingerprint` matches the current text:

1. Inspect `podcast transcript refine-brief` / `transcript_refine_brief_tool`.
2. Run a whole-episode context pass over `deferred_queue` and `garble_hits` (skill `podcast-transcript-refine`).
3. Apply high-confidence fixes and batch ambiguous spans for the host.
4. Escalate listen-first spans to `podcast-transcript-audition`.
5. Mark done via `transcript_refine_done_tool` or `podcast transcript refine-done` (or waive via `refine-waive --reason ...`).

`notes` and `reason` are capped at 2000 characters (`GATE_TEXT_MAX_CHARS`). Pass `--expected-fingerprint` (`expected_fingerprint` in MCP/HTTP) to refuse with `transcript_changed` (HTTP 409) if words changed after review. Each status change that modifies the record is one History step. On HTTP `POST /api/transcript/refine/done`, repeating `done` while already `done` and current is a no-op, whereas `done` after a waiver replaces the waiver.

**One unsure-word line:** `analysis.unsure_word_confidence` (0.7 in `.agents/defaults/pipeline.yaml`) defines unsure words (`is_unsure_word`: non-suppressed, non-ignored words with `confidence < threshold`). `low_confidence_words_tool`, `podcast transcript review --threshold`, `refine-brief` (`low_confidence_open_words`), `GET /api/transcript/refine/status` (`low_confidence_words`), mapped word `unsure` flags, pending cut `unsure_words`, and bulk-approve `skip_unsure` all share this rule. See [gui-integration.md § Unsure words](gui-integration.md#unsure-words).

Mode (`analysis.transcript_refine.mode` in `.agents/defaults/pipeline.yaml`):

| Mode | Behavior |
| --- | --- |
| `waive_unattended` (default) | Hard-fail interactive and MCP; auto-waive on `PODCAST_BATCH=1` or `--unattended`, never in an assistant's `pipeline_run` |
| `require` | Always hard-fail until `done` or `waived` |
| `off` | Skip the gate step |

### What stales a refine decision

`done` and `waived` store `transcript_fingerprint` (a digest of every track's active and archived word text in original ordinal order).

| Change | Stales the decision |
| --- | --- |
| Correcting or replacing word text (`correct_word`, `correct_phrase`, replace, `precorrect --apply`, `apply_glossary_entries_tool`) | Yes |
| Re-transcription or any ASR change to word text | Yes |
| Approving a focus, tighten, or NL cut; ripple or punch deletes; apply-all | No (removed words stay in `archived_words`) |
| Reconcile passes and `suppressed`, `audibility_status`, or `ignored` changes | No |
| Word timing and clip placement | No |

## Decision tree

| Symptom | Layer |
| --- | --- |
| Wrong speaker's words on a track | Reconcile (bleed suppress); audition if dominance is ambiguous |
| Same moment, different words on two tracks | Precorrect cross-track sync, then refine |
| Garbled proper noun or episode title | `show_glossary.yaml` -> precorrect -> refine |
| Low-confidence word, grammar unclear | Refine batch -> audition |
| Single ambiguous span | Audition only |

## Exporting the transcript

`podcast transcript export`, MCP `export_transcript`, and HTTP `POST /api/transcript/export` write edited-timeline transcripts into `export/` under the episode stem.

- **Formats:** `txt`, `md` (default with `srt`), `readable.txt` (see [readable-transcript-export.md](readable-transcript-export.md)), `srt`, and `vtt`.
- **Timeline clock:** Cut and muted words are omitted, and timestamps reflect deliverable timeline seconds.
- **Atomicity and errors:** Files in one export call write all-or-nothing. `--dry-run` takes no lock and writes nothing. Real exports fail with `transcript_missing` when nobody has transcribed the episode, `transcript_empty` when no turns remain, `export_target_not_file` if a destination is not a file, and `export_busy` when another render holds the lock past timeout or concurrent writes hit `EXPORT_SLOTS` (2 global, with guests capped at `GUEST_EXPORT_SLOTS` = 1).
- **Listing:** `podcast transcript exports`, MCP `list_exported_transcripts`, and HTTP `GET /api/export/files` inspect existing export files (`<stem>.{txt,md,readable.txt,srt,vtt}`) and report `current: false` when the transcript changed after export.

## Captions (SRT/VTT)

Both `transcript export` and `export_deliverables` generate word-timed SRT/VTT cues through `src/podcast_mcp/export/transcript.py`:

- Non-suppressed, heard words map to the timeline clock, never split mid-word, and prefer sentence breaks (`.!?...`) over phrase breaks (`,;:`) before hard wrapping. A break never leaves a one-word lead cue unless a single word exceeds `max_chars_per_line`.
- **Minimum on-screen hold (#790, #816):** Cues shorter than `min_duration_sec` first merge with an adjacent same-track cue if the gap is at most `merge_max_gap_sec`, the merged cue obeys all limits, and no other track has a word inside that gap. Any cue still under `min_duration_sec` extends its end to `min_duration_sec`, capped by the next same-track cue and the next cue on any other track starting at or after its unextended end.
- **Freshness (`captions_match`):** Because SRT/VTT files do not store `CaptionLimits`, `exported()` marks a caption file current when every cue matches consecutive words of one track in order, starts at its first word's start, and ends at or after its last word's end.

| Limit | Default | Config path |
| --- | --- | --- |
| Max cue duration | 7.0s | `export.captions.max_duration_sec` |
| Max characters per line | 42 | `export.captions.max_chars_per_line` |
| Max lines per cue | 2 | `export.captions.max_lines` |
| Min cue duration | 1.0s | `export.captions.min_duration_sec` |
| Max gap to merge a short cue across | 1.5s | `export.captions.merge_max_gap_sec` |

`podcast transcript export` accepts `--max-duration-sec` (`> 0` and `>= min_duration_sec`), `--max-chars-per-line`, and `--max-lines` (`>= 1`), exiting 2 on invalid flags; invalid `export.captions` values in YAML fail with a domain `ValueError` (exit 1). `min_duration_sec` and `merge_max_gap_sec` are YAML-only.

## Troubleshooting

- **Zero bleed words during cross-talk:** See [transcript-reconcile.md#debugging-no-bleed-words](transcript-reconcile.md#debugging-no-bleed-words) and check stem freshness after `render_dialogue_stems`.
- **Focus theme wrong or proper nouns unfixed:** Verify `show_glossary.yaml` exists and `precorrect_transcript` plus agent refine ran.
- **Reconciliation stale:** Run **Refresh mix** / **Update** in Studio or run `assemble_timeline` / `reconcile_transcript` after audio edits or FX changes. Pass 2 reconcile runs automatically in a full pipeline run.
- **Overlapping speakers:** Keep both speakers when off-mic capture cannot be safely gated; see [audio-engineering.md#retained-bleed-during-overlapping-speech](audio-engineering.md#retained-bleed-during-overlapping-speech).
- **Missing Whisper or aligner model:** `transcribe_tracks`, `transcribe_track`, and `podcast transcribe` refuse before modifying transcripts with `model_needed` and the `podcast bootstrap --component ...` command.
