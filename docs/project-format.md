# Episode project format

**Canonical spec:** [episode-format-v2.md](episode-format-v2.md) (version `2.44`. Versions `2.0` through `2.43` open and are saved as `2.44`. The `podcast episode upgrade` command copies those workspaces to new `2.44` ones). Version `2.44` is additive: `setup.context` holds the transcript settings the app set (names and terms, the word list, the expected speaker count), each with a digest of the `transcript_context.yaml` value it was set over, and is left out when empty. Version `2.43` drops `visibility` from project and staged comments. Version `2.42` is additive: the optional `meta.room_tone_extract_bed`, omitted until a choice is saved and after a reset. Version `2.41` is additive: the optional top-level `setup` block holds what the app keeps about the episode beside its edits. `setup.sign_offs.refine` and `setup.sign_offs.align` are the review sign-offs (`status`, `updated_at`, `source`, `notes`, the `fingerprint` of what was reviewed, and for alignment `accepted_drift` and `accepted_plan_digest`). It is left out of the project file when empty and is always in history and saved snapshots, so Undo, Redo and Go back restore it. Version `2.40` is additive: the optional `review.comments[].visibility` (`hosts`, omitted otherwise), also on a staged session's comments, keeps a comment from every share link. Version `2.39` is additive: a camera file (`timeline.cameras[].media[]`) can hold `left_sync`, the sync rows of recordings that left the project, such as a guest's file that is on its way again. Nothing shows by them, each counts again once its recording is back, and the field is left out when there are none. A ripple cut's `editorial.edit_log[].inverse.still_curves` lists the tracks for b-roll sound whose volume curve it left where it was. Version `2.38` is additive: a crop box (`timeline.cameras[].framing`, `timeline.program.shots[].framing` and `timeline.program.overlays[].framing`) can hold `whole` `true`: all of the picture shows in that shape, with black beside it, and the crop next to it stays for later. It is left out when false, so an older show looks as it did. B-roll (`timeline.program.overlays[]`) can hold `sound` (`ref`, the source with its file's own sound, `gain_db`, `volume_set` once someone changed that volume, `fade_in_ms` and `fade_out_ms`, and `moved` for a sound that someone moved by hand, which no longer follows), left out when it is silent, as all b-roll was before. Version `2.37` is additive: a ripple cut's `editorial.edit_log[].inverse.anchors` can hold a `social_clip`, a `shot` or an `overlay`: a saved social clip, a camera shot, or a title, b-roll or still that the cut took away or shortened, so restoring the cut brings it back. A cut made before has none, and its restore leaves them out as it did. Version `2.36` is additive: the optional `sources[].video.sar_num` and `sar_den` are the shape of the file's pixels, such as 4 and 3 for HDV, absent when they are square. A file imported before has no shape stored and counts as square until it is taken out and imported again. Version `2.35` keeps a camera's crops by aspect: `timeline.cameras[].framing` is an object like a shot's, `16:9`, `9:16` and `1:1` to a crop, in place of the one `framing_default`. The step puts the old crop under its own aspect, so a zoom made for upright clips no longer crops the wide show. Version `2.34` is additive: the optional `timeline.program.font` is the font of name titles and captions (`inter`, `nunito`, `source_serif` or `bebas_neue`), absent for `inter`. Version `2.33` is additive: a ripple cut's `editorial.edit_log[].inverse.anchors[]` can hold a `session` beside a `comment` or `chapter`, the place of a recorded session that waits for Accept, so Restore can put it back; a `2.32` build rejects that kind. Version `2.32` is additive: the optional `editorial.edit_log[].inverse.levels[]` of a ripple cut (`SeamLevels`: `track_id`, `parameter`, `points`, `first`, `last`, `level_out`, `level_in`, `after`, `decision_id`) holds the volume points the cut took out, so Restore can put them back; null means the cut was made before volume points moved with their audio. Version `2.31` changes no field: history and saved snapshot files are zlib-compressed, and a `2.30` build refuses the project rather than misread them (see [history.md](history.md#storage-layout)). Version `2.30` stores transcript words as content-addressed blobs under `objects/` (`words_ref`, `archived` runs, a combined `ObjectRef`) and writes the project file compact; see [episode-format-v2.md](episode-format-v2.md). Version `2.29` is additive: `timeline.program.colors` can hold the show's own `text`, `box` and `highlight` colors for name titles and captions, omitted when they are the usual ones (#6045). Version `2.28` is additive: `timeline.program.overlays[]` can hold a lower third's `name`, `subtitle` and `align` and b-roll's `source_start`, omitted when unset (#6045). Version `2.27` is additive: `social.clip_candidates[].author` records who added or proposed the clip, omitted when absent (#6334). Version `2.26` adds `text_source` to each transcript word (`asr`, `person`, `agent`, `auto`, `unknown`), omitted for an ASR word whose confidence is not exactly `1.0`; opening an older file marks every word at confidence exactly `1.0` as `unknown`, history snapshots included, and a build older than `2.26` refuses the file. Version `2.25` is additive: the optional `editorial.edit_decisions[].queued_under` (the `meta.agent_review` setting when an agent queued the item) and `editorial.edit_log[].applied_by` (who applied the edit) are omitted when absent (#3125). Version `2.24` adds the optional `meta.agent_review` (`required` or `off`, omitted when `required`, not in history snapshots, read by the agent gate; the host sets it with the Studio Settings switch or `podcast episode set-agent-review`) and moves an agent's `guest:suggest` edit reason to `agent:suggest` when an older file opens (#3125). Version `2.23` is additive: the optional `sources[].storage.remote` record (`profile`, `key`, `sha256`, `size_bytes`, `verified_at`, `released`) says an original has a verified copy in a bring-your-own bucket and may have been freed locally. It is omitted until something records a copy, holds no credential, and `podcast storage restore-local` reads it. `podcast storage release-local --apply` writes it with `released` true before it deletes the one verified original, and `restore-local` sets `released` back to false after a verified restore; undo, redo and snapshot restores keep the project's current record (#6124). Release can add `mode`, `sha256` and `size_bytes` to a source that had no `storage` block; history treats a `storage` block holding only those with `mode` `copy` and a `remote` record as the same state as no block, and on a source without `video` ignores the `sha256` and `size_bytes` beside a `remote` record, so a release is never an undo step (a block with those fields and no `remote` is a real state of its own), while a change to `quick_fp`, `bookmark` or another mode still is. Version `2.21` is additive: the optional top-level `storage` block (`mode`, `target`, `workspace_id`, `byo_profile`) records where the user wants the project's media kept, and a project without it is Local. Version `2.20` added `editorial.edit_decisions[].command_proposal`, written only for a held agent command (#3125). Version `2.22` is additive (`timeline.cameras`, `timeline.program` and `sources[].video`, each omitted until a project has video, and `sources[].storage`, #6030). Attached audio records `storage.quick_fp` (mode `copy`) on its source, with or without video and with no format bump. `program.shots[]` is stored as `id`, `s`, `e`, `c` with defaults left out, and a shot's `e` is left out when it equals the next shot's `s`. The three-way project merge reads each shot with its `end` written out, so a shot's end never depends on its neighbour while two writers merge. A camera is Unsynced for a lead source when it has no media or any of its media lacks a usable sync row for that source (`Camera.unsynced_for`); the director never picks an Unsynced camera, and a camera never counts as synced on the strength of one good chapter. A build older than `2.22` refuses a file this build saved with the coded error `project_version_newer`, even when it holds no video.

Primary file: `episode.sharecut` in the episode workspace directory.

The file is the same version `2.44` JSON document. `EPISODE_PROJECT_FILENAME` (`src/podcast_mcp/models/episode.py`, mirrored in `gui/web/src/utils/projectFile.ts`) is the source for engine code. The previous name `episode.project.json` is not read as a project. Studio adopts it at the first real open: opening a project (Home, `--project`, MCP, the GUI open and pick routes, a share guest's open, `podcast gui`, `podcast tunnel`) renames `episode.project.json` to `episode.sharecut` in place (same bytes, logged once) before the first read. Discovery and polls never rename: the Studio hand-off lookup, the meta polls, Recents listing and the handoff ping only map the old name to `episode.sharecut`. Recents list an entry stored under the old name as `episode.sharecut` once that file exists in its folder, merged with an existing `episode.sharecut` entry (the newer `opened_at` wins), and they write nothing while listing; an entry whose folder still holds only the old file is listed under the old name and opens normally. Copy and relocate operations (golden-ear, workspace relocation) adopt the source first, so the source folder is renamed before it is copied. The rename is one-way: an older build can no longer open the folder. When both files exist, `episode.sharecut` is used and the old file is left alone. If the old file is newer, Studio logs a warning (once per file per process), because an older build saved after the rename and those edits are not loaded; copy them over by hand if you need them. On Windows, a rename refused because another program briefly holds the file (an antivirus or indexer sharing violation) is retried for up to 2 s. If the rename still fails (a read-only folder, for example, which on Windows can look like a sharing violation and so fails after that 2 s), the open returns the coded error `project_old_filename` and the file must be renamed by hand; a share guest's open that cannot rename finds the project missing (`project_not_found`) instead.

Studio's Open and Pick actions reject a resolved project path that cannot be
represented as UTF-8 before trying the rename. Rename the workspace folder to
a UTF-8 name and open it again.

**Objects folder.** Version 2.30 keeps transcript words in `objects/` beside `episode.sharecut`. The commit sweep (see [persistence.md](persistence.md)) treats `episode.sharecut`, any other `.sharecut` file beside it (such as the conflicted copy that a synced folder makes), the snapshots in `history/index.json` and `history/saved/` as roots, and deletes any other blob older than an hour. While a second project file is there, no history snapshot is swept. Studio opens only `episode.sharecut`, **Duplicate** leaves the second file out of the copy, and `podcast doctor --project` warns about it and says how to open that version. A copy of the project file without its own `objects/` folder is unsupported: copy the whole workspace folder (`copy_relocated_workspace` and `podcast episode upgrade` carry `objects/`).

## Layout

```
my_episode/
├── episode.sharecut
├── objects/             # Transcript words, named by sha256 (required with the project file)
├── raw/                 # Source recordings (never overwritten)
├── transcripts/         # ASR and prosody caches
├── history/             # Undo/redo snapshots (editable state only)
├── artifacts/           # Renders, waveform pyramids (peaks/*.wfpk), pipeline logs
└── export/              # Final audio (WAV + configured formats), SRT, MD
```

### Decision: A project is the project file plus its objects folder

<!-- decision
id: D-project-file-plus-objects
status: accepted
date: 2026-12-21
decided-by: calebn
evidence:
- PR 6537 owner approved, by reaction, going ahead after being told the file copied alone would not open
manual-review: Reviewers of project format, copy, move and archive changes check that objects/ travels with the file
-->

A project is episode.sharecut together with its objects/ folder. The file copied on its own does not open.

## Key entities

- **tracks** — Logical lanes (`host`, `guest_1`, `music_bed`, `intro`, …)
- **clips** — Timeline placements. A clip an Insert made from a saved segment carries `segment_ref` (`segment_id`, `version`, `content_sha256`), absent on every other clip; see [segments.md](segments.md#insert). An `own_lane` insert also stores `placement` in `history.entries[].params` and `document_sync.last_command.payload`, both free-form dicts: no shape change, no version bump, and a `ripple` insert omits the key so its bytes are unchanged (decision and replay limit in [segments.md](segments.md#insert)). Clip models ignore unknown fields, so an older build that opens such a project drops `segment_ref` on its next save, without an error. That field shipped inside `2.0`, before the version bump to `2.1`.
- **edit_decisions** — Non-destructive cuts (remove ranges with crossfade ms; a pending padded cut also keeps `bound_pad`, the room tone it plays)
- **automation_envelopes** — Volume keyframes per track
- **processing_chains** — FFmpeg effect params per track
- **pipeline_runs** — Step execution history
- **history** — Undo/redo cursor and snapshot index (see [history.md](history.md))
- **storage** — Optional. The mode the user asked for (`local`, `hybrid`, `vault`), its target (`hosted` or `byo`), and the workspace or bring-your-own profile name it uses. It holds no credential: an unknown key is refused. It is an intent, not an entitlement: the mode a project runs in is the lesser of this and what the account allows, computed on read and never written back (`models/storage.py`). A mode change does not undo and is not in history snapshots. `podcast storage set-mode local` removes the block rather than writing a default one. An agent's `storage_set_mode_tool` with `apply=true` is refused.

Schema: [schemas/episode.project.schema.json](../schemas/episode.project.schema.json)

## Compatibility boundary

Before the first beta tester build ships, format changes need no migration.
After that delivery, every structural persisted-shape change requires a project
version bump and a tested, one-shot CLI upgrade of every older released fixture.
This includes additive fields and history-only changes. A version bump without
a shape change also requires the upgrade tests. A file saved by a shipped build
must still open: `load_project` moves a known older document to the current
version in memory with the shared `STEPS` table (`models/project_format.py`) and
leaves the file as it was until the next normal save. A newer or unknown version
fails with the coded errors `project_version_newer` (update the app) and
`project_version_unsupported` (open it with the version that saved it, or restore
a backup). The studio's HTTP routes answer both as a 400 with that code and the
same sentence; `POST /api/project/open` and the CLI's open paths use the error's sentence too, and `podcast episode upgrade` has its own.

`scripts/project_compat.py` owns the developer guard. Its generated
`schemas/episode.project.shape.lock.json` records both validation and serialization
schemas, defaults, aliases, constraints, and model unknown-field policies.
Concrete snapshot sections come from the current episode models because
`ProjectStateSnapshot` alone has broad dictionary fields. The guard checks the
snapshot extractor's field coverage. It omits schema titles, descriptions,
examples, and comments. Persisted fields with those names and literal defaults
remain in the lock. The public schema version, model default, and runtime
supported version must agree.

The release ledger is `tests/fixtures/project_compat/releases.json`. It lists
`v0-1-2`, the 0.1.2 build at project version `2.0`, which the guard upgrades to
the current version. An empty ledger means no released-format compatibility has
been tested.
The development workspace is generated coverage of today's format, with a tiny
raw WAV stub. It is never a released fixture or evidence of historical support.
`development-video` is a second generated workspace that holds cameras, a
Program (its output at 30000/1001 fps, stored, never recomputed after a cut) and camera sources whose files are text placeholders, not media. The
guard replays both. `develop-2-20` is a capture from an unmodified develop
checkout at format `2.20`, not a product release, and the guard upgrades it
through `podcast episode upgrade`.

After the first capture, the trusted Git base protects each ledger entry, its
producer metadata, and the complete frozen file inventory. A PR cannot clear the
ledger, remove frozen files, or refresh a released version's lock to bypass the
rule. A newly captured release using the current version must also match the
current shape, including when the base ledger was empty. Missing or unreadable
Git base objects fail the guard. Initial adoption permits a base with neither
lock nor ledger.

### Decision: Shipped formats open through a migration, with no other compatibility code

<!-- decision
id: D-format-migration-only
status: accepted
date: 2026-11-11
decided-by: calebn
evidence:
- #3742 owner: "Yes to all 3 items", including upgrading an older project when it is opened
- PR 6537 planning, 2026-12-21: owner wants migration on load instead of backwards-compatibility code
enforced-by:
- tests/test_project_format.py::test_a_2_0_document_opens_in_memory_and_is_written_as_2_1_only_by_a_save
- tests/test_project_compat.py::test_guard_fails_when_a_released_version_loses_its_migration_step
-->

A format that a shipped build wrote always opens through a migration that upgrades it on load, checked in CI, and no other backward-compatibility code is kept. load_project upgrades in memory and the next save writes the file, after which an older build may not open it.

## Check or refresh the lock

Use the PR target branch as the trusted base. Before the first delivery, refresh
the lock after a format edit:

```bash
uv run python scripts/project_compat.py lock --base "origin/$(python3 scripts/branches.py base)"
uv run python scripts/project_compat.py check --base "origin/$(python3 scripts/branches.py base)"
uv run pytest -q --no-cov tests/test_project_compat.py
```

The updater applies the same release policy and replay checks as CI before it
writes. After a release, update the supported version, model default, and public
schema version together. Add the real upgrade command and migration-specific
expected-value tests in the same change as the first break.

The guard validates original canonical/index/current-snapshot agreement before
history adoption can repair it. It validates every indexed snapshot, including
the redo side, and every retained snapshot file outside the index. Each snapshot
is applied to a fresh project copy and saved again. The guard checks all raw
fields, including explicit null and empty values, and the render completion
marker. It also exercises history navigation, undo, and redo through current
runtime readers and writers. Source media remains unchanged.

Existing development project fixtures outside `project_compat` supply only
project save/load checks. Their historical `history: null` value is normalized
to the current empty history for that check. In particular, `ami_bleed_60s`
references three snapshots that are absent from its fixture. It provides no
history compatibility evidence. Complete history is mandatory in the dedicated
corpus; missing files there fail.

## Capture a tester build

Capture a miniature workspace saved by the actual build before delivery. Include
populated editable sections, at least one undo and one redo state, all retained
snapshots, and small source files under `raw/`. Stop edits before capture. Use
non-sensitive source material. Do not fabricate a fixture for an older version
or recreate saved JSON with current models.

Run the capture from the unchanged checkout that produced the build. Its lock
must already be committed and match its runtime models. Record the actual build
identifier or receipt in `--build`, the full producer commit in `--source-commit`,
and the capture time in `--captured-at`:

```bash
uv run python scripts/freeze_project_fixture.py \
	--source /path/to/saved-miniature \
	--id beta-first-tester \
	--build 'actual installer identifier and build receipt' \
	--source-commit "$(git rev-parse HEAD)" \
	--captured-at 'actual UTC capture time'
```

The script copies saved project, history, and raw bytes unchanged. It adds the
producer's shape lock and hashes every file in the frozen directory. It rejects
symlinks and external snapshot references. Copy failures leave no published
fixture. Review and commit the capture and ledger before delivering the build.
The script verifies the producer checkout and records the supplied build receipt;
it cannot attest that a private installer was delivered. Follow the
[tester-delivery checklist](desktop-packaging.md#freeze-the-project-format-before-tester-delivery).

## Upgrade after a real format break

`podcast episode upgrade` upgrades workspaces from any version in the `STEPS` table (`models/project_format.py`, `2.0` through `2.43`) to the current one, `2.44`. [episode-format-v2.md](episode-format-v2.md#version-policy) says what each version added. The guard invokes this fixed command for every released fixture
older than the current version:

```bash
python -m podcast_mcp.cli.main --no-progress episode upgrade \
	--project /path/to/old/episode.sharecut \
	--output /path/to/new-workspace
```

`--project` names a file called `episode.sharecut`. `--output` names a new workspace directory. The command
must publish its current `episode.sharecut`, history index, every retained upgraded snapshot, and
unchanged raw media there. It must leave the source unchanged. The guard first
requires ordinary loading to leave the source file unchanged (it opens a known older
version in memory, or refuses it with `project_version_unsupported`). A missing command,
nonzero exit, absent output, discarded history, changed media, or failed current
replay fails CI. History cursor, entry order, ids, labels, timestamps, operations,
params, and snapshot references must survive; additive index fields are allowed.
An intentional renamed history field needs explicit semantic proof in that
migration change.

Read old JSON directly in a future upgrader. Do not open it through
`ProjectWorkspace` or a normal mutation. Its locking must preserve the existing
in-process then file-lock order; the current commit lock requires a current
`EpisodeProject`. Add a path-based entry only when that real command needs it.

A schema lock and finite fixtures cannot prove semantic compatibility. Validators,
default factories, path behavior, and meaning can change without a schema diff.
Review those changes and add migration-specific expected-value assertions.
Synthetic guard tests prove enforcement plumbing, never a historical upgrade.
