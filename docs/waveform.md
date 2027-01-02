# Waveform peak pyramids (`.wfpk`)

A **peak pyramid** is a multi-resolution min/max/RMS summary of one media file.
The DAW viewer draws waveforms from it at any zoom without decoding audio.
The engine lives in
[`engines/waveform_pyramid.py`](../src/podcast_mcp/engines/waveform_pyramid.py),
and its knobs live in the `waveform` block of
[`contracts/timeline-zoom.json`](../contracts/timeline-zoom.json).

> **Status:** the engine (format, build, decode, I/O and job pool), the
> HTTP API (status, tiles, PCM windows; host and guest), the client data
> layer, the raster worker and the timeline renderer (§ Client) are in place.
> Pyramids are the only waveform format. `gc_pyramids` deletes week-old
> orphan `.wfpk` files.
> Zoom clamps to `effectiveMaxZoomPxPerSec(sessionSec)` (§ Deep zoom).

## Contract knobs

`contracts/timeline-zoom.json` → `waveform` is read by Python through
`util/contracts.py` and mirrored in the generated
`gui/web/src/utils/timelineZoom.generated.ts` (`uv run python scripts/export_timeline_zoom.py`;
CI's `frontend-suite` job runs it with `--check`).

| Key | Value | Used by |
| --- | --- | --- |
| `format_version` | 1 | File header, pyramid key |
| `base_samples_per_bin` | 64 | Level 0 frames per bin (`base_spp`) |
| `level_factor` | 4 | Each level has `factor`× the frames per bin of the level below |
| `bins_per_data_tile` | 4096 | Tile size; levels are added while a level has more bins than this |
| `max_tiles_per_request` | 16 | Tile request cap |
| `pcm_block_frames` | 65536 | Host deep-zoom PCM block size |
| `render_tile_css_px`, `overscan_css_px`, `paint_dpr_cap`, `min_clip_css_px`, `line_mode_max_samples_per_px` | 512, 512, 2, 6, 4 | Client rendering |
| `quiet_amp`, `quiet_min_duration_sec`, `quiet_wash_min_zoom_px_per_sec` | 0.04, 0.12, 8 | Quiet wash |
| `log_floor_db`, `coarse_column_sec`, `coarse_peak_alpha` | −54, 0.05, 0.35 | Display scale and coarse-zoom peak dimming (client only) |

`max_content_px` (15,000,000) at the top level caps timeline content width;
`min_viewport_span_sec` (0.001) is the shortest presence viewport span, and
`snap_tick_decimals` (6, 1 µs) is the precision snap ticks round to, both read
by Python and the GUI. The
generated TS exports `effectiveMaxZoomPxPerSec(sessionSec) =
min(MAX_ZOOM_PX_PER_SEC, MAX_CONTENT_PX / max(sessionSec, 1))` and
`paintDpr(dpr) = clamp(round(dpr·8)/8, 1, PAINT_DPR_CAP)`, so `512·paintDpr` is
always an integer. `paintDpr` is client-only: `paint_dpr_cap` has no Python getter
and reaches TS as `PAINT_DPR_CAP` via `scripts/export_timeline_zoom.py`; the same
is true of `log_floor_db`, `coarse_column_sec` and `coarse_peak_alpha`
(`WAVEFORM_LOG_FLOOR_DB`, `COARSE_COLUMN_SEC`, `COARSE_PEAK_ALPHA`). Python
reads only the keys it needs, through
`util/timeline_zoom.py` getters (`waveform_format_version()`,
`base_samples_per_bin()`, `level_factor()`, `bins_per_data_tile()`,
`max_tiles_per_request()`, `pcm_block_frames()`). `max_tiles_per_request()` is
for the tile route that a later part of #429 adds.

## Format

All integers are little-endian. A file is a header, a level table, then the
level data.

**Header** (64 bytes, `struct` `<4sHHIIQIHHIHH24x`):

| Offset | Type | Field | Value |
| --- | --- | --- | --- |
| 0 | `char[4]` | magic | `"WFPK"` |
| 4 | `u16` | version | 1 |
| 6 | `u16` | header_bytes | `64 + 16·L` (header plus level table) |
| 8 | `u32` | sample_rate | Decoded sample rate |
| 12 | `u32` | channels | Decoded channel count |
| 16 | `u64` | total_frames | Frames in the media |
| 24 | `u32` | base_spp | Frames per bin at level 0 (64) |
| 28 | `u16` | level_factor | 4 |
| 30 | `u16` | level_count | `L` |
| 32 | `u32` | bins_per_tile | 4096 |
| 36 | `u16` | bin_bytes | 6 |
| 38 | `u16` | flags | 0 |
| 40 | — | reserved | 24 zero bytes |

**Level table:** `L` entries of `{u32 spp, u32 bins, u64 data_offset}` (16 bytes each).

**Data:** the levels are stored one after another. Each bin is
`i16 min, i16 max, i16 rms` (6 bytes). `min`/`max` are in ±32767, and `rms`
is in 0..32767.

**Levels:** level ℓ has `spp = base_spp · factor^ℓ` and
`bins = ceil(total_frames / spp)`. Bin `i` covers frames
`[i·spp, min((i+1)·spp, total_frames))`, so only the last bin can be short.
Levels are added while the coarsest level has more than `bins_per_tile` bins.
Empty media has one level with 0 bins.

**Determinism:** the file holds no timestamps or paths. The same input gives
the same bytes.

`read_meta(path)` rejects a file with bad magic, an unsupported version, a
wrong `bin_bytes`, a `header_bytes` that disagrees with `level_count`, bad
header fields, a truncated header or table, `spp` that does not increase per
level or whose level 0 value is not `base_spp`, a bin count that disagrees with
`total_frames`, or level data outside the file. `read_bins(path, meta, level,
start_bin, count)` reads raw bins with one seek and one read, clipped at the
end of the level.

## Build

`spool_levels(chunks, *, sample_rate, channels, spool_dir)`
(`engines/waveform_levels.py`) is pure numpy. It takes an iterable of float32
`(frames, channels)` chunks and returns a `LevelSpool`: every level's int16
`(bins, 3)` bins, each level in its own spool file.

1. **Level 0:** it cuts 64-frame slices and carries the remainder into the
   next chunk. Per bin it computes the min and max over frames×channels, and
   `sumsq` in float64 over every sample. The sample count per bin is
   `64·channels`, except for the tail bin. NaN input counts as 0.
2. **Coarser levels:** level-0 statistics are folded in batches while the media
   decodes. Each level folds `level_factor` bins at a time and keeps the
   remainder for the next batch; only the last group is padded, with neutral
   values (`+inf`, `−inf`, `0`). A level starts once the one below holds more
   than `bins_per_tile` bins.
3. **Quantize:** `min = floor(mn·32767)`, `max = ceil(mx·32767)` and
   `rms = round(sqrt(sumsq/count)·32767)`. Min and max are clipped to ±32767,
   and RMS to 0..32767. Rounding goes outward, so the envelope never
   under-reports the decoded samples.

Build memory does not grow with the media length. A spool stays in memory up to
1 MiB and then moves to a temp file in the peaks directory (never the
system temp directory, which is often RAM). Until the build ends, a long file
needs disk space for both the spools and the output, about twice the output
size.

`write_pyramid(out, spool, sample_rate=…)` copies the spools behind the header
into a unique sibling temp file
(`.{name}.XXXX.tmp`), fsyncs it, moves it into place with `os.replace`, then
fsyncs the directory. An existing `out` is replaced: pyramids are
content-addressed, so a valid file gets identical bytes and a corrupt one is
repaired.

`write_synthetic_pyramid(out, *, sample_rate, total_frames, seed, silent=False)`
writes a deterministic, mono, speech-like pyramid without decoding: phrases
alternate with pauses. It uses the same level reduction. Large-project
fixtures use it.

### Decode

`decode_media(path)` returns `(sample_rate, channels, chunks)`, with chunks of
1,048,576 frames. Each chunk read loops until the chunk is full or the input
hits EOF.

- **WAV fast path:** stdlib `wave` reads uncompressed integer PCM of 8, 16, 24
  or 32 bits. Samples are scaled by `2^(bits−1)`; 8-bit samples are unsigned
  (`(v−128)/128`), and 24-bit samples are sign-extended. The shared
  `util/wav_pcm.py` decoder normalizes complete frames in float64 and returns
  float32 to the waveform reader or float64 to alignment.
  The header's data size must fit the file; a WAV that declares 0, `0xFFFFFFFF`
  or more bytes than it holds (streamed or truncated) goes to the ffmpeg path
  instead. An empty `data` chunk followed only by known RIFF metadata chunks
  (`LIST`, `id3 `, `ID3 `, `JUNK`, `bext`, `iXML`, `cue `, `smpl`, `PAD `) is still
  read on the fast path. Unknown printable chunk IDs take the ffmpeg path.
- **ffmpeg fallback:** anything `wave` rejects (float WAVs, an
  EXTENSIBLE WAV whose sub-format is not integer PCM, compressed media) streams through
  `FFmpegEngine.stream_pcm_f32`. That method probes with
  `probe(path, untrusted=True)`, then runs ffmpeg with the same
  `-protocol_whitelist file,crypto,data`, `-threads 1`, `-f f32le -ac <ch>
  -ar <sr> pipe:1`. A 600 s watchdog (a caller may pass a shorter `timeout_sec`) kills a stuck process. It is armed only while waiting on
  ffmpeg for each chunk, so time the consumer spends between chunks never
  counts, and a long episode decodes as long as ffmpeg keeps producing output.
  Each chunk's watchdog carries its own generation, so a timer that fires after
  its chunk's read (and, at end of input, the wait for ffmpeg's exit) has
  finished is ignored, even once the next chunk has armed a new one. Only a
  timer that fires at the deadline, just as a full read returns, can still
  kill ffmpeg; the next read then reports the watchdog kill.
  Closing the generator kills ffmpeg too. A non-zero exit raises with the last
  2 KB of ffmpeg's stderr and says whether the watchdog fired. Because the command
  passes `-ac <ch>`, ffmpeg remaps inputs with more than two channels whose
  layout is not its default for that count; mono and stereo are unchanged.
  A complete whole-file decode compares ffmpeg's final output timestamp with
  a declared positive audio-stream duration when ffprobe reports one audio
  stream and no bitrate estimate. `asetpts=PTS-STARTPTS` resets that stream's
  origin before the check, so an audio offset relative to video cannot hide
  a short decode. Timestamp gaps remain, and the emitted PCM stays packed
  with no inserted silence. A successful ffmpeg exit that ends more than
  0.25 s short fails the build before publication. The allowance covers
  observed MP3 encoder padding at 8 kHz (0.152 s). Missing or malformed final
  progress evidence also fails. Progress shares the decoder's existing stderr
  temporary file, and the check reads only its last 2 KB.
  `AudioProbe.duration_sec` is the first audio stream's length from its first
  sample (a longer video track does not count, and neither does a late audio start,
  which `AudioProbe.audio_start_sec` carries); the audio stream's own duration is
  carried separately for this check. An ffprobe
  bitrate estimate, multiple audio streams, a failed packet scan, or a missing audio-stream duration
  makes the comparison uncertain, so those decodes are accepted on successful
  ffmpeg exit. The check detects short tails, but does not detect interior damage
  when decoding still reaches the declared endpoint. Window and mono decode
  do not use this whole-file check.

