# Transcript workflow

Canonical guide for transcript quality: when each layer runs, what it fixes, and how it fits the pipeline.

CLI and MCP pipeline entry points use the public `podcast_mcp.services.pipeline`
facade for execution and working configuration. Its implementation modules live
in `services/pipeline/`; transcript processing remains in the domain engines and
edits called by the pipeline. Episode workspaces used by transcript CLI and MCP
commands come from `podcast_mcp.services.app`; callers import their service from
its owning package rather than the root services namespace. Transcript service
classes are exported by `podcast_mcp.services.media`; processing and export
behavior are unchanged by that package boundary.

Deep dives: [transcript-reconcile.md](transcript-reconcile.md), [transcript-precorrect.md](transcript-precorrect.md).

Agent skill hub: [.agents/skills/podcast-transcript-workflow/SKILL.md](../.agents/skills/podcast-transcript-workflow/SKILL.md).

Combined reads derive current per-source text without repairing the persisted artifact. For an initialized transcript, semantic edits update the stored combined before the history snapshot; pure placement and metadata-only changes preserve it. Transcript export never saves its read projection. See [history](history.md) for the distinction between absent, explicit empty and legacy combined-only data.

## Four layers

| Layer | What it does | Changes text? | Changes audio? | Skill |
|-------|----------------|---------------|----------------|-------|
| **1. Acoustic** | Word-level RMS; tag bleed (only along a measured bleed path, #774) / inaudible; suppress in combined | No | No | `podcast-transcript-reconcile` |
| **2. Rules** | Glossary, homophones, cross-track sync | Yes (rules) | No | `podcast-transcript-precorrect` |
| **3. Refine** | Agent context/grammar fixes from deferred queue | Yes (reviewed) | No | `podcast-transcript-refine` |
| **4. Escalate** | Listen-first single-span decisions | Yes (one span) | No | `podcast-transcript-audition` |

Every word records who wrote its text (`TranscriptWord.text_source`: `asr`, `person`, `agent`, `auto` or `unknown`; [episode-format-v2.md](episode-format-v2.md)). The author of the history step decides it, except that resolving a review word with Looks right (`keep_word`) records the confirmer (`person`, or `agent` for an agent-sourced triage) and never lowers a person's mark: an `agent` or `agent:<slug>` author writes `agent`, every other author (the host, a guest's `share:<id>`, a job's `system` step, no actor) writes `person`, and only automatic passes write `auto`: the glossary rules (precorrect's hand and learned rules, and the word-list apply) and cross-track sync. The guard that keeps learned rules, bleed copies and cross-track sync off a person's or agent's wording reads `text_source`, not confidence and alignment score, so a re-timing or a new alignment score never lowers it (`text_is_deliberate`: `person`, `agent`, `unknown`). A hand rule in `show_glossary.yaml` still applies over such a word and leaves it marked as it was. A project saved before this field marks every word at confidence exactly `1.0` as `unknown`, which the guard holds like a person's; `apply_glossary_entries_tool` reports those hits as `held_back_unknown`.

Layers 1-3 tools (transcribe, reconcile, suppress, correct, precorrect, refine) are registered from `mcp/tools/transcript.py`, except the clip bleed-restore tools (`inspect_clip_bleed_tool`, `restore_clip_bleed_tool`, in `mcp/tools/timeline.py`), the pre-compression acoustic de-bleed tools (`debleed_tracks_tool`, `set_track_debleed_tool`, `diagnose_bleed_tool`, in `mcp/tools/bleed.py`), and single-call review triage (`triage_review_queue_tool`, `resolve_triage_item_tool`, which is host only), which live in `mcp/tools/edits.py` so agents can inspect deferred words, low-confidence ASR, suppressed bleed context, and pending edit holds together (with opt-in bounded MCP `AudioContent` clips) before escalating unresolved items to human audition. Layer 4 listens through `mcp/tools/play.py` and applies single-span fixes with `transcript.py` tools such as `correct_transcript_phrase_tool`.

## Pipeline order

```text
ingest_tracks
transcribe_tracks
merge_transcript
render_dialogue_stems          # pass 1 stems (raw-ish, for audibility)
reconcile_transcript           # pass 1 — suppress bleed/inaudible
precorrect_transcript          # glossary + cross-track + report
require_transcript_refine      # agent: refine-done / waive; --unattended auto-waives
analyze_focus_cuts
focus_from_transcript
analyze_fillers_pauses
tighten_from_transcript
clean_audio
compress_tracks
balance_tracks
assemble_timeline              # final stems (edits + FX)
reconcile_transcript           # pass 2 — post-FX audibility refresh
mix_with_music
master_loudness
export_deliverables
```

`precorrect_transcript` runs **once** (after pass 1 reconcile). Pass 2 reconcile updates suppression metadata only. Precorrect apply resets the refine sign-off (`setup.sign_offs.refine` in the project) to **pending**.

