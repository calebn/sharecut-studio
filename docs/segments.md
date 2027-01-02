# Segments

A segment is a reusable piece of audio: an intro, an outro, a sponsor read or a sting. It is the audio, how its clips sit relative to each other, a level, a lane role and a ducking flag, plus an optional chapter title and transcript. The library keeps segments per user, so any episode on this machine can use them.

This page covers the library and its files, [Insert](#insert) (put a saved segment on an episode's timeline), [Drift](#drift) and [Update](#update-one-copied-segment), [Studio](#studio), and the [show kit](#show-kit), a saved list of segments that an episode applies in one step. Saving, listing, exporting and importing change no episode project. `podcast segment --help` and `podcast kit --help` list the commands.

## Copy, not link

Saving a segment copies the audio out of the episode. Moving or deleting the episode never breaks the segment, and editing the segment later never touches the episode.

## Where it lives

`PODCAST_CONFIG_DIR/segments/` (default `~/.config/podcast_mcp/segments/`):

```
segments/
  .segments.lock
  warm-intro-1a2b3c4d/
    v1/segment.json, clip-01.flac
    v2/segment.json, clip-01.flac
```

The id comes from the name: its ASCII slug, or `segment-` when the name has no slug, plus eight hex digits of a hash (`slug_id_for` in `segments/model.py`). A name is refused (`segment_name_invalid`, `kit_name_invalid`) when it is blank, has no letter, digit or symbol in it, or holds a NUL or a lone surrogate. Each version is staged in a hidden folder and lands by one rename under the library lock, so a reader never sees half a version and two writers never lose each other's.

## `segment.json`

| Field | Meaning |
|---|---|
| `schema_version` | `1`. Any other value is refused with `segment_schema_unsupported`. |
| `id`, `name`, `version` | Identity. `version` starts at 1 and the store assigns it. |
| `kind` | `intro`, `outro`, `sponsor`, `sting` or `other`. |
| `role` | The lane role (`dialogue`, `music`, `sfx`, `intro`, `outro`). |
| `fader_db` | Level of the lane. |
| `duck_under_dialogue` | Whether the lane lowers under speech. Capture sets it to false. |
| `chapter_title` | Optional chapter marker text. |
| `clips` | `audio` (a file in the segment), `offset_sec` from the segment start, `duration_sec`, `fade_in_ms`, `fade_out_ms`, `join_in_mode` and `lane`. The file has no fade curve, since storing one is a segment schema change: an insert creates linear fades, and capture puts a curved fade into the audio instead. |
| `transcript_words` | Optional words (`text`, `start`, `end`, seconds from the segment start). Capture does not write them yet. |
| `media` | For each audio file, its `sha256` and `bytes`. |

Unknown fields are refused. `content_sha256` is a hash of the sorted media hashes and the layout (every other field except id, name, version and `schema_version`). It is how an import recognises content it already has.

## Saving a segment

`podcast segment save` cuts the clips you name, or every clip overlapping a timeline range (trimmed to it; clips on muted tracks are left out), into the library as FLAC.

- Offsets count from the earliest selected clip, so a range that starts in silence loses its lead-in.
- The role is `dialogue` when a dialogue track is among the clips, so a voice over music stays a voice wherever the music starts. Otherwise it is the role of the first clip's track. `--role` overrides it.
- The fader is the level that the loudest of the tracks plays at in the episode (its balance or music gain plus its fader).
- A range that cuts a clip in the middle drops the fade and crossfade at the cut. Clips that overlap on one track get separate lanes, except clips that crossfade, which are saved as one file.
- Without `--kind`: a selection starting in the first 120 s is an `intro`, one ending in the last 120 s of the timeline an `outro`, else `other`.
- The audio is each clip's source window, from the track's cleaned recording when bleed was removed, with its mute regions, ignored words and clip gain baked in, as the episode renders them. So are its track's volume points and what the track plays below the loudest one. Music saved without the talk over it keeps the points you drew, and leaves out the dips and fades of the mix, which the next episode's mix makes for itself.
- It is not the full episode render: the processing chain is not applied, and linear fades and joins are stored in the layout, not in the audio (an insert applies them). A curved fade is in the audio, and clips that crossfade are saved as one file, since the blend plays a little of both recordings past their edges.
- Clips with a timing map (clock drift), or with bleed restore or room-tone fills under mutes in the saved window, are refused with `segment_render_unsupported`, because the episode would sound different. Clips under 10 ms are refused with `segment_clip_too_short`.

`podcast segment list` shows the newest version of each segment and lists a damaged one rather than hiding it; older versions are not checked. It checks the manifest and each audio file's presence and size without reading the audio. `--deep` also verifies the audio hashes, which catches a same-size change. `show`, import, export, insert and the MCP `segment_list_tool` verify the hashes. `remove` deletes every version. A refused export leaves a file already at the target as it was.

## Conflict rules

- The same content as an intact stored version (same `content_sha256`, audio matching its hashes) is `unchanged`: nothing is written and the existing id and version are returned, even when the incoming file has another name. A stored version whose audio is damaged does not count: importing or saving the segment again lands as the next version and repairs the library (`segment remove` clears it for good).
- Re-importing older content after a newer version exists is `unchanged` too: any intact stored version with the same content counts, and the newer version stays the newest. The same content under a new name returns the existing id, not a new segment.
- The same name with different content is the next version. The id stays, and an earlier version is never overwritten.
- A different name with different content is a new segment at version 1.

## The `.sharecutseg` file

A zip of `segment.json`, the audio files and `MANIFEST.sha256` (`<sha256>  <name>` per other file). One segment per file. An import checks, before anything reaches the library:

- at most 64 entries and 2 GiB unpacked (checked against the headers and again while reading), 1 GiB per file, `segment.json` at most 1 MiB, the manifest at most 64 KiB, and no file compressed more than 100:1 once it is over 1 MiB;
- every entry name is a plain file name: no directories, no absolute path, no `..`, no symlinks, no repeats (names are compared ignoring case);
- the manifest lists exactly the files in the zip, and `segment.json` names exactly the audio files;
- every hash matches, and the schema version is known.

The manifest detects corruption, not forgery: anyone can repack a zip and recompute it, so an import is an integrity check, not a trust decision, and nothing is signed. Reading a stored segment (`get`, `show`, `export`) checks the audio hashes again and raises `segment_hash_mismatch` for a file that was changed or removed; `list` reports a removed or resized file as damaged, and `list --deep` a same-size change too.

## Insert

`podcast segment insert PROJECT SEGMENT --at start|end|SEC` puts a saved segment on the timeline. It runs the `InsertSegment` document command, so the edit is journaled, synced and one undo step like every other timeline edit. It is host only: a share link never reaches the host's library. The newest version is used unless `--version` names one, and the library audio's hashes are checked first. The position is from 0 to the timeline end inclusive; `end` is read when the edit runs, under the document lock, so an edit saved a moment earlier is not split. The code is `services/document/segment_insert.py` (audio copy and the command's service) and `edits/segment_insert.py` (the project edit). The audio is copied into the project's `raw/` as `segment-<sha256><ext>`, and the same audio inserted twice is stored once.

**Ripple (the default).** In one undoable mutation the edit opens the segment's length at `at` with the ripple `insert_gap` and `paste_segment` use (every dialogue track, earlier inserted-segment lanes that play between the talk, plus the tracks the segment lands on), moves chapters, review comments and volume envelopes on rippled tracks at or after the point (a comment the point falls inside grows to cover the segment), places the clips, and rebuilds the combined transcript when what it reads moved. A clip straddling the point is split. Pending decisions move only when all their tracks ripple. A timeline range starting at or after `at` shifts by the segment length, and one that straddles `at` grows. Source-time decisions keep their source bounds. A recorded timeline placement at or after `at` shifts too; one the segment lands inside stays, and approval asks to select it again. Applied decisions and held commands keep their recorded positions; a held command that names a time is shown and approved where that audio is now. A waiting volume or ducking change on a rippled track is rewritten to follow that track's curve. A pending sealed exact range moves with its audio when all of it can move and the same audio still plays there, and otherwise stays where it was recorded. Approval rechecks a sealed range against the current timeline.

Each clip carries `segment_ref` (the segment id, version and content hash that went in). [Drift](#drift) compares it with the library. A clip split or moved later keeps its `segment_ref`; a copy made by duplicate or paste does not, and plays all the same.

**Lanes and tracks.** Lane 0 of a segment whose role is not `dialogue` goes on the project's first track of that role that plays it at the level it was saved with (a second sting beside the first): the track's gain and fader together are the segment's `fader_db`, and its volume curve reaches full level. A muted track is passed over, since nobody would hear the segment, and so is a music, intro or outro track with a recording, since the mix sets that track's gain from the recording and fades it. Without such a track the lane gets one of its own. The volume curve is held at full level under the segment, so music that fades out just before it does not leave it silent. Every other lane, and every dialogue segment, gets a new track named for the segment (`Name`, `Name 2`, ...) with the segment's role and `fader_db`. A new dialogue track has the segment name as its label and speaker, since a sponsor read is not one of the episode's speakers. If a track or speaker already goes by that name (compared ignoring case), the new track is called `Name (segment)` instead, so speaker-keyed edits never merge the segment into a real speaker. The new dialogue track still joins every dialogue ripple.

**Own lane.** `--own-lane` (`placement: "own_lane"`), for music under dialogue, changes nothing already in the episode: a dialogue clip across `at` is not split, and later clips, chapters, comments, pending edits and volume envelopes stay where they are. Every lane gets a new track (lane 0 too), with the segment's role and `fader_db`, so the segment plays over the dialogue it overlaps and shares no track with older clips. Inserting it again adds more tracks. The timeline grows only when the segment runs past the end. A dialogue-role segment is refused with `segment_placement_unsupported`: it would become a speaker track, join every later ripple and trigger ducking. **The new lane plays at the level the segment was saved with until it is ducked.** Insert does not duck: run `ApplyDucking` (Studio's "Duck music under speech" in the track inspector or Commands and shortcuts, MCP `apply_ducking_tool`, CLI `podcast edit duck`), which ducks a music-role lane by default, with or without `duck_under_dialogue`; a lane of another role (an intro, outro or sound segment) ducks only when its segment was saved with that flag or the lane is named ([envelopes.md § Ducking](envelopes.md#ducking)).

**What stays put (ripple).** Music and sfx tracks do not ripple (the same scope as `insert_gap`), so a music bed spanning the point stays continuous. The track the segment lands on does, and so does the first unmuted recorded track of the segment's role, where the segment gets a track of its own: a recorded outro moves along when an outro segment goes in before it. Segments inserted earlier do move: a lane that holds only library segments, none of them playing under a recorded speaker, has its own place between the talk, so every ripple (an insert, a cut, a trim, a Restore) moves it with the talk. An outro stays right after the last word when you cut, and an intro inserted last pushes the ad and the outro along. A segment laid under the talk (own lane, or dragged there) stays where it is, and so does a lane that also holds a recording. A cut notes which segment lanes it moved, so Restore moves those and leaves the others; a segment put in after the cut moves too, or it would play over the words that come back. A cut that runs across such a segment removes that part of it, as it does for a speaker. When the cut did not name the segment's track and the speech guard hears sound from it there, the cut is held for confirmation first, unless the call overrides the audio checks. The inserted audio has no transcript words, so text-based edits see no words there. Project names, hashes and the copied audio live in the project, which a share guest receives; the library itself and the `InsertSegment` command stay host only.

**What is applied.** The clips' source windows, offsets, fades and join modes. The segment's `chapter_title`, when it has one, becomes a chapter marker at `at`, unless another chapter starts in that printed second after the insert (after any ripple has moved the chapters); then the audio still goes in, and the result's `chapter_skipped` names the holder. A title is stored with edge spaces and invisible format/control characters stripped, and a blank title adds none. `duck_under_dialogue` is stored in the library, not copied into the project. `ApplyDucking` reads it from the library through each clip's `segment_ref` when it picks non-music tracks to duck (a music lane ducks by role, with no library read), so a library edit after the insert shows only on the next ducking run ([envelopes.md § Ducking](envelopes.md#ducking)).

**Dry run and timeline revision.** `--dry-run` reports what would move and changes nothing: the project is read where it is, and a workspace still under its retired entry-file name (see [project-format.md](project-format.md)) is not renamed. It also reports a `timeline_revision`. Pass it back as `--expected-revision` (`expected_revision`) and the insert is refused with `segment_timeline_changed`, leaving the project and history as they were, if the clips, tracks, chapters, comment spans or pending edits it covers changed since (`timeline_revision` in `segment_insert.py` lists what it covers; a comment's text or a clip's level is not in it).

An `own_lane` insert records `placement` in the journaled command and the history entry; a `ripple` insert omits it ([project format](project-format.md)). Limit: undo and redo restore snapshots, not commands, so they never re-run an insert; but a build older than this one that re-applies a journaled `own_lane` command ignores the unknown `placement` key and would ripple, and a replayed project would then differ. The repo has no replay guard for unknown payload keys to extend, so this is documented, not blocked.

### Mixing

A segment lane (a track with no recording whose clips have a file of their own, as a segment's do) is rendered to its own stem and mixed into the premix, bounces, previews, exports and share range audio, with the clip offsets, fades, the track's volume fader and mute, and any envelope on it. An `own_lane` segment that runs past the dialogue makes the premix longer. Notes:

- The mix fade settings (`mix.fade_in_sec`, `mix.fade_out_sec`) apply only to music, intro and outro tracks that have a recording. A segment lane has only its clips' own fades, so a segment at the very start or end of the episode starts and stops at its clip edges without the 2 s and 3 s fades. The mix step leaves a lane's own envelope, ducking included, untouched, but it re-renders a lane stem that went stale (a dip applied since the last render) before it mixes, so `podcast pipeline run --only mix_with_music` right after ducking applies the dip; the summary says `1 segment lane stem refreshed` or `N segment lane stems refreshed`. Fresh stems are not re-rendered.
- The headroom trim counts the lane: a loud segment lowers the trim for the whole mix.
- A ripple dialogue segment is mixed at its own level; it is not loudness balanced with the recorded dialogue tracks.
- Whether an insert makes the transcript reconciliation stale follows what it changes. A ripple insert of a non-dialogue segment at or after the end of the dialogue moves no dialogue clip and leaves a fresh reconciliation fresh. An insert that moves or splits dialogue (an intro at the start, one inside speech or between clips) marks it stale, because the dialogue clips' timeline positions and cross-track overlap windows change. A dialogue segment, which adds a speaker, always marks it stale. An own-lane insert moves nothing and never does.
- After an insert an existing mix is out of date. A full or Part export re-mixes by itself; a named loudness-variant export and publishing a review version refuse it with `stale_mix`, and guest range playback with `mix_out_of_date`. `podcast render-preview` or a pipeline run refreshes it.
- A lane whose segment audio file is gone fails the render with `segment_source_missing`, naming the lane. Re-insert the segment or restore the file.
- A project that had segment lanes before they were mixed re-mixes once on its first mix with a build that mixes them.

## Drift

`podcast segment drift PROJECT`, MCP `segment_drift_tool` and `GET /api/segments/drift?path=` answer one question: which segments inserted into this episode no longer match the library. All three return the same rows from `report_segment_drift` (`services/document/segment_drift.py`), and nothing is written or journaled. There is no auto-update.

Identity is content first. A clip's `segment_ref` is `(segment_id, version, content_sha256)`; the version number alone is not stable, because a hand delete or a remove and re-import can reuse it. The report has one row per distinct ref. The first rule that matches decides the state:

1. `missing`: the segment has no versions in the library.
2. `damaged`: the newest version, or the ref's own version when the library lists it, fails the cheap check.
3. `current`: the newest version's content is the ref's, whatever its number.
4. `missing`: the ref's version number is not in the library.
5. `changed`: the ref's version exists and its content differs from the ref.
6. `newer`: the ref's version exists with the ref's content and the newest version's content differs.

The check reads `segment.json` and file sizes only, never audio hashes, so `current` means the library's record matches, not that the audio is verified.

In Studio, hosts see a notice when the report and the library listing agree that a newer version is available. Keep current audio dismisses that notice for those library versions during this episode session; it writes nothing, and a newer version can surface again. To take the new version, see [Update one copied segment](#update-one-copied-segment). Missing, changed, damaged and unreadable reports do not imply a newer version.

## Update one copied segment

`podcast segment update PROJECT CLIP --version N` defaults to a read-only preview. It identifies the selected clip and exact library version, reports the unchanged placement and length, and returns a revision token. To apply, repeat the same command with `--apply --expected-revision TOKEN`. The host MCP uses `segment_update_tool`. The actual edit goes through `UpdateSegment`, one document history step. No library update ever changes an episode automatically.

The first supported case is a full, unedited single-clip non-dialogue segment on its own isolated track, with the same layout, duration and mix metadata in both library versions. The level may differ, and the copy's track then takes the new one, since the mix measures the music's gain again each time. Cuts elsewhere in the episode don't count as an edit of the copy, also when they moved it; a cut that took a part of it does. A chapter counts only inside the copy, and a mute only where the copy plays. The command refuses an ambiguous, split, trimmed, annotated or incompatible copy rather than guessing what to replace. Nothing ripples. It copies verified new media to the episode, changes just the selected clip's source and provenance and its track's fader, and retains the old media for Undo and other copies. Reopening or modifying the episode/library between preview and apply requires a fresh preview when any consulted state changed.

In Studio, select exactly one copied clip in Edit to review its newer version: Review update previews that occurrence without writing anything, and Update selected clip confirms only the reviewed version and revision. Unsupported copies or stale previews keep the current audio; review again before confirming. Different-length or multi-clip updates and edited occurrences are not offered.

## Host MCP tools

Host agents have `segment_*_tool` (`mcp/tools/segments.py`) and `kit_*_tool` (`mcp/tools/kits.py`); each tool's description says what it takes. They use the same services as the CLI, so errors carry the same codes. There is no MCP tool for removing, exporting or importing a segment or a kit; those are CLI only (and Studio routes). All are host only: the guest share MCP has an explicit tool allowlist with none of them on it, and `InsertSegment` stays out of every share role's document commands.

By default an agent's insert or update is held for the host (`pending_host_approval`) and the host approves or rejects it in Studio, unless the host lets assistants apply directly (agent review off). A host insert is applied at once. `kit_apply_tool` refuses an agent at either setting.

## Studio routes

Studio reaches the library and the kits over HTTP routes in `gui/routes/` (`segments.py`, `segment_import.py`, `kits.py`, `kit_import.py`). They are adapters on the same services as the CLI and MCP tools and add no segment rules of their own. They are host only: a foreign Origin or Host, or a relayed (guest) request, is refused. A service refusal carries its code in `X-Sharecut-Error-Code`. The web clients are `gui/web/src/api/segments.ts` and `kits.ts`.

Importing a file in Studio is two steps, so nothing reaches the library before the person has seen what it is: a preview that runs the same file checks as the import, then an add or a cancel. A file is at most 1 GiB. A checked file expires after an hour, and there are four slots per kind: when all are taken the oldest waiting file is removed to make room, and if all four are uploads or adds in progress the new one is refused (`segments/import_staging.py`). The preview never waits on the library lock.

## Studio

Studio shows the library on Home (a Segment library section after Recent) and in a Library sheet that Commands and shortcuts and the Settings row open, from Home or inside a project (`gui/web/src/segments/`). A row has Play, and More with Export as file and Remove from library. Removing cannot be undone, since the library is outside project History, and episodes that already use the segment keep their copy. A damaged row is listed with its problem and can only be removed. Guests see no Import or Export.

Import takes a `.sharecutseg` or `.sharecutkit` file, from the button or dropped on the page, shows what it holds and adds it only when you confirm (see also [Kit import](#kit-import)).

**Open in ShareCut.** The installed iPhone and iPad app implements opening `.sharecutseg` and `.sharecutkit` files from the share sheet. It waits while another import sheet is open or a take is armed, then opens the same segment or kit preview over the current screen without navigating away once those holds clear. A plain `.zip` still enters through Import. The native receiver, shared preview and document type registration have landed; the physical TestFlight acceptance (cold start, Files/Mail/AirDrop listing and opening, iCloud download, no Uncompress action and recording holds) remains outstanding on #1777. See [the mobile Segment library](../ux/pages/mobile.md#segment-library).

**Save as segment.** In Edit, choose Save as segment for a clip selection or a range (More menu or Commands and shortcuts; no default key), then give it a name and a kind. A range must take in every unmuted track that has audio in it, since a segment keeps every track. The server picks the role (see [Saving a segment](#saving-a-segment)).

**Insert segment.** With the playhead set (Action bar), or from More for a clip or a range, or from Commands and shortcuts, pick a segment, a position (At start, At end or At playhead) and what happens to the episode: Move the rest later (`ripple`) or Play over the episode (`own_lane`). A music segment starts on Play over the episode and every other role on Move the rest later; a dialogue segment cannot have its own lane. The card shows a preview from the saved episode before Insert, and inserts the previewed version against the previewed timeline revision: if the saved timeline changed, it asks you to refresh the preview. It never says an own-lane segment will be ducked, since insert does not duck. The cards are in `gui/web/src/stages/edit/` and `stage/edit/`.

## Show kit

A kit is an ordered list of library segments with where each goes, for example an intro at the start and an outro at the end. A new episode applies it in one command. The kit is offered, never applied by itself. Only the host's action applies it: `kit apply`, `kit_apply_tool` (refused for an agent), or Studio's notice ("Add them"). Inserting at `start` ripples later audio, as every insert does.

**Where it lives.** `PODCAST_CONFIG_DIR/kits/` (default `~/.config/podcast_mcp/kits/`), beside the segment library, with the same conventions: `<id>/v<N>/kit.json`, an id from the name (prefixed `kit-` when the name has no slug), a version assigned by the store, a version staged in a hidden folder and landed by one rename under `.kits.lock`. The same name with other entries is the next version; entries equal to the newest version are `unchanged`. Only the newest version counts, because it is the one `kit apply` uses: saving an older list again is a new version, not a report of the old one. An earlier version is never overwritten. A name is at most 200 characters and a note 500. A kit holds no audio, only segment ids.

**`kit.json`.**

| Field | Meaning |
|---|---|
| `schema_version` | `1`. Any other value is refused with `kit_schema_unsupported`. |
| `id`, `name`, `version` | Identity, as for a segment. |
| `entries` | 1 to 32, in the order they are applied. Each: `segment_id`, `version` (a whole number pins that segment version; `null` means the newest when the kit is applied), `at` (`start`, `end` or seconds, read by `segments/position.py` like `--at`, never negative) and an optional `note`. |

Unknown fields are refused (`kit_invalid`). The content hash covers the entries only, so a rename is a new kit (a new id).

**`.sharecutkit`.** A zip of `kit.json`, `MANIFEST.sha256` and, for each segment version the kit uses, that segment's `segment.json` and audio as flat entries named `segNN__<file>` (a segment version used by two entries is stored once). An import runs the `.sharecutseg` checks, with the cap raised from 64 to 290 files (at most 8 audio files per segment) and the compression-ratio limit applied from 64 KiB instead of 1 MiB, and also requires every kit entry to name a segment in the file and every segment in the file to be named by an entry (`segments/kit_bundle.py`). Those checks finish before the library is written. A later per-segment validation or library failure can leave earlier segments added; importing the same file again finishes the job. Like `.sharecutseg`, the manifest is an integrity check, not a signature.

**Import.** Each segment goes through the library's own dedupe (`added`, `unchanged` or `new_version`; the same audio under another name returns the existing id). A pinned `version` in the file is rewritten to the version the segment has in this library, because version numbers belong to a library. The kit is then stored under `--on-conflict`: `new-version` (the default) stores it as the next version when a kit of that id has other entries, `skip` leaves the existing kit as it is and reports `skipped`; the file's segments are still added, since they never overwrite anything. Importing the same file again changes nothing.

**Apply.** `podcast kit apply ID PROJECT` (and `kit_apply_tool`) first refuses, before anything is written: an unknown kit; every entry whose segment or pinned version is not in the library, all named in one message; a segment whose audio changed; and any refusal the whole kit meets when it is run on a copy of the project. The copy does not run the document service's own write path, so that is not a guarantee against a failure of the write itself. Then each entry is a ripple insert, in order. `start` and `end` are read when that entry runs, so `end` is the end of the timeline after the earlier entries have rippled (an intro at `start` and an outro at `end` on an 8 s episode with a 2 s intro and 2 s outro lands the outro at 10 s, ending at 12 s). Seconds are read the same way, on the timeline as the earlier entries left it. Each entry follows the insert's chapter rule, so entry 2 sees entry 1's chapter.

**Undo.** There is no compound document command, so a kit is one undo step per entry: undoing a three-entry kit takes three undos. A failure of the write itself after the first entry (a full disk, a lock timeout, a document conflict) stops the apply with a message that names the entry and counts the earlier ones that went in; those stay applied, each its own undo step. Retrying the whole kit would insert them again, so undo them first or apply the rest by hand with `segment insert`. There is no resume argument yet. An uncoded file failure (`kit_apply_failed`) may already have changed the episode, even when no earlier entries completed: check the episode and History before retrying.

**Dry run.** `--dry-run` runs the same chain on a copy, entry by entry, so each report accounts for the ripples of the entries before it, and writes nothing. To apply a reviewed plan, pass the dry run's `plan_token` to `--plan-token` (`expected_plan_token`). The plan covers the starting timeline, the kit layout and the resolved segment versions and content. A mismatch during preflight or a timeline change before the first entry takes the document lock returns `kit_plan_changed` before any entry is written. Once the first entry starts, each entry still writes separately and keeps its own History step.

**Offer.** `podcast kit offer PROJECT`, MCP `kit_offer_tool` and `GET /api/kits/offer?path=` answer whether an episode should be offered the show kit, and which kits, and write nothing. A kit is offered when the episode has a clip, none of its clips came from a segment, and the kit's newest version is usable: every entry's segment version is in the library and passes the cheap read (`segment.json` parses, the files exist and the sizes match). The offer does not hash audio, so `kit apply` can still refuse a changed segment. "Not now" is a Studio concern kept per user in the browser; it is not stored in the project.

**Doctor.** `podcast doctor` warns for each kit (newest version) whose segments are missing from the library, naming up to five of them, and for a kit that cannot be read. It reads only `kit.json` files and segment folder names, so a segment that is present but damaged is reported by the segment check under [Doctor](#doctor), not by the kit line.

### Studio notice

When the host opens an episode and a kit is offered, a notice asks "Add your show's intro and outro?", names the first kit's entries, and offers "Add them" and "Not now". Nothing is applied without the tap. Add them applies the kit and offers Undo, which takes back each entry in turn and stops, saying how many it undid, if the project changed meanwhile. Not now hides the notice for that episode and kit on this device. Guests never see it.

### Kits section (web)

Home lists the kits below the Segment library, and the Library sheet lists them under a "Kits" heading (`gui/web/src/kits/`). Host only. A healthy row shows the name, version and entry count, and More offers Edit kit and Export as file. A kit that is not usable stays listed with the reason and offers Edit kit instead of Export (when the segment library is available); a damaged kit offers nothing.

**New kit** opens a sheet where you name the kit and add segments, in order, each at Start or End and at its latest or a pinned version. An intro starts on Start and every other kind on End. Start entries apply in turn, each at the very start of the episode, so a Start entry that follows another one lands ahead of it; the sheet says so. The sheet adds no notes and no positions in seconds: set a position with `podcast kit save`, and a note or a position with `kit_save_tool`.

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

**More → Edit kit** opens the same sheet on the newest version. The name cannot change. Notes are kept, and a pinned version or a position in seconds stays unless you change it. A save that changes nothing stores nothing; a change stores the next version; a save from a draft that is out of date is refused. Existing episodes keep their copies.

#### Kit import

The segment toolbar's one Import button takes either kind of file. A kit preview shows each entry and what the add will do with its segment; there is no Play. If adding stops partway (a busy library, a full disk), the segments already added stay, and choosing Add to library again finishes.

## Doctor

`podcast doctor` checks the newest version of each segment in the library by looking at `segment.json` and each audio file's presence and size, without reading the audio, so the support bundle (which runs the same checks) stays cheap. `podcast doctor --deep` also hashes the audio. It prints a `[warn]` line for each damaged segment (at most five, then a count of the rest). The fix line is the same text `podcast segment list` prints: import the segment again, which stores a new version and keeps the older ones; `podcast segment remove ID` is named only when the segment has no older version, because it deletes every version. A segment removed while doctor runs is left out. An absent or intact library prints nothing. A damaged segment does not fail doctor. Older versions are not checked.

## Not built yet

- General replacement of different-length, multi-clip or edited occurrences; the newer-version notice, Keep current audio and explicit same-layout single-clip Update are built in Studio, CLI and host MCP (see [Update one copied segment](#update-one-copied-segment)). Ducking is built: `podcast edit duck`, `apply_ducking_tool` and Studio's "Duck music under speech" in the track inspector ([envelopes.md § Ducking](envelopes.md#ducking)); attack, hold and release have no Studio control.
- A Studio screen to rename a segment or rename an existing kit (Studio lists, auditions, removes, saves from a selection, inserts, exports and imports a segment file, and lists, saves, edits, exports and imports kits, see [Studio](#studio) and [Kits section (web)](#kits-section-web)).
- A compound document command that makes a whole kit one undo step.
- Default keys for `segment.save`, `segment.insert` or `segment.library`.
- "Used in N episodes" on a library row: the library records no usage.
- Kit files under `podcast segment`: kits export and import with `podcast kit export` and `podcast kit import`, and `segment export` takes one id.
- Library access for guests. The library is host only and no share role reaches it.
- Pasting a clip from a saved segment.
- Capturing a transcript or a chapter title.
- Setting `duck_under_dialogue` or `chapter_title` (no command writes them yet).
- Per-clip gain and mute-region data beyond what is rendered into the audio.

## Decisions

Design choices, each with its reason.

- **Name-derived id stays.** No rename operation exists: the same content under a new name keeps the existing id, and new content under a new name is a new segment. `segment_ref` also holds the content hash, so a later change can relink by content.
- **`schema_version` stays `Literal[1]` with unknown fields refused; a new field is schema 2 on purpose.** Beta has no libraries worth carrying, and a reserved extensions object would hide format changes from older builds. `content_sha256` is now pinned by a golden-hash test, so a field that changes every stored hash fails a test instead of passing unseen.
- **One role and one fader per segment.** Capture puts the difference between the tracks' levels in the audio, and a voice among them makes the whole segment dialogue. Insert maps lanes by that role; a per-lane table is a schema 2 change when capture can write one.
- **No sample rate or channel count in `segment.json`.** Insert probes the copied file anyway to build its source, so declaring them would only add a second truth.
- **Trust is integrity only, with no signature.** Segments move between people as files the user chooses to import; a signature needs a key story that does not exist yet. Insert re-checks the hash on its own copy.
- **`capture.py` moved to `services/document/segment_capture.py`.** It imports engines and the workspace service, and `services/` is where the new Insert code lives.
- **Dedupe compares FLAC bytes and stays that way.** A different ffmpeg build making a new version is harmless, since each version has its own content hash and a `segment_ref` points at one version.
- **A kit names segments, it does not contain them.** The library stays the one home of audio, so editing a segment (a new version) reaches every kit that names it by id, and a pinned `version` is the way to freeze one. A bundle copies the audio in so a kit travels on its own.
- **Kit conflicts mirror segment versions.** There is no overwrite: the same name with other entries is the next version, and `--on-conflict skip` exists for the person who wants their own list kept.
- **One undo step per entry.** A compound `ApplyKit` document command was weighed and left out: it would add a payload, a capability row, share-role tests and generated schemas, and the per-entry steps are each journaled, visible in History and individually undoable.