`read_pcm_minmax(path, start_frame, frames)` returns int16 `(n, 2)` per-frame
min/max across channels, for host deep zoom. `n` is clipped at the end of the
media. NaN samples count as 0 and ±inf as ±1, as in `spool_levels`, so a NaN in one
channel never hides another channel's peak. `frames` is capped at 4 × `pcm_block_frames` (262,144); a larger
window raises `ValueError`. WAVs use a bounded `setpos`/`readframes`. Other media use
`FFmpegEngine.decode_window_f32`, which seeks through `MediaSeek` (so an `.m4a`
window starts on `start_frame`, as in a full decode), stops reading
at exactly `frames` frames, and has a 30 s watchdog. `-frames:a` is not used,
because ffmpeg counts it in decoder packets, not samples. `probe_pcm_source(path)`
says which path a file takes (`needs_decode`); passing it back as
`read_pcm_minmax(..., source=)` parses the WAV header once (the service bounds
only the ffmpeg path).

### Keys, files and jobs

- **Key:** `media_key(rel_posix, size, mtime_ns)` is
  `sha256("{format_version}|{build_revision}|{rel}|{size}|{mtime_ns}[|a0]")[:20]`, where `rel`
  is the workspace-relative POSIX path and `|a0` is added for media with several audio
  streams (#2110). A change to any keyed attribute gives a
  new key. Build revision 2 invalidates earlier pyramids
  that could contain a short decode while keeping `.wfpk` format version 1.
  Device and inode (`file_revision`) are left out
  on purpose, so the key survives a copied or restored workspace.
- **File:** `pyramid_path(peaks_dir, slug, key)` is
  `artifacts/peaks/{slug}.{key}.wfpk`, resolved with `resolve_within`.
  `ref_slug(kind, id)` is `{kind}-{id}` for ids matching `SAFE_TRACK_ID`, and
  otherwise `{kind}-h{sha1(id)[:12]}`. The hash, rather than `slug_track_id`, keeps
  distinct ids from colliding.
- **Reuse:** before a build, `reuse_existing_pyramid` hard-links any
  `*.{key}.wfpk` that passes `read_meta` to the new name, or copies it when
  linking fails. An existing target that fails `read_meta` is never deleted: a
  valid candidate is copied over it, or the caller's rebuild replaces it, both
  through an atomic `os.replace`, so a valid file that another build publishes
  meanwhile is never removed. A corrupt candidate is skipped. Reuse,
  publication, corruption cleanup, pruning, and GC share the directory lock
  `artifacts/peaks/.waveform.lock` across threads and processes; PCM decoding
  runs outside it. A build rechecks reuse before publishing after its decode.
- **Prune:** when a fresh ref lookup confirms the completing key is current,
  `prune_ref_pyramids` keeps that key plus the
  newest other key for the slug, and deletes `.tmp` files older than one day.
  Production callers supply a fresh current-media-key callback. An older job
  that finishes after the media changes skips pruning; a direct build without
  current-key authority also skips it. File mtime does not decide which key is
  current, including when a result was hard-linked from another ref.
- **Jobs:** `schedule_pyramid_build(ref, key, audio, out)` queues a build on a
  two-worker pool (`waveform` threads). It dedupes pending output paths,
  and it refuses a key whose build into that `peaks/` folder failed in this
  process while the retry window is open (another project holding the same file
  has its own), then retries it, because failures can be transient
  (a missing or damaged audio-tool pair, a full disk, a watchdog kill). The window
  starts at `FAILED_RETRY_SEC` (300 s) and doubles with each consecutive
  failure of the key, up to `FAILED_RETRY_MAX_SEC` (1 h), so media that never
  decodes stops costing a decode every few minutes. If the previous retry
  deadline passed by more than its window, the next failure starts again at
  300 s. A key's first failure is
  logged at WARNING and repeats at DEBUG; a successful build forgets the key. Failed-key memory is an LRU of 4,096 keys; changed media
  gets a new key and is retried at once. A job
  leaves the pending set only after `os.replace`, so a key that is not pending
  either has its file or is marked failed until its retry window ends (#421).
  A project build holds workspace admission when queued and while it reads
  media and publishes the pyramid. A cancelled queued build releases admission
  and clears its pending entry without opening the media.
  - `pyramid_build_pending(out)` and `pyramid_build_failed(peaks_dir, key)`
    report job state.
  - `wait_pyramid_jobs()` blocks until builds finish. It is used by tests and
    at `atexit`.
  - `build_pyramid(...)` is the synchronous build. It runs inside
    `progress_task("waveform.build", …)`.

## Media refs and status

A **media ref** names one media file the viewer draws
([`engines/waveform_media.py`](../src/podcast_mcp/engines/waveform_media.py)):

| Ref | Source | Listed when | Kind |
| --- | --- | --- | --- |
| `track:<id>` | `track.media` | The track has media | `raw` |
| `source:<id>` | `project.sources[]`, resolved like `engines/clip_sources.resolve_clip_audio_path` | At least one clip references it | `raw` |
| `stem:<id>` | `artifacts/tracks/<id>.wav` | `stem_is_fresh(project, id)`; ids must match `SAFE_TRACK_ID` | `stem` |

Paths stay under the workspace (`resolve_under_workspace` / `resolve_within`);
a ref whose path escapes is skipped. A cross-lane clip that pins another lane's
file through `source_id` gets its own `source:` ref, whose key matches the
`track:` ref of the same file, so its pyramid is hard-linked instead of rebuilt.

A raw ref whose original **Free up space** deleted stays `ready` while its
pyramid is on disk: `media_index` rebuilds the key from the size and mtime in the
storage sync ledger, so tiles are served to the host and to share guests without
the file. A PCM window needs the file and answers 404, so deep zoom keeps the
finest pyramid level.

[`services/media/waveform.py`](../src/podcast_mcp/services/media/waveform.py) adds:

- **`media_index(project_path)`:** the refs of one project, cached in an LRU
  of 16 keyed by the project JSON's `file_revision`. Each entry also stores a
  stat signature (size and mtime, or missing) of the files that decide
  availability without touching the project JSON: each track's media, each
  clip-referenced source, and each track's stem WAV and `.hash` sidecar
  (`media_watch_paths`, derived from the same ref walk as
  `collect_media_refs`). A hit whose signature changed is re-parsed, so media
  that appears later or a re-rendered stem shows up on the next call. A parse
  is cached only when the revision is the same before and after it. Keys are
  recomputed with `stat()` on every call, so media edits that do not touch the
  project JSON still change the key.
- **`waveform_status(project_path, kind)`:** returns `WaveformStatusResult` from
  `services/media/results.py`. Its media entries form a discriminated union of
  `ReadyWaveformEntry`, `GeneratingWaveformEntry`, and `UnavailableWaveformEntry`.
  Python callers read typed fields. The host and share HTTP routes serialize
  the result as `{"format_version": 1, "media": {ref: entry}}`.

  | State | Entry |
  | --- | --- |
  | Ready | `{"status": "ready", "key", "sample_rate", "channels", "total_frames", "base_spp", "level_factor", "bins_per_tile", "levels": [{"spp", "bins"}]}` |
  | Building | `{"status": "generating"}` (a missing pyramid that is not pending is queued) |
  | Failed | `{"status": "unavailable", "reason": "no-media" \| "decode-failed" \| "unsafe-id"}` |

  A pending build is checked before the file (#421). `read_meta` results are
  cached per pyramid file. A failed metadata read or a tile read shorter than
  the cached header promises evicts that header. Cleanup takes the directory
  build lock and validates the current file again. It deletes only a file that
  is still corrupt, preserving a valid concurrent replacement. Lock timeout
  or file I/O failure leaves cleanup for a later request. An affected tile or
  PCM request gets a 404 with `no-store`. The next status call rebuilds a
  missing file or serves a valid replacement.
- **Hooks** (engine functions, re-exported by the service):
  `schedule_track_waveforms(project, track)` queues the track ref plus the
  source refs of that track's clips; `ensure_track_waveforms(project, track)`
  builds them inline and returns how many are on disk;
  `ensure_project_waveforms(project, *, sources=True)` runs it for every track with
  media (`sources=False` builds only the `track:<id>` refs);
  `schedule_stem_waveforms(project, track_ids)` queues just-rendered stems.
  They run after `add_track`, `set_track_media`, ingest consolidate, record
  landing, stem renders (`assemble_timeline` / `_render_track_stems`; pass-1
  `render_dialogue_stems` queues none) and `PlayService.ensure_stem`;
  the pipeline's `ingest_tracks` step builds inline with
  `ensure_project_waveforms` (its summary reports "N waveforms").
- **`gc_pyramids(project_path)`:** once per process per project, deletes
  pyramids whose ref slug is no longer listed and that are older than 7 days
  (per-ref pruning never reaches deleted refs). A guest status poll can
  trigger the pass. A failed pass is retried on a later status call and never
  fails the status request.
  GC refreshes the saved media index after acquiring the directory lock before
  deciding which ref slugs are orphaned. It uses a caller's earlier index only
  for the artifact directory. The fresh lookup preserves refs saved while GC
  waited for publication, but does not serialize concurrent project writes.
- **`pcm_block(project_path, ref, key, block)`:** one host deep-zoom block.
  Decoded compressed blocks are kept in an LRU of 32 blocks (at most 8 MiB)
  keyed by media path, key and block, so refs of one file share entries. The
  LRU is checked before the media is probed, so a hit opens no file and takes
  no slot. On a miss the request takes that block's lock (`util/keyed_lock`
  `KeyedLocks`, dropped once idle), checks the LRU again, and only then runs
  `probe_pcm_source` once to pick the read path, so a request that waited on
  another's decode of the block reads the cached result without opening the
  media. Media off the WAV fast path takes one of `PCM_DECODE_MAX_CONCURRENT`
  (4) decode slots (a `ConcurrencyGate` from `util/rate_limit`) without
  waiting. When all are taken it raises `WaveformBusyError` instead of
  starting another ffmpeg. The slots are process-wide, shared by every tab and
  project. One tab's fetch limit (4) never trips them alone, but two tabs or
  projects doing compressed deep zoom can. The client then re-queues the 503
  after `Retry-After`, which costs latency, not correctness. Concurrent
  requests for one block share a decode: later callers wait on the block's
  lock instead of taking a slot, and the next one reads the block if it
  failed. A waiter gives up after `_PCM_WAIT_SEC` (the 30 s
  `PCM_WINDOW_TIMEOUT_SEC` watchdog) with `WaveformBusyError` (the same 503 +
  `Retry-After: 1`), so parked request threads stay bounded on their own. A
  decode runs to the end (at most the 30 s ffmpeg watchdog) even when
  its client has gone away, for example after leaving the project, and holds
  its slot until then. Its block is still cached for a return visit. WAVs take
  no slot and are not cached (the fast path is cheaper than the memory). Only
  bytes that passed the after-read key check are stored. The LRU trusts the
  key (size + `mtime_ns`): compressed media replaced by different bytes of the
  same size within one mtime tick keeps serving the old samples until they are
  evicted. Tiles and the browser's immutable cache already have the same limit.
  Neighbouring blocks are not decoded ahead.
- **Social clip energy:** `ClipService.propose` first builds any missing
  `track:<id>` pyramids inline with
  `ensure_project_waveforms(project, sources=False)` (clip-source refs are not
  built here), so the ranking does not depend on background builds.
  `clips/social.py` then reads each track's pyramid once per call through `engines/waveform_media.track_pyramid` and
  `engines/waveform_pyramid.pyramid_peak`, at the coarsest level with
  `spp ≤ sample_rate / 16`. It never builds itself and falls back to 0.5 when
  no pyramid is readable.

## API

`AnalysisService.waveform_snap_window` keeps snap-tick requests within a two-second window around their focus.

Host routes ([`gui/routes/waveform.py`](../src/podcast_mcp/gui/routes/waveform.py))
need the host role (`require_host`) and a project path (`resolve_project`);
`/api/waveform` is a host-binding protected prefix.

| Route | Response | Rules |
| --- | --- | --- |
| `GET /api/waveform/status?path=&kind=raw\|stem` | JSON | `Cache-Control: no-store` |
| `GET /api/waveform/tiles/{key}?path=&ref=&level=&start=&count=` | octet-stream: the concatenated bins of data tiles `[start, start+count)`, clipped at the end of the level | Validates the ref grammar, `key` (`^[0-9a-f]{20}$`), that the file exists, the level, `start`, and `1 ≤ count ≤ max_tiles_per_request`. No index and no project parse. `Cache-Control: private, max-age=31536000, immutable` (no ETag: the URL carries the key) |
| `GET /api/waveform/pcm/{key}?path=&ref=&block=` | octet-stream: int16 `(min, max)` pairs for frames `[block·B, min((block+1)·B, total))`, `B = pcm_block_frames` | **409** when `key` is not the ref's current key, checked before and after the read. **503** with `Retry-After: 1` when every compressed-media decode slot is busy. Immutable |

Errors map bad input to 400, missing refs or pyramids, and media that cannot be
read or decoded, to 404, stale keys to 409, a busy PCM decoder to 503 (with
`Retry-After`) and anything else to 500, and always send `Cache-Control: no-store`. Tile bytes are
`i16 min, i16 max, i16 rms` per bin, as in the file.

Guest routes (`gui/routes/review_share.py`, services
`share_daw_waveform_status` / `share_daw_waveform_tiles` in
`services/collaboration/share_playback.py`) need the `view` capability and only cover `kind=raw`:

- `GET /api/review/{token}/daw/waveform/status`: read rate class.
  Like the host status, it queues missing pyramids. It is the only builder for
  media that predates the eager hooks, and the viewer polls it. The build pool
  dedupes by output file with two workers on the 4-core floor machine (more on
  a machine with more cores, see [pipeline.md](pipeline.md)), so a guest can
  cause at most one build per missing ref, and at most two decodes at once,
  or `cpu_budget() / 2` on a machine with more than 4 cores. A failed key reports `decode-failed` until its retry
  window ends. GC runs once per process per project and deletes only
  week-old orphans.
- Guest bins are zero outside the spans the link's timeline plays, and such a ref carries its own
  key ([share-tokens.md § Guest waveforms and audition images](share-tokens.md#guest-waveforms-and-audition-images)).
  Masked copies live in `artifacts/peaks/shared/`.
- `GET /api/review/{token}/daw/waveform/tiles/{key}?ref=&level=&start=&count=`:
  only `track:` / `source:` refs, and only the key the status lists for that link
  (404 otherwise).
  Audio rate class on the relay and the host (no RPM; the request takes an
  audio concurrency slot before any disk work and holds it until the response is sent).
  Each request checks the live share registry and sidecar access policy. Review
  version membership comes from a separate in-process cache of immutable ID
  sets, keyed by the episode project's file revision and limited to 16 entries.
  A changed project is parsed again; a project that changes during both load
  attempts returns a busy response without caching the result or revoking the
  share. The media index still checks the live raw ref and key independently.

Guest waveform service failures use `gui/routes/guest_errors.py` and the shared
`tool_refusal` policy. Coded input refusals return `400`, missing-resource refusals
`404`, stale keys `409`, and decoder contention `503` with `Retry-After`.
Refusals carry `X-Sharecut-Error-Code` and redact host paths. Unmarked service
failures return fixed `500` detail and log their traceback on the host.
Each projected failure sends `Cache-Control: no-store` and releases an acquired audio slot.
Successful tile responses retain immutable caching and release their slot after delivery.

There is **never** a guest PCM route: raw samples never go to guests.

Guest tiles are cached `private, max-age=31536000, immutable` under their
content-addressed key, so revoking a share does not remove tiles a guest's
browser already downloaded.
Revocation stops new requests only.

## Client

`gui/web/src/waveform/` holds the viewer's data layer and rasterizer, and
`timeline/WaveformLayer.tsx` draws each clip from it. Each module has a
`*.test.ts`.

- **Refs and status.**
  - `mediaRef.ts`: `clipMediaRef(clip, laneTrack, kind)` returns
    `stem:<lane>` while the lane's stem is fresh in FX mode, otherwise
    `source:<source_id>` or `track:<origin track>`.
    `clipMediaStartSec` returns the media time at the clip's left edge: the
    live source start, or the timeline clock for stems.
    `mediaSignature(project)` covers the inputs that decide the listed refs.
  - `statusStore.ts`: one poller per (project, kind), through
    `api.ts` `loadWaveformStatus` (host route, or the share route for
    `share:` keys). It polls again after 1, 2, then 4 s while anything is
    generating, and stops otherwise. A failed poll backs off the same way, except that a
    4xx other than 408/429 stops polling until the next refresh, or until a subscriber arrives at least 5 s later (STOPPED_RETRY_MS). It polls at once on a media-signature
    change (the `WaveformStatusSync` leaf) and after a tile 404 (once per
    key, until a poll no longer lists that key as ready). `useWaveformStatus(projectPath, kind, ref)` returns one entry,
    with the same object identity while it is unchanged.
- **Data** (budgets in `budgets.ts`: bitmaps 128 MB, or 48 MB on the phone
  shell / in `"lite"` mode; tiles 64 or 32 MB; PCM 32 MB; 4 fetches in flight on the host and
  3 through a share, or 2 in `"lite"` mode, tiles and PCM combined; the caches re-trim when the
  shell breakpoint or quality tier changes; a slot freed by either store
  wakes both, via `waveformFetchGate.onRelease`, a `listenerSet`. When PCM is
  queued, the tile store leaves one shared fetch slot available for it rather
  than depending on listener registration order).
  - `pyramidStore.ts`: missing data tiles are queued in visible, overscan,
    and prefetch priority buckets, deduplicated, and fetched in runs of up to
    `max_tiles_per_request`. Each mounted layer replaces its visible and
    overscan request set as the view changes, so queued tiles it left are
    dropped; requests already in flight still finish into the cache. A 429,
    or a 503 with `Retry-After`, holds the run back
    until `Retry-After` and then re-queues it. Any
    other failure holds it back for 5 s. A 404, or tiles missing from a short
    response, are skipped until their key is ready again or for 30 s. Zoom and
    scroll never abort a fetch; only leaving the project does. When a ref
    becomes ready, the store prefetches the coarsest level and the next two
    levels when each has at most 8 tiles. `getBins` returns a copy, and
    missing bins have `rms = -1`.
  - `pcmStore.ts` (host only): block-aligned `(min, max)` frames. One rendered
    tile queues at most 64 blocks at a time. Visible blocks run ahead of
    overscan blocks, and a layer replaces its queued range after a view change
    so blocks outside it are dropped. A 409 or 404 polls status again. Failed
    blocks are held back the same way (429, or the
    host's busy 503 with `Retry-After`: until `Retry-After`, then re-queued;
    otherwise 5 s).
  - `pyramidMath.ts`: `levelFor` and the pyramid and PCM envelope
    reductions (the PCM one is the envelope of the piecewise-linear
    interpolant).
- **Rendering.**
  - `renderTiles.ts` holds the tile geometry. Tile `k` covers media seconds
    `[k·512/zoom, (k+1)·512/zoom)`, at paint DPR `d = paintDpr(dpr)`. The
    module also computes the origin snapped to device pixels, the visible
    range with ±512 px overscan, the canvas rectangle clipped to the clip,
    the tile keys, and the mode: pyramid, pcm, or pcm drawn as a line.
  - `shade.ts` turns an envelope into per-column geometry: the peak span and
    the RMS body in device rows. Amplitudes map through
    `displayAmplitude(v, gain, scale)`: linear clamps `|v|·gain` at 1, or log
    maps `(dB − floor) / −floor` with `floor = log_floor_db` (−54 dB), so
    −30 dBFS lands at 0.44 of the half-lane and digital zero or anything
    under the floor draws nothing. The gain is the View amplitude × the clip
    gain × the post-fader track gain (chip on), applied before the mapping. Silence and columns
    with no data are skipped, and thin columns are widened to 1 row
    (pyramid) or 1.5 rows (PCM). It also holds the row-coverage formula and
    `coarsePeakEdge`: past `coarse_column_sec` (50 ms) media seconds per
    device column, the peak (`edge`) tint's alpha drops to
    `coarse_peak_alpha` (0.35), so the RMS body reads as the shape.
    `rasterCpu.ts` and `rasterGl.ts` both draw from this geometry, so the two
    cannot drift apart. Each pixel is `core·rc + edge·(pc − rc)`,
    premultiplied.
  - The WebGL2 path uploads the geometry as a `cols × 1` RGBA32F texture and
    draws one full-screen triangle.
  - `raster.worker.ts` uses WebGL2 on an `OffscreenCanvas` when it can, and
    otherwise the CPU rasterizer. It falls back to the CPU after a context
    loss. A GL tile comes back as a transferred `ImageBitmap`. A CPU tile
    comes back as its transferred RGBA pixels, and `rasterClient.ts` builds
    the bitmap on the main thread with `createImageBitmap`. The worker never
    makes a bitmap from pixels: in Playwright's WPE WebKit that crashed the
    web process from a `WebCore: Worker` thread (#1110). A bitmap the page
    cannot build counts as an error reply.
  - `rasterClient.ts` keeps at most 4 jobs outstanding (2 in `"lite"` mode). It drops queued jobs
    that are no longer wanted, but caches results that arrive late. A
    provisional request never replaces a queued exact one. A `postMessage`
    that throws frees its slot and reports the key, and a result whose job
    is gone is closed. Pending `rasterParity()` calls settle with null on a
    reset or a worker crash. Its backend is `none` without `Worker` (jsdom).
    A worker that crashes (`onerror`, e.g. out of memory, or
    `onmessageerror`, whose lost reply would hold its slot forever) is
    restarted up to `RASTER_WORKER_RESTARTS` (2) times;
    `RASTER_RESTART_REARM_TILES` (64) finished tiles after a crash re-arm
    that budget. Queued jobs go to the new worker, and the reported backend
    stays until it is ready. `rasterWorkerRestarts()` (E2E hook
    `workerRestarts`) counts restarts since load, so a restart can be told
    apart from normal running. Once the budget is spent the backend is
    `none` until reload. `subscribeRasterFailed` reports the keys of jobs
    that died: a render that threw (an `error` reply), a `postMessage` that
    threw, those in flight at a crash, and on the last crash the queued
    ones. A key is reported at most `RASTER_JOB_RETRIES` (1) time; its next
    failure retires it until reload (`requestRaster` refuses it and
    `hasRaster` is true), so a poison tile cannot loop. An `onerror` crash
    charges a failure to each key in flight, so a key in flight at crashes
    close together is retired the same way and a poison tile cannot spend
    the restart budget. The re-arm forgets crash charges on keys not yet
    retired, so two unrelated crashes do not retire an innocent tile. An
    `onmessageerror` restart charges nothing: only one reply was lost. A
    worker that cannot be constructed means `none` at once. The listener
    sets here, the ready listeners in `statusStore.ts` and the `FetchGate`
    waiters in `budgets.ts` use `listenerSet.ts` (emit over a snapshot; a
    listener that throws is rethrown in a microtask and does not stop the
    others).
  - `bitmapCache.ts` holds the finished bitmaps and calls `close()` on
    every one it evicts. It indexes cached bitmaps by render group, zoom, and
    tile, then checks overlapping tiles from the nearest zoom. While
    a tile's exact bitmap is pending, the nearest overlapping bitmap serves
    as a stand-in. A bitmap rendered from a coarser level remains provisional
    and never counts as the exact hit.
- **Colours:** `timeline/waveformTheme.ts` `waveformStyle(layer, colorVar,
  theme)` returns the lane's core and edge tints as RGBA floats. Without a
  readable fill it falls back to `--color-waveform-peak` (resolved through a probe element,
  since the token is `color-mix()`), with the edge at
  0.6 alpha.
- **E2E hook:** `waveform/e2eHook.ts` sets `window.__SHARECUT_E2E_WAVEFORM`
  to `{backend, tilesRendered, tilesByMode, workerRestarts, rasterParity(), crashWorker()}` (`tilesByMode`
  counts finished tiles per mode: `pyramid`, `pcm`, `line`), in test and
  `VITE_SHARECUT_E2E=1` builds only. `rasterParity()` renders a fixed tile
  in the worker through WebGL2 and through the CPU, and returns the largest
  difference, `max(|Δa|, |Δ(rgb·a)|/255)`. `crashWorker()` runs the client's
  crash handling on the live worker (terminate and restart), so a spec can
  check a real restart; `workerRestarts` counts restarts since load.

### Renderer

`timeline/WaveformLayer.tsx` is a `memo` component with primitive props:
`{mediaRef, kind, mediaStartSec, clipLeftCss, clipWidthCss, zoom, colorVar,
role, gainDb, clipGainDb}`. `ClipBlock` renders one for the clip, and a second for the
trim ghost, which starts at the ghost's source start and has the ghost's
width.

- **Subscriptions.** The layer subscribes to its ref's status entry, the DPR,
  the amp zoom, the scale mode, the post-fader flag, the theme and its
  visible tile range. The range comes from a selector over `scrollLeft` and
  `timelineViewportWidth` that returns a string (`"k0:k1"`), so scrolling
  re-renders the layer only when tiles come or go.
- **Geometry (S5).** `origin` puts media time 0 on a device pixel. Tile
  `k`'s canvas (`canvas.clip-waveform-tile`) covers only the part of
  `[k·512 + origin, +512)` inside the clip, and its backing store is
  `sw × round(height·d)` device px. The layer's height is measured with a
  `ResizeObserver` (`ui/useResizeObserver`) on `.clip-waveform` itself, never
  read during render; the layer's own box spans the clip, so a lane-height
  step resizes it and the observer reports it. Clips narrower than
  `min_clip_css_px` (6) get no layer.
- **Draw.** The layer draws the cached bitmap for the tile key
  (`mediaKey|zoom|d|heightDev|style|ampZoom|k`, with `style` = `v2|scale|tints`
  and `ampZoom` the display gain) with `drawImage` on a 2D
  context. Without one, it draws a stand-in (the nearest zoom that overlaps,
  or a render from a coarser level that is already loaded) and asks for the
  data and a raster. A tile whose render is already queued or in flight is
  skipped (`rasterClient.hasRaster`), so data events do not rebuild its job. If the queue later drops that job as unwanted (`subscribeRasterDropped`), or the job dies (a render or post that threw, or a crashed worker: `subscribeRasterFailed`), any layer that still wants the key asks again.
  The mode is pyramid, or host PCM below level 0, drawn as
  a line under 4 frames per device column. Guests use level 0 bins
  stretched over several pixels.
- **Hold the old ref.** A new ref (for example, a cross-lane `source_id` flip)
  replaces the old pyramid only once it is ready. Data requests use the held
  ref. `unavailable` or a project change hides the waveform.
- **Quiet wash.** The wash comes from max-pooled column peaks, at 8 px/s
  and above (`timeline/quietWash.ts` `quietBandsInView`). A quiet run is
  judged over the mounted tile range plus `quiet_min_duration_sec` on each
  side (within the clip), then clipped to the mounted range, so a long pause
  still washes when a deep zoom shows only milliseconds of it. Columns are
  one CSS px, but never finer than a level-0 bin. It is memoized, and
  recomputed only when the range, the geometry, the loaded pyramid tiles or
  the Silence shading chip changes. Hidden when the eye popover's Silence
  shading chip is off.
- **Move ghosts.** Ghosts carry `origin_track_id` and always draw raw media.
- **Lane hint.** `laneWaveformStatus` returns generating when any ref of the
  lane is generating. It returns unavailable only when every ref is known
  and none is ready.
- **Backend.** `TimelineView` mounts `WaveformStatusSync`, which also starts
  the worker and installs the E2E hook. It renders `data-waveform-backend`
  on `.timeline-area`.

### Display scale

The eye popover's **Waveform scale** is three-way (icon segments): **Auto** (the default) draws
`role === "dialogue"` lanes in dB and every other role linear
(`resolveWaveformScale`); **Linear** and **Log (dB)** force one scale on
every lane. The amplitude ×N control (the popover's amplitude scrub field, ×1 to ×16 with a ×1.25 step,
or `Shift+ArrowUp/Down`) is a pre-mapping gain under both scales: under log,
×2 lifts the shape by 6 dB. The **Waveforms post-fader** chip in the same popover (off by default)
multiplies the display gain by the track's output gain,
`dbToLinear(gain_db + fader_db)` (`utils/audio.ts` `trackOutputGainDb`), in
every audition mode. The clip's own Gain scales the waveform whether or not
the chip is on: `WaveformLayer` takes it as `clipGainDb`, beside the track
`gainDb` it adds only post-fader, and the sum is rounded to 0.5 dB
(`postFaderDisplayGain`, `waveform/types.ts`) so a fader or clip Gain drag
re-rasterizes at most once per half dB. The clip gain scales at draw time
only: peaks are not re-extracted, and the rasterizer clamps each column to
the lane (`displayAmplitude`), so +12 dB cannot overflow. The seam blend
draws each side with its own clip gain. It follows the displayed clip, so
the single-clip Inspector Gain row's drag redraws the raw waveform live (a
preview draft, put back on Escape or a refused save) and a saved or queued
gain shows at once; the multi-clip Gain row has no live preview, and the
waveforms move when the change is queued. A fresh FX stem already carries
the clip gain (it is baked into the stem render), so a stem waveform takes
no clip gain and a lane drawn from a fresh stem does not follow the drag;
the raw waveform and a stale stem's fallback take the clip gain
(`clipWaveformGainDb`, `waveform/mediaRef.ts`). The scale,
amplitude and post-fader flag are remembered per project, per browser, in
`localStorage` (`sharecut.waveformView`, `utils/waveformViewPref.ts`, 32
most-recent projects) — a convenience like `sharecut.laneHeight`, not a
durable project store. Tabs share the map; the last write wins.
`renderTiles.ts` `styleKey` is bumped to
`v${SHADE_VERSION}|${scale}|${tints}` (`v2|scale|tints`) so tiles re-render
when the scale or the shading version changes.

### Deep zoom

Zoom runs from `min_zoom_px_per_sec` (0.05) to `max_zoom_px_per_sec`
(12,000 px/s: 12 CSS px a millisecond, four samples a CSS px at 48 kHz, and the
ruler's finest step is 10 ms), and the ceiling is
session-aware: `effectiveMaxZoomPxPerSec(sessionSec)` keeps
`sessionSec × zoom ≤ max_content_px` (15,000,000 px), so a one-hour session
tops out near 4,167 px/s. `utils/zoom.ts` `clampZoomPxPerSec(zoom,
sessionSec)` applies it to every zoom path (keys, pinch, wheel, Fit,
`setZoomPxPerSec`, follow). When the session length changes (`setProject`,
`hydrate`, document updates), `state/dawStore.ts` `zoomReclampPatch`
re-clamps the zoom, keeping the time at the view centre, and is merged into
the same store update as the new project, so no frame shows an over-ceiling
zoom. In fit mode (not user-zoomed, not following, a mounted timeline),
a `setProject` that changes the length also writes its fit zoom and scroll 0 in that update
(`fitZoomPatch`), so a cut lays the lanes out once. `TimelineView` still fits
on mount, resize and history preview.

The ceiling was chosen under every engine's layout limit. Blink and WebKit store layout coordinates as `LayoutUnit`, a 32-bit fixed-point value in 1/64 px, so they saturate at 2³¹ / 64 ≈ 33.5 M px (Blink `platform/geometry/layout_unit.h`, WebKit `platform/LayoutUnit.h`). Gecko stores `nscoord` in app units, 60 per CSS px, capped at `nscoord_MAX` = 2³⁰, so about 17.9 M px (`gfx/src/nsCoord.h`). These figures come from the engine sources, and no test here measures them. `gui/web/e2e-compat/deep-zoom.spec.ts` checks the 15 M px ceiling itself on Chromium and WebKit (ruler ticks, tiles, envelope and scroll range within 1 px).

- **Modes.** While a device column spans at least a level-0 bin
  (`base_samples_per_bin`, 64 frames) the layer draws the pyramid. Below
  that, the host draws `(min, max)` PCM blocks from `/api/waveform/pcm/`,
  and under `line_mode_max_samples_per_px` (4) frames per device column it
  draws them as a line (the envelope of the piecewise-linear interpolant).
  Guests have no PCM route: they stop at level 0, whose bins stretch over
  several pixels.
- **Precision.** Tile geometry stays source-anchored (`t = k·512/zoom`, no
  accumulation), snap ticks round to 1 µs on client and server (`snap_tick_decimals`), presence
  x-fractions carry 6 decimals, and drag thresholds are in pixels (`edit/dragThreshold.ts`: a
  handle click-vs-drag of 3 px net for fade, trim, roll, pending-cut and social-clip handles, a 5 px travel
  before a clip-body move starts, and a 0.5 px roll commit; move no-op 0.5 px or 0.1 ms, whichever is
  smaller; ruler comment span 4 px), so edits work at any zoom. Domain minimums (0.05 s spans,
  `MIN_EDGE_SPAN_SEC` in `utils/clipEdgePreview.ts`; integer-ms fades) are unchanged.
- **Bounded DOM.** The ruler, the Levels envelope and the waveform tiles
  mount only what meets the viewport: the ruler in 2048 px chunks
  (`utils/timelineViewport.ts` `viewportChunkRange`, a selector that
  returns a string), the envelope in the ruler's window (`useRulerWindow`,
  drawing only the points inside it), the tiles in 512 px tiles plus overscan. A ruler never
  mounts more than `ceil((viewport + 4096) / 70) + 1` ticks. Only the Levels point being dragged stays mounted outside the window, so pointer capture survives a scroll; a selected or focused point that leaves the window is unmounted.

**Budgets & slow-machine `"lite"` tier:** the bitmap cache holds 128 MB (48 MB on the phone shell or in `"lite"` mode), data
tiles 64 MB (32 MB on the phone shell or in `"lite"` mode) and PCM 32 MB. There are 4 fetches in
flight on the host and 3 through a share (2 in `"lite"` mode), and 4 raster jobs outstanding (2 in `"lite"` mode). `qualityTier.ts` selects `"lite"` automatically when the host is below the 4-core CPU / 8 GB RAM floor (`hardwareConcurrency < 4` or `deviceMemory < 8`) or under sustained main-thread pressure (`PerformanceObserver` `longtask`: >= 4 tasks >= 50 ms totaling >= 600 ms inside 5,000 ms, cooling back down to `"standard"` after 30,000 ms without new long tasks unless below the hardware floor). In `"lite"` mode `WaveformLayer` also caps paint DPR to 1 (`min(dpr, 1)`), avoiding HiDPI pixel bloat on slow devices.
**Desktop webviews:** WebGL2 in a worker needs `OffscreenCanvas`. Where a
webview lacks it (older WKWebView, some WebKitGTK builds), or a GPU context
is lost, the CPU worker draws the same pixels
([desktop-packaging.md](desktop-packaging.md)).

## Retained transcript recordings

Raw waveform media listings include source IDs referenced by clips or retained
transcripts. A transcript recording remains available for timing repair after its
last clip is removed. `collect_media_refs`, `track_media_refs`, and media watch
paths share this source selection. The existing source ref, pyramid key, and
workspace path checks apply to these recordings.


## Create and edit a track volume envelope

Show the volume envelope (**Show volume envelope** in the track inspector, or
the Volume envelope layer in the eye popover), then add a point from the lane's
create menu (long press, right click, or Shift+F10): **Add volume point**. The
new point is selected and **Inspect** opens its **Time** and **Level** in the
Inspector (the inspector sheet on a phone). The layer is shared by all tracks and hiding it does not change saved
audio. Shared-project Editors can edit the envelope; Commenters and Viewers can
select points and read their values but cannot edit them.

On a short phone screen, drag or tap the inspector sheet's grip to raise it to full height to reach the envelope controls.

**Time** is in seconds from 0 to the end of the timeline and **Level** runs from
0 to 1.50: zero is silent and 1.00 leaves the track’s volume unchanged. Each
gesture on a field (a drag, an arrow step, a typed value confirmed with Enter)
is one save and one Undo step; a value outside the range is refused and stays
as typed, never clamped. A saved curve with exactly one point applies that level
across the track. The GUI’s first-point operation adds endpoint anchors at the
prior level; before the first and after the last point, the endpoint level
holds. This automation is separate from the track volume fader and effects.

Moving a point onto a time another point already holds is refused with a way to
**Select the point there**. Existing coincident points keep their distinct IDs
and remain independently editable and removable. Ordinary seeking, panning and
clip selection do not create points.

**Remove point**, or Delete/Backspace on the selected point, removes it. The
last point instead offers **Remove volume envelope**, returning automation to
unity while leaving track volume and effects intact. Each confirmed change is one
Undo step; unchanged values create no step. If another editor changes the
envelope, the sheet shows an alert and **Reload points** dismisses it once the
host’s points are loaded. A submitted save is allowed to finish; closing a view
does not pretend to cancel that command.

### Decision: Envelope lane gestures

<!-- decision
id: D-envelope-lane-gestures
status: accepted
date: 2026-10-31
decided-by: calebn
evidence:
- #2294
- Owner's choice on the decision cards for the envelope lane
enforced-by:
- gui/web/src/timeline/LaneEnvelope.test.tsx::adds a point at the click's time and level, selects it, one save
- gui/web/src/timeline/LaneEnvelope.test.tsx::lets a guest's arrows reach the keymap and changes nothing
manual-review: an envelope gesture change is checked for seek on empty lane and no whole-line drag
-->

On the timeline lane, clicking the line adds a point, tapping empty lane
seeks, and the line cannot be dragged as a whole. A guest's arrow keys pass
through a focused point.