Pass 2 reconcile, and the reconcile a premix render runs (Studio's render job defers it to right after the mix is ready), change only
audibility flags, so they never stale a refine decision (see
[§ What stales a refine decision](#what-stales-a-refine-decision)).

In the host GUI, an approval blocked by this gate offers one **Cut anyway**
button (in the inspector, the Review queue's prompt, the timeline action or, for
a replayed approval, its Needs attention row in the Review queue). It records a
waiver with the reason "Cut anyway, chosen by the host" as a user decision; it
does not retry or automatically approve the edit. Check the transcript first if
you are unsure, then retry the approval intentionally.

Resume examples:

```bash
podcast pipeline run --project episode.sharecut --from precorrect_transcript
podcast pipeline run --project episode.sharecut --from assemble_timeline   # includes pass 2 reconcile
podcast pipeline run --project episode.sharecut --unattended              # auto-waive refine gate
```

## What reconcile fixes (and does not)

**Fixes:** Words tagged `bleed` or `inaudible` get `suppressed: true` and are **omitted** from the combined transcript and search/play gating. The per-track transcripts in the project (blobs in `objects/`, referenced by `episode.sharecut`) still retain all words.

Reconcile computes one target per word, so a repeat run on an unchanged project reports zero changes and a scoped pass reaches the same target as a full pass. The rules are in [transcript-reconcile.md](transcript-reconcile.md).

**Does not:** Revert a word's `suppressed` once a person or agent set it directly (`audibility_locked: true`, #768). `set_word_suppressed_tool`, `apply_bleed_suppression_tool` / `suppress-bleed` called with an explicit word list, and `apply_low_audibility_suppression_tool` called with an explicit `words` list all lock the word the same way `ignored` already does; reconcile — including pass 2 after `assemble_timeline` and the text-match overlap pass — skips a locked word entirely instead of recomputing its audibility over the decision. A heuristic `suppress-bleed` or low-audibility apply (no explicit list) does not lock, since it is just reconcile's own verdict recomputed (#781). Speaker attribution's automatic suppression (`run_speaker_attribution`, the home-speaker gate) also leaves a locked word's `suppressed` value alone. `set_word_automatic_tool` / `podcast transcript suppress-word --automatic` / the `SetTranscriptWordAutomatic` document command / Studio's "Return to automatic" button clear the lock without changing `suppressed`, so the **next** reconcile pass recomputes the word (#824). See [episode-format-v2.md](episode-format-v2.md) for the field.

Word times stay in **source-media seconds** at every layer — reconcile, precorrect, and refine never rewrite them onto the edited clock. Audibility maps word spans to the timeline through `SessionTimeline`; when rendered stems are absent, it also places raw samples on that same clock before measuring directed bleed paths. Raw caches follow the current lane and each clip's selected source file, including extra recordings. An unavailable selected source or truncated clip invalidates the whole lane cache. Follow-transcript gating still reads rendered stems (see [episode-format-v2.md § Timebase invariant](episode-format-v2.md#timebase-invariant)).

**Word-span plausibility (#979):** Whisper and the forced aligner both stretch a single word across digital silence on a gated track (lab: Whisper's `-huh.` 1438.48–1444.32, the aligner's `Uh` 1438.48–1444.46), and cuts, peer-speaking checks and audibility all trust word spans. So once word times are final, at the end of `transcribe_tracks` (after ASR, forced alignment and `retime_words`, on fresh and reused transcripts alike) and of a standalone transcribe (`podcast transcribe`, MCP `transcribe`), a word longer than its class cap is trimmed onto its own recording (`edits/word_spans.py`). Every token of `tighten.filler_words`, `tighten.backchannels` and `tighten.discourse_markers` is capped at `analysis.heuristics.max_short_token_sec` (1.0 s); any other word at `max_word_audibility_sec` (2.0 s). The search for the word's voice (`edits/voiced_runs.py`, floor: the track's audibility floor, `TrackRmsCache.profile.audibility_floor_db`) covers the span plus `analysis.heuristics.word_span_end_slack_sec` (0.3 s) past its end, stopping where the next word starts, because Whisper ends spans early on gated tracks: its `-huh.` ends 40 ms before the real uh-huh at 1444.36. Only a stretched token is trimmed: one whose voiced audio in that window fits the cap (plus 0.1 s for run-edge rounding). The trimmed span is the voiced runs nearest the search end that fit in the cap, or a run's last cap seconds when one run alone is longer; with no voiced audio it is the span's last cap seconds. The end anchors the trim because a stretch runs back from the real audio: the aligner's `Uh` ends inside it and Whisper's `-huh.` just before it. The new span ends no later than the old end plus the slack, never past the next word's start, so word order holds, and it never exceeds the cap. The word keeps its old span in `trimmed_from`, and the step summary adds "N implausible word span(s) trimmed". A span holding more voice than its cap is words missing from the transcript, not one stretched token (lab: Lana's `-huh.` at 1571.18–1591.96 over 15 s of her speech). It keeps its times and is marked `overlong`, which puts it in the ASR timing flags and precorrect's refine queue below. A second run changes nothing: a trimmed span is under its cap, and an overlong span measures the same voice again. `ignored` words keep their span, since it drives the render mute, and so do words a person re-timed (`timing_edited`), since that span is deliberate. Trimming moves no short word whose span is already under its cap: the onset of a short Whisper word that runs early stays early unless the aligner re-times it, or `align_tracks` finds its start missing from its own track and moves it onto the opening, keeping the old start in `snapped_from` (#1059, [multitrack-ingest.md § Word starts missing from their own track](multitrack-ingest.md#word-starts-missing-from-their-own-track)).

**Looped words already in a project:** the ASR loop guard runs on new decodes and on ASR cache reads. A stored transcript whose audio still matches is reused, and a plain re-run drops a loop it still holds (`repair_reused_loops`, own-text test only; [pipeline.md](pipeline.md) § `transcribe_tracks` has the rules). A hand-edited transcript, or one with a locked, ignored or re-timed word, keeps its loop and the log says so. Studio **Re-transcribe** (or `--force`, attended when the transcript is hand-edited) runs ASR again, replaces hand edits and applies the guard; re-timing an unedited transcript from its ASR cache (its word aligner changed) also reads the cache through the guard.

**ASR timing flags:** After `transcribe_tracks`, `overlong` words and words still longer than `analysis.heuristics.max_word_audibility_sec` (default **2.0 s**), which otherwise happens only to `ignored` words and words whose recording could not be decoded for the trim, are soft-marked `audibility_status: deferred` and listed in `artifacts/transcript_timing.json`. Those timestamps are **not** clamped. Precorrect copies those into `deferred_queue` (`kind: anomalous_word_duration`) for refine/audition. With `transcribe.forced_alignment.enabled`, the flag runs on the aligned spans; a re-timed word loses Whisper's `deferred` status and is re-judged. A word the aligner cannot place (a numeral or symbol) keeps Whisper's times clamped between its re-timed neighbours; one the clamp collapses is flagged `deferred`.

**Threshold (#715):** `DEFAULT_MAX_WORD_DURATION_SEC` (`engines/asr_timing.py`) also
sets `analysis.heuristics.max_word_audibility_sec`'s default, since both the
aligner-off path and the audibility/bleed/precorrect checks share one constant.
The rule, fixed before measuring: let L be the longest word the shipped forced
aligner placed on the scored LibriSpeech clips, plus the worst `|duration
error|` against MFA gold on those same clips (`word_boundary_metrics.
duration_errors_sec` over `matched_word_pairs`). Keep the default only while
`L + 0.5 <= DEFAULT_MAX_WORD_DURATION_SEC`; otherwise raise it to
`ceil((L + 0.5) * 4) / 4`, and never lower it — real long words run 1-1.5 s,
and nothing measured supports a smaller cap for unaligned words. Measured
2026-09-28: L = 0.76 s (longest aligned word) + 0.22 s (worst duration error)
= 0.98 s, so `0.98 + 0.5 = 1.48 <= 2.0` and the cap stays at **2.0 s**. See
[docs/testing.md § Shipped pass results (#715)](test-results.md#shipped-pass-results-715)
for the full measured tables, including the 1.0-2.5 s lab duration-count
sensitivity table this rule leans on.

**Word-boundary benchmark:** `scripts/benchmark_word_boundaries.py` compares native
Whisper or supplied candidate timestamps against the same real-audio reference
fixture under `tests/fixtures/word_boundary/`. The reference times are published
MFA alignments, not hand-checked truth. Only matching normalized words are
scored; the report also counts missed reference and extra predicted words.
Boundary MAE averages absolute start and end errors over matched words. The
`words_over_150ms_fraction` counts a word when either boundary differs by more
than 150 ms. The initial three-clip faster-whisper `base` CPU/int8 baseline is
**82.3 ms** MAE over 42/48 reference words, with **15/42 (35.7%)** matched
words over 150 ms; six reference words were missed and four predictions were
extra. This read-speech baseline cannot establish accuracy on conversational
podcast audio. See [testing.md](test-results.md#word-boundary-benchmark) for the
reproduction command and fixture provenance. The metric also reports a signed
bias, `mean_start_error_ms`/`mean_end_error_ms` (prediction minus reference),
for tuning boundary padding. `scripts/benchmark_forced_aligners.py` runs
pinned CTC forced-aligner candidates (an ONNX wav2vec2-base and a
WhisperX-style torch wav2vec2-large) over the same fixtures and the lab tape.
[#641](https://github.com/calebn/sharecut-studio/issues/641) measured them and
recommends `onnx-base`: 42.98 ms MAE and 4.8% of matched words over 150 ms on
LibriSpeech, against native's 82.3 ms / 35.7%, at an RTF of 0.044.
`transcribe.forced_alignment.enabled` runs it in the pipeline (on by default once
the model is downloaded, [#780](https://github.com/calebn/sharecut-studio/issues/780);
the model download remains opt-in, and a saved explicit request can be turned off
in Studio while the model is missing; shipped in [#714](https://github.com/calebn/sharecut-studio/issues/714)); measured
pipeline results are [#715](https://github.com/calebn/sharecut-studio/issues/715).
See [testing.md § Lab tape: alignment testing grounds](test-results.md#lab-tape-alignment-testing-grounds).

**Does not fix:**

- ASR mishearings on words still marked `audible` (e.g. “Budapest” for “Puro Pinché Party”)
- Wrong speaker attribution when both tracks are loud (dominance below `bleed_dominance_db`)
- Grammar or proper nouns — use precorrect + refine

## Workspace files

| File | Purpose |
|------|---------|
| `{workspace}/show_glossary.yaml` | Show title, recurring terms, replacements |
| `{workspace}/transcript_context.yaml` | Guest names, skip spans, and episode overrides, written by hand. The app reads it and keeps what it changes (the learned word list among them; `glossary list` marks a row `active: false` when a hand rule overrides it) in `setup.context` of `episode.sharecut` |
| `artifacts/transcript_timing.json` | Stretched ASR word flags from transcribe (words the plausibility trim could not reach; no time rewrite) + `asr_loops` (one entry per transcribe job, a track's own media or an extra source file, that had anything to report; a job with nothing to report has no entry. Fields: `label`, `track_id`, `dropped` (looped words removed), `start`/`end` (seconds, unrounded; `null` when `dropped` is 0), `dense_words` (kept words in squeezed runs), `looped_segments` (decode windows over the compression-ratio threshold that dropped no word). This run only, not stored in the project or the ASR cache; a stored, unedited transcript that still holds a loop is repaired on reuse and recorded here once (the run that dropped the words, archive slots renumbered around them; edited transcripts and ones holding a person's decision (a locked, ignored or re-timed word) are left as stored, a repair renumbers later word indices and archive ordinals and reopens the refine review, and Undo restores the words); the guard's 2.4 compression-ratio threshold is fixed. The pipeline summary shows entries with `dropped` > 0 as "dropped N looped word(s) at A.AA-B.BBs on <track>" (two decimals, as in the log), and past 3 such entries as "dropped N looped word(s) on M tracks, first at A.AA-B.BBs on <track>", N being the total and M the number of jobs) + `forced_alignment` per-job outcomes (each freshly-aligned job also carries `align_sec`, the wall time `WordAligner.align` took; a cache hit or a kept-Whisper failure has no `align_sec`; `no_evidence_words` counts words below `min_word_score` when the floor is on, #195) |
| `artifacts/transcript_precorrect_report.json` (latest dry run / pipeline report) | Glossary/cross-track fixes, `deferred_queue`, `garble_hits` |
| `setup.sign_offs.refine` in `episode.sharecut` | Gate: `pending` / `done` / `waived` + the `fingerprint` of the reviewed word text (reported as `transcript_fingerprint`). The same `edits/review_gate.ReviewGate` as `setup.sign_offs.align`; `REFINE_GATE` in `edits/transcript_refine_status.py` supplies only the fingerprint and brief |

The Studio Prepare stage edits per-project **Terms** and **Guest names**. Each change is
one History step in `episode.sharecut`, over what `transcript_context.yaml` says. These values join the show title in Whisper's
initial prompt (`TranscriptContext.initial_prompt_text()`, read by the
faster-whisper engine that `transcribe_tracks` actually calls; the
`whisper.cpp` engine (`engines/whisper_cpp.py`) accepts the same kind of
prompt but has no caller in the transcribe pipeline today — tests and
`scripts/benchmark_transcribe_backends.py` are the only callers, and neither
passes one). Saving a change marks the vocabulary as needing transcription;
**Re-transcribe** runs the pipeline from `transcribe_tracks` through downstream
steps.

A transcription hears whole recordings, also after cuts and trims. Words of which half or less
still plays go to the archived words (`settle_new_words`), so the Script shows only what you
hear, and Restore, a trim, a move or Line up that plays them again brings them back. A recording
that no clip plays yet, such as a take that waits for Accept, keeps all its words. A recording made
in a session keeps them too, and readers get only the ones that play (`engines/off_record.py`).

Vocabulary status avoids another full project load on an unchanged saved-file
revision after its first validated read. It caches only immutable transcript revision
and hand-edit metadata and the settings the app set (`setup.context`), up to 16 file revisions
per process. It always reloads the
layered glossary/context YAML, so titles, prompt budgets and vocabulary edits appear
immediately. Cold reads and changed files still validate the full project.

Each transcript stores the vocabulary revision it was produced with. Studio
asks for re-transcription when any transcript differs from the episode's revision
(`vocabulary_revision`): single-track runs update only that track, a concurrent
edit stays stale, and a project without transcripts never asks. ASR caches
include model, language, prompt, and the VAD / decode options (`transcribe.vad`,
`transcribe.decode`). The prompt
has a 400-character limit by default (shared with the punctuation primer below),
and Studio rejects terms that would be truncated. This changes future ASR
output, not existing transcript words.

Pipeline transcription, MCP `transcribe_track`, and CLI `podcast transcribe`
resolve `transcribe.language` from the same pipeline configuration. The staged
working set takes precedence over shipped defaults. The default is `en`, so
MCP and CLI no longer auto-detect the language by default. Set
`transcribe.language: null` to use Whisper auto-detection. Auto-detection and
English remain distinct cache inputs.

Each transcript records the language ASR decoded in as `asr_language` (the explicit
code, or the detected one on an auto run; `Transcript.language` is unchanged and still
read by the aligner and export). Changing `transcribe.language` to a different explicit
language makes the next pipeline run re-transcribe the tracks made in another language;
auto never does, a transcript without a recorded language is compared by its `language` (`en` by
default) and never stamped with the requested one, a non-string value such as an
unquoted YAML `no` counts as auto (quote `"no"` for Norwegian),
and an edited transcript is kept and reported until its replacement is confirmed. See
[pipeline.md](pipeline.md) § `transcribe_tracks`.

`TranscriptContext.transcription_vocabulary()` captures the prompt and revision
together. A vocabulary save during ASR leaves that run stamped with its original
revision, so Studio can still report it as stale. Vocabulary limits live in
`project/transcript_context.py`. A writer is one History step under the project lock; a busy
project is reported as any other (Studio HTTP 503).

**Punctuation priming (#769).** A project with no show title, terms or guest
names used to send Whisper no prompt at all. For some tracks (rambling,
filler-heavy speech Whisper finds ambiguous) that let its first decode window
come out with no sentence punctuation or capitals; with
`condition_on_previous_text` on, that style then carried through the entire
track, because every later window conditions on the previous one's own
unpunctuated output rather than resetting each time. Lab evidence: one Zoom
track's first window decoded with 0 capitals and 0 end-punctuated words with no
prompt, at every temperature and VAD setting tried; any short, properly
punctuated prompt fixed it end to end (29/2995 capitalized, 1/2995 punctuated
before, comparable to its peers after — see the PR for exact figures). So
`TranscriptContext.initial_prompt_text()` (`project/transcript_context.py`) now always
sends a fixed punctuation-priming sentence (`DEFAULT_PROMPT_PRIMER`, currently
"Podcast episode transcript."), followed by any Terms/Guest names/show title,
whenever `transcribe.initial_prompt` is not turned off. This is a real change
to future ASR output for every project, not only ones with a saved vocabulary;
re-transcribe (or a changed-audio run) is needed to apply it to existing
transcripts. ASR caches include this prompt in their input key.
`transcribe_tracks` also
flags a dialogue track whose punctuation rate lands far below its peers'
average (`collect_punctuation_outlier_flags`, needs at least two dialogue
tracks with 100+ words each so a short clip or a two-word peer can't trip it;
punctuation counts a trailing CJK/full-width mark (`。！？`) the same as
`.`/`!`/`?`, after stripping a closing quote or bracket first, so `word."` or
`你好。` both count; `artifacts/transcript_timing.json` → `punctuation_flags`,
step summary "low punctuation rate on `<track>`"), catching a case the primer
does not fully fix without needing a redecode to notice.

The primer is never cut mid-word to fit `transcribe.initial_prompt_max_chars`:
below the primer's own length (27 characters), the prompt falls back to
vocabulary alone (still comma-truncated to fit at a term boundary, dropped
entirely rather than split mid-word if not even the first term fits), never a
partial primer sentence; above it, vocabulary is truncated the same way (or
dropped entirely if none fits) to leave the primer whole. Saving vocabulary is
rejected only when the prompt actually has to cut some of it to fit — never
merely because the limit is below the primer's length, which just drops an
empty or already-cut vocabulary and sends the primer alone (#804). A
vocabulary already saved close to the 400-character default can now lose its
last term to the added primer even though it fit before #769;
`run_transcribe_plan` logs a warning
(`TranscriptContext.initial_prompt_vocabulary_truncated()`) the next time that
project transcribes, rather than failing silently — shorten the saved terms
or guest names, or raise `transcribe.initial_prompt_max_chars`, to clear it.

**Re-time words on a pre-#769 project.** `podcast_mcp/edits/transcript_reuse.py`'s
`plan_retime` looks up a reused track's ASR cache under the *current* primed
prompt first; a track whose transcript predates this change has its cache keyed
by the older, unprimed prompt (`full_prompt_text() or None`) instead, so that
lookup misses. `plan_retime` retries with that fallback prompt before giving up,
and records which jobs needed it (`TranscribePlan.retime_fallback`) so
`run_transcribe_plan` tries them under that same fallback prompt on the real
run. Because the cache file it found could be evicted or cleaned up between
planning and running, `run_transcribe_plan` re-checks each of those jobs'
cache under the fallback prompt again at run time (`#804`): a job whose cache
still hits reuses the fallback prompt as before; a job whose cache no longer
exists falls through to the current primed prompt instead, so a real Whisper
decode never runs unprimed (which would recreate #769 for that track). Re-time
only reuses cached words, so which prompt produced them does not matter as
long as the audio and model still match.

ASR reads only input-keyed `transcripts/{id}_{audio16}_{inputs16}.json` caches.
The older `{id}_{audio16}.json` fallback is removed. Those filenames remain
audio identity evidence for persisted transcripts without a hash; their contents
are never reused as ASR results. A successful ASR cache write
keeps that variant and one previous variant by write time for the exact job ID
and audio hash. Extra source recordings have their own job IDs. Pruning deletes
other input variants, the old unkeyed name, and alignment sidecars whose ASR
parent is not retained. Other jobs, other audio hashes, symlinks, and directories are untouched. Cache
paths that alias another transcript file or collide with a retired `{track_id}.json` or `combined.json` mirror name
are rejected.

ASR publication, pruning, and alignment-cache publication share a per-family
`artifacts/transcript-cache-{id}_{audio16}.lock` with a 10-second timeout.
Inference runs outside the lock. Failed ASR writes do not prune anything; cleanup
failures log a warning and keep the successful transcription. Cache hits do not
prune or refresh write time. An alignment that finishes after its ASR parent was
evicted keeps its result in memory without publishing an orphan sidecar.
Pruned caches can be regenerated; stored project transcripts and undo history
remain authoritative.

With `transcribe.forced_alignment.enabled`, alignment results get their own
cache beside the ASR cache: `transcripts/{id}_{audio16}_{inputs16}.word_align_{key16}.json`,
keyed by the aligner identity (repo, revision, file, window settings, the score method,
plus the directory, size and mtime of a `PODCAST_MCP_WORD_ALIGNER_MODEL` override) and
a hash of Whisper's words. A forced run (`--force`) skips it. `transcribe.forced_alignment`
is not an ASR cache input, so toggling the flag never re-runs Whisper. The sidecar also
stores per-word `scores` alongside the aligned spans, and the aligner identity includes
the score method, so older sidecars miss once. The cache write is
best-effort: a failed write logs a warning and keeps the aligned spans. Writing a new
alignment cache deletes older ones for the same ASR cache.

On Intel Macs with ONNX Runtime 1.23.2, a run that requires the aligner refuses a
custom model setting before it reads a model. The host CLI, MCP, and Studio
report `model_override_unsupported`. Unset `PODCAST_MCP_WORD_ALIGNER_MODEL`
to use the verified model.

**Default (#780).** `transcribe.forced_alignment.enabled` is a tri-state resolved once at the
options boundary (`engines/asr_options.ForcedAlignment`, from `word_aligner_installed()`, a
presence check that does not hash the snapshot): unset follows the installed model (on when
the snapshot is downloaded, otherwise unavailable), `false` always keeps Whisper's times, and
`true` requires the model. `transcribe_tracks` and `podcast transcribe` raise
`ModelMissing` (`model_needed`, with the download command) before changing any transcript when the
flag is `true` and the model is missing; they never fall back silently. The resolved state and
its reason go to `transcript_timing.json` → `forced_alignment` (`enabled`, `requested`,
`installed`, `blocked`, `reason`) and, when off, to the step summary ("forced alignment
unavailable: …" / "forced alignment off: …"). A transcript whose `word_aligner` is `null`
still carries Whisper's own word times; `audition_context_tool` lists `whisper_word_times`
in `limits` for such windows so an agent double-checks cut points. In Studio, a blocked
explicit `true` stays checked and can be switched off; the unset missing-model default stays
unchecked, unavailable, and locked until the model is downloaded.

For acoustic evidence around an approximate word edge, request host
`audition_context_tool` with `detail="full"` or use `podcast play context --detail full`.
Its [speech-activity frames](nl-editing.md#reading-audition-evidence) describe the fresh
rendered stem. A detected speech frame can guide auditioning around the edge.
For a pending cut, `edits.pending[].cut_edges` locates its selected edges and
reports nearby measured quiet and detected speech on other dialogue lanes.
Use `detail="visual"` to locate [placed word boundaries](nl-editing.md#reading-audition-evidence)
on the waveform clock, including another occurrence of a repeated clip. These
bounds reflect the saved transcript and current placement when the audio extract
covers the plot window on a proven clock.
Use `combined_waveform` to compare those positions with the other dialogue lanes
on the same axis.

Use host `fresh=true` when saved stems lag behind current edits, or `compare_edit_id` to compare those placed words on the current and Suggested clocks without applying the pending edit. Both use the transcript of each recording that plays, including alternates and accepted takes.

The run-only `retime_words` flag (Studio **Re-time words** in the Prepare stage
Ready column, CLI `pipeline run --retime-words`, MCP
`pipeline_run(retime_words=true)`) re-times stored transcripts without re-running Whisper:
it reads Whisper's cached words for the track's current model, language, vocabulary prompt
and decode options (`TranscriptionEngine.read_asr_cache`, the same lookup `transcribe_job`
uses), then aligns them and replaces the stored transcript, going through the alignment
cache above like any other alignment. Reused transcripts with no ASR cache for the current
inputs are skipped and reported; only Re-transcribe can rebuild them. Hand-edited transcripts
are re-timed only with the same `overwrite_edited` confirmation Re-transcribe uses; CLI
`--retime-words` and MCP `retime_words` never send that confirmation, so they skip edited
transcripts and report them.
The run fails before changing any transcript when the word aligner cannot load. A track
whose alignment fails is listed under `forced_alignment.retime.failed` in
`transcript_timing.json`, not under `retimed`.

**Silence hallucinations (#521).** Whisper invents words over silent stretches (mostly
low-volume bleed tracks). ASR runs Silero VAD first (`transcribe.vad.enabled`, default on)
and decodes with `hallucination_silence_threshold`. VAD keeps quiet speech down to about
40 dB below the talker (measured on `tests/fixtures/asr_gold` with `base.en`). Fainter bleed
is dropped, so bleed-phrase alignment on very quiet bleed falls back to gap alignment; for
such episodes lower `transcribe.vad.threshold` or turn `transcribe.vad.enabled` off. After
ASR, each word whose loudest 10 ms frame is under its own track's audibility floor, or sits
over digital silence, gets `suspect_hallucination: true` (#1366). The floor is
`LevelProfile.audibility_floor_db`, the one per-track floor reconcile and tighten read
(27 dB under the track's speech level, never closer than 6 dB over its room; see
[transcript reconcile](transcript-reconcile.md)), and the frames are measured the way the
floor was (mono, 8 kHz), so the same recording at any level flags the same words. A track
whose loudest frames sit within 6 dB of its room has no floor to judge by, so only its
digital silence flags; a track with no live audio flags every word. ASR
cache files store unflagged words; the flags are recomputed from the current
`transcribe.silence_filter` settings after every ASR run or cache read, so the filter is not
a cache input. `transcribe_tracks` re-flags a reused transcript when its audio identity, silence filter settings, word spans or flag state differ from its stored `silence_filter_fingerprint` (only the track's levels are decoded; Whisper does not re-run). This also rechecks a same-span phrase correction that clears a flag. The fingerprint is stored after reflagging, so unchanged runs reuse the stored flags without decoding the audio. Legacy transcripts without a fingerprint are checked once. Turning the filter off applies on the next pipeline run without Re-transcribe. When a track cannot be decoded its silence flags stay cleared (aligner-evidence flags, below, still apply and are then the only flags on that track), a warning is logged, the step summary adds "silence filter skipped on N track(s)", and no fingerprint is stored, so the next run retries the decode (for example once ffmpeg is fixed).

**Aligner evidence (#195).** With `transcribe.forced_alignment.enabled`, each word the aligner
places gets `alignment_score`, the mean posterior of the frames it used. A score below
`transcribe.forced_alignment.min_word_score` (default 0.01, 0 = off) also sets
`suspect_hallucination`, but only when the audio agrees (#780): the word's own track holds
no voice over the aligned span (the silence filter's own test against the track's
audibility floor, one floor for one question, #1382), or
another dialogue lane is `evidence_bleed_margin_db` (3) louder over the same session-clock
span (`engines/asr_silence.SpeechLevels`: selected media is streamed into 10 ms frame levels
at 8 kHz, about 0.7 MB per half hour of unique media, then the lane's `gain_db` is applied,
matching reconcile's level rule). A peer clip's `source_id` selects the recording and the
clip's source offset selects the measured seconds; primary track media is used when that lane
has no clips. Missing selected media or an uncovered peer-lane gap is unknown evidence, so
unrelated primary audio cannot create a bleed flag. Extra-source transcripts continue to count
as evidence. The two halves run at different
times, because the other-track half reads the session placement and `transcribe_tracks` runs
before `align_tracks`: transcription and the reused-transcript re-flag apply the own-track half
only (`bleed_check` off, so a wrong ingest offset can never flag a real word), and
`reconcile_transcript` (after `align_tracks`, on both passes) re-flags every stored dialogue
transcript under the full gate (`refresh_settled_silence_flags`, "aligner evidence re-flagged on
N track(s)" in its summary). The `silence_filter_fingerprint` records which scope produced the
flags and a digest of the relevant track gains, clip placement, and selected media file
revisions (`evidence_term`), so an evidence-input change re-flags once and a later
`transcribe_tracks` run leaves reconcile's bleed flags alone. Unchanged inputs reuse the
stored flags without decoding selected media. The score alone never flags: it
is a mean over emitting frames and is low by construction on one-to-four-frame words such as
"um", "uh" and "to" (on the lab tape the ungated flag marked 97 of the speaker's own words per
episode; the gate keeps the 64 bleed and 3 silent flags and none of those). It is flag-only,
reviewed the same way, and catches hallucinations over room noise or bleed that the track's own
floor test cannot; words the aligner could not place have no score and are judged by the
silence filter alone. `transcript_timing.json` →
`forced_alignment.jobs[].no_evidence_words` counts them, and the step summary adds "N aligned
word(s) with no acoustic evidence". A person's or agent's text correction drops the word's stale
score: `correct_word` clears `alignment_score` and the flag when the text changes, and
`correct_phrase` writes new unscored words, so the evidence flag does not come back on a corrected
word (the silence filter still re-checks its span on the next run, because the flag-state term of
the fingerprint changes). Automated `precorrect_transcript` rewrites (glossary and cross-track
sync) keep the evidence, since the audio under the word is unchanged: a word rewrite keeps its
score and flag, and a phrase rewrite gives each new word the lowest old score and the flag if any
old word had it. A changed floor re-flags reused transcripts without
decoding Whisper; turning `forced_alignment.enabled` off does not remove scores already stored on
reused transcripts, so they keep flagging until `min_word_score` is 0 or the track is
re-transcribed; transcripts re-timed before scores existed, or scored under an older
`alignment_score_method`, show as "not re-timed" until Re-time words runs.

The flag is informational and nothing filters on it. Reconcile, merge, tighten and exports
treat a flagged word like any other (reconcile's inaudible pass often suppresses it anyway).
Review flagged words with `transcript_refine_brief_tool` (`suspect_hallucination_open_words`,
`suspect_hallucination_sample`, limited to the first ten records, each with its `text_source` so a word a person or agent wrote is not suppressed on a guess) or Studio's Script (dotted underline, tooltip "Possible transcription with no matching speech", screen reader status and the same line in the word sheet on unsuppressed, unignored flagged words), and suppress real
hallucinations with `set_word_suppressed_tool`. If a track still loops, set
`transcribe.decode.condition_on_previous_text: false`.

`podcast transcribe` / `transcribe_track` read the same `transcribe.*` settings as
`pipeline_run`: the project's staged working set (Studio Pipeline pane,
`pipeline_set_config_tool`), or the shipped defaults when nothing is staged. The CLI has no
working set, so it always uses the shipped defaults. Reading them never stages a working set for the project.

**Reuse policy:** `transcribe_tracks` never re-runs ASR over a transcript that
already exists for the same audio. Studio's **Re-transcribe** (`force_transcribe`),
CLI `--force`, or `transcribe.overwrite: true` replace it explicitly; forcing skips
the ASR disk cache and re-runs Whisper. Changed
media re-transcribes automatically. Transcripts edited through `correct_word`,
`correct_phrase`, `set_word_suppressed`, `set_word_automatic`, `set_words_ignored`, `verify_transcript`, a word action in `resolve_triage_item_tool` (keep, suppress or correct) or transcript
cleanup are flagged `user_edited`. An unattended (Batch) run refuses to replace one, before
any ASR, both when overwrite was requested and when its audio changed (its word
times are stale); the error names each track and reason. A host's run can be attended to replace
them with a warning (an assistant's run cannot at `agent_review` `required`), or use Studio **Re-transcribe** (after a names or terms change) or Prepare, Advanced, **More** on **Transcribe each track**, **Run again from here**,
each of which names the edited tracks and asks before replacing them.

**What counts as an edit:** `user_edited` is set by `TranscriptService` (`correct_word`,
`correct_phrase`, `set_word_suppressed`, `set_word_automatic`, `set_words_ignored`, `verify_transcript`, transcript cleanup), and by `resolve_triage_item_tool` for keep, suppress and correct on a word,
which MCP tools, CLI (`podcast transcript correct`, `correct-phrase`, `suppress-word`,
`cleanup-batch`) and Studio all reach through their named document commands.
The commands validate the same typed payloads on each surface (for example, correction
text must be valid plain text and cleanup entries must have text strings). The flag is
set only when the words actually changed. Automated passes stay unmarked on
purpose because re-running the pipeline re-derives them: precorrect (glossary and
cross-track), reconciliation, speaker attribution, audio-quality and bleed
suppression, and transcript sync. Editing `episode.sharecut` by hand is not
detected; set `"user_edited": true` on that transcript to protect it.

**Stale-index guard (#650, #744):** the `CorrectTranscriptWord` / `CorrectTranscriptPhrase` /
`SetTranscriptWordSuppressed` / `SetTranscriptWordsIgnored` document commands and the
`correct_transcript_tool` / `correct_transcript_phrase_tool` / `set_word_suppressed_tool` /
`set_words_ignored_tool` MCP tools take an optional `expected_text` — the word (or
space-joined phrase) text the caller read at those indices. `TranscriptService` checks it inside
the same transaction as the mutation, for all four via the shared
`_guarded_transcript_edit` helper (`edits/transcript_correct.require_word_text`),
comparing whitespace-collapsed, case-sensitive text; indices that no longer exist count as
a mismatch too; a mismatch means another edit (a
remote host, a guest, or an agent) shifted or changed those words since the caller last
read them. A document command mismatch is a 409 conflict, same shape as other stale-state
conflicts, and nothing is applied; an MCP tool mismatch is a `ValueError` tool error. In Studio the
inline editor always sends the text it opened with; the word Inspector sends the span
text captured when the word was selected or End index last changed, and only when every
word in that range is loaded and its loaded copies agree (otherwise it sends none and
shows a hint under Apply); Suppress and Ignore send the word's currently rendered text,
or no guard when that text can't be confirmed (a word in the range isn't loaded, or two
loaded copies of an index disagree), same as Apply. When the Action bar's Ignore/Restore sends no guard, its status message says
"text not verified".
The word Inspector captures once per word (#746): the draft is seeded when the
word first loads (a different word remounts the word Inspector), never on a text change, so a
peer's edit to the word under correction (including its own successful Apply) does not
reset what the user is typing. A successful Apply re-captures from the words the host
returned — the End index moves to match a phrase's applied word count — so the next Apply
guards against the correction just made; if those words do not read as the applied text,
it sends none and shows the hint under Apply. An Undo or Redo of the word Inspector's own Apply
(the words go back to a span it applied or replaced) moves the captured text and End index
with them, so the next Apply does not conflict. An Undo of an Apply that went out without
span text (the hint was showing) returns the word Inspector to sending none, with the hint under
Apply, rather than a stale baseline. After a 409, Studio loads the host's
current transcript words (the `detail` phase) before reporting the refusal; the word Inspector
keeps the typed draft, re-captures the span text from them, and, when that text differs from
the refused text, says Apply again retries against the current text. If the load failed and
no live update has arrived yet, it keeps the host's re-read wording instead.
Once any Studio correction of the same word (same track and start index) lands, live or
replayed from the offline queue, earlier refusals of it leave **Needs attention**.
`podcast transcript correct` / `correct-phrase` / `suppress-word` all take it as
`--expected-text`; the batches (`apply_transcript_cleanup_tool` /
`podcast transcript cleanup-batch`, `verify_transcript_tool`) take it on each entry, and one
mismatch refuses the whole batch. Omitting it keeps the edit unguarded. An entry also takes
`source_id`, the recording whose words its indexes count, and any other field is refused.
MCP/CLI callers (`correct_transcript_tool`, `correct_transcript_phrase_tool`,
`podcast transcript correct --expected-text`), the inline chip editor, and Suppress /
Ignore do not re-capture: the fix for a rejected edit there is to re-read the transcript
and redo it against its current text.

**What a fixed phrase keeps:** words that are the same at both ends of the phrase keep their
times, mutes and marks, and so does every word where the count stays the same. Only the rest is
timed anew, within its own span; an added word shares the time of the word beside it, never a
pause, which may be shortened later. New words are muted if one that they replace was, and a
muted word that the new text leaves out stays, because its mute is on the word
(`edits/transcript_correct.rewritten_words`).

**Ignore vs. suppress (#633):** `set_words_ignored_tool` (MCP) and the Action bar's
Mute row (Restore ignored words once ignored) on a selected Script range both call
`set_words_ignored` — a text-and-audio hide for review passes. The word (or word
range) stays struck through in the transcript and in the combined transcript; only its
audio is muted, computed from the transcript at render time and never written to
`Clip.mute_regions`, so restore always un-mutes exactly what ignore muted and
never an unrelated tighten mute. On a lane of a speaker split, the word's part on the
other lanes is silent too, except under another speaker's own words. This is different from `set_word_suppressed`,
which is text-only: a suppressed word is dropped from the combined transcript but
its audio is untouched. When that drop would otherwise take the word out of every
same-track utterance's `[start, end)` window — its utterance's first or last word,
or a run between two utterances — ShareCut Studio's view mapper still lists it as
a chip, attached to the nearest same-track utterance (`_edge_suppressed_word_indices`,
#752); the combined transcript itself is unaffected, so Correct still opens the word and
Unsuppress brings it back into the combined text. A track whose words are all
suppressed has no combined utterance to attach to. The mapper instead lists its
words on dimmed, view-only `suppressed_only` rows (one per gap-run), so
Correct → Unsuppress still reaches them (#758). Reconcile and speaker attribution
never flip `ignored` automatically. A new transcription, or re-timing, of the recording
keeps its ignored words as they are, with their text and times (`edits/muted_words.py`), in
place of what is heard there now, so the same audio stays silent. When the file itself
changed, that holds if at least half of the earlier words are said at the same times, as in
a cleaned copy; another recording starts with none ignored. A cut that takes half of an
ignored word or more takes the word out of the Script, and what is left of it stays silent
until the cut is restored. No `EditDecision`, cut, or `edit_log` record is
created either way, but ignore additionally creates none of the mute-region
bookkeeping that a `tighten.edit_mode: mute` cut would.

**Low-confidence walkthrough (#634):** it reads the server's `unsure` flag (`transcript/lowConfidence.ts`), which follows
`analysis.unsure_word_confidence`, as does `low_confidence_words_tool`. ShareCut Studio walks those words Next/Previous
from the Script's unsure chip; a corrected word (confidence set to 1.0) leaves the list and
the walk continues with the nearest flagged word after (Next) or before
(Previous) it in transcript order, even when an agent batch-corrects several.

**Multi-take word identity (#1486):** a word index belongs to its track and
recording, `(track_id, source_id, word_index)`. Selection, presence, correction,
Ignore/Restore, low-confidence navigation, and captions keep that source key;
an unkeyed transcript is the current primary recording, not a fallback for a
missing explicit take. `cut_words_tool` and `cut_utterance_tool` resolve the
selected transcript's source seconds to one current timeline placement and
recheck that placement when approved. They retain the normal session-ripple
policy, so a clear-scope cut can also move or remove overlapping lane material.
Ambiguous or changed source placement is held for review instead of targeting a
different take.

CLI `podcast transcribe` and MCP `transcribe_track` are the explicit re-transcribe
path: they run ASR even when a transcript exists (the ASR disk cache still counts),
replace only the transcripts they produce, keeping other tracks and extra-source
transcripts, and log a warning when they replace a `user_edited` one. While the host's
`agent_review` is `required`, an assistant's `transcribe_track` or `pipeline_run` that would
replace one is refused (`actor_not_permitted`), at the call or, when its original was freed,
at approval. Either call otherwise waits for the host's
approval and then runs as a Studio job ([decision](share-tokens.md#decision-host-agent-edits-wait-for-the-host-while-review-is-on)).

Set context before transcribe when possible:

```bash
podcast transcript context set --project episode.sharecut \
  --show-title "Shot of Truth Podcast" --guest-name "Olga Araceli" --term "Puro Pinché Party"
```

CLI `context set` accepts repeatable `--remove-term` and `--remove-guest-name`.
When combined with `--file`, file fields are merged first, term/name flags append entries, and the title
flag overrides the file title. Removals apply last. Matching is case-sensitive after trimming spaces;
removal wins over adding the same entry. Removing an absent entry preserves the
vocabulary revision. These edits change future prompts, not existing words.

Host agents can call `get_transcript_vocabulary_tool(project_path)` to read the
terms, guest names, revision, and re-transcription status. Pass that exact
`revision` as the required `base_revision` to
`set_transcript_vocabulary_tool(project_path, terms, guest_names, base_revision)`.
Both lists replace the saved lists; empty lists clear them. Pass `null` only if
the read returned a null revision. A stale revision rejects the entire save;
reload and review the current values before retrying. Show title and other
context settings are preserved. An agent's
call is held for the host while agent review is `required` (`pending_host_approval`; read the
vocabulary again after approval). Each save is one History step. The tools use the same prompt-budget and
entry-limit validation as Studio.

### Example `show_glossary.yaml`

```yaml
show_title: Shot of Truth Podcast
replacements:
  - match: Budapest Party
    replace: Puro Pinché Party
  - match: shot shoot podcast
    replace: Shot of Truth Podcast
  - match: in sight fear
    replace: inciting fear
  - match: wazoo
    replace: Wazzu
  - match: port the weather
    replace: port de verdad
garble_patterns:
  - Buddha Pachan
  - Charter Truth
```

Show-specific names belong here, not in global `.agents/defaults/transcript_glossary.yaml`.

Replacements keep the matched word's edge punctuation (`wazoo,` becomes `Wazzu,`), and `phrase` rules match across it (`new york,` hits `new york`).

For one mishearing, fix it, then `suggest_glossary_entry_tool` (`podcast transcript glossary suggest`), ask the person, and `add_glossary_entry_tool` to keep it in this episode's learned word list; `remove_glossary_entry_tool` undoes it and `list_glossary_entries_tool` shows the list. An agent's add and remove are held for the host while agent review is `required` (the reply has `pending_host_approval` and no entry id, so list the entries after approval); at `off` each applies at once as one History step. To fix the words already in the transcript, call `apply_glossary_entries_tool` (full profile; `dry_run` defaults to true, then pass its `plan_token`) or `podcast transcript glossary apply [--dry-run]`; it is one undoable History entry and a finished refine needs a new pass; at agent review `required` an agent's `dry_run=false` is held for the host to approve (the reply has `status` `pending_host_approval` and `proposal_ids`, not `changed`; at agent review `off` it applies at once; the preview is never held). Keep hand edits of `show_glossary.yaml` for show-wide lists. With `--profile transcript` only `add_glossary_entry_tool` is loaded (it judges the pair again and refuses what `suggest` would); use the `full` profile or the CLI for the rest. See [transcript-precorrect.md](transcript-precorrect.md#learned-words).

## Agent gate (`require_transcript_refine`)

After `precorrect_transcript`, the pipeline step **`require_transcript_refine`** blocks until status is **done** or **waived** and its fingerprint still matches the reviewed transcript text.

1. `transcript refine-brief` / `transcript_refine_brief_tool`
2. Whole-episode context pass + `deferred_queue` / `garble_hits` (skill **podcast-transcript-refine**)
3. Apply high-confidence fixes; batch ambiguous items for user
4. Escalate listen-first spans to **podcast-transcript-audition**
5. `transcript_refine_done_tool` (held for the host while agent review is `required`; the host's CLI: `transcript refine-done`, or `refine-waive --reason …`)

The host GUI reaches the same gate over HTTP: `POST /api/transcript/refine/done` records refine-done for the human (source `user`) through `TranscriptRefineService.mark_checked`, and `GET /api/transcript/refine/status` reads it back (see [gui-integration.md](gui-integration.md#transcript-check-routes)). `notes` and a waiver `reason` may be at most 2000 characters (`GATE_TEXT_MAX_CHARS`, one limit for the transcript and align gates on every surface); longer text is refused in plain words and nothing is written. `refine-done` (CLI `--expected-fingerprint`, MCP `transcript_refine_done_tool(expected_fingerprint=…)`, HTTP `expected_fingerprint`) takes the `fingerprint` from `refine-status`; if the transcript changed since, it is refused with `transcript_changed` (HTTP 409) and nothing is written. Leave it out and the call is unchanged. Review sends it on the closing mark and on a re-mark after a Fix (a 409 shows the review-again message); the align gate has no such option. On the HTTP route (`mark_checked`), a repeat of `done` while the record is still `done` and current changes nothing, and a `done` after a waiver replaces it, because checking is the stronger record. The CLI and MCP `refine-done` (`mark_done`) rewrite the record when anything but `updated_at` would change (who signed, `notes`, the fingerprint); an identical repeat writes nothing, takes no History step and returns the record already held. "Cut anyway" in Review stays a waiver (`refine/waive`, reason "Approved after listening in Review") and reads back as `waived`, never `done`. Each done or waive that changes the record is one History step, so Undo takes it back ([history.md](history.md)).

**One unsure-word line.** The config key `analysis.unsure_word_confidence` (0.7 as shipped, `.agents/defaults/pipeline.yaml`; read through `config.defaults.unsure_word_confidence`, applied by `edits/unsure_words.is_unsure_word`) is the one confidence below which a word is unsure. `low_confidence_words_tool` / `podcast transcript review --threshold` (both default to it; the tool passes none and the service applies it), the refine brief's `low_confidence_open_words`, the status route's `low_confidence_words`, the mapped word's `unsure` flag, a pending cut's `unsure_words` and the `ApproveEdits` `skip_unsure` guard all use it, and all skip suppressed and muted words, so the counts agree. Approving cuts in bulk through the host CLI or a guest link (MCP has no bulk approve; at agent review `required` an agent's edits wait for the host) leaves a cut over an unsure word pending (reason `unsure_word`), and so does `edit apply-suggested` for all pending sounds or several ids (named in `held` and `held_unsure`) and any guest Apply suggested actions; Studio's Review Queue Cut all does too (the card says "It has a word we're not sure of. Check the word first, then cut."), but Studio's Apply suggested actions does not: check the word, then approve that cut by name ([gui-integration.md § Unsure words](gui-integration.md#unsure-words)).

Mode (`analysis.transcript_refine.mode` in pipeline.yaml):

| Mode | Behavior |
|------|----------|
| `waive_unattended` (default) | Hard-fail interactive/MCP; auto-waive when `PODCAST_BATCH=1` or `--unattended` (never in an assistant's `pipeline_run`) |
| `require` | Always hard-fail until done/waived |
| `off` | Skip the gate step |

Focus/tighten/NL service entry points also call the same assert so agents cannot bypass via direct tools.

### What stales a refine decision

`done` and `waived` record `transcript_fingerprint`, a digest of the text the refine pass reviewed (`reviewed_transcript_fingerprint` in `edits/transcript_refine_status.py`, the one function every `REFINE_GATE` check uses). It hashes, per transcript (track ID and source ID), each word's text in original order. Words a cut archived (`archived_words`) still count at their original positions.

| Change | Stales the decision? |
|--------|----------------------|
| Correcting or replacing word text (`correct_word`, `correct_phrase`, replace, precorrect apply) | Yes |
| Re-transcription or any other ASR change to word text | Yes |
| Approving a Tighten, focus, or NL cut; ripple or punch deletes; apply-all | No. The removed words are archived and still count |
| A render's reconcile (`play --rerender`, pending preview, Refresh; Studio's render job runs it right after the mix is ready), pass 2 reconcile, and `suppressed`, `audibility_status`, or `ignored` changes | No |
| Word timing and clip placement | No |

A host who waives once can approve hits one at a time, apply all, and render without re-waiving.

## Decision tree

| Symptom | Layer |
|---------|-------|
| Wrong speaker’s words on a track | Reconcile (bleed suppress); audition if dominance ambiguous |
| Same moment, different words on two tracks | Precorrect cross-track sync, then refine |
| Garbled proper noun / episode title | `show_glossary.yaml` → precorrect → refine |
| Low-confidence word, grammar unclear | Refine batch → audition |
| Single ambiguous span | Audition only |

## Exporting the transcript

The Transcript section can write `readable.txt`, a paragraph-style reading copy. Its speaker turns, word mapping, paragraph heuristic, combined-only cut refusal, and audio-sidecar behavior are documented in [Readable transcript export](readable-transcript-export.md). The existing detailed TXT and Markdown formats, captions, defaults, preview, and Copy behavior remain unchanged.

One call writes the edited episode's transcript next to the audio, in `export/`, under the
episode's file stem: `TranscriptService.export(formats, dry_run, with_text, limits)`. CLI
`podcast transcript export --project P [--format txt|md|readable.txt|srt|vtt]... [--dry-run] [--text] [--json]`
(default formats `md` and `srt`), MCP `export_transcript(project_path, formats, dry_run,
with_text)`, and host HTTP `POST /api/transcript/export` all return the same result: `language`
(the most common `Transcript.language`, `en` by default), `turns`, `duration_sec`, a six-turn
`preview`, a `cue_sample`, the `files` written (`format`, `path`, `name`, `bytes`, `language`,
`written`, `current`) and, with `with_text`, the full reading `text`.

- Content is the edited timeline: what is cut or muted is omitted, times are on the deliverable clock.
- `txt` is the reading text: a title line, `Language: xx`, then `Speaker  m:ss` blocks. `md`
  is `**Speaker** [m:ss]: text` (`[h:mm:ss]` from one hour). `srt` and `vtt` are word-timed cues.
- At either `agent_review` setting, an assistant's `export_transcript` writes new files at once. If any
  file it would write is already there, the whole call waits for the host as `ExportTranscript`
  ([share tokens](share-tokens.md#decision-host-agent-edits-wait-for-the-host-while-review-is-on)).
- The files are written together or not at all. `--dry-run` takes no lock or slot and writes nothing.
  An episode that nobody transcribed refuses a real write with `transcript_missing`, and one whose
  words are all cut or muted with `transcript_empty`; host HTTP/MCP and guest
  transcript writes share a global 2-slot concurrency cap (`EXPORT_SLOTS`), with guests capped at 1
  slot (`GUEST_EXPORT_SLOTS`) so 1 slot is always reserved for the host (full slots or a render
  lock held past 30 s refuse with `export_busy`). A destination that is not a file
  (a folder named like an export) refuses with `export_target_not_file` before any file is replaced.
- `podcast transcript exports --project P [--json]` and MCP `list_exported_transcripts` list
  what is on disk (`<stem>.{txt,md,readable.txt,srt,vtt}` only, never
  `bounces/` or `clips/`) with `mime`, `language`, `modified` and `current` (false once the
  transcript was edited since the file was written). Listing takes no lock and omits a
  file if it disappears before its bytes or modification timestamp can be read.
  `GET /api/export/files` lists the same files with the audio, chapters and feed file by id, and
  downloads them (see [gui-viewer.md](gui-viewer.md)).
- The pipeline's Export step and audio Export write `md` and `srt` through the same renderers
  (`export/transcript.py: render_transcript_formats`).

## Captions (SRT/VTT)

`transcript export` and the pipeline's `export_deliverables` step both
build cues through `export/transcript.py` (`utterances_to_srt` / `utterances_to_vtt`), the
one place SRT/VTT cues are built. Cues are word-timed: kept (non-suppressed) words are
grouped per track the same way `merge_transcripts` groups a combined utterance
(`engines/utterance_runs.transcript_word_runs`), each word is mapped source → timeline
clock (`SessionTimeline.map_word_spans`), the words that the mix leaves silent are dropped
(ignored, on a muted track, or mostly under a full mute: `export/heard_runs.heard_word_runs`),
and a run is then greedily split into cues that
respect `CaptionLimits` — never splitting inside a word, preferring a sentence-ending
(`.!?…`) break over a phrase (`,;:`) break over a hard cutoff, and wrapping each cue's
text onto up to `max_lines` lines of at most `max_chars_per_line` characters. A Chinese, Japanese or Korean letter counts
as two, and there are no spaces between the words of a language that
has none (`util/word_spacing.py`), as in burned-in captions
(`engines/video_caption_text.py`). A single
word longer than `max_chars_per_line` still gets its own (overlong) line rather than being
split. A run that already fits the limits whole stays one cue even if it contains
internal sentence/phrase punctuation (`"Yeah, totally."` is one cue, not two): a break is
only taken when the remainder does not fit, and never when it would leave a one-word lead
cue (`"Anyway,"` alone) — the break must leave at least two words behind it. The final cue
list across every track is sorted by start, so a shorter run on one track that starts
partway through a longer run on another interleaves correctly instead of trailing it. The
markdown transcript (`combined_transcript_markdown`) stays whole utterances. Like the captions,
it and the other reading formats leave out the words that the mix leaves silent. Only the
transcript on screen shows them, so they can be restored. Whitespace inside a
word (a line break or a blank line) becomes one space in its cue, and a word with no text gets no place in any cue (#2736).

**`current` for SRT and VTT.** The file does not record the limits its cues were cut with,
so `exported()` does not rebuild it to compare (`captions_match`). Each cue must instead
be consecutive words of one track, the same words in order, starting where its first word
starts and not ending before its last word ends, and the cues together must hold every
caption word once. An edited word makes the file stale, and so does a word moved in time
so that it no longer starts its cue, ends after its cue, or leaves its cue's run of words
(also across a cue boundary without changing any cue's first word). A cue's end is only a
lower bound, since the minimum on-screen hold can extend it, so a cue's last word that now
ends earlier inside the cue, or a move inside a cue that leaves its words where they were,
still reads as current. When two tracks start the same word in the same millisecond,
a cue that could belong to either is matched so that every cue still finds its words.

**Minimum on-screen time (#790, cross-track guards #816).** A cue under
`min_duration_sec` first tries to merge into its nearest same-track neighbour (smaller
gap first) when the gap between them is at most `merge_max_gap_sec`, the merged cue still
fits every other limit, and no other track has a *word* timed inside the gap being
bridged — checked at word granularity, not cue granularity, since another track's cue can
start before the gap and still have a later word land inside it (an interjection
mid-utterance). A qualifying merge can pull in a neighbour from a different utterance
run, not just a different split of the same run. Any cue still under `min_duration_sec`
after that is held to that duration by extending its end, capped at the start of the next
cue on the *same* track and at the start of the next cue on *any other* track that begins
at or after this cue's own (pre-hold) end — a track already mid-utterance when this cue
starts isn't a "next" cue to cap against, but one that starts once this cue is naturally
done is. Neither pass can violate `max_duration_sec`, `max_chars_per_line`, or
`max_lines`; the hold-to-minimum pass does not re-check `max_duration_sec` since it only
affects display time, not text.

Defaults (common caption guidance — about 2 lines of about 42 characters, at most 7s):

| Limit | Default | Config path |
|-------|---------|-------------|
| Max cue duration | 7.0s | `export.captions.max_duration_sec` |
| Max characters per line | 42 | `export.captions.max_chars_per_line` |
| Max lines per cue | 2 | `export.captions.max_lines` |
| Min cue duration | 1.0s | `export.captions.min_duration_sec` |
| Max gap to merge a short cue across | 1.5s | `export.captions.merge_max_gap_sec` |

Set them in [`.agents/defaults/pipeline.yaml`](../.agents/defaults/pipeline.yaml)
(`export.captions`, used by `export_deliverables`), or per invocation with
`podcast transcript export --format srt --max-duration-sec … --max-chars-per-line … --max-lines …`
(the same flags apply to `--format vtt`); unset CLI flags fall back to the pipeline defaults.
`min_duration_sec` / `merge_max_gap_sec` are yaml-only (no CLI flags). `--max-lines` must
be at least 1 and `--max-duration-sec` must be greater than 0 — the CLI rejects a bad flag
value with a usage error (exit 2). `export.captions` yaml values are checked the same way
at load, but as a domain error (exit 1), since they aren't CLI flags: `min_duration_sec`
must be greater than 0 and at most `max_duration_sec` (a longer minimum than the duration
cap would hold cues past the cap it's supposed to respect), and `merge_max_gap_sec` must
be at least 0.

## Troubleshooting

**Zero bleed words during known cross-talk** — See [transcript-reconcile.md](transcript-reconcile.md#debugging-no-bleed-words). Check stem freshness after `render_dialogue_stems`.

**Focus theme wrong / “Budapest” in outline** — Precorrect + agent refine were skipped or `show_glossary.yaml` missing.

**Reconciliation stale** — Studio's mix rebuild finishes first and reconciles right after, so the transcript can stay out of date after **Mix up to date** until the reconcile finishes (it grows with episode length): Deliver's Mix row and the Script notice stay quiet while the reconcile is pending (the row reads **Current**), and an export waits for it. If that reconcile fails, the project stays stale; only the pipeline step `export_deliverables` (CLI, MCP) warns in `export_qc.json`, the Studio export succeeds silently, and the Deliver Mix row detail **Transcript out of date** and the host's Script header notice **Transcript out of date · Update** (its own full-width row under the tools, and neither it nor the Deliver row shows while a reconcile is pending; shown once, while the Script is open, the reconcile is stale with no background reconcile pending, `render_status.reconciliation.pending`, the mix fresh and no render, pipeline or activity job running have all held for 3 s; **Update** runs **Refresh mix**, whose job re-runs the deferred reconcile, and the Script stays editable while it shows; guests, Docs Editors on a share link included, never see it, and nothing shows when `analysis.reconcile_on_render` is false or `transcript_mode` is `off`, which `render_status.reconciliation.auto` reports beside the raw `stale`) are the GUI signals, so recovery is **Update**, the next audio edit, **Refresh mix**, or a CLI/MCP reconcile. Otherwise run `assemble_timeline` or `render_preview` after FX/edits; pass 2 reconcile runs automatically in full pipeline.

**Optional second precorrect** — Only if FX materially changes cross-track overlap text; not part of default pipeline.

The home-speaker gate and track enrollment reuse one bounded PCM WAV reader per
track. Each window keeps the same frame rounding and resampling as the standard
decoder, without loading the whole stem. The gate indexes bleed windows while
retaining the first window in scan order when several overlap a word.


### Acoustic follow-up when speakers overlap

Keep both speakers when the off-mic capture cannot be removed safely. The bleed-gate workflow attempts supported local alignment and preserves unresolved audio. Inspect alignment proposals and `skipped` reasons before judging the mix. Saved manual or declined timing choices remain authoritative after reopening. See [retained bleed during overlapping speech](audio-engineering.md#retained-bleed-during-overlapping-speech) for tools and limits.

Pipeline Run, MCP `pipeline_run` and `transcribe_track`, and CLI `podcast transcribe`
check the Whisper model before they change anything. When it is not downloaded (or does
not match its pin) they refuse with `model_needed`, naming the model, its size and
`podcast bootstrap --component whisper`; the Run route answers 409 with the same fields.
When the active Studio host already queued a first run for an imported episode,
its MCP `pipeline_run` reports `pipeline_setup_waiting`. Studio starts the saved run
when the selected models are ready. Standalone commands still run when requested.

A model that goes missing after that check (such as RNNoise in a mix step) fails the job; `pipeline_run`
re-raises it as the same `model_needed` refusal with the command, while the Studio job text stays the plain
"{label} is not downloaded." line. That holds for every job text, including the live progress message, a failed step's error and an agent job's message: they
all take the exception's plain line, and only `error_model.command` carries the command. (An agent job
has no `error_code`, so the Activity chip shows the plain line without a Download button.)

For explicit precorrect edits, use the immutable report reference returned by the
apply operation or selected in History. See [Transcript precorrect](transcript-precorrect.md#report).
