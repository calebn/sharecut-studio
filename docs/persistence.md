# Persistence catalog

Durable stores used by ShareCut. **Before adding a new JSON sidecar or SQLite file**, read this catalog, extend an existing store, and register any new store, sidecar, or cache in `contracts/persistent-stores.json` (`tests/test_persistent_store_catalog.py` fails on unlisted stores, and `scripts/export_persistent_stores.py` renders [Store classification](#store-classification)).

## Ownership and locking rules

- **SQLite owner teardown.** Persistent SQLite owners that register `sqlite_connection_finalizer` (session sync, record participants, live comments, uploads, video segments, review approvals, delegated sharing, share identity, and share registry) close their connections when their last owner is collected, using per-connection finalizers that capture only the connection and lock (never the owner) and never commit. Finalizers do not run at interpreter exit because a daemon thread may still hold store locks. Explicit `close()` remains the deterministic teardown path, and tests close connections explicitly (with `contextlib.closing` when committing and closing).
- **File locks.** Lock sidecars (`*.lock`) coordinate processes and store no data. `util/file_locks.py` is the only module that builds a `FileLock` or calls `fcntl.flock` (`tests/test_lock_ownership.py`), and `util/project_state.py` defines the core project lock filenames pinned by `tests/test_lock_sidecar_paths.py`; store-specific locks (`swap.lock`, `shares.json.lock`, `video-landing.lock`, `video-host.lock`, `storage-restore.lock`, `storage-sync.lock`, and `export_marker.py` locks) live in their owning modules.
- **Cross-store lock order.** Acquire locks in order and never reverse: workspace admission, storage sync, storage restore, render lock, storage profile holds, project commit lock, and SQLite write lock.
- **No-write reads.** Read-only metadata and lookup paths (`GET /api/session/meta`, `GET /api/project/meta`, guest `shares.json` lookups, `lookup_report_by_reference`, and `create=False` store opens) never parse the full project or create absent SQLite files or sidecars.

### Workspace admission

Workspace operations enter a same-machine, same-OS-account admission authority under an account-local `workspace-admission-v1/` root (Windows uses `AppData/Local/ShareCut Studio/workspace-admission-v1` under the process token profile, app-container hosts use `~/Library/Application Support/ShareCut Studio/workspace-admission-v1`, and desktop POSIX uses the account-database home `.podcast_mcp/workspace-admission-v1`, independent of `HOME` and `PODCAST_*` overrides) before taking render, project-state, commit, or SQLite locks.

- **Lease and incarnation.** The authority uses persistent OS-backed path gates and a rollback-journal SQLite lease database (`DELETE` journal mode so exclusive ownership drains readers). Loaded workspaces check directory identity (including directory birth time where supported) and incarnation; mounts without birth time keep normal edits and refuse exclusive relocation.
- **Relocation rules.** Cooperating builds under one OS account on one machine are required; older binaries and remote accounts do not participate in admission. Windows refuses network roots and non-NTFS filesystems (`WorkspaceAuthorityError`) and distinguishes cross-volume local NTFS moves (`WorkspaceCrossVolumeError`).
- **Quiescence and crash recovery.** Exclusive moves drain in-process store opens, background workers, watchers, and WebSockets behind one deadline before closing connections and taking `exclusive_relocation` on source and target (never holding `render_lock` or `project_commit_lock` across the rename). Unfinished moves persist intent rows in `workspace-admission-v1/relocations.sqlite` (`util/relocation_intent.py`) and reconcile on Studio startup and before any move (`at_target`, `at_source`, or fail-closed `ambiguous`).
- **Media and transcript invariants.** Raw recordings are immutable, and uncertain `ffprobe` fallbacks never become numeric source or media durations. The authoritative combined transcript lives in `objects/` (referenced by `episode.sharecut`), not in `transcripts/`.

## Inventory

### Store rules and platform limits

- **Project and word objects.** `ProjectWorkspace.mutate` commits `objects/<sha256>` blobs, history snapshots, `history/index.json`, and `episode.sharecut` under `project_commit_lock` (`30 s` timeout raises `project_busy`), running `validate_project_invariants` (`project_invariant_violation`) before touching disk. Unreferenced blobs are swept at most hourly under `project_commit_lock`; unreadable roots, corrupt snapshots, or symlinked `objects/` abort the sweep. Pre-`2.13` upgrades strip retired `transcript_gate`, `transcript_gate_scope`, `off_speaker_mute_regions`, and `retained_bleed_alignments` fields.
- **Transcript context.** `load_transcript_context` layers `transcript_glossary.yaml`, `pipeline.yaml` `analysis.speaker_id`, `show_glossary.yaml`, `transcript_context.yaml`, and `setup.context`. A stored setting applies while the YAML leaf digest (`over`) matches, so later hand edits win; `learned_replacements` and `vocabulary_revision` ignore the digest.
- **Podcast shows and segment libraries.** Show YAML files (`<config>/shows/<id>.yaml`, mode `0600`), segment versions (`<config>/segments/<id>/v<N>/`), and kit versions (`<config>/kits/<id>/v<N>/`) are single-owner locked stores. Unknown top-level show keys are preserved on write (builds up to `0.1.6` refuse them). Segment reads verify every audio SHA-256 (`segment_hash_mismatch`).
- **Storage profiles and BYO buckets.** Bucket keys sit in `<config>/storage-profile-secrets.json` (mode `0600`), never in `episode.sharecut`, feeds, exports, or logs; non-private permissions fail writes (`storage_secrets_not_private`) and read status falls back to Local. Profiles with active `storage-release-holds.json` entries cannot be removed or retargeted unless freed objects are verified at the destination (`--forget-missing` drops only missing folders).
- **Review publication.** POSIX descriptor-pinned staging and quarantine (`artifacts/review/.staging-review-*`, `.failed-review-*`, mode `0700`) require atomic no-replace directory renames and fail with `review_artifacts_not_private` on non-private roots. Review publishing is unavailable on Windows; `stage_version` resolves the mix first so missing or stale mixes report their portable error before the platform refusal. Listen-link frozen versions (`mix.*`, `timeline.json`) are immutable and never pruned; paused live links keep a frozen snapshot under `artifacts/review/paused/<share_id>/`.
- **Render hashes.** Render outputs (`artifacts/tracks/*.wav`, `premix.wav`, `mastered.wav`) publish via sibling temps and drop their `.hash` before replacement. Reading `.hash` without `render.lock` relies on that drop-before-swap contract; `mastered_is_fresh` falls back to the `master.*` settings recorded in `mastered.hash` when callers omit run config, while `premix_stale_vs_mix` compares against `mix_peak_ceiling_db(defaults)`.
- **Public diagnostics reports (relay).** Under `PODCAST_REPORT_STORE`, `reports.sqlite3` and `bundles/<id>.zip` expire and delete after 30 days, while `idempotency_keys` tombstones remain until 37 days (`410 Gone` on replay). Raw `idempotency_key` values are never stored or logged, and the GitHub token stays in the relay environment. Host outbox and submission records follow private-storage checks (`outbox_storage_not_private`) and purge local payload files on settlement.
- **Derived caches.** ASR (`transcripts/*.json`), prosody (`transcripts/prosody/*.json`), waveform pyramids (`.wfpk`), audition play cache (`artifacts/play_cache/*.wav`), resampler locality (`<cache>/resampler_locality.json`), and tunnel status (`<cache>/tunnel/*.json`) are deletable at any time and rebuilt on demand.

### Store classification

<!-- BEGIN generated: persistent-stores (scripts/export_persistent_stores.py) -->

Generated from `contracts/persistent-stores.json`; edit the contract and run
`uv run python scripts/export_persistent_stores.py`. `tests/test_persistent_store_catalog.py` fails
when the source names a store the contract does not list. **Role** is `authoritative` when losing
the store loses a decision or data nothing else holds, and `derived` when it is rebuilt from
other stores. A host log, counter or report queue that nothing rebuilds is `authoritative`.
**Deletable** means deleting it loses no editorial data (a gate resets to pending). The two are
independent: a derived store is always deletable, and an authoritative store is deletable only when
losing it merely resets a gate or proposal, or drops this machine's own records that no editorial
step reads back (preferences, logs, counters, unsent diagnostics reports), never an editorial
decision, a frozen artifact or a record the relay serves to others.
**Duplicate** is `copy_relocated_workspace` with `WORKSPACE_COPY_IGNORE` (`artifacts`, `history`,
`_build`, `.git` at any depth) plus the files in `WORKSPACE_COPY_KEEP` and the de-bleed and gate-fill
file that each track plays (`WORKSPACE_COPY_TRACK_FILES`); **Move** renames the whole folder, so every project path travels
and only the host stores that name a workspace are repointed. The golden-ear scratch copy is a
third copier: a duplicate plus `artifacts/premix.wav` and `premix.hash` (rows marked in
**Notes**). Host paths start with a
root in angle brackets: `<config>`, `<state>`, `<cache>` and `<log>` are the
[Data roots](#data-roots); `<relay>`, `<backup>` and `<tauri-config>` are the relay's, the
registry backup's and the desktop app's own folders.

| Store | Scope | Paths | Owner | Role | Deletable | Duplicate | Move | Notes |
|-------|-------|-------|-------|------|-----------|-----------|------|-------|
| `episode-project` | project | `episode.sharecut` | `project/store.py` | authoritative | no | yes | yes | The editorial source of truth; duplicate rewrites workspace_dir and the name. |
| `transcript-context` | project | `transcript_context.yaml` | `project/transcript_context.py` | authoritative | no | yes | yes | Hand-written episode glossary and transcript settings, at the workspace root; the app reads it and keeps what it sets in episode.sharecut. |
| `show-glossary-layer` | project | `show_glossary.yaml` | `project/transcript_context.py` | authoritative | no | yes | yes | Optional hand-written glossary layer read under transcript_context.yaml; never written by the app. |
| `raw-media` | project | `raw/**` | `services/media/ingest.py` | authoritative | no | yes | yes | Imported recordings and extracted room-tone beds; a folder named history, _build or artifacts anywhere below is dropped on duplicate. |
| `video-segments` | project | `media/video_segments/**` | `services/record/upload_direct.py` | authoritative | no | yes | yes | Guest video segments recorded in the room, including files set aside as .mismatch after a failed hash check. |
| `asr-cache` | project | `transcripts/*.json` | `engines/transcribe.py` | derived | yes | yes | yes | Whisper output and forced-alignment sidecars keyed by audio identity, so a duplicate keeps working cache hits. |
| `prosody-cache` | project | `transcripts/prosody/*.json`<br>`transcripts/prosody/*.lock` | `edits/prosody_profile.py` | derived | yes | yes | yes | Per-track prosody profiles and their writer locks; outside artifacts, so a duplicate copies them. |
| `export-deliverables` | project | `export/*.chapters.json`<br>`export/chapters.json`<br>`export/bounces/**`<br>`export/clips/**`<br>`export/*.wav`<br>`export/*.mp3`<br>`export/*.m4a` | `export/episode.py` | derived | yes | yes | yes | Exported masters, bounces, clips and chapter files the user takes away; rebuilt by exporting again. |
| `export-variants` | project | `export/variants/**` | `services/pipeline/export_variant.py` | derived | yes | yes | yes | Immutable one-off variant bundles (audio, master QC record, receipt) under a content key. |
| `golden-ear-source` | project | `.golden_ear_source.json` | `services/document/golden_ear_workspace.py` | derived | yes | yes | yes | Fingerprint of the source a golden-ear scratch workspace was copied from; present only in that copy. |
| `word-objects` | project | `objects/*` | `project/object_store.py` | authoritative | no | yes | yes | Packed transcript words and combined transcript, named by sha256 and referenced by episode.sharecut and history; a project file without them does not open. |
| `object-sweep-stamp` | project | `artifacts/objects.swept` | `project/object_sweep.py` | derived | yes | no | yes | Modified time of the last hourly sweep of unreferenced objects; holds no data. |
| `project-history` | project | `history/**` | `project/history` | authoritative | no | no | yes | Undo and redo snapshots plus index.json; never copied by a duplicate, so a copy starts with no undo steps. |
| `lock-sidecars` | project | `artifacts/episode.sharecut.lock`<br>`artifacts/render.lock`<br>`artifacts/transcript-cache-*.lock`<br>`artifacts/peaks/.waveform.lock`<br>`artifacts/play_cache/.cache.lock`<br>`artifacts/deliver/.grounded_copy.lock`<br>`artifacts/record_session_summaries.json.lock`<br>`artifacts/review/paused/swap.lock`<br>`artifacts/review/shares.json.lock`<br>`artifacts/record/ingest-*.lock`<br>`artifacts/record/land-*.lock`<br>`artifacts/record/room.lock`<br>`artifacts/record/video-landing.lock`<br>`artifacts/record/video-host.lock` | `util/project_state.py` | derived | yes | no | yes | Cross-process lock files that hold no data; they ride along on Move and are recreated on demand. |
| `export-markers` | project | `artifacts/exporting/*.lock`<br>`artifacts/merging/*.lock`<br>`artifacts/rendering-video/*.lock` | `util/export_marker.py` | derived | yes | no | yes | One lock file per running export, merge or video render so a crash is distinguishable from a live run. |
| `publish-journals` | project | `artifacts/tracks/.*.replace-published.json`<br>`artifacts/.*.replace-published.json` | `util/atomic_render.py` | derived | yes | no | yes | Journal of a multi-file render replacement in flight; removed once the set is published. |
| `align-accept-gate` | project | `artifacts/align_accept_status.json` | `edits/align_accept_status.py` | authoritative | yes | no | yes | An older build's align sign-off, read only while the project holds none; deleting it then resets the gate to pending. |
| `refine-gate` | project | `artifacts/transcript_refine_status.json` | `edits/transcript_refine_status.py` | authoritative | yes | yes | yes | An older build's refine sign-off, read only while the project holds none; deleting it then resets the gate to pending. |
| `shares-json` | project | `artifacts/review/shares.json` | `services/collaboration/share_rows.py` | authoritative | no | no | yes | Per-episode share metadata without tokens or paths; a duplicate holds no working link, and Move rebases the registry rows instead. |
| `session-sync-db` | project | `artifacts/session/sync.db` | `services/session_sync/service.py` | authoritative | no | no | yes | DAW session journal and presence, plus the record-session, upload, guest inbox segment note (record_inbox_segments) and review-approval tables that share this file. |
| `document-log-db` | project | `artifacts/session/document.db` | `services/document_sync/service.py` | authoritative | no | no | yes | Append-only document command journal whose server_seq orders every announced change. |
| `grounded-copy` | project | `artifacts/deliver/grounded_copy.json` | `feed/grounded_copy_store.py` | authoritative | no | yes | yes | Pending, accepted and rejected show-note bullets and clip copy with their grounding issues. |
| `record-session-summaries` | project | `artifacts/record_session_summaries.json` | `services/record/sessions.py` | authoritative | no | no | yes | Per-session takes, consent rosters and landing targets that let recovery links work after a room ends. |
| `record-inbox-view` | project | `artifacts/record/inbox_view.json` | `services/record/inbox/view.py` | derived | yes | no | yes | What the last guest inbox pickup pass left in temporary storage (mode 0600, no names, keys or digests); the next pass rewrites it. No shipped build writes it yet (#5268). |
| `record-room` | project | `artifacts/record/**` | `models/episode.py` | authoritative | no | no | yes | Keeper uploads, guest video that came without a bucket (video_peer_uploads), the host's own camera video as it is recorded (video_host) and chunk staging for a recording room before they land on the timeline. |
| `precorrect-reports` | project | `artifacts/precorrect/reports/**` | `project/precorrect_report.py` | authoritative | no | no | yes | Immutable per-edit precorrect outcomes that command journal and history refer to by id. |
| `held-plans` | project | `artifacts/held_plans/*.json` | `edits/speaker_plans.py` | authoritative | yes | no | yes | Speaker gate, attribute and split plans awaiting host approval, or applied within the last day, named by digest; a day-old unreferenced plan is dropped. |
| `conversation-align` | project | `artifacts/alignment/conversation_align.json` | `edits/align_artifact.py` | derived | yes | no | yes | Last applied or planned clip offsets and bleed-lag evidence from align_tracks. An align accept records this plan's digest, so deleting it voids the accept and export asks to re-run align_tracks and review again. |
| `align-reuse` | project | `artifacts/alignment/reuse.json` | `edits/align_reuse.py` | derived | yes | no | yes | Input key a full align run left, so an unchanged rerun can skip. |
| `clipped-onsets` | project | `artifacts/alignment/onsets.json` | `edits/align_reuse.py` | derived | yes | no | yes | Clipped-onset leads keyed by timeline audio and lanes. |
| `reconcile-reuse` | project | `artifacts/reconcile/reuse.json` | `edits/reconcile_reuse.py` | derived | yes | no | yes | Input key that lets an unchanged reconcile step skip. |
| `precorrect-reuse` | project | `artifacts/precorrect/reuse.json` | `edits/precorrect_reuse.py` | derived | yes | no | yes | Input key that lets an unchanged precorrect step skip. |
| `precorrect-report` | project | `artifacts/transcript_precorrect_report.json` | `edits/transcript_precorrect.py` | derived | yes | no | yes | Latest pipeline precorrect report that refine triage and reuse read back. |
| `gate-fill` | project | `artifacts/gate_fill/**` | `edits/gate_fill_reuse.py` | derived | yes | no | yes | Per-track room-tone fill FLACs and their reuse sidecar. Duplicate takes the file that each track plays. |
| `step-records` | project | `artifacts/transcript_timing.json`<br>`artifacts/track_outputs.json`<br>`artifacts/master_qc.json`<br>`artifacts/export_qc.json` | `pipeline/steps.py` | derived | yes | no | yes | Per-step result records the pipeline writes for later steps and for status. |
| `join-ranker` | project | `artifacts/join_ranker.json` | `edits/join_ranker.py` | derived | yes | no | yes | Trained join-quality ranker; rebuilt from join_labels.jsonl. |
| `join-labels` | project | `artifacts/join_labels.jsonl` | `edits/join_labels.py` | authoritative | no | no | yes | Append-only listener labels the join ranker trains on. |
| `focus-outline` | project | `artifacts/focus_outline.json`<br>`artifacts/focus_outline.md` | `edits/focus.py` | derived | yes | no | yes | Narrative outline from a focus pass, as JSON and as Markdown for reading, kept for review. |
| `speaker-profiles` | project | `artifacts/speaker_profiles/**` | `engines/speaker_id.py` | derived | yes | no | yes | Voiceprint and verdict caches for speaker attribution. |
| `level-profiles` | project | `artifacts/level_profiles/**` | `engines/level_profile.py` | derived | yes | no | yes | Windowed level measurements and source caches. stems/ holds one 8 kHz level profile per stem that a cut check or a reconcile has read whole. |
| `room-tone-pools` | project | `artifacts/room_tone_pools/**` | `engines/room_tone_pool.py` | derived | yes | no | yes | Candidate room-tone pools per track. |
| `track-evidence` | project | `artifacts/track_evidence/**` | `engines/evidence_records.py` | derived | yes | no | yes | Bounded ring of per-track evidence records. |
| `debleed` | project | `artifacts/debleed/**` | `engines/debleed_pipeline.py` | derived | yes | no | yes | De-bleed stems, restored audio, and the pre-room-tone stage kept until the room-tone run. Duplicate takes the file that each track plays. |
| `proxy-media` | project | `artifacts/proxy/**` | `services/media/proxy_media.py` | derived | yes | no | yes | Browser proxy chunks for source media, with each guest's masked chunks, their lossless base and the list of bucket objects under guest/. |
| `proxy-original` | project | `artifacts/proxy-original/**` | `services/media/proxy_original.py` | derived | yes | no | yes | Original-quality proxy artifacts, each with a descriptor.json written last. |
| `video-cache` | project | `artifacts/video/**` | `engines/video_cache.py` | derived | yes | no | yes | Video analysis and render cache with a manifest, and the stat stamp last verified for a camera file (verified.json). |
| `video-export-pieces` | project | `cache/video_chunks/**` | `services/media/_video_piece_cache.py` | derived | yes | yes | yes | Rendered pieces of video exports, kept so that the next export makes only what changed. |
| `waveform-pyramids` | project | `artifacts/peaks/*.wfpk` | `engines/waveform_pyramid.py` | derived | yes | no | yes | Min/max/RMS pyramids whose key hashes the workspace path, so a stale copy would miss anyway. |
| `play-cache` | project | `artifacts/play_cache/*.wav`<br>`artifacts/play_cache/mix_trim_*.json` | `services/document/play_cache.py` | derived | yes | no | yes | Audition and compose output plus mix-trim headroom records. |
| `track-renders` | project | `artifacts/tracks/*.wav`<br>`artifacts/tracks/*.hash` | `pipeline/steps.py` | derived | yes | no | yes | Per-track rendered stems and the hash that says what built each. |
| `premix-render` | project | `artifacts/premix.wav`<br>`artifacts/premix.hash` | `engines/premix_record.py` | derived | yes | no | yes | Rendered premix and its input hash. Golden-ear copies it. |
| `mastered-render` | project | `artifacts/mastered.wav`<br>`artifacts/mastered.hash` | `engines/play_audit.py` | derived | yes | no | yes | Mastered render and its input hash. |
| `export-render-record` | project | `artifacts/export_render.json` | `export/render_record.py` | derived | yes | no | yes | Edit head and file stamps of the last canonical export; never copied with a workspace. |
| `export-held-audio` | project | `artifacts/export_held_audio.json` | `export/held_audio.py` | derived | yes | yes | yes | Which recording spans each exported audio file holds; a guest downloads a file only when its spans are still shared. A duplicated episode takes it along with its `export/` folder. |
| `export-parts` | project | `artifacts/export_parts.json`<br>`artifacts/parts/**` | `export/part_record.py` | derived | yes | no | yes | Record and work folder for exported Parts. |
| `review-versions` | project | `artifacts/review/*/timeline.json`<br>`artifacts/review/*/peaks.json`<br>`artifacts/review/*/mix.*` | `services/collaboration/review_versions.py` | authoritative | no | no | yes | Published review versions: guest timeline snapshot, peaks and mixed audio are immutable and never pruned; deleting one makes pinned Listen links refuse with 409 frozen_review_view_unavailable or review_media_not_found. Versions of the same mix share one mix.wav as hard links where the disk allows it, so a write in place would change them all. |
| `review-paused` | project | `artifacts/review/paused/**` | `services/collaboration/share_pause.py` | authoritative | no | no | yes | Frozen copy taken at pause time and served while a live review link is paused; it cannot be rebuilt, and deleting it makes the paused link fail with 409 paused_review_view_unavailable. |
| `review-staging` | project | `artifacts/review/.staging-review-*/**`<br>`artifacts/review/.failed-review-*/**` | `services/collaboration/review_versions.py` | derived | yes | no | yes | Publication staging and failure quarantine. |
| `studio-host` | project | `artifacts/studio-host.json` | `services/app/studio_host.py` | derived | yes | no | yes | Ephemeral pointer to a running Studio; stale after a Move until the Studio announces again. |
| `storage-sync-ledger` | project | `artifacts/storage/sync-ledger.json` | `services/media/storage_sync.py` | derived | yes | no | yes | Per-original upload state; deleting it only costs a HEAD per file. |
| `import-staging` | project | `artifacts/.uploads/**` | `services/media/import_staging.py` | derived | yes | no | yes | Off-lock staging for media imports; item.json per staged item. |
| `diagnostics-plots` | project | `artifacts/diagnostics/**` | `edits/audio_quality.py` | derived | yes | no | yes | Content-named audition waveform and lane plot PNGs. |
| `share-registry` | host | `<state>/share_registry.sqlite`<br>`<state>/*.bak.sqlite` | `services/collaboration/share_registry.py` | authoritative | no | n/a | n/a | The only store of share tokens; Move rebases project_workspace in all four tables. |
| `share-registry-snapshot` | host | `<backup>/registry.sqlite` | `util/registry_backup.py` | derived | yes | n/a | n/a | Standalone WAL-safe snapshot written by backup-registry. |
| `share-identity` | host | `<state>/share_identity.sqlite` | `services/share_auth/store.py` | authoritative | no | n/a | n/a | Restricted-share principals, ACLs, sessions and passkeys. |
| `recent-projects` | host | `<config>/recent_projects.json` | `services/app/recent_projects.py` | derived | yes | n/a | n/a | Home's recent list; Move forgets the old path and records the new one. |
| `setup-runs` | host | `<config>/setup-runs.json`<br>`<config>/setup-runs.dispatch.lock` | `services/jobs/setup_runs.py` | authoritative | no | n/a | n/a | Queued setup runs with their workspace generation; Move repoints queued rows. |
| `relocation-intents` | host | `<state>/relocations.sqlite` | `util/relocation_intent.py` | authoritative | no | n/a | n/a | Crash-recovery intent row for an in-flight Move. |
| `workspace-admission` | host | `<state>/workspace-admission-v1/**` | `util/workspace_admission.py` | authoritative | no | n/a | n/a | Workspace lease database and gate files that fence Move, duplicate and open. |
| `host-prefs` | host | `<cache>/prefs.yaml`<br>`<cache>/prefs.yaml.lock` | `util/host_prefs.py` | authoritative | yes | n/a | n/a | Machine Whisper model, video-used flag and OpenH264 opt-in state; serialized under prefs.yaml.lock via util/host_prefs.py (used by engines/models/whisper.py and services/media/openh264.py) and fail-closed on corrupt YAML. |
| `podcast-shows` | host | `<config>/shows/*.yaml`<br>`<config>/shows/.*.lock` | `feed/show_store.py` | authoritative | no | n/a | n/a | One YAML per show with channel pins, host roster and episode-number ledger. |
| `segment-library` | host | `<config>/segments/*/v*/segment.json`<br>`<config>/segments/.segments.lock` | `segments/store.py` | authoritative | no | n/a | n/a | Reusable intros, outros and stings with audio and layout. |
| `kit-library` | host | `<config>/kits/*/v*/kit.json`<br>`<config>/kits/.kits.lock` | `segments/kit.py` | authoritative | no | n/a | n/a | Ordered lists of segment ids; names segments, copies none. |
| `storage-profiles` | host | `<config>/storage-profiles.json`<br>`<config>/storage-profile-secrets.json`<br>`<config>/storage-release-holds.json` | `services/media/storage_profiles.py` | authoritative | no | n/a | n/a | Bring-your-own bucket profiles, their secrets (mode 0600) and the project files with freed originals. |
| `guest-inbox` | host | `<config>/guest-inbox/keys.json`<br>`<config>/guest-inbox/capabilities/*.json`<br>`<config>/guest-inbox/*.lock` | `services/record/inbox/keys.py` | authoritative | no | n/a | n/a | Guest inbox keys and capability rows (mode 0600). No shipped build writes them yet (#5268). |
| `relay-config` | host | `<config>/relay.yaml`<br>`<config>/relay_host_id`<br>`<config>/relay_lease.json`<br>`<config>/relay-admin.yaml` | `config/runtime.py` | authoritative | no | n/a | n/a | Relay connection, install id, enrolled lease and relay admin settings. |
| `oauth-clients` | host | `<config>/github-oauth.json`<br>`<config>/google-oauth-client.json` | `services/share_auth/oauth_credentials.py` | authoritative | no | n/a | n/a | Operator-supplied OAuth client files for restricted shares; never committed. |
| `diagnostics-submissions` | host | `<config>/diagnostics_submissions.json`<br>`<config>/.diagnostics_submissions.lock` | `services/support/report_submission.py` | authoritative | yes | n/a | n/a | Pre-POST idempotency keys and receipt fields for diagnostics reports. |
| `diagnostics-outbox` | host | `<config>/diagnostics_outbox/outbox.json`<br>`<config>/diagnostics_outbox/.outbox.lock`<br>`<config>/diagnostics_outbox/payloads/*` | `services/support/diagnostics_outbox.py` | authoritative | yes | n/a | n/a | Opted-in offline diagnostics reports waiting to send; deleting it drops the unsent reports, not any editorial data. |
| `tunnel-status` | host | `<cache>/tunnel/*.json`<br>`<cache>/tunnel/*.lock` | `services/collaboration/tunnel_status.py` | derived | yes | n/a | n/a | Live tunnel phase snapshot per tunnel identity; outlives its tunnel. |
| `resampler-locality-cache` | host | `<cache>/resampler_locality.json` | `engines/ungated_audio.py` | derived | yes | n/a | n/a | Measured resampler warm-up and guard widths per FFmpeg build and rate pair (at most 128 entries); written atomically, and a missing, corrupt or invalid entry is measured again. |
| `model-cache` | host | `<cache>/models/**` | `engines/models/whisper.py` | derived | yes | n/a | n/a | Downloaded ASR and aligner model files with their config, tokenizer and vocabulary. |
| `video-export-pieces-host` | host | `<cache>/video-exports/**` | `services/media/_video_piece_cache.py` | derived | yes | n/a | n/a | The export pieces of projects that a cloud drive syncs. |
| `resampler-locality` | host | `<cache>/resampler_locality.json` | `engines/ungated_audio.py` | derived | yes | n/a | n/a | Calibrated FFmpeg resampler warm-up and guard sample widths keyed by ffmpeg build id and sample-rate pair; rebuilt atomically on miss. |
| `request-audit-log` | host | `<log>/request-audit.jsonl` | `gui/request_audit.py` | authoritative | yes | n/a | n/a | Append-only request audit log in the platform log folder; nothing rebuilds it, and deleting it loses only the host's record of past requests. |
| `approve-window-log` | host | `<log>/approve-windows.jsonl` | `edits/approve_window_log.py` | authoritative | yes | n/a | n/a | Optional per-approval window log for tuning; nothing rebuilds it, and deleting it loses only past tuning records. |
| `report-lookup` | host | `<relay>/reports.sqlite3` | `util/relay_protocol/report_lookup.py` | authoritative | no | n/a | n/a | Relay-side index of submitted diagnostics reports (also written by the relay). |
| `relay-report-bundles` | host | `<relay>/bundles/*.zip`<br>`<relay>/reports.publish.lock` | `src/podcast_relay/reports.py` | authoritative | no | n/a | n/a | Submitted diagnostics report bundles, one per report id, kept until the report expires, and the lock that keeps one publisher per store. Publishing reads the bundle, so a queued report without it retries until it expires and never publishes; a published report's bundle link returns 404. |
| `relay-usage` | host | `<relay>/usage.sqlite` | `src/podcast_relay/usage.py` | authoritative | yes | n/a | n/a | Relay monthly proxied-byte counters; path comes from PODCAST_RELAY_USAGE_DB. Nothing rebuilds them; deleting the file restarts this month's counts, and so lifts this month's caps, once the relay restarts (it also counts in memory). |
| `desktop-cli-offer` | host | `<tauri-config>/cli-tools-prompted-v1` | `gui/desktop/src-tauri/src/main.rs` | derived | yes | n/a | n/a | Marker that the packaged app already showed its one-time CLI install offer; written by Rust only. |

<!-- END generated: persistent-stores -->

## Data roots

A host whose `HostPlatform.can_host_tunnel` is false (iOS, unknown) never writes a Studio tunnel file under the tunnel status directory (`<cache>/tunnel`).

`HostPlatform.data_roots(home)` in `util/host_platform.py` defines the default location of every host-local store; a `PODCAST_*` override still wins. The desktop rows (macOS, Linux, Windows, the generic rows and the fail-closed unknown row) keep the paths named throughout this catalog. The iOS row keeps the same stores inside the app container, which is `HOME`:

| Root | Desktop | iOS |
|------|---------|-----|
| config (`PODCAST_CONFIG_DIR`, `relay.yaml`) | `~/.config/podcast_mcp` | `Library/Application Support/ShareCut` |
| state (share registry, share identity) | `~/.podcast_mcp` | `Library/Application Support/ShareCut/state` |
| cache (`PODCAST_MCP_CACHE`, models, tiles) | `~/.cache/podcast_mcp` | `Library/Caches/ShareCut` |
| new episodes (`PODCAST_WORKSPACE_ROOT`) | `~/ShareCut` | `Documents` |
| exports and support bundles | `~/Downloads` | `Documents/Exports` |
| sidecar and engine logs | `~/Library/Logs/ShareCut Studio`, `~/.local/state/SharecutStudio` | `Library/Logs/ShareCut` |

### Decision: Share tokens stay in private storage

<!-- decision
id: D-tokens-stay-in-private-storage
status: accepted
date: 2026-11-14
decided-by: calebn
evidence:
- #3871: the owner approved, on 2026-11-14 in the project chat, keeping review share tokens out of the Files-visible Documents folder and in private app storage
- The #3810 audit found the registry already under Application Support on iOS, with absolute workspace keys that go stale when the container moves
enforced-by:
- tests/test_host_data_roots.py::test_no_private_root_sits_inside_a_folder_the_person_can_open
- tests/test_share_registry_workspace_keys.py::test_links_survive_the_container_moving
- tests/test_share_registry_workspace_keys.py::test_an_edited_sidecar_cannot_redirect_or_re_arm_a_link
- tests/test_share_registry_workspace_keys.py::test_a_new_sidecar_row_names_no_workspace_and_no_token
- tests/test_ios_sim_proof.py::test_a_registry_or_credential_file_in_documents_fails
- tests/test_share_tokens_at_rest.py::test_a_used_project_and_its_exports_hold_nothing_derived_from_a_link
- tests/test_share_tokens_on_the_wire.py::test_review_guests_receive_nothing_derived_from_each_others_links
- tests/test_share_tokens_on_the_wire.py::test_record_guests_receive_nothing_derived_from_each_others_links
- tests/test_record_ws.py::test_a_removal_with_no_known_link_closes_every_invite
-->

A share token, and the secret that keys recording identities, live only in the share registry and the share identity store under the state root. No state, config, cache or log root sits inside the folder of projects or the exports folder, on any host row. The Files-visible `shares.json` holds no token and no workspace path, and the registry, not the sidecar, decides which folder a token opens. On an app-container host the registry names a project relative to the container, so links survive a reinstall that moves it. The state root is included in device backup by default; excluding it is an open product question. The project folder knows a link only by its share id. The share id is 12 hex characters of a `uuid4` (48 bits), is not a credential, and never authorizes anything: possession of a token is proven only by the registry lookup on each request. Record participants are bound to the share id in `record_participant_leases`, guest client ids are `guest-<share id>-<suffix>` and `rec-<connection id>`, and an unnamed guest is called `Guest`, so no byte of the project folder, the exports folder or the diagnostics bundle holds a token, a prefix or word of one, or a digest of any of those. The lease table and the owner's one-time steps are in [recording-session.md § Participant leases](recording-session.md#participant-leases). The closure invariant is a guard on the model, not an upgrade feature: every removed non-host participant has a lease row, and a removal that cannot be attributed to a link closes the room.

The private-directory walk for the share registry (`util/registry_backup_posix.py`) stops at the row's `trust_root`: nothing above it is checked on iOS, where the ancestors of the container belong to the OS. Every directory from the container down is still checked. Desktop rows have no trust root, so the walk runs to `/` as before.

### Decision: Freeing local space is the user's action, and freed audio comes back by itself

<!-- decision
id: D-free-local-space-on-request
status: accepted
date: 2026-12-18
decided-by: calebn
evidence:
- #6124
- owner, 2026-12-18: "yes to all three", which approved freeing local space
enforced-by:
- tests/test_storage_release.py::test_apply_frees_only_the_verified_files_and_records_them_first
- tests/test_storage_release.py::test_restore_brings_a_freed_file_back_and_clears_the_flag
- tests/test_storage_restore_on_demand.py::test_transcribe_fetches_the_freed_original_before_reading_it
-->

Local originals are removed only when the user asks, and each freed source is recorded. When the audio is needed again it is fetched back and checked against its checksum. Previews stay local.

## When to extend which store

| Need | Prefer |
|------|--------|
| Undoable episode, transcript, clip, or comment edits | `ProjectWorkspace.mutate` to project JSON and history |
| Podcast listing pins, guid, and first export time | `EpisodeProject.feed` via `SetFeedField` and `ClearFeedField` ([podcast-feed.md](podcast-feed.md)) |
| Show facts shared across episodes | `<config>/shows/<id>.yaml` via `feed/show_store.py` ([podcast-feed.md § Shows](podcast-feed.md#shows)) |
| Reusable segments and show kits | `<config>/segments/` via `segments/store.py` and `<config>/kits/` via `segments/kit.py` ([segments.md](segments.md)) |
| Append-only DAW or document commands | `services/session_sync/` (`artifacts/session/document.db` and `sync.db`) |
| Unique public IDs with cooldown and reuse | Share registry (`services/collaboration/share_registry.py`) |
| Per-episode share caps, version binding, general access | `artifacts/review/shares.json` via `ShareService` |
| Record-session roster, consent, takes, chunks, and live comments | Prefixed `SyncStore` tables in `artifacts/session/sync.db` ([recording-session.md](recording-session.md#where-state-lives)) |
| Restricted ACL, sessions, magic links, passkeys, and agent credentials | `services/share_auth/` (`share_identity.sqlite`) |
| Machine-wide host preferences (Whisper model, video-used, OpenH264 state) | `<cache>/prefs.yaml` and `prefs.yaml.lock` via `util/host_prefs.py` |

**Anti-pattern.** Adding an ad-hoc `*.json` index or one-off DB under `~/.podcast_mcp/` or `artifacts/` without updating `contracts/persistent-stores.json` and tests.

## Cross-store consistency and recovery

### Decision: Episode edits share one command path while independent stores keep their locks

<!-- decision
id: D-episode-edit-command-boundary
status: accepted
date: 2026-12-06
decided-by: calebn
evidence:
- #3115 owner answer (comment 7462067621), contract 2 on the boundary between episode and show data.
enforced-by:
- tests/test_capabilities_manifest.py::test_project_gui_row_needs_mcp_and_cli_unless_listed
- tests/test_feed_write.py::test_a_show_value_is_saved_in_the_show_file_not_the_project
-->

Studio, the CLI and MCP must use the same named command for an episode edit
so it has the same effect on history. Show settings, vocabulary, context and
QA records that live outside the episode keep their own locking. A workflow
that spans stores must define how each step recovers from failure.

- Independently locked non-project stores (`ShowStore`, `SegmentStore`, `KitStore`, `DiagnosticsOutboxService`, and `share_registry.sqlite`) keep separate locks. ShareCut does not use distributed transactions across them.
- Episode mutations commit under `project_commit_lock` and append to `artifacts/session/document.db`. Crashes between the project save and the journal append reconcile on next open via `document_sync.last_command`. Damaged `document.db` files are quarantined as `document.db.damaged-<time>` and replaced with `server_seq` continuing above the old sequence (`document_sync/journal_file.py`).
- Record landing compensates races against `episode.sharecut` with `record_land_rollbacks` retries in `sync.db` under `artifacts/record/land-<session_id>.lock` (`120 s` timeout raises `RecordLandingError`). Review publication stages privately and verifies canonical project landing before keeping or quarantining staged media.

### Decision: A media import commits as one undoable edit

<!-- decision
id: D-media-import-single-edit
status: accepted
date: 2026-12-06
decided-by: calebn
evidence:
- #3115 owner answer (comment 7462067621), contract 3 on adding or replacing external media.
enforced-by:
- tests/test_atomic_media_import.py::test_atomic_batch_import_single_multi_and_replace_with_1_step_undo_redo_across_restart
- tests/test_atomic_media_import.py::test_cli_and_mcp_stage_before_commit_and_1_step_undo_redo
-->

Stage and validate copies in the background. Show progress and allow
cancellation before committing. A failed or cancelled import must leave
the originals and the existing timeline intact.

Staged uploads (`artifacts/.uploads/import_<batch_id>/`) run `ffprobe` and SHA-256 checks outside `project_commit_lock`. Invalid or cancelled batches leave `raw/`, `episode.sharecut`, history, and `document.db` untouched. Committed imports claim distinct `raw/` paths and unlink only newly published `raw/` files if `ProjectWorkspace.mutate` fails before commit; crashes after project save reconcile via `journal_saved_command`.

### Decision: The edit journal links to detailed correction reports

<!-- decision
id: D-correction-report-reference
status: accepted
date: 2026-12-06
decided-by: calebn
evidence:
- #3115 owner answer (comment 7462067621), contract 1 on per-word reports and deterministic replay.
enforced-by:
- tests/test_precorrect_report.py::test_recovery_journals_reference_without_reading_or_rerunning_report
- tests/test_precorrect_report.py::test_cli_mcp_and_host_http_read_same_full_report
- tests/test_precorrect_report.py::test_report_unavailable_retry_does_not_rerun_the_edit
-->

Load [per-word details](transcript-precorrect.md#report) on demand in Studio.
The CLI and MCP expose the same result. If the report is unavailable, offer
to retry the read without repeating the edit.

`PrecorrectTranscript` writes its immutable versioned report under `artifacts/precorrect/reports/v1/` before commit and stores only a bounded reference in the project and journal; a missing report file never blocks history replay or edit validity.
