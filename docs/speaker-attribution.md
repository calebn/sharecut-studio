# Speaker attribution

Recommended FOSS speaker embedding for standalone recognition and same-room bleed cleanup.

Bleed reconcile tags words by **RMS dominance** (which mic is louder). Same-room recording often needs **speaker identity** (whose voice is this?) via enrolled ECAPA profiles. This is verification, not unsupervised diarization.

## Install

There is one speaker model: the ECAPA ONNX export (`podcast bootstrap --component speaker-ecapa`, ~83 MB, or **Get** on the inline Model need row inside Prepare's **Split speakers** panel after it says the model is not downloaded; #1998, #5840). It runs on `onnxruntime`, which is a core dependency, so there is no speaker extra. Without the downloaded model, the commands that embed audio (`enroll`, `score`, `compare`, `label`, `gate-track`, `attribute` and `split`) and **Split speakers** refuse instead of running. A missing or stale ONNX model is `model_needed` (HTTP 409; the message names `podcast bootstrap --component speaker-ecapa`, with `--upgrade` for a stale file). `speaker_backend_unavailable` stays for what a download cannot fix: a `PODCAST_MCP_SPEAKER_ECAPA_MODEL` override that is missing or does not load. Its message names the override variable. `doctor` still lists the ONNX backend as unavailable in both cases; `doctor`, `profiles`, `set-speaker-count` and `move-lane-span` do not need the default backend and still run. A developer or test run opts in with `PODCAST_SPEAKER_BACKEND=mock` or `backend="mock"`; Split speakers still refuses the mock. `podcast speaker doctor` lists the mock only under that opt-in (#1999).

**Profiles from the Resemblyzer era must be enrolled again.** The Resemblyzer backend is gone. Its embeddings have 256 values and ECAPA's have 192, so a profile enrolled with it does not match: scoring stops with `speaker_profile_outdated`, naming the profile, until you enroll that speaker again (`podcast speaker enroll`, or the enrollment spans of Split speakers). Profiles enrolled with SpeechBrain ECAPA keep working, because the ONNX model gives the same embeddings (cosine 1.0).

## Standalone CLI

From a coding agent's terminal, at agent review `required` some of these commands wait for the host: [setup.md § Commands in a coding agent's terminal](setup.md#commands-in-a-coding-agents-terminal).

```bash
podcast speaker doctor
podcast speaker enroll --project episode.sharecut
podcast speaker enroll --project PATH --speaker NAME --track T --start 10 --end 40
podcast speaker profiles --project episode.sharecut
podcast speaker score --project PATH --track host --start 10 --end 12
podcast speaker compare --project PATH --start 978.65 --end 979.49
podcast speaker compare --project PATH --track-a host --start-a 10 --end-a 12 \
  --track-b guest --start-b 20 --end-b 22
podcast speaker label --project PATH --track host --start 10 --end 12 --dry-run
podcast speaker label --project PATH --track host --start 10 --end 12 --apply
podcast speaker gate-track --project PATH --dry-run
podcast speaker gate-track --project PATH --apply
podcast speaker set-speaker-count --project PATH --speakers 2
podcast speaker attribute --project episode.sharecut --dry-run
podcast speaker attribute --project episode.sharecut --apply
podcast speaker split --project PATH --track room --speakers 3 --dry-run
podcast speaker split --project PATH --track room --enroll "Ana=12:20" --enroll "Ben=31:40" --apply
```

`compare --start/--end` scores every dialogue stem at the same source window and returns `own` / `bleed` / `uncertain` roles. Pair mode (`--track-a` / `--track-b`) compares two windows A/B.

From a coding agent's terminal at agent review `required`, the CLI `set-speaker-count`, `move-lane-span` and the `--apply` forms of `gate-track`, `attribute` and `split` wait for the host as the MCP tools do, and at `off` apply at once; a dry run runs at once. Computing a plan, held or dry, may save voiceprints under `artifacts/speaker_profiles/`; rejecting the item leaves them, and they change no word or lane. An approved `set-speaker-count` records an agent count, as the tool's does. `speaker_gate_track_tool` and `speaker_attribute_tool` compute the plan on a copy of the project outside every lock, store it under `artifacts/held_plans/` named by its sha256, and submit `ApplySpeakerPlan` with that digest; see [share-tokens.md](share-tokens.md). `gate-track` slides windows over speech regions and suppresses non-home speaker spans (primary path for same-room bleed). Then run bleed-mute to gate stems acoustically.

Long runs support `--json-progress` (`speaker-enroll`, `speaker-attribute`, `speaker-gate` task IDs). Parent contract: [progress.md](progress.md).

## Enrollment audio source

Enrollment and scoring always read **raw source media** (`track.media.path`, or the matching `SourceRecording` when a transcript carries `source_id`), never rendered timeline stems (`artifacts/tracks/{id}.wav`). Word and window timestamps live on the recording's source clock, whereas rendered stems are on the timeline clock (shifted by `align_tracks` offsets, edited by cuts, altered by FX, and muted by `transcript_gate`). Track enrollment (`enroll_track`) concatenates clean, non-suppressed audible word slices into voiced chunks of at least `1.5 s` (falling back to one combined chunk when a track has less than `1.5 s` of clean speech) before computing ECAPA embeddings, avoiding noisy isolated-word vectors. Legacy profiles previously enrolled from `"processed"` stems are automatically invalidated (`status: "stem_changed"`) so they re-enroll from raw source media. A profile records two keys for its source file: `stem_hash` is the file revision (device, inode, size, mtime) and is the fast check; `stem_content` is `<size>:<sha256 of the whole file>`, and is compared only when the revision no longer matches, so a profile survives copying, moving or restoring the project from backup, while a file rewritten in place (its modification time changes) still invalidates it, even at the same size. The digest is computed once per process for each revision of a file, and no profile file is rewritten when profiles are read. After a copy the first load in each process hashes the whole file, which takes seconds for a multi-gigabyte file until the profiles are re-enrolled. A raw source with several audio streams is read on its first stream and both keys carry the `:a0` marker (#2110), so profiles enrolled before are skipped the same way, including by `load_profile`'s identity fallback. Profiles enrolled before `stem_content` existed cannot be matched after a copy and must be re-enrolled with `podcast speaker enroll`. When profiles exist on disk but some do not validate, loading logs one warning per workspace and set of stale ids (a track whose source media is missing is not counted, and a multi-stream source needs `ffprobe` to read the `:a0` marker, so a profile can also read as out of date where it is missing) (`N speaker profile(s) are out of date (ids); re-enroll with ...`) instead of silently running without them.

`podcast speaker profiles` (and `speaker_profiles_tool`) lists every profile on disk with `stem_hash`, `stem_content`, `valid` and `status`. `status` is `ok`, `stem_missing` (no source media for the track), `stem_changed` (the source file differs from the enrolled one, or the profile was enrolled from a legacy `"processed"` stem) or `legacy_key` (no content key and the revision differs); `valid` is true only for `ok`.

Prefer segment enroll from clean owner-only spans when auto-enroll would bake bleed into the profile.

## Known speaker count

Set `analysis.speaker_id.expected_speaker_count` with `podcast speaker set-speaker-count` (one History step), or write it by hand in `transcript_context.yaml`. Agents should ask the user when reachable; batch pipeline infers from dialogue track count when unset. Home-gate warns when distinct winning identities exceed the expected count.

## Multi-speaker on one track

To give each person their own lane, split the track: `podcast speaker split --project PATH --track T --speakers N` (`--dry-run` by default; `--apply` to split), or `speaker_split_tool` (an agent's apply is held for the host at agent review `required`). It needs the speaker count and a real embedding backend; `--enroll NAME=START:END` names a speaker and seeds their cluster; enroll some or all speakers (recommended, so similar voices are not merged), and the rest are clustered. Lanes share the media, muted where another speaker owns the audio. Hand-overs land in pauses measured on the recording's own levels; a short reply keeps its whole voiced run, and a hand-over that stays inside a voiced run is flagged as crosstalk. Flagged crosstalk plays on its likeliest speaker's lane (default `--crosstalk owner`), on both lanes (`--crosstalk both`, twice in the mix) or on a shared lane (`--crosstalk lane`). One undo step. ShareCut Studio's **Split speakers** (one-step entry from Prepare's **Getting ready** section (on a phone, the entry after Sources) or any unsplit Source card, plus **Split speakers…** in the track inspector and Commands and shortcuts) runs the same service as a job with a required speaker count (`2` to `8`, never guessed or pre-filled), optional speaker names, optional **Voice sample** enrollment bounds in source seconds (with timeline **Hear sample**), and a `dry_run: true` **Find voices** preview surfacing per-voice **Hear**, turn confidence, **Low confidence**, and **Overlapping speech** flags before committing with **Apply split** in one Undo step; it always uses the owner crosstalk mode (never `both` or `lane`). The MCP and CLI result carries `crosstalk_sec`. The dry run also carries `preview`: clips to hear each voice before splitting, as `{start_sec, end_sec, speakers}` in source seconds. Two voices get one 10 s window around a hand-over with 3 s or more of each heard alone (the most balanced, then the one with least crosstalk); otherwise, and for one or three or more voices, a 5 s clip of each voice. Clips count only confident, non-crosstalk turns, and a voice with less than 2 s of that gets no clip (#5693). Design, lab accuracy and failure modes: [multitrack-ingest.md § Split one recording by speaker](multitrack-ingest.md#split-one-recording-by-speaker).

To keep one lane and only label words, enroll segment profiles with distinct `speaker_id` values and optional `--home-track` for bleed attribution. `label` applies `speaker_match_*` on overlapping words (and, for another speaker's voice, suppression when `auto_suppress` is on). `--apply` (or `speaker_label_tool` with `dry_run` off) saves through the `LabelSpeakerWindow` document command: one undo step, and an open Studio sees the change (#1849).

## When the pipeline runs it

Inside `precorrect_transcript` when `analysis.speaker_id.mode` is `auto` (product default) or `always`, and either reconciled bleed thresholds (`audibility_status == "bleed"`, whether `suppressed` is true or false) are met or cross-track sync emits `low_similarity` deferrals. `never` skips entirely (CI / no speaker model). Effective `pipeline.yaml` `analysis.speaker_id` settings apply unless overridden by `show_glossary.yaml` or `transcript_context.yaml`. When embeddings confirm `role == "own"` (margin ≥ `min_margin`) on a reconciled `"bleed"` word that is not `ignored` or `audibility_locked`, `run_speaker_attribution` restores it to `audibility_status: "audible"`, `dominant_track: null`, `suppressed: false`, and records `speaker_match_track` / `speaker_match_score`.

```yaml
analysis:
  speaker_id:
    mode: auto
    bleed_word_threshold: 50
    bleed_ratio_threshold: 0.02
    max_speaker_gap_sec: 0.55
    gate_window_sec: 0.75
    gate_hop_sec: 0.25
```

Bleed mute uses enrolled profiles to keep owner speech open across short inter-word gaps when `max_speaker_gap_sec` > 0. Filler/NL cuts skip bleed-labelled spans and force track-local scope when speaker role is `bleed`.

## Same-room workflow

1. `podcast edit debleed` — run pre-compression multitrack acoustic de-bleed on aligned dialogue tracks
2. `podcast speaker enroll` (segment enroll from clean owner spans when possible)
3. `podcast speaker gate-track --dry-run` then `--apply`
4. Solo-audition with `play --source processed:TRACK`

## MCP

- `speaker_doctor_tool`
- `speaker_enroll_tool` (optional `speaker_id`, `start_sec`, `end_sec`, `home_track_id`; writes only the voiceprint cache, so it applies at once for an agent too; an agent is refused when it would replace a voiceprint made from a chosen range)
- `speaker_profiles_tool`
- `speaker_score_tool`
- `speaker_compare_window_tool`
- `speaker_compare_pair_tool`
- `speaker_label_tool`
- `speaker_gate_track_tool` (`track_id`, `dry_run`, `plan_token`; the dry run returns `plan_token` when it would change a word (null when the project folder cannot be written), and an agent's apply is held for the host at agent review `required` and applies at once at agent review `off`)
- `speaker_set_count_tool` (one History step; while agent review is `required` an agent's call is held for the host; it is recorded as an agent count, which `speaker_split_tool` does not trust: pass `speaker_count` to the split)
- `speaker_attribute_tool` (`dry_run`, `plan_token`; held and applied like `speaker_gate_track_tool`)
- `speaker_split_tool` (`track_id`, `speaker_count`, optional `names`, `enrollment` `{name: [[start, end], …]}` source seconds for some or all speakers, `crosstalk_mode` `owner` (default)/`both`/`lane`, `room_tone_fill`, `dry_run`, `plan_token`; the dry run returns `preview` clips and `plan_token` (null when the project folder cannot be written); an agent's apply is held for the host at agent review `required` and applies at once at agent review `off`; on apply returns `crosstalk_sec`, `low_confidence_sec` and `history_head_id`)
- `speaker_move_lane_span_tool` (`from_lane`, `to_lane`, `source_start`, `source_end` source seconds on sibling split lanes, with or without cuts inside; what plays stays the same, and the span's mutes, gaps, levels, comments, waiting suggestions and restorable cuts go along; one undo; returns `history_head_id`; an agent's call is held for the host at agent review `required` and worked out again at approval)
- `speaker_merge_lane_tool` (`from_lane`, `to_lane`: sibling split lanes of one person; everything on `from_lane` goes to `to_lane`, with takes, comments, cuts and waiting suggestions, and `from_lane` is removed; it then plays with `to_lane`'s volume and effects; one undo; returns `removed_tracks`, `words_moved`, `split_ended` and `history_head_id`; an agent's call is held for the host at agent review `required` and worked out again at approval)

`audition_context` (`detail=full` or `visual`) adds `speaker_roles` when profiles exist (uses the real speaker backend when installed). Each lane is scored on its longest phrase in the window, read from the recording that plays there (a later take included); a lane with no words in the window is scored around the middle of the widest piece it plays, and a lane that plays nothing there is left out.

## Prove-out

Real-model checks set `PODCAST_TEST_ECAPA_ONNX` to the downloaded ONNX file. On real fixtures, verify `compare` discriminates known bleed windows before claiming cleanup success.
