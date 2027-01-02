---
name: podcast-transcript-workflow
description: >-
  Hub for transcript quality: acoustic reconcile, rule-based precorrect, agent
  refine, and listen-first audition. Use when cleaning transcripts, fixing bleed,
  or before focus/tighten/NL edits — read this first for layer order and pipeline
  gates. Layer skills are podcast-transcript-reconcile, -precorrect, -refine,
  -audition, -correct (not this hub for a single-layer task).
---

# Transcript workflow (hub)

Read **[docs/transcript-workflow.md](../../../docs/transcript-workflow.md)** for the full operator guide.

## Four layers (in order)

| # | Layer | Skill | Pipeline step(s) |
|---|-------|-------|------------------|
| 1 | Acoustic — suppress bleed/inaudible | **podcast-transcript-reconcile** | `reconcile_transcript` (after `render_dialogue_stems` and after `assemble_timeline`; raw media is mapped through `SessionTimeline` when stems are absent) |
| 2 | Rules — glossary, cross-track | **podcast-transcript-precorrect** | `precorrect_transcript` (once, after pass 1 reconcile) |
| 3 | Refine — context/grammar fixes | **podcast-transcript-refine** | `require_transcript_refine` (agent clears via `refine-done`; it waits for the host while agent review is `required`) |
| 4 | Escalate — one span, listen-first | **podcast-transcript-audition** | On demand from refine |

Quick single-word fix: **podcast-transcript-correct** (use refine for batches). CLI word and phrase corrections, suppression/automatic changes, and cleanup batches use the same named document commands as MCP.

## Full pipeline checkpoint

```
transcribe → merge → render_dialogue_stems → reconcile → precorrect
→ require_transcript_refine [YOU: refine → refine-done]
→ focus / tighten / NL edits → FX → assemble → reconcile → export
```

Do **not** run focus, tighten, or narrative cuts until refine status is **done** or explicitly **waived**. Unattended batch runs (`--unattended` / `PODCAST_BATCH=1`) auto-waive when mode is `waive_unattended`; an agent's `pipeline_run` never waives.

## What reconcile does / does not

