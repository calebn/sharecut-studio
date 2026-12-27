---
name: podcast-mix-music
description: >-
  Mix intro, outro, and music beds with fade-in/out envelopes under dialogue.
  Use when assembling the final stereo premix before mastering — not dialogue
  FX cleanup (podcast-audio-cleanup) or loudness master/export
  (podcast-master-export).
---

# Mix music

## Defaults

From `.agents/defaults/pipeline.yaml`:

- Music under VO: `mix.music_under_vo_db` (-18 dB relative to dialogue LUFS, staged onto each music/intro/outro track's `gain_db` by `mix_with_music`; `fader_db` stays untouched for user trim)
- Automatic duck depth: `mix.duck_db` (-10 dB dip under dialogue from the unducked bed level in `mix_with_music`; `0.0` disables automatic ducking and holds music steadily at `dialogue LUFS + music_under_vo_db`)
- Fade in: 2s, fade out: 3s (scaled proportionally whenever `fade_in_sec + fade_out_sec > duration` so short clips and stingers never invert or mute)
- Explicit ducking depth: `apply_ducking_tool` defaults to `mix.music_under_vo_db` (-18 dB) when `depth_db` is omitted, cleanly supersedes automatic `mix:duck:` dips without triggering a stale-ducking warning right after `mix_with_music`, and writes explicit `duck:` dips that later `mix_with_music` runs preserve while staging unducked unity `gain_db` to `dialogue_lufs` (so default dips land at `dialogue_lufs + music_under_vo_db` and custom `depth_db` dips land at `dialogue_lufs + depth_db` regardless of `mix.duck_db` or run order)

The premix is a unity sum (no 1/N) trimmed to `mix.premix_peak_ceiling_db` (true peak).

## Track roles

- `intro`, `outro`, `music` — automation fade envelopes on volume
- `dialogue` — already processed; included in premix

## Workflow

The host's commands; an agent uses `pipeline_run` and asks the host to add the track.

```bash
podcast episode add-track --project episode.sharecut --id bed --file music/bed.wav --role music
podcast pipeline run --project episode.sharecut --only mix_with_music
```

## Duck music under dialogue

Run `apply_ducking_tool` (`podcast edit duck --project episode.sharecut`). It reads the transcript, so transcribe first. Preview with `dry_run=true`, then pass the reply's `plan_token` as `expected_plan_token`. `apply_ducking_tool` queues a `ProposeDucking` proposal for Studio Review by default, without mutating envelopes (when the host lets assistants apply directly, agent review `off`, it applies at once and cannot ask for review: the tool has no `review_required` argument) (the host's CLI applies `ApplyDucking` directly in one undo step unless they pass `--propose`; from your terminal it is held like the tool, and applies at once at agent review `off`).

- Omit `track_ids` to duck every unmuted music track, including a music segment lane inserted from the library (no flag needed), and every other non-dialogue track that holds a library segment saved with `duck_under_dialogue`; name tracks to duck an intro, outro or sound track that has no such flag. A dialogue track is refused.
- A segment inserted with `own_lane` plays at the level the segment was saved with until it is ducked, so insert it first and then run this. How a segment lane is mixed: [docs/segments.md § Mixing](../../../docs/segments.md#mixing). Insert: [docs/segments.md § Insert](../../../docs/segments.md#insert); the show kit: [docs/segments.md § Show kit](../../../docs/segments.md#show-kit). In Studio the same step is the track inspector row "Duck music under speech".
- When applying a reviewed show kit before mixing, pass the kit dry run's `plan_token` as `expected_plan_token` to `kit_apply_tool` (host only; an agent is refused, dry run included), or the host passes it as `--plan-token` to `podcast kit apply`. If the plan is refused with `kit_plan_changed`, run the preview again and review it before applying.
- `depth_db` omitted is `mix.music_under_vo_db`. Optional `timing` (MCP `timing={...}` / CLI `--timing '{...}'`) sets `attack_sec`, `hold_sec`, `release_sec`, `min_gap_sec`, `min_speech_sec`. There is no threshold.
- Fades and your own points are only ever lowered, never raised. Run it again after changing the cut or the settings: earlier generated points are replaced.
- `pipeline run --only mix_with_music` refreshes a segment lane's stale stem, so it applies a dip made since the last render (the summary says `1 segment lane stem refreshed` or `N segment lane stems refreshed`).
- Order does not matter: `mix_with_music` writes automatic speech ducking (`mix:duck:`) when no explicit `ApplyDucking` dips exist (staging flat at `dialogue_lufs + music_under_vo_db` if automatic ducking is skipped over active speech), and preserves explicit `ApplyDucking` dips (`duck:`) and your own points when present while staging unducked unity to `dialogue_lufs` and re-placing only its four `mix:fade:` points. A cut does not move saved fade or dip points; a changed fade length or stem length makes the mix rerun re-place the fade points, and an explicit dip near them is stale (the step summary says so); run ducking again. A mix run no longer deletes a `pan` envelope.
- When dialogue has no transcript yet, `mix_with_music` falls back to track-relative acoustic speech detection (`LevelProfile`) on dialogue stems for automatic ducking; explicit `apply_ducking_tool` still requires a transcript. Listen to a render for the level under speech and the first word.

## Custom envelopes

Use MCP `set_envelope` or edit `automation_envelopes` in project JSON:

The MCP tool generates IDs for points that omit them. When replacing an
existing envelope through MCP or editing its project JSON, preserve each
point's `id` while changing its time or value.

MCP `set_envelope` submits `ProposeEnvelope` for Studio Review (by default the host approves; when the host lets assistants apply directly, agent review `off`, it applies at once, and the tool has no `review_required` argument; once applied it is undoable and shown live in the DAW). Pass `expected_points` with the `[{id, time, value}]` you last read, copied verbatim; if someone edited the envelope since, the call fails with a conflict instead of overwriting their edit. Re-read and retry. It replaces only the volume envelope; a `pan` envelope on the same track is kept.

```json
{"id": "fade-in-start", "time": 0, "value": 0},
{"id": "fade-in-end", "time": 2, "value": 1},
{"id": "fade-out-start", "time": 120, "value": 1},
{"id": "fade-out-end", "time": 123, "value": 0}
```

Values are linear gain (0 = silent, 1 = unity).

Whether an agent's edit waits for the host or applies at once depends on the host's setting; see **podcast-edit-natural-language** (Waiting or applied) and check `status` in each reply.
