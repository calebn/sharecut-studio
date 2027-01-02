---
name: podcast-mute-bleed
description: >-
  Run or bypass pre-compression acoustic de-bleed (lag-compensated Dugan gain-sharing
  automixer + soft expander + spectral suppression) across aligned dialogue tracks
  and diagnose residual bleed before/after. Use when wrong-mic bleed is audible in
  stems or premix — not for changing transcript suppression flags
  (podcast-transcript-reconcile).
---

# Acoustic de-bleed (pre-compression)

Pre-compression acoustic de-bleed (`debleed_tracks`, #5631, #5695) runs automatically in the default pipeline: Pass 1 runs right after `require_align_accept` (waveform-only Stage 1+2 before `extract_room_tone_beds`, `fill_gate_holes`, `render_dialogue_stems`, and `reconcile_transcript`), and Pass 2 runs after transcript reconciliation/refinement right before `clean_audio`, `compress_tracks`, `balance_tracks`, and final stem rendering to layer J1-invariant off-speaker room-tone replacement (`debleed_roomtone.py`) while preserving laughs, breaths, and un-transcribed backchannels. Direct `debleed_tracks_tool` / `podcast edit debleed` calls also apply Stage 3 automatically whenever reconciled transcripts already exist.

## When to use

- `audition_context_tool` / `podcast play context` reports **`echo_risk`** or `diagnose_bleed_tool` shows measurable peer-only residual bleed or comb-filter risk.
- You want to run or re-run pre-compression acoustic de-bleed outside a full pipeline run (`debleed_tracks_tool`).
- You want to bypass or re-enable de-bleed on one track (`set_track_debleed_tool`), bypass or re-enable automatic reduction on one clip (`set_clip_auto_reduction_tool`), or restore a specific clip span back to untouched raw audio (`inspect_clip_bleed_tool` + `restore_clip_bleed_tool`). A host agent's track de-bleed, clip auto-reduction and restore changes are held for host approval at agent review `required`; at agent review `off` the first two apply at once, and a restore does only on a track de-bleed that agent applied (others: `actor_not_permitted`). Verify once they have applied.

## Tools

| Tool | Use |
|------|-----|
| `debleed_tracks_tool` | An agent's call is held for the host at agent review `required` (`pending_host_approval`; stop and wait, do not retry; applied at once at agent review `off`; after approval the item stays listed until the de-bleed lands). Run pre-compression hybrid Dugan + lag-compensated expander + spectral de-bleed across aligned dialogue tracks, writing `artifacts/debleed/<track_id>_<hash>.wav` and recording `Track.debleed` + `RestoreDebleed` undo inverse |
| `set_track_debleed_tool` | Enable or bypass (`enabled=false`) pre-compression de-bleed on one track without touching raw media (held for an agent at agent review `required`, applied at once at `off`) |
| `set_clip_auto_reduction_tool` | Enable or bypass (`auto_reduction=false`) track-level automatic reduction on one clip while keeping sibling clips de-bled (an agent's call is held for the host at agent review `required`; applied at once at agent review `off`) |
| `track_topology_tool` | Not a guest tool, read-only: finds a dialogue track that carries its peer's voice at full level (a combined call recording) or two copies of one mix, with the fix (`track_set_media_tool` to swap in a solo file, recommended; `debleed_tracks_tool` to extract using the peer) and a 10 s listen span. Clean mics and bleed need nothing. CLI: `podcast bleed topology <project>` |
| `diagnose_bleed_tool` | Not a guest tool, read-only before-vs-after acoustic bleed verification: peer-only residual bleed, ±500 ms overlap-normalized NCC (`comb_filter_risk`, `echo_risk`, `clean`), room-floor continuity / pumping / dropout scores, own-speech preservation, worst-first residual windows, and opt-in raw-vs-processed A/B audio (`include_audio=true`, `boost_db`). CLI: `podcast bleed diagnose <project>` |
| `inspect_clip_bleed_tool` / `restore_clip_bleed_tool` | Inspect attenuated `Track.debleed` spans on a clip and save clip-local `bleed_restore` bypass spans that blend untouched raw audio back pre-FX (an agent's restore is held for the host at agent review `required`; at agent review `off` it applies at once, only on a track de-bleed that agent applied) |
| `play_audio_tool` / `play_compose_tool` | Audition processed vs raw audio in bleed or double-talk passages |

**CLI (the host's; an agent uses the tools above; from your terminal at agent review `required`, `edit debleed`, `set-debleed` and `set-clip-auto-reduction` wait for the host):** `podcast edit debleed`, `podcast edit set-debleed --track <id> [--disabled|--enabled]`, `podcast edit set-clip-auto-reduction --clip <id> --enabled|--disabled`, `podcast bleed diagnose <project>`

## Workflow

1. Confirm track alignment (`align_tracks` / `require_align_accept`).
2. Run `debleed_tracks_tool` (at agent review `required` an agent's call replies `pending_host_approval` and changes no audio until the host approves, so stop and wait, do not retry; or run the default pipeline, which runs `debleed_tracks` automatically after alignment). After the host approves, the item stays listed while Studio's `debleed` job runs, then leaves; do not propose it again. If it stays, the host approves it again (`debleed_stale`: the recordings or transcript changed during the run; `job_slot_busy`: another job was running, or a stopped run had not ended yet; `project_busy`: a render held the lock too long; `pending_edit_changed`: the host switched de-bleed for that track during the run, and the host's newer switch wins). The host's Stop also leaves it pending, until the commit starts; a commit that has started finishes. On a held item, `pending_edit_changed` means the item, or something a held edit reads (the project, a pending edit, the settings, the word list), changed while the approval prepared the de-bleed, so the host reviews and approves it again; `replay_not_applied` with "nothing to run on" means de-bleed is turned off or fewer than two tracks are live.
3. Verify with `diagnose_bleed_tool` — inspect peer-only bleed reduction, comb-filter/echo NCC risk, room-floor continuity, and own-speech preservation.
4. If an entire clip needs untouched raw audio, call `set_clip_auto_reduction_tool(..., auto_reduction=false)` (or `podcast edit set-clip-auto-reduction --clip <id> --disabled`); if a specific passage within a clip needs raw audio, inspect with `inspect_clip_bleed_tool` and restore that span via `restore_clip_bleed_tool` (or Studio's Clip inspector **Restore original audio**), or bypass the track with `set_track_debleed_tool(..., enabled=false)`. An agent's `set_clip_auto_reduction_tool`, `restore_clip_bleed_tool`, `debleed_tracks_tool` and `set_track_debleed_tool` calls are held for the host at agent review `required` (at agent review `off` they apply at once, a restore only on a track de-bleed that agent applied), so verify once they have applied.
5. Re-render stems/premix (`render_preview`) if running outside a full pipeline run.

## Design

- **Pre-compression order:** runs before `extract_room_tone_beds`, `fill_gate_holes`, `clean_audio`, `compress_tracks`, and `balance_tracks` so downstream dynamics never amplify bleed.
- **Two-pass pipeline order:** Pass 1 runs purely from aligned waveforms (zero transcript dependency) before `extract_room_tone_beds`, `fill_gate_holes`, and pass-1 reconciliation; Pass 2 runs once reconciled transcripts and extracted room-tone beds exist right before `clean_audio`, `compress_tracks`, and `balance_tracks` so downstream dynamics never amplify bleed. Clean tracks with no measurable bleed path stay untouched (`track.debleed = None`).
- **Non-destructive & undoable:** untouched raw files in `raw/` are never modified; `debleed_tracks` writes hash-addressed `artifacts/debleed/<track_id>_<hash>.wav`, snapshots `Track.debleed`, and records a `RestoreDebleed` inverse in `editorial.edit_log`.

See [docs/audio-engineering.md](../../../docs/audio-engineering.md#decision-pre-compression-hybrid-de-bleed-replaces-transcript-coupled-acoustic-bleed-gates).
