---
name: podcast-master-export
description: >-
  Master episode loudness and export WAV, MP3, M4A, and transcripts. Use for
  final delivery to podcast hosts (Spotify, Apple, etc.). For stem/range
  bounces without mastering use podcast-bounce-export.
---

# Master and export

## Loudness target

- **-16 LUFS** integrated, **-1.5 dBTP** true peak (podcast / Apple-friendly)
- Configured in `.agents/defaults/pipeline.yaml` under `master`
- Full loudness measurement returns no measurement after its FFmpeg process fails
  or when there is no audio or zero audio frames decode, including with progress
  callbacks. Decoded silence still measures at -70 LUFS. Successful measurements
  keep their values and automatic audio stream selection.
- Mastering measures the premix with one `ebur128` pass (I, TP, LRA, gate threshold) and
  picks a plan from it:
  - **`loudnorm`** when the gain to the target keeps the true peak under the ceiling:
    FFmpeg's `loudnorm` in linear mode fed those values (raising effective `LRA` up to
    20 LU on two-pass runs so natural multi-guest range stays linear), accurate to a few
    tenths of a LU without the 1-2+ LU drift and pumping of single-pass `loudnorm`.
  - **`limit`** when that gain would push peaks over the ceiling (a peaky premix): the
    same static gain into a 4x-oversampled `alimiter` (5 ms attack, 150 ms release) 0.5 dB
    under the ceiling, then a trim onto the target. It re-drives the limiter when it took
    more loudness than the trim can restore.
  Details: [docs/audio-engineering.md § Mastering plan](../../../docs/audio-engineering.md#mastering-plan--mastering-qc).
- Mastered WAV keeps the premix sample rate/channels (neither loudnorm's internal 192 kHz
  path nor the limiter's oversampling is left in deliverables).

## Verify after mastering

`master_loudness` writes `artifacts/master_qc.json` — **always read this after
mastering** before telling the user the episode is ready:

```json
{
  "target_integrated_lufs": -16.0,
  "measured": {"integrated_lufs": -16.0, "true_peak_db": -1.7, "lra": 7.9},
  "within_tolerance": true,
  "issues": [],
  "premix_input": {"input_i": -21.1, "input_tp": -1.0, "input_lra": 7.0, "input_thresh": -32.0, "target_offset": 0.0},
  "plan": "limit",
  "normalization_type": null,
  "limiter": {"gain_db": 5.1, "drive_db": 5.9, "limit_db": -2.0, "renders": 2, "converged": true, "trim_db": 0.3, "peak_reduction_db": 6.9, "loudness_reduction_lu": 1.1}
}
```

`premix_input` is the premix as measured, before any mastering. If `plan` is `"limit"`,
tell the user the premix was too peaky for a static gain and report the limiter's
`peak_reduction_db` (gain reduction on the loudest peak) and `loudness_reduction_lu`
(its average reduction); several dB of loudness reduction is worth a listen. `converged: false` (QC issue
"Limiter did not converge after 3 renders") means the limiter could not reach the target
under the ceiling; the master is quieter than requested, so report it. If the plan
is `"loudnorm"` and `normalization_type` is `"dynamic"`, the premix LRA exceeded the
effective linear ceiling (up to 20 LU) and loudnorm compressed it dynamically — `master_qc.json`
records `"Loudnorm fell back to dynamic mode instead of linear gain"` in `issues` and sets
`within_tolerance: false`.

If `within_tolerance` is `false`, read `issues` and flag it to the user before export —
don't proceed silently. Tolerances: `master.qc_lufs_tolerance_lu` (default `0.5` LU),
`master.qc_true_peak_tolerance_db` (default `0.3` dB).

## Final ship gate: export_qc.json

`export_deliverables` writes `artifacts/export_qc.json` — a rollup of **reconciliation
staleness** plus `master_qc.json`'s issues, so a stale-audibility episode can't silently
ship unnoticed:

```json
{
  "reconciliation": {"stale": false, "fingerprint": "...", "last_reconciliation_hash": "..."},
  "master_qc": {"within_tolerance": true, "issues": []},
  "alignment": {"checked": true, "accepted": true, "tracks": {"guest": 0.0}, "issues": []},
  "issues": [],
  "ok": true
}
```

**Always read `export_qc.json` after running `export_deliverables` (or the full
pipeline) and before telling the user the episode is ready.** If `ok` is `false`:

- `reconciliation.stale: true` — re-run `reconcile_transcript_tool` (or `render_preview`
  with reconciliation enabled) and re-export; see
  [podcast-transcript-reconcile](../podcast-transcript-reconcile/SKILL.md).
- A `master_qc` issue — see the loudness QC section above.
- Unmapped transcript words in `timebase.issues` — wrong clock or cut-away words. (Whisper's zero-length words are not unmapped: they appear as `timebase.tracks.<id>.zero_length_words` with a warning and do not flip `ok`; this includes one stamped exactly where a cut begins.)
- Inverted words in `timebase.issues` (`timebase.tracks.<id>.inverted_words`) — a word ends more than 20 ms before it starts: corrupt timing from a bad merge or manual edit, not Whisper output. Fix the word's times.
- A stacked-clip issue in `timebase.issues` (`timebase.stacked_clips`) means two clips read the same source and overlap by more than 50 ms on the timeline. This applies on one lane for every role and across two dialogue lanes. Each row pairs `track_ids[i]` with `clip_ids[i]`; delete or trim one clip, or re-run `align_tracks` (#520).
- An `alignment` issue - a clip sits more than the align threshold off the reference clock, an `unconfirmed_hold` candidate is still pending, or the align artifact is unreadable, and the alignment was not accepted (after a stale accept, only clips that moved more than the threshold since `align done` count). Use `podcast-align-audio`: listen, nudge, `align done`.

Plain source/timeline **drift** after edits is expected; it appears under `warnings` /
`timebase.warnings` and does **not** flip `ok` by itself. Zero-length ASR words that map
onto the timeline are also a `timebase.warnings` entry (`zero_length_words`), not a drift
issue. Relative align drift above `align.large_move_sec` without an accept is an
issue (`alignment.issues`). An `align done` / waive counts whoever made it. An assistant's
waits for the host while agent review is `required`, and an unattended waiver never counts.

This check is non-blocking by design (matches `master_qc.json`) — it reports, it
doesn't raise, so an agent decides whether to re-run steps or ship as-is.

From the CLI, `podcast pipeline run` already prints this verdict as an `Export QC: ok|FAILED (N issue[s]), M warning[s] (<path>)` line (plus each issue) right after a run that reached `export_deliverables` — read that line instead of opening `export_qc.json` by hand. MCP `pipeline_run` returns the same verdict lines after `Completed through …` and one line per step. The command exits 1 when the verdict is not ok (strict by default); pass `--no-strict` to get the report with exit 0 and decide yourself.

## Workflow

Export re-mixes a stale premix and re-masters when `artifacts/mastered.hash` doesn't match, so no manual Refresh is needed before Export. A change to `master.integrated_lufs`, `master.true_peak_db` or `master.lra` also re-masters on the next Export (the hash covers those, not the QC tolerances, which only re-judge `master_qc.json`).

Export checks every unmuted track included in the mix. An edit to music, intro, outro, or
sound effects, or a selected media change, rebuilds that track's stem before remixing.
`check_loudness_tool` only measures an existing file. Read its `stale` and `stale_reason`
separately from `pass`: `pass` is the measured loudness verdict, while `stale: true`
means the premix, master, or exported WAV has a known freshness problem. An explicit
unrelated file reports `stale: null`; `stale: false` does not prove that an exported
file's bytes match the master. For tracked project audio, also inspect the `balance` map;
re-run `balance_tracks` when a dialogue entry's `stale` value is true. A fresh dialogue
track left unchanged by automatic cleanup still needs normal gain staging and master/peak QC. Run Export to refresh
stale audio.

Same `PipelineService.export_audio` / `render_final` path as the **Export** button on Sharecut Studio's Deliver stage / `Mod+E` (formats chosen on the page, progress with Cancel, then the written files) and the Pipeline tab’s `export_deliverables` step.

Studio, CLI `export-audio`, MCP `export_audio_tool`, and the pipeline export step
refresh the current edited-timeline SRT and Markdown whenever transcripts exist,
and write the chapters file whenever the project has chapters.
Those paths appear alongside the audio paths in the result. Caption validation,
transcript preparation, and all temporary writes complete before publication, so a
failed preparation or encode, or cancellation before publication, keeps the earlier
audio and transcripts. Final file replacements of the whole-episode export are not a crash-atomic transaction.

The host's command; an agent uses `pipeline_run`.

```bash
podcast pipeline run --project episode.sharecut --from master_loudness
```

Outputs in episode `export/`:

- `{name}.wav` (PCM copy of mastered mix when `export.wav: true`)
- Encoded files from `export.formats` (default: `{name}.mp3` at 128 kbps)
- `{name}.md` combined transcript (whole utterances; timestamps are `[m:ss]`, `[h:mm:ss]` past an hour)
- `{name}.srt` captions: word-timed cues split to `export.captions` limits (default ≤7s,
  ≤42 chars/line, ≤2 lines, ≥1s on screen) — see
  [docs/transcript-workflow.md § Captions](../../../docs/transcript-workflow.md#captions-srtvtt)
- `{name}.chapters.json` Podcasting 2.0 chapters (only when the project has chapters; a project
  without chapters removes an older file)

`{name}` is a portable sanitized filename stem, not the project title verbatim:
`My Episode: Part 1/2` exports as `My_Episode_Part_1_2.wav`. Dot-path names,
Windows device names such as `CON`, and overlong titles are made safe; long stems
use a stable hash suffix and stay in `export/`.

For stems/range **without** mastering, use [podcast-bounce-export](../podcast-bounce-export/SKILL.md) (`bounce_audio_tool` / `podcast pipeline bounce`).

## Configurable FFmpeg formats

Edit `.agents/defaults/pipeline.yaml`:

```yaml
export:
  wav: true
  formats:
    - ext: mp3
      codec: libmp3lame
      bitrate_kbps: 128
    - ext: flac
      codec: flac
    - ext: m4a
```

Per-format options: `codec`, `format` (container `-f`), `bitrate_kbps`, `sample_rate`, `channels`, `extra_args` (list of extra FFmpeg argv tokens). `extra_args` are the host's: at either agent review setting you are refused (`actor_not_permitted`) if you set them or export with them. If the host staged them, pass your own `formats` without them to `export_audio_tool`; `render_final` is refused.

Legacy: if `formats` is omitted, only `mp3_bitrate_kbps` is used to emit a single MP3.

Re-encode without full pipeline:

```bash
podcast pipeline export-audio --project episode.sharecut
```

MCP: `export_audio_tool(project_path, formats?, target?)` — an optional list of format objects overrides the yaml `formats` for that run, and optional `target` exports a named loudness variant (refused when combined with `start_s`/`end_s`). Returns `{"paths": [...], "master": {...}, "edit_head_id": "..."}`; `master` is `master_qc.json` (check `target_integrated_lufs`, `target_true_peak_db` and `within_tolerance`), and `edit_head_id` is the latest history entry that is not a mix rebuild, read when the export checkpoints. Use `podcast pipeline export-audio --target <id>` on the CLI. At either agent review setting an export of the episode (no range, no `target`) that runs at once writes no feed file and the result carries `feed`: call `feed_write`, which waits for the host unless a write would change nothing. If any file the export would write is already there, the call (and `render_final`) returns `pending_host_approval` and writes nothing: stop, do not retry, and tell the user to approve it in Studio. The same applies to a Part `overwrite=true` of a taken name. A `target` copy never waits.

Export one range as a Part: `podcast pipeline export-audio --project episode.sharecut --start 720 --end 1470` (seconds on the timeline; both flags together), or MCP `export_audio_tool(project_path, start_s=720, end_s=1470)`; add `--name "Interview"` / `name=` for a file name of your own (no extension). The range is cut from the premix and mastered on its own to the export target, then written as `<Episode> - Part <N>.<ext>` (or `<name>.<ext>`) with captions, Markdown and chapters cut to the range, times starting at 0. It never touches the episode's master, QC, `export_render.json` or feed file, and a bad name is refused (`export_part_name_invalid`) and so is a name that already has files (`export_part_name_exists`). `--overwrite` / `overwrite=true` replaces the whole earlier set of that name but never the episode's own files (`export_part_name_reserved`). Files the new export does not write, such as a FLAC from an earlier format list, are deleted: ask the user before passing it. The default number is one above the highest. The result is `{"paths", "file_ids", "part": {"number", "name", "replaced", "start_s", "end_s", "master"}}`; read `part.master.measured` against `target_integrated_lufs` and `issues`. A range under 1 s or outside the timeline is refused (`export_range_invalid`), as is a named loudness target (`export_range_target_conflict`, HTTP only). See [pipeline.md](../../../docs/pipeline.md#export-a-part-of-the-episode).

Cancelling is safe: files replace `export/` only after every one is written, so a cancelled whole-episode export, or one that fails before publication, leaves the earlier one untouched (a Part overwrite that was killed mid-swap is put right by the next Part export or the next export-files listing). In the CLI the first Ctrl+C cancels (stderr `Export cancelled. Files from an earlier export are unchanged.`, exit 130, nothing on stdout); ffmpeg runs in its own session, so the terminal's Ctrl+C does not kill it mid-file. A second Ctrl+C kills ffmpeg and quits at once (exit 130). Closing the terminal, `kill` and Ctrl+\ also stop ffmpeg along with the command. Over MCP, cancel the request (`notifications/cancelled`) and the encode stops (`cancel_export_tool(project_path)` on the host MCP cancels active Studio export jobs, but it refuses an assistant at either agent review setting, and the assistant can still cancel its own request; it raises `export_running_elsewhere` if an external process owns the export). Do not rely on a reply to the cancelled request (over JSON-RPC there is none; an in-process client may still get the error): check `export/` or make the next call. Mastering is not interrupted by the first cancel: it takes effect once the master is ready.

## Configurable caption cue limits

```yaml
export:
  captions:
    max_duration_sec: 7.0
    max_chars_per_line: 42
    max_lines: 2
```

`podcast transcript export --format srt` / `--format vtt` take the same limits as CLI options
(`--max-duration-sec`, `--max-chars-per-line`, `--max-lines`); unset ones fall back to
`export.captions`. See [docs/transcript-workflow.md § Captions](../../../docs/transcript-workflow.md#captions-srtvtt).

## Deliver status and optional outputs

- `deliver_status_tool(project_path)` / `podcast deliver status --project episode.sharecut` (and remote editor tool `guest_deliver_status`) return the Deliver rows (`episode`, `chapters`, `listen`, `feed`, `clips` — host; `episode`, `chapters`, `feed` — editor), `deliver_skip`, and `next`.
- To skip or re-include an optional output (`chapters`, `listen`, `feed`, `clips`; Editor links may toggle `chapters` and listing-editable `feed`), submit `SetDeliverSkip` via `submit_document_command_tool` / `podcast doc submit`. Skipping preserves `edit_head_id` so exports do not go stale.

## Agent notes

- Master only the **premix** — do not re-normalize individual tracks after mix.
- If export is too loud/quiet, adjust `master.integrated_lufs` in pipeline.yaml and re-run `--only master_loudness` and `export_deliverables`.
- `play --source export` uses the latest `export/*.wav`, not encoded files.
