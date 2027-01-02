# Segments

A segment is a reusable piece of audio (intro, outro, sponsor read, or sting) saved per user: audio files, clip layout, lane role, fader level, ducking flag, and optional chapter title and transcript. Saving copies audio out of the episode, so moving or deleting an episode never breaks a segment, and library edits never touch existing episodes. Saving, listing, exporting, and importing change no episode project. Run `podcast segment --help` and `podcast kit --help` for commands.

This page covers the library, [Insert](#insert), [Drift](#drift), [Update one copied segment](#update-one-copied-segment), [Studio](#studio), and the [show kit](#show-kit).

## Where it lives

`PODCAST_CONFIG_DIR/segments/` (default `~/.config/podcast_mcp/segments/`):

```
segments/
  .segments.lock
  warm-intro-1a2b3c4d/
    v1/segment.json, clip-01.flac
    v2/segment.json, clip-01.flac
```

`slug_id_for` (`segments/model.py`) builds each id from up to 48 ASCII slug characters (or `segment-` when the name has no ASCII slug) plus 8 hex digits of a SHA-256 hash (`segment_name_invalid`, or `kit_name_invalid` for kits, when blank, lacking a letter/digit/symbol, or containing NUL or a lone surrogate). Each version is staged in a hidden directory and landed by one atomic rename under `.segments.lock`.

## `segment.json`

| Field | Meaning |
|---|---|
| `schema_version` | Integer `1` (`segment_schema_unsupported` otherwise). |
| `id`, `name`, `version` | Identity. `version` starts at `1` and is assigned by `SegmentStore`. |
| `kind` | `intro`, `outro`, `sponsor`, `sting`, or `other`. |
| `role` | Lane role (`dialogue`, `music`, `sfx`, `intro`, `outro`). |
| `fader_db` | Lane level. |
| `duck_under_dialogue` | Whether the lane ducks under speech (capture sets `false`). |
| `chapter_title` | Optional chapter marker text. |
| `clips` | `audio` (filename in the version folder), `offset_sec` from segment start, `duration_sec`, `fade_in_ms`, `fade_out_ms`, `join_in_mode`, `lane`. No fade curve is stored (a schema 2 change): capture bakes curved fades into the audio, and insert creates linear fades. |
| `transcript_words` | Optional `{text, start, end}` in seconds from segment start (capture does not write them yet). |
| `media` | Map of audio filename to `{sha256, bytes}`. |

Unknown fields are refused (`segment_invalid`). `content_sha256` hashes sorted media SHA-256 digests and layout fields excluding `id`, `name`, `version`, and `schema_version`.

## Saving a segment

`podcast segment save` captures named clips (`--clips`) or every clip overlapping a timeline range (`--range`, trimmed to the range; muted tracks omitted) as FLAC:

- Offsets start at the earliest selected clip (leading silence is dropped).
- Role defaults to `dialogue` if any dialogue track is included, else the first clip's track role; `--role` overrides it.
- `fader_db` is the loudest included track's `output_gain_db` (`gain_db + fader_db`), clamped to `[FADER_MIN_DB, FADER_MAX_DB]`, with quieter tracks' relative offsets baked into their audio.
- Range cuts inside a clip drop fades and crossfades at the cut; overlapping clips on one track take separate `lane`s, while crossfading clips are rendered into one file (`blended_runs`).
- Default `--kind`: `intro` if starting in the first `120 s`, `outro` if ending in the last `120 s` of the timeline, else `other`.
- Audio renders each clip's cleaned source (when de-bleeded) with mute regions, ignored words, clip `gain_db`, and track volume points (excluding mix dips/fades when saved without dialogue). Track processing chains, linear fades, and non-crossfade joins are stored in layout rather than baked (curved fades and crossfades are baked).
- Refusals: `segment_render_unsupported` (timing map, or bleed restore / room-tone fills under mutes in the saved window), `segment_clip_too_short` (`< 10 ms`), `segment_range_invalid`, `segment_selection_invalid`, `segment_selection_empty`, `segment_clip_unknown`.

`podcast segment list` shows each segment's newest version and lists damaged ones rather than hiding them (older versions are unchecked). By default it checks `segment.json` and each audio file's presence and size; `--deep` hashes audio to catch same-size corruption. `show`, `import`, `export`, `insert`, and MCP `segment_list_tool` verify audio hashes. `remove` deletes all versions; a refused `export` leaves an existing target file untouched. `save` and `import` report `added`, `new_version`, or `unchanged`.

## Conflict rules

- Matching `content_sha256` against any intact stored version returns `unchanged` with that existing `id` and `version` (even under a different name). Damaged stored versions are ignored, so re-importing or re-saving writes the next version and repairs the library (`segment remove` deletes it permanently).
- Re-importing older intact content when a newer version exists returns `unchanged` and leaves the newest version intact.
- Same name with different content writes the next version under the same `id` without overwriting earlier versions.
- New name with different content creates version `1`.

## The `.sharecutseg` file

A zip containing `segment.json`, audio files, and `MANIFEST.sha256` (`<sha256>  <name>` per other file), one segment per bundle. Before writing to the library, import checks:

- `<= 64` entries, `<= 2 GiB` unpacked (checked on headers and while streaming), `<= 1 GiB` per file/bundle, `segment.json <= 1 MiB`, `MANIFEST.sha256 <= 64 KiB`, and compression ratio `<= 100:1` above `1 MiB`;
- plain filenames only (no directories, absolute paths, `..`, symlinks, or case-insensitive duplicates);
- manifest lists exactly the other bundle entries, `segment.json` names exactly the audio entries, all hashes match, and `schema_version` is `1`.

`MANIFEST.sha256` checks integrity, not forgery (bundles are unsigned). Stored reads (`get`, `show`, `export`) re-verify audio hashes (`segment_hash_mismatch`).

## Insert

`podcast segment insert PROJECT SEGMENT --at start|end|SEC` submits the host-only `InsertSegment` document command (`services/document/segment_insert.py`, `edits/segment_insert.py`), journaled and synced as one undo step. Share links cannot reach the host library.

1. Reads `--version` (default newest; `< 1` is `segment_version_invalid`) and verifies library audio hashes (`segment_unknown`, `segment_hash_mismatch`).
2. `segments/position.py` parses `at` (`start`, `end`, or finite decimal seconds in `[0, timeline_end]`; `1_0`, `0x10`, `nan`, `inf`, and bools fail with `segment_position_out_of_range`). `end` travels as `"end"` and resolves under the document lock. CLI and MCP always send the resolved integer `version` so journal replay stays pinned.
3. Copies each audio file to a temp file in `raw/`, verifies its hash and probes duration (`segment_media_invalid` if shorter than layout beyond `0.05 s` slack, layout `> 24 h`, fade `> 1 h`, or clip `< 1 ms`), and renames to `raw/segment-<sha256><ext>` (never trusting an existing target; identical audio shares one `seg_<sha256>` source).
4. **Ripple (default):** Opens the segment's duration at `at` with the `insert_gap` / `paste_segment` ripple scope (`ripple_track_ids`: all dialogue tracks, earlier segment-only lanes between talk, and the landed/first-unmuted-recorded track of the segment's role), splits straddling clips, shifts chapters, review comments (straddling comments grow), and volume envelopes, places clips, and rebuilds combined transcripts when read tracks move. Pending decisions move only when all their tracks ripple: timeline ranges at/after `at` shift (straddling grow), source-time decisions keep source bounds, timeline placements at/after `at` shift (straddling stays and approval asks to reselect), applied decisions and held commands keep recorded positions (time-named held commands display/approve where the audio moved), waiting volume/ducking changes rewrite to follow their track curve, and pending sealed exact ranges move only if all tracks move and identical audio plays there (rechecked on approval).
5. Each inserted clip carries `segment_ref` (`segment_id`, `version`, `content_sha256`), preserved across split/move and dropped on duplicate/paste.