- **Does:** Hide bleed/inaudible words from the combined transcript (metadata only; audio unchanged). Identical overlap dupes on a measured bleed pair → `text_match_count == 0` there after reconcile; the source mic wins by lag, identical words at another spacing both stay, and pairs with no measured path are never text-matched (#774).
- **Silence hallucinations:** ASR uses VAD; words under their own track's voice floor (or over digital silence) carry `suspect_hallucination`, judged against the track's own levels so the flags do not move with recording level (with the forced aligner, on by default once downloaded, also words it places with no acoustic evidence, i.e. `alignment_score` below `transcribe.forced_alignment.min_word_score` **and** the word's own track quiet over the span or another dialogue lane louder there; a low score alone never flags, #780). Peer evidence follows the lane clip's selected `source_id` and offset. A missing selected source is unknown evidence. A low score alone never flags; see [the transcript workflow guide](../../../docs/transcript-workflow.md) for the evidence and cache rules. The flag does not filter audio. Find flagged words in `transcript_refine_brief_tool` (`suspect_hallucination_open_words` / `suspect_hallucination_sample`) or Studio Annotate, and suppress real hallucinations with `set_word_suppressed_tool`.
- **Does not:** Fix ASR text on audible words — use precorrect + refine.
- **Audio follow-up:** After transcript is clean, **podcast-mute-bleed** gates stems from non-suppressed intervals.

While the host reviews agent edits (`agent_review` `required`), an agent cannot
replace a hand-edited transcript through `transcribe_track` or `pipeline_run`
(`actor_not_permitted`); only the host confirms that, in Studio (Prepare, Advanced, **More** on
**Transcribe each track**, **Run again from here**). At `required`,
an agent's `transcribe_track` and `pipeline_run` also wait for the host's approval (`pending_host_approval`):
tell the user, stop, and do not call again.

Pipeline, CLI `podcast transcribe`, and MCP `transcribe_track` use the same
`transcribe.language` setting, `en` by default. Set it to YAML `null` in pipeline
configuration for auto-detection. Language remains part of the ASR cache key. An explicit language that differs from the one a transcript was made in (`asr_language`; an older transcript counts as its `language`, `en` by default) re-transcribes it on the next run; auto never does, and an edited transcript is kept until replacing it is confirmed. Quote `"no"` (Norwegian) in YAML, since unquoted `no` reads as false, which means auto.

ASR reads only input-keyed caches and retains the new write plus one previous
variant per recording job and audio hash. A pruned cache may require ASR again;
stored project transcripts and undo history remain authoritative.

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

## Workspace setup

Host CLI (an agent uses `set_transcript_vocabulary_tool` and `add_glossary_entry_tool`; while agent review is `required` the CLI commands wait for the host from your terminal; at either setting `context set` is refused if it would change more than terms and guest names, `--show-title` included. Put all the terms in one `context set`: approving one waiting update makes another refuse as changed. Never set `PODCAST_ACTOR=host` or unset your agent's variables to get past a refusal):

```bash
podcast transcript context set --project PATH --show-title "..." --guest-name "..." --term "..."
```

Add `{workspace}/show_glossary.yaml` for show-specific replacements (see doc examples). Each word records who wrote its text (`text_source`); automatic passes never replace a person's or agent's wording, except a hand rule, which keeps the word marked as it was ([docs/transcript-workflow.md](../../../docs/transcript-workflow.md)).

## Decision tree

| Problem | Go to |
|---------|-------|
| Bleed / wrong track audible | reconcile → audition if ambiguous |
| Cross-track word mismatch | precorrect report → refine |
| Stretched ASR token / missing words in a long span | `transcribe_tracks` trims a word over its class cap (fillers/backchannels/discourse 1.0 s, other words 2.0 s) whose span is mostly silence onto its own voiced audio, up to 0.3 s past its end, and keeps the old span in `trimmed_from`. A word over its cap that holds more voice than the cap keeps its times as `overlong`: words are missing there. `overlong` words and words still over 2.0 s (undecodable recording) → `transcript_timing.json` + deferred `anomalous_word_duration` → refine / audition (do **not** clamp times by hand) |
| Word times are Whisper-only (`transcripts[].word_aligner: null`; `audition_context_tool` `limits` has `whisper_word_times`; summary says "forced alignment unavailable") | `podcast bootstrap --component word-aligner`, then Studio **Re-time words** / `pipeline_run(retime_words=true)` (the host's CLI: `pipeline run --retime-words`); until then treat word edges as approximate (measured 120 ms early at a lab cut, #775) and audition cut points (#780) |
| Episode name / Spanish garble | show_glossary → precorrect → refine |
| Low-confidence / grammar | refine → audition |
| One unclear span | audition only |

## Exporting the transcript

`podcast transcript export --project P [--format txt|md|srt|vtt]... [--dry-run] [--text] [--json]`
or MCP `export_transcript(project_path, formats=["md","srt"], dry_run, with_text)` writes the
edited episode's transcript next to the audio (all files or none; `transcript_empty` when
nothing is left, `export_busy` while another export runs). Use `--dry-run` / `dry_run` to
preview the turns and language first. `podcast transcript exports` / `list_exported_transcripts`
list the files on disk with their `mime`, `language` and whether each is still `current`.
At either agent review setting, an `export_transcript` call that would replace a file replies
`pending_host_approval` and writes nothing: stop, do not retry, and tell the host it waits in
Studio. Ask for formats that are not on disk yet in a separate call. The held reply has no text;
use `dry_run` with `with_text` to read it.
Full contract: [docs/transcript-workflow.md](../../../docs/transcript-workflow.md#exporting-the-transcript).

## Handoffs

- After precorrect: **podcast-transcript-refine** (`refine-brief` → episode pass → `refine-done`)
- After refine: **podcast-focus-episode**, **podcast-tighten-dialogue**, **podcast-edit-natural-language**
- Stale audibility after FX: `reconcile_transcript` (pass 2 in full pipeline) or `render_preview`
