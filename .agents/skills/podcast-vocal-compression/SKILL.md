---
name: podcast-vocal-compression
description: >-
  Apply gentle speech compression to dialogue tracks via FFmpeg acompressor.
  Use when vocals need more even level before the final mix — not broad cleanup
  presets (podcast-audio-cleanup) or inter-track LUFS balance (podcast-balance-levels).
---

# Vocal compression

## Defaults

From `.agents/defaults/pipeline.yaml`:

- Threshold: calibrated to each track's `LevelProfile.loud_db` when `compression.threshold_db` is left at the shipped `-18 dB` default (targeting 3–6 dB peak GR regardless of input gain); explicit `compression.threshold_db` overrides are applied verbatim
- Ratio: 3:1
- Attack / release: 15 ms / 150 ms
- Makeup: **0 dB** by default (0–36 dB, converted to FFmpeg linear gain `10**(makeup_db/20)` in `[1, 64]`, omitted when 0) — `balance_tracks` runs after compression and
  measures the compressed signal, so makeup is compensated by gain staging.
  Non-zero makeup only risks clipping the stem before the mix gain.

## Workflow

The host's commands; an agent uses `pipeline_run`.

```bash
podcast pipeline run --project episode.sharecut --only compress_tracks
```

Then re-render:

The host's commands; an agent uses `pipeline_run`.

```bash
podcast pipeline run --project episode.sharecut --from assemble_timeline
```

## Guidelines

- Podcast speech: aim for **3–6 dB** gain reduction on peaks, not pumping.
- Do not compress music/SFX tracks with this skill — dialogue roles only.
- Compression runs at assemble via `processing_chains` on the project file.
- `compress_tracks` owns the one acompressor on each dialogue chain. Re-running it is safe: it overwrites any existing acompressor (from an earlier run, the `podcast_standard` preset or `add_effect_tool`) with `compression.*` in the same position with bypass kept, removes extra acompressors, and logs and counts both in the step summary. To keep a hand-tuned compressor, skip the step: MCP `pipeline_run(..., skip_steps=["compress_tracks"])` (an agent's call waits for the host while the host reviews agent edits), CLI `--skip compress_tracks`, or uncheck **Compress tracks** in the Pipeline pane.