**Lanes and tracks.** For ripple inserts, lane `0` of a non-dialogue segment reuses the first unmuted track of that role playing at the segment's `fader_db` (within `0.05 dB` and `lane_level == 1.0`, skipping staged-role tracks with `media`), holding the volume curve at `1.0` under the segment. Additional lanes and all dialogue segments get new tracks (`Name`, `Name 2`, ...; dialogue sets `speaker` to the label and avoids case-insensitive label/speaker collisions with `Name (segment)`). New dialogue tracks join every later dialogue ripple.

**Own lane.** `--own-lane` (`placement: "own_lane"`) moves nothing, splits nothing, puts every lane on a new track at its saved `fader_db`, and extends the timeline only if the segment runs past the end. Dialogue segments are refused (`segment_placement_unsupported`). Own-lane segments play at saved `fader_db` until ducked with `ApplyDucking` (`apply_ducking_tool`, `podcast edit duck`, or Studio "Duck music under speech"), which auto-ducks music-role lanes and ducks other roles only when `duck_under_dialogue` is true or `track_ids` names them ([envelopes.md § Ducking](envelopes.md#ducking)).

**What stays put (ripple).** Music and SFX tracks not landed on do not ripple; an unmuted recorded track of the segment's non-dialogue role ripples to make room. Earlier segment-only non-dialogue lanes that never overlap recorded speech (`segment_lanes`) ripple with dialogue; cuts record which ones moved so Restore moves those plus any segment inserted later. Cuts across a segment remove that span, and unnamed segment tracks with audible speech trigger the speech guard unless overridden. Inserted segments carry no transcript words; copied audio and `segment_ref` travel to share guests, while the library and `InsertSegment` stay host only.

**What is applied.** Source windows, offsets, fades, and `join_in_mode`. A non-blank `chapter_title` (trimmed, control/format characters stripped) is added at `at` unless another chapter already starts in that printed second post-ripple (`chapter_skipped` names the holder). `duck_under_dialogue` remains in the library and is read at `ApplyDucking` time via `segment_ref`.

**Dry run and timeline revision.** `--dry-run` opens with `adopt=False` (no legacy rename), probes library audio read-only, writes nothing, and returns `timeline_revision` covering clips, tracks (`id`, `role`, `label`, `speaker`), chapters, comment spans, and pending edit scopes/witnesses. Passing `--expected-revision` (`expected_revision`) refuses drift with `segment_timeline_changed`. `own_lane` writes `placement` to the journal/history while `ripple` omits it ([project format](project-format.md)); an older build without `placement` support would ripple a replayed `own_lane` entry.

### Mixing

Segment lanes render to their own stems and mix into premixes, bounces, previews, exports, and share range audio with clip offsets, fades, track fader/mute, and envelopes (extending premix duration if an `own_lane` segment runs past dialogue):

- `mix.fade_in_sec` / `mix.fade_out_sec` apply only to media-bearing music/intro/outro tracks; segment lanes use their own clip fades. `mix_with_music` (`podcast pipeline run --only mix_with_music`) preserves lane envelopes and refreshes stale unmuted segment-lane stems (`1 segment lane stem refreshed` / `N segment lane stems refreshed`).
- Headroom trim includes segment lanes; ripple dialogue segments mix at their own `fader_db` without dialogue loudness balancing.
- Reconciliation staleness: `own_lane` inserts and non-dialogue ripple inserts at/after dialogue end leave fresh reconciliation fresh; inserts that move/split dialogue or add a dialogue track mark it stale.
- Any insert stales the existing premix: full/Part export re-mixes automatically, named loudness-variant exports and review publishing fail with `stale_mix`, and guest range playback fails with `mix_out_of_date` (`podcast render-preview` or a pipeline run refreshes it). Missing segment audio fails render with `segment_source_missing`.

## Drift

`podcast segment drift PROJECT`, `segment_drift_tool`, and `GET /api/segments/drift?path=` call `report_segment_drift` (`services/document/segment_drift.py`, read-only) and return one row per distinct `segment_ref` using the first matching rule:

1. `missing`: segment has no versions in the library.
2. `damaged`: newest version, or `ref.version` when listed, fails the cheap read.
3. `current`: newest version's `content_sha256` matches `ref.content_sha256` (regardless of version number).
4. `missing`: `ref.version` is absent from the library.
5. `changed`: `ref.version` exists with a different `content_sha256`.
6. `newer`: `ref.version` matches `ref.content_sha256`, and the newest version differs.

Drift reads `segment.json` and file sizes without hashing audio, so `current` does not verify audio bytes. Studio notifies hosts when report and library agree a newer version exists; **Keep current audio** dismisses the notice for those versions during the episode session without writing.

## Update one copied segment

`podcast segment update PROJECT CLIP --version N` (`segment_update_tool`, `UpdateSegment`) defaults to a read-only preview returning a `revision` token; `--apply --expected-revision TOKEN` (`apply=true`) replaces the clip's source, `segment_ref`, and track `fader_db` in one undo step without rippling, keeping old media for Undo and other copies.

Only an unedited, single-clip, single-media, non-dialogue segment on its own isolated unmuted track (matching layout, duration, kind, role, `duck_under_dialogue`, and `chapter_title`, with no mutes, clip gain, non-linear curves, timing map, contained chapters, comments, envelopes, chains, or edit dependencies) can update (`segment_update_unsupported`). Any consulted episode or library change between preview and apply fails with `segment_update_changed`. In Studio Edit, select one copied clip to use **Review update** and **Update selected clip**.

## Host MCP tools

`mcp/tools/segments.py` (`segment_list_tool`, `segment_show_tool`, `segment_save_tool`, `segment_insert_tool`, `segment_update_tool`, `segment_drift_tool`) and `mcp/tools/kits.py` (`kit_list_tool`, `kit_show_tool`, `kit_save_tool`, `kit_apply_tool`, `kit_offer_tool`) mirror the CLI services and codes. Remove, export, and import are CLI/HTTP only. None are on the guest share allowlist, and `InsertSegment` / `UpdateSegment` are host-only document commands. Agent `InsertSegment` and `UpdateSegment` calls are held (`pending_host_approval`) unless agent review is off; `kit_apply_tool` always refuses agents.

## Studio routes

`gui/routes/` (`segments.py`, `segment_import.py`, `kits.py`, `kit_import.py`) exposes host-only HTTP adapters (`gui/web/src/api/segments.ts`, `kits.ts`), returning service error codes in `X-Sharecut-Error-Code`. Import uses two-step staging (`segments/import_staging.py`, `1 GiB` max, `1 h` TTL, `4` slots per kind): preview verifies without taking the library lock, evicts the oldest waiting file when full, and refuses (`*_staging_full`) if all 4 slots are active uploads/commits.

## Studio

- **Library (`gui/web/src/segments/`):** Shown on Home and in the Library sheet (Settings / Commands and shortcuts). Rows offer Play and More (Export as file, Remove from library — un-undoable, episodes keep their copies); damaged rows show their problem and Remove only. Guests see no Import or Export. Import accepts `.sharecutseg` or `.sharecutkit` via button or page drop and previews before adding.
- **Open in ShareCut:** The iPhone/iPad app opens `.sharecutseg` and `.sharecutkit` files from the share sheet (waiting while another import sheet is open or a take is armed) into the same preview over the current screen; plain `.zip` uses Import. Physical TestFlight acceptance remains open on `#1777` ([mobile Segment library](../ux/pages/mobile.md#segment-library)).
- **Save as segment:** In Edit (More menu or Commands and shortcuts, no default key) for a clip selection or range covering all unmuted tracks with audio.
- **Insert segment (`gui/web/src/stages/edit/`, `stage/edit/`):** From Action bar (playhead), More (clip/range), or Commands and shortcuts. Defaults to At start (`intro`), At end (`outro`), or At playhead, and `own_lane` for `music` / `ripple` otherwise (dialogue cannot use `own_lane`). Previews against `timeline_revision`, prompts refresh on drift, and never promises auto-ducking for `own_lane`.

## Show kit

Ordered list of 1–32 library segment entries stored in `PODCAST_CONFIG_DIR/kits/` (default `~/.config/podcast_mcp/kits/`), mirroring segment storage (`<id>/v<N>/kit.json`, `kit-` fallback prefix, `.kits.lock`, atomic rename, no audio stored). `name <= 200` chars, `note <= 500` chars.

| `kit.json` field | Meaning |
|---|---|
| `schema_version` | Integer `1` (`kit_schema_unsupported` otherwise). |
| `id`, `name`, `version` | Identity, as for segments. |
| `entries` | 1–32 ordered entries: `segment_id`, `version` (int `>= 1` or `null` for newest at apply), `at` (`start`, `end`, or non-negative seconds), optional `note`. |

Unknown fields fail with `kit_invalid`. `content_sha256` hashes `entries` only (a rename makes a new kit id).

**`.sharecutkit` & import (`segments/kit_bundle.py`).** `podcast kit export` writes (and `podcast kit import` reads) a zip of `kit.json`, `MANIFEST.sha256`, and deduplicated `segNN__<file>` members per `(segment_id, version)` pair (`<= 290` entries, `<= 8` audio files/segment, `64 KiB` ratio floor). Pre-write validation checks headers, manifest, kit/segment ids, and 1-to-1 entry/member coverage before unpacking audio. Each segment imports via standard dedupe (remapping pinned versions to local library versions); `--on-conflict` is `new-version` (default) or `skip` (returns `skipped`; segments still import). Partial write failures leave earlier segments in the library so re-importing finishes.

**Save, apply & dry run (`services/document/kit_apply.py`).** `podcast kit save NAME -s SEGMENT[@VERSION][:AT]` saves a kit (`kit_save_tool` also accepts `note`). `podcast kit apply ID PROJECT` (`kit_apply_tool`) preflights unknown kit, all missing segments/versions (`kit_segment_missing`), audio hashes, and a dry-run copy check before writing. It then submits ripple `InsertSegment` commands in order (`start`/`end`/seconds evaluated against the timeline as earlier entries leave it), each as its own undo step (`undo_steps`). A write failure names the failing entry and prior completed count; an uncoded file failure raises `kit_apply_failed` (check History before retrying). `--dry-run` returns `plan_token`; passing `--plan-token` (`expected_plan_token`) rejects pre-first-entry drift with `kit_plan_changed`.

**Offer (`services/document/kit_offer.py`).** `podcast kit offer PROJECT`, `kit_offer_tool`, and `GET /api/kits/offer?path=` offer usable newest kits when the episode has clips and zero `segment_ref`s (cheap read, no audio hashing).

### Studio notice

When a host opens an eligible episode, the frame notice asks "Add your show's intro and outro?" with **Add them** and **Not now** (persisted per episode and kit in browser storage). **Undo** reverses entries one by one and stops with a partial count if the project changed. Guests never see it.

### Kits section (web)

Listed on Home and in the Library sheet (`gui/web/src/kits/`, host only). Healthy rows offer **Edit kit** and **Export as file**; unusable kits show the reason and **Edit kit** when the segment library is available; damaged kits offer no actions. **New kit** sets Start/End and Latest/pinned per entry (`intro` defaults to Start, others End; sequential Start entries prepend ahead of earlier ones; notes and numeric seconds require CLI/MCP).

<a id="edit-kit"></a>

#### Decision: Editing a kit preserves existing episodes

<!-- decision
id: D-kit-edit-versions
status: accepted
date: 2026-12-08
decided-by: calebn
evidence:
- #1777 owner answer (comment 7504281343) on the prefilled editor, version choice and on-demand ducking.
enforced-by:
- gui/web/src/kits/KitEditorSheet.test.tsx::prefills exact saved entries and keeps the read-only name; Cancel saves nothing and returns focus
- tests/test_kit_save_route.py::test_saves_a_new_kit_then_a_new_version_then_reports_unchanged
- tests/test_kits.py::test_apply_uses_a_pinned_version_and_numeric_positions
-->

New entries use the latest segment version unless you pin one. To refresh
[ducking](envelopes.md#ducking), use the track inspector or Commands and shortcuts.

**More → Edit kit** opens the same sheet on the newest version with `name` read-only, preserving notes, numeric positions, and pinned versions unless changed; unchanged saves write nothing, and stale drafts are refused (`kit_changed`).

#### Kit import

Uses the shared Import button/drop target, previews each entry's segment outcome without Play, and resumes cleanly if interrupted partway.

## Doctor

`podcast doctor` (cheap check; `podcast doctor --deep` hashes audio) warns (`[warn]`) for up to 5 damaged newest segment versions (plus count of remaining) with the fix line (`podcast segment remove ID` is shown only when no older version exists), plus kits with missing segments (up to 5 names) or unreadable `kit.json`. Absent/intact libraries print nothing; warnings never fail doctor.

## Not built yet

- General replacement of different-length, multi-clip, or edited segment occurrences; Studio controls for ducking attack, hold, and release.
- A Studio screen to rename a segment or kit.
- A compound document command for one-step kit undo.
- Default keyboard shortcuts for `segment.save`, `segment.insert`, or `segment.library`.
- Episode usage counts on library rows (`Used in N episodes`).
- Kit bundles under `podcast segment` or multi-id `segment export`.
- Guest library access; pasting a clip with `segment_ref`; capturing `transcript_words`, `chapter_title`, `duck_under_dialogue`, or unbaked per-clip gain/mute data.

## Decisions

- **Name-derived id stays.** No rename exists: identical content under a new name reuses the existing id; new content under a new name is a new segment. `segment_ref` keeps `content_sha256` for content-based relinking.
- **`schema_version` stays `Literal[1]` with `extra="forbid"`.** Format changes increment the schema rather than adding an extensions bag; golden-hash tests pin `content_sha256`.
- **One role and one fader per segment.** Capture bakes inter-track level differences into audio and promotes mixed dialogue selections to `dialogue`; per-lane metadata waits for schema 2.
- **No sample rate or channel count in `segment.json`.** Insert probes the copied file anyway, avoiding a second source of truth.
- **Integrity-only manifest, no signatures.** Bundles are user-chosen local files; Insert re-hashes its copy.
- **`capture.py` lives at `services/document/segment_capture.py`.** It depends on engines and workspace services alongside Insert.
- **Dedupe hashes FLAC bytes.** Different FFmpeg builds cleanly create a new version without breaking pinned `segment_ref`s.
- **Kits reference segments by id.** Segment updates reach kits using Latest while pinned versions freeze an entry; `.sharecutkit` bundles embed audio for portability.
- **Kit conflicts mirror segment versioning.** Same-name edits append a version without overwriting; `--on-conflict skip` keeps the local kit.
- **One undo step per kit entry.** Keeps existing `InsertSegment` history/sync/schema contracts without a compound command.
