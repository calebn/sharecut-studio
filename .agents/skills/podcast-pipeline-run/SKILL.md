---
name: podcast-pipeline-run
description: >-
  Run the full Podcast MCP processing pipeline or resume from a step. Use for
  automated episode production after tracks are added — not for editing the
  shared steps/params working set first (podcast-pipeline-tune).
---

# Pipeline run

**Whisper weights:** If `transcribe_tracks` will run and the selected model is not cached, `pipeline_run` / `podcast pipeline run` fail fast (no silent Hugging Face pull). Download first via `podcast bootstrap --component whisper --whisper-model …`, the Sharecut Studio first-run wizard, or the Pipeline tab picker.

## Full pipeline order

Transcript hub: **podcast-transcript-workflow** — [docs/transcript-workflow.md](../../../docs/transcript-workflow.md).

1. ingest_tracks
2. transcribe_tracks
3. align_tracks — conversation clock (bleed/gaps); default on; skip for unrelated clips
4. require_align_accept — hard agent gate (`podcast align done` / waive; auto-waive small moves if `--unattended`, never moves above `align.large_move_sec`)
5. extract_room_tone_beds (`room_tone.extract_bed`, **on by default**) — cuts a room-tone bed from each eligible dialogue track that has none (an explicitly cleared bed stays off until successful explicit Extract), from its own quiet stretch, ahead of every step that picks a fill; a recorded bed is never replaced; music, intro and outro tracks are left alone; switched off, it reads no audio and changes nothing
6. fill_gate_holes (`gate_fill.mode`, **auto by default**) — room tone under the digital silence a recorder's noise gate (Zoom) leaves between words on each dialogue track: its recorded bed, else comfort noise matched to its own noise under its speech; never another track. Runs before pass-1 stem rendering, reconciliation, prosody, and tighten analysis so downstream analysis and stems see filled room air instead of digital-silence collapse. The bleed-gate step fills its own mutes with the lane's room tone separately ([Bleed mute fill](../../../docs/audio-engineering.md#bleed-room-floor-preservation)). The summary names each track's holes, seconds filled and level, or why it stayed silent. Undo `after fill_gate_holes` to remove it. See [docs/pipeline.md § Gate fill](../../../docs/pipeline.md#gate-fill).
7. merge_transcript
8. render_dialogue_stems — pass-1 stems for audibility
9. reconcile_transcript — **pass 1** (suppress bleed/inaudible)
10. precorrect_transcript — glossary, cross-track sync, report
11. require_transcript_refine — hard agent gate (`refine-done` / waive; auto-waive if `--unattended`)
12. analyze_prosody (`prosody.enabled` in pipeline.yaml, **on by default**) — caches a per-track prosody profile (pitch, rate, energy, prominent words, boundaries) for `audition_context` to read, compositing any active gate fill; runs after `precorrect_transcript` (a standalone `--only analyze_prosody` needs reconcile/precorrect done first); a no-op with a clear summary if `praat-parselmouth` (the `prosody` extra) is not installed. See [docs/pipeline.md § Prosody profile](../../../docs/pipeline.md#prosody-profile).
13. analyze_focus_cuts (`focus.enabled` in pipeline.yaml) — an outline (`artifacts/focus_outline.md`), **not a cut list**; when off it writes nothing and only reports `skipped (focus.enabled=false)`
14. focus_from_transcript (no-op unless `focus.auto_apply: true`)
15. analyze_fillers_pauses (no-op unless `tighten.enabled: true`)
16. tighten_from_transcript (no-op unless `tighten.enabled: true`)
17. apply_sound_actions (`tighten.apply_non_speech`, **on by default**, independent of `tighten.enabled`) — applies each non-speech sound's suggested action (a laugh with another speaker over it is lowered, an unclear sound is left, a cut is ripple across every dialogue track) in one undo step; the summary names what it applied and how many cuts went over another speaker. Filler, pause, repetition and restart proposals are not touched. When tighten analysis did not run, the step finds those sounds itself without the Whisper word probe (#1608). The host undoes `after apply_sound_actions` to revert it; set `tighten.apply_non_speech: false` to leave the sounds pending.
18. clean_audio — default HPF unless a fresh dialogue chain has positive clean-source evidence
19. compress_tracks — default compressor with the same fresh-chain bypass; explicit FX/custom settings and uncertain sources retain normal processing. See [automatic cleanup bypass](../../../docs/audio-engineering.md#automatic-cleanup-bypass).
20. balance_tracks
21. assemble_timeline — final stems (edits + FX)
22. reconcile_transcript — **pass 2** (post-FX audibility refresh)
23. mix_with_music
24. master_loudness
25. export_deliverables

**Alignment:** After ASR, `align_tracks` places whole-file dialogue clips on one session clock (see **podcast-align-audio**). Unattended runs keep the scorer result and waive `require_align_accept` when `align.accept.mode` is `waive_unattended`; an agent's `pipeline_run` never waives. Agents clear the gate with listen + `align_done_tool`.

Human review for focus cuts: after `analyze_focus_cuts`, use `list_edit_decisions_tool` /
host approval in Studio Review (see **podcast-focus-episode**), then resume `--from analyze_fillers_pauses`.

Resume notes: `--from reconcile_transcript` starts at **pass 1**. For pass 2 only, use `--from assemble_timeline`.

## Long raw sessions: content cut before tighten

Omit track and speaker for session handoffs; explicit selectors analyze one lane. Use the [handoff evidence contract](../../../docs/inaudible-cuts.md#narrative-handoffs). Re-clear refinement after word removal; pause-only trims preserve clearance. See the [refinement gate](../../../docs/transcript-workflow.md#agent-gate-require_transcript_refine).

The default pipeline cuts no content: focus and tighten are off, so a raw session exports at full length. Before any tighten on a long raw session:

1. **Content cut** (after sign-off; it usually exceeds the 15% guard). Remove off-topic runs and meta talk, then the dead start, on every dialogue track with **podcast-edit-natural-language**. Work from the end of the episode toward the start; the dead start (`--start 0`) is always last:
   ```bash
   # each off-topic run / meta talk, latest first
   podcast edit suggest-handoff-cut --project episode.sharecut --keep-left-end <L> --keep-right-start <R>
   podcast edit ripple-delete --project episode.sharecut --start <cut_start> --end <cut_end> --no-inaudible-opt
   # last: the dead start shifts everything after it
   podcast edit search --project episode.sharecut --query "<first kept line>"   # timeline_start
   podcast edit ripple-delete --project episode.sharecut --start 0 --end <timeline_start-0.5>
   ```
   MCP: `suggest_handoff_cut_tool`, `ripple_delete_tool`, `search_transcript_tool`.
2. **Tighten the kept range:** `podcast propose-edits --project episode.sharecut` (**podcast-tighten-dialogue**). Removed words are gone, so proposals fall only in kept material. Reject tighten proposals made before the cut (`podcast edit reject --ids …`). The refine decision stays clear: cuts and renders never stale it.
3. `analyze_focus_cuts` is an outline, not a cut list (see step 12 above). Use **podcast-focus-episode** for the editorial judgment.

Rationale and details: [docs/pipeline.md § Long raw sessions](../../../docs/pipeline.md#long-raw-sessions-content-cut-before-tighten).

`podcast pipeline run` and `podcast render-preview` report progress automatically (stderr / `--json-progress`). MCP tools inherit the same progress framework — relay tool headlines to the user; do not invent status. Spec: [docs/progress.md](../../../docs/progress.md). The first heartbeat of a long step can arrive about a second after the step starts; that quiet first second is normal, not a stall.

**Unattended:** `podcast pipeline run --unattended` or `PODCAST_BATCH=1` auto-waives the align (small moves only; a move or held candidate above `align.large_move_sec`, or unlocked drift above it, stops the run) and refine gates when `align.accept.mode` / `analysis.transcript_refine.mode` are `waive_unattended` (default). Agents in MCP sessions leave this unset and clear gates with **podcast-align-audio** / **podcast-transcript-refine**.

**Agent runs with agent review `off`**: the steps run and apply at once, but the run replaces
no export for you. It skips `export_deliverables`, then exports only new files. If a name is
taken, the reply says the export waits for the host, with a proposal id: your edits are in, so
do not run it again. It waives no review gate (`unattended`, Batch mode and `PODCAST_BATCH`
count as `require`), writes no feed file, and refuses `export.formats[].extra_args`. A `config`
that would skip a review (a gate mode moved toward `off`, a higher `align.large_move_sec`) is
refused, or ignored with `use_working_set=false`. A terminal
`podcast pipeline run` prints the refusal for a taken name and exits 1.

**Agent runs while the host reviews agent edits** (`agent_review` `required`, the default): `pipeline_run` changes nothing and replies `pending_host_approval`. Tell the user it is waiting in Studio's Review Queue, then stop: do not call it again. The host sees the first and last step, the steps it leaves out, and every changed setting; on approval Studio runs exactly those as a background job. To see how it went, call `pipeline_get_config_tool` and read `run` (`item_id`, `status`, `error_code`, `steps`). `run` is the project's newest pipeline job. It is yours only if `run.item_id` is your proposal id. Any other value, or null, means yours has not started or its record is gone. If it failed or was stopped with no `steps`, call `list_edit_decisions_tool`. While your proposal id is listed, the request is still waiting in Review, so do not ask again. Once it is gone, the request is closed: tell the host how it ended and ask again only if they want it. If steps ran, they stay and you must ask again. The exception is `model_needed`: Studio runs it again itself once the model is downloaded, under the same `item_id`, if the host downloads it with the project open, so do not ask again. If `run` still says `model_needed`, ask the host before asking again. A run with a step after an align or refine gate but without the gate step (`from_step`, `only_step`, a gate unticked in the working set) is refused at once (`align_accept_required`, `transcript_refine_required`) until that gate is clear; for align, a `done` or `waived` review of the current align plans that `align_tracks` has not reset counts. An approved run still stops at a gate step that is not clear. It also refuses (`actor_not_permitted`) `unattended=true`, `skip_steps` naming a gate step, a `config` that changes a gate mode or the `analysis.speaker_id` speaker count, `transcribe.overwrite_edited` and any run that would replace a hand-edited transcript. `pipeline_set_config_tool` refuses the same changes, `reset=true`, and turning a gate step off. An agent's `align_done_tool`, `transcript_refine_done_tool` and the two waive tools wait for the host too.

**Performance:** `assemble_timeline`/`render_dialogue_stems` and `export_deliverables` parallelize their internal per-track/per-format work by default (`performance.max_workers` in `pipeline.yaml`, `0` = auto). Tighten analysis uses threads (the automatic count, capped at the CPU budget) when speaker profiles are enrolled and `max_workers` is 0 or unset, so only `max_workers: 1` forces it serial there; without profiles it stays serial unless `max_workers` is an explicit N >= 2. On the synthetic benchmark project (4-CPU cloud machine, measured on the code before #4544, which ran auto as threads for every project) threads lost from 150 to 2400 words (1000 words: 13.0 s serial vs 23.3 s on 4 threads); raw non-WAV media was not measured; on the lab tape with enrolled profiles the default took 56.3 s against 130.5 s with `max_workers: 1` (#2364). Tighten proposals prepare raw audio for eligible acoustic gaps or cut candidates and build timeline evidence for candidate analysis. Step order itself never changes. Set `max_workers: 1` for deterministic single-threaded reproduction while debugging a specific cut/render issue. De-bleed runs its 24 s blocks in up to four child processes (about 1 GB of RAM each, chosen from cores and free RAM, not `max_workers`); a `de-bleed worker` warning means a child was lost and the run finished that work in-process. Details: [docs/pipeline.md#performance](../../../docs/pipeline.md#performance).

## Commands

The host's `run` commands; an agent uses `pipeline_run`. `pipeline list` runs for both.

```bash
podcast pipeline list
podcast pipeline list --json
podcast pipeline run --project episode.sharecut
podcast pipeline run --project episode.sharecut --unattended
podcast pipeline run --project episode.sharecut --from precorrect_transcript
podcast pipeline run --project episode.sharecut --from tighten_from_transcript
podcast pipeline run --project episode.sharecut --from assemble_timeline
podcast pipeline run --project episode.sharecut --only transcribe_tracks
podcast pipeline run --project episode.sharecut --force   # re-run ASR over existing transcripts
podcast pipeline run --project episode.sharecut --retime-words  # re-time stored transcripts from the ASR cache, no Whisper (fails with the download command when the word aligner is not installed)
podcast pipeline run --project episode.sharecut --no-strict  # report a failed QC verdict but still exit 0
```

Forced word alignment is on by default when the word aligner is downloaded (`podcast bootstrap --component word-aligner`); without it the summary says "forced alignment unavailable: …" and word times are Whisper's own (`transcripts[].word_aligner: null`), so audition cut points before trusting them (#780). In Studio, an explicit saved request blocked by a missing model stays checked and can be turned off; the unset missing-model default stays unavailable. Existing transcripts are reused (a second run does not call Whisper). On seeded projects use `--from merge_transcript` or rely on the skip. `--force` / MCP `force_transcribe=true` re-transcribes; if a hand-edited transcript would be replaced (forced, or its audio changed) and the run is unattended, it fails with `TranscriptOverwriteRefused` naming each track and reason — rerun attended, or have the user choose Studio Prepare, Advanced, **More** on **Transcribe each track**, **Run again from here**, and accept its replace prompt (in Batch mode, only a Studio replace prompt confirms replacing edits). While the host reviews agent edits, an agent's run that would replace one is refused whether attended or not. `--retime-words` / MCP `pipeline_run(retime_words=true)` re-times reused transcripts whose ASR cache is present for `transcribe.forced_alignment.enabled` (turned on for that run) without re-running Whisper (not with `--force` / `force_transcribe`, which is rejected); hand-edited transcripts are always skipped from the CLI/MCP (no confirmation to send) and reported in the summary. After a `--retime-words` / `retime_words=true` run, read `artifacts/transcript_timing.json` → `forced_alignment.retime` (`retimed`, `failed`, `skipped_edited`, `skipped_no_asr_cache`), not only the summary line. Tell the user about each `skipped_edited` track: only Studio **Re-time words**, after its replace prompt, can re-time those. Re-transcribe (`--force`) the `skipped_no_asr_cache` tracks.

`pipeline list` shows each step's enabled / no-op / disabled state under the effective config; `--json` for scripting. After `pipeline run`, read the `Export QC:` line on stdout (ok/FAILED, issue count, path) before treating an export as shippable (MCP `pipeline_run` returns the same per-step lines and verdict after `Completed through …`; read each step's summary, such as an align note about uncorrected clock drift; a failed or cancelled Studio run's error ends with the steps it finished and their summaries, after the whole message of a coded refusal such as transcript_overwrite_refused) — a run that exported with a not-ok verdict exits 1 by default (`--no-strict` exits 0 and leaves the call to you).

ASR caches retain two input variants per recording job and audio hash, the new
write and one previous write. Legacy unkeyed cache files are not read. A pruned
cache cannot support Re-time words until Re-transcribe regenerates it. Stored
project transcripts still follow the reuse and edited-transcript guards above, plus the
language rule: an explicit `transcribe.language` that differs from the one a transcript was
made in re-transcribes it on the next run, auto never does, and an edited transcript is kept
until replacing it is confirmed.

## After automation

1. Listen to `artifacts/premix.wav` or `export/{name}.wav` (where `{name}` is a
   safe export stem; for example `My Episode: Part 1/2` becomes
   `My_Episode_Part_1_2.wav`)
2. Tweak `edit_decisions` or `automation_envelopes` in project JSON; change a
   track's level with `track_set_volume_tool` and mute it with
   `track_set_mute_tool` (saved mix, undoable; only re-mixes on refresh; a host agent's call is held for host approval by default and applies at once at agent review `off`, so re-run only after it has applied or the host has approved it)
3. Re-run from the affected step

## MCP

Agents can call `pipeline_run`, `render_preview`, and `render_final` with the project path.
At either agent review setting, a `render_final` that runs at once writes no feed file and its reply says to call `feed_write`. If a file it would write is already there, it returns `pending_host_approval` instead: stop, do not retry. The export the host approves writes the feed.
To edit visible steps/params (same as Sharecut Studio Pipeline pane), use **podcast-pipeline-tune**
(`pipeline_get_config_tool` → optional `pipeline_analyze_tool` → `pipeline_set_config_tool` → `pipeline_run`).
CLI equivalents: `podcast pipeline analyze --project P [--set k=v ...]`, `podcast pipeline config [--set k=v ...]`,
and `podcast pipeline run ... --set k=v` (repeatable, run-only override never saved — e.g. `--set focus.enabled=true`).

## Episode workspace layout

```
episode/
├── episode.sharecut
├── objects/       # transcript words; keep with episode.sharecut
├── raw/
├── transcripts/
├── artifacts/
└── export/
```

Whether an agent's edit waits for the host or applies at once depends on the host's setting; see **podcast-edit-natural-language** (Waiting or applied) and check `status` in each reply.
