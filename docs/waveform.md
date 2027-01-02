# Waveform peak pyramids (`.wfpk`)

A **peak pyramid** is a multi-resolution min/max/RMS summary of one media file, letting the DAW viewer draw waveforms at any zoom without decoding audio. Engine: [`engines/waveform_pyramid.py`](../src/podcast_mcp/engines/waveform_pyramid.py); knobs: [`contracts/timeline-zoom.json`](../contracts/timeline-zoom.json) (`waveform` block). Pyramids are the only waveform format; `gc_pyramids` deletes week-old orphan `.wfpk` files, and zoom clamps to `effectiveMaxZoomPxPerSec(sessionSec)` (§ [Deep zoom](#deep-zoom)).

## Contract knobs

`contracts/timeline-zoom.json` → `waveform` is read by Python (`util/contracts.py`, `util/timeline_zoom.py`) and exported to `gui/web/src/utils/timelineZoom.generated.ts` (`uv run python scripts/export_timeline_zoom.py`; CI `frontend-suite` runs `--check`).

| Key | Value | Used by |
| --- | --- | --- |
| `format_version` | 1 | File header, pyramid key (`waveform_format_version()`) |
| `base_samples_per_bin` | 64 | Level-0 frames per bin (`base_spp`, `base_samples_per_bin()`) |
| `level_factor` | 4 | Bins folded per coarser level (`level_factor()`) |
| `bins_per_data_tile` | 4096 | Data tile size; levels grow while coarsest bins > this (`bins_per_data_tile()`) |
| `max_tiles_per_request` | 16 | Host and guest tile request cap (`max_tiles_per_request()`) |
| `pcm_block_frames` | 65536 | Host deep-zoom PCM block size (`pcm_block_frames()`) |
| `render_tile_css_px`, `overscan_css_px`, `paint_dpr_cap`, `min_clip_css_px`, `line_mode_max_samples_per_px` | 512, 512, 2, 6, 4 | Client tile geometry, DPR cap (`PAINT_DPR_CAP`), min clip width, line-mode cutoff |
| `quiet_amp`, `quiet_min_duration_sec`, `quiet_wash_min_zoom_px_per_sec` | 0.04, 0.12, 8 | Quiet wash thresholds |
| `log_floor_db`, `coarse_column_sec`, `coarse_peak_alpha` | −54, 0.05, 0.35 | Client log scale (`WAVEFORM_LOG_FLOOR_DB`) and coarse peak dim (`COARSE_COLUMN_SEC`, `COARSE_PEAK_ALPHA`) |

Top-level zoom keys read by both Python and TS: `min_zoom_px_per_sec` (`0.05`), `max_zoom_px_per_sec` (`12000`), `max_content_px` (`15000000`), `zoom_step` (`1.25`), `min_viewport_span_sec` (`0.001`), and `snap_tick_decimals` (`6`, 1 µs). Generated TS helpers: `effectiveMaxZoomPxPerSec(sessionSec) = min(MAX_ZOOM_PX_PER_SEC, MAX_CONTENT_PX / max(sessionSec, 1))` and `paintDpr(dpr) = clamp(round(dpr·8)/8, 1, PAINT_DPR_CAP)` (so `512·paintDpr` is an integer). Client-only keys (`paint_dpr_cap`, `log_floor_db`, `coarse_column_sec`, `coarse_peak_alpha`) have no Python getters.

## Format

All integers are little-endian: 64-byte header (`struct` `<4sHHIIQIHHIHH24x`), `L` × 16-byte level-table entries (`<IIQ` `{u32 spp, u32 bins, u64 data_offset}`), then sequential level data (`i16 min, i16 max, i16 rms`, 6 bytes/bin; `min`/`max` in `±32767`, `rms` in `0..32767`).

| Offset | Type | Field | Value |
| --- | --- | --- | --- |
| 0 | `char[4]` | `magic` | `"WFPK"` |
| 4 | `u16` | `version` | `1` |
| 6 | `u16` | `header_bytes` | `64 + 16·L` |
| 8 | `u32` | `sample_rate` | Decoded sample rate |
| 12 | `u32` | `channels` | Decoded channel count |
| 16 | `u64` | `total_frames` | Total media frames |
| 24 | `u32` | `base_spp` | Level-0 frames/bin (`64`) |
| 28 | `u16` | `level_factor` | `4` |
| 30 | `u16` | `level_count` | `L` |
| 32 | `u32` | `bins_per_tile` | `4096` |
| 36 | `u16` | `bin_bytes` | `6` |
| 38 | `u16` | `flags` | `0` |
| 40 | — | `reserved` | 24 zero bytes |

- **Levels & determinism:** Level `ℓ` has `spp = base_spp · factor^ℓ` and `bins = ceil(total_frames / spp)`; bin `i` covers frames `[i·spp, min((i+1)·spp, total_frames))` (only the tail bin may be short). Coarser levels are added while the coarsest level has `> bins_per_tile` bins; empty media has 1 level with 0 bins. Files omit timestamps and paths, so identical inputs yield identical bytes.
- **Readers:** `read_meta(path)` rejects bad magic, unsupported version, `bin_bytes != 6`, mismatched `header_bytes`/`level_count`, invalid header fields (`sample_rate`/`channels`/`base_spp`/`bins_per_tile < 1` or `factor < 2`), truncated header/table, non-increasing `spp` or `levels[0].spp != base_spp`, `bins != ceil_div(total_frames, spp)`, or out-of-bounds `data_offset + bins·6`. `read_bins(path, meta, level, start_bin, count)` seeks once and reads clipped at level end.

## Build

`spool_levels(chunks, *, sample_rate, channels, spool_dir)` (`engines/waveform_levels.py`) reduces float32 `(frames, channels)` chunks into per-level int16 `(bins, 3)` spools:

1. **Level 0:** Cuts 64-frame slices (carrying chunk remainders), computing per-bin `min`/`max` over `frames × channels` and float64 `sumsq` over all samples (`64·channels` per bin, except tail). `sanitize_pcm` maps `NaN → 0` and `±inf → ±1`.
2. **Coarser levels:** Folds `level_factor` bins in batches as audio decodes, keeping remainders until `finish()`, which pads only the last group with neutral `(+inf, -inf, 0)`. A new level starts once the level below exceeds `bins_per_tile` bins.
3. **Quantize:** Outward rounding (`min = floor(mn·32767)`, `max = ceil(mx·32767)`, `rms = round(sqrt(sumsq/count)·32767)`), clipped to `±32767` and `0..32767`, so envelopes never under-report peaks.

Spools stay in memory up to `SPOOL_RAM_BYTES` (1 MiB) before spilling to temp files in `spool_dir` (never system `/tmp`), keeping build RAM independent of media length while needing ~2× output disk space during the build. `write_pyramid(out, spool, sample_rate=…)` writes via `atomic_write` (sibling temp file, fsync, `os.replace`, directory fsync). `write_synthetic_pyramid(out, *, sample_rate, total_frames, seed, silent=False)` writes a deterministic mono speech-like pyramid for large-project fixtures.

### Decode

`decode_media(path)` (`engines/waveform_pcm.py`) yields `(sample_rate, channels, chunks)` in `PCM_STREAM_CHUNK_FRAMES` (1,048,576) frame chunks:

- **WAV fast path:** Uncompressed integer PCM (8/16/24/32-bit, including `WAVE_FORMAT_EXTENSIBLE` integer PCM via `util/wav.open_wav` + `util/wav_pcm.decode_integer_pcm`, scaled by `2^(bits−1)`, 8-bit offset by 128, 24-bit sign-extended) when header `data` size fits the file. Declaring `0` (`data` followed by anything other than up to 16 known RIFF metadata chunks: `LIST`, `id3 `, `ID3 `, `JUNK`, `bext`, `iXML`, `cue `, `smpl`, `PAD `), `0xFFFFFFFF`, or more bytes than available falls back to ffmpeg.
- **ffmpeg fallback:** Float WAVs, non-integer `EXTENSIBLE` sub-formats, and compressed media stream through `FFmpegEngine.stream_pcm_f32` (`probe(path, untrusted=True)`, `-protocol_whitelist file,crypto,data`, `-threads 1`, `-f f32le -ac <ch> -ar <sr> pipe:1`; layout remaps `> 2` non-default channels, leaving mono/stereo intact). A per-chunk generation-scoped `PCM_STREAM_TIMEOUT_SEC` (600 s, caller-overridable via `timeout_sec`) watchdog arms only while reading/waiting on ffmpeg—consumer time between chunks never counts—and closing the generator kills ffmpeg; non-zero exits raise `PcmDecodeError` with the last 2 KB of stderr and watchdog status. Whole-file decodes with one audio stream, a positive `audio_duration_sec`, and no bitrate estimate check `asetpts=PTS-STARTPTS` progress (last 2 KB of stderr) and fail before publication if final output ends `> 0.25 s` short (covering 0.152 s 8 kHz MP3 padding) or lacks a final timestamp; timestamp gaps stay packed with no inserted silence, and bitrate-estimated, multi-stream, or failed-scan inputs accept a clean exit.
- **Deep-zoom PCM (`read_pcm_minmax`):** Returns int16 `(n, 2)` per-frame min/max across channels (same `sanitize_pcm` rules; `n` clipped at EOF), capped at `PCM_WINDOW_MAX_BLOCKS * pcm_block_frames()` (4 × 65,536 = 262,144 frames; larger raises `ValueError`). WAVs use bounded `setpos`/`readframes`; other media use `FFmpegEngine.decode_window_f32` via `MediaSeek` (30 s `PCM_WINDOW_TIMEOUT_SEC` watchdog, sample-counted stop rather than `-frames:a`). `probe_pcm_source(path)` returns `PcmSource` (`needs_decode`) so services parse WAV headers once per request.

### Keys, files and jobs

- **Key:** `media_key(rel_posix, size, mtime_ns, *, first_stream=False)` is `sha256("{format_version}|{build_revision}|{rel}|{size}|{mtime_ns}[|a0]")[:20]`, where `rel` is workspace-relative POSIX path, `_BUILD_REVISION = 2` (invalidates pre-tail-check pyramids under format v1), and `|a0` marks multi-audio-stream media. Device/inode (`file_revision`) are excluded so keys survive workspace copies/restores.
- **File & slug:** `pyramid_path(peaks_dir, slug, key)` resolves `artifacts/peaks/{slug}.{key}.wfpk` via `resolve_within`. `ref_slug(kind, id)` uses `{kind}-{id}` when matching `SAFE_TRACK_ID`, else `{kind}-h{sha1(id)[:12]}` (lossless vs `slug_track_id`).
- **Reuse & lock:** `reuse_existing_pyramid` hard-links (or `atomic_write`-copies) any valid `*.{key}.wfpk` to the target name without ever unlinking a corrupt existing target (replaced atomically on write/copy). Reuse, publication, corruption drop, pruning, and GC synchronize on `artifacts/peaks/.waveform.lock` (`PYRAMID_LOCK_TIMEOUT_SEC = 30 s`); decoding runs outside the lock and rechecks reuse before `write_pyramid`.
- **Prune:** When a fresh `current_ref_key` lookup confirms the built key is still live, `prune_ref_pyramids` keeps the live key plus the newest other key for that slug and deletes `.*.tmp` files older than `TMP_MAX_AGE_SEC` (1 day). Direct builds without current-key authority or superseded jobs skip pruning.
- **Jobs:** `schedule_pyramid_build(ref, key, audio, out)` runs on a `ThreadPoolExecutor` (`waveform` threads, `spare_core_workers(PYRAMID_FLOOR_WORKERS)` = `max(2, cpu_budget() * 2 // 4)` workers), deduped by output path (`_PENDING` cleared only after `os.replace`). Failed `(peaks_dir, key)` pairs enter an LRU of 4,096 with exponential backoff (`FAILED_RETRY_SEC = 300 s`, doubling per consecutive failure up to `FAILED_RETRY_MAX_SEC = 1 h`, resetting if a retry window elapsed by more than itself; first failure logs WARNING, repeats DEBUG; success clears it; new media key retries at once). Project builds hold workspace admission (`reserve_worker`); cancelled queued builds release admission and clear `_PENDING` without opening media. Helpers: `pyramid_build_pending`, `pyramid_build_failed`, `wait_pyramid_jobs` (tests and `atexit`), and synchronous `build_pyramid` (runs inside `progress_task("waveform.build", …)`).

## Media refs and status

[`engines/waveform_media.py`](../src/podcast_mcp/engines/waveform_media.py) defines drawable media refs (paths must stay under the workspace via `resolve_under_workspace` / `resolve_within`):

| Ref | Source | Listed when | Kind |
| --- | --- | --- | --- |
| `track:<id>` | `track.media` | Track has `media` | `raw` |
| `source:<id>` | `project.sources[]` (like `engines/clip_sources.resolve_clip_audio_path`) | Referenced by ≥ 1 clip or retained transcript | `raw` |
| `stem:<id>` | `artifacts/tracks/<id>.wav` | Track has audio, `stem_is_fresh`, and `SAFE_TRACK_ID` | `stem` |

Cross-lane clips using `source_id` share keys with the origin `track:` ref and reuse via hard-link. Raw refs whose original **Free up space** deleted remain `ready` while their pyramid is on disk: `media_index` reconstructs keys from `size_bytes` and `mtime_ns` in the storage sync ledger (tile routes serve them; PCM windows return 404).

[`services/media/waveform.py`](../src/podcast_mcp/services/media/waveform.py) adds:

- **`media_index(project_path)`:** LRU of 16 per `(project_path, file_revision)` plus a stat signature over `media_watch_paths` (track/source media + stem WAV and `.hash` sidecars) so external media/stem edits invalidate hits without touching project JSON. Caches only if `file_revision` matches before and after `open_project`.
- **`waveform_status(project_path, kind)`:** Returns `WaveformStatusResult` (`services/media/results.py`; HTTP wire `{"format_version": 1, "media": {ref: entry}}`), checking `_PENDING` before disk: `ready` (`{key, sample_rate, channels, total_frames, base_spp, level_factor, bins_per_tile, levels: [{spp, bins}]}`), `generating` (queues unqueued missing pyramids), or `unavailable` (`reason`: `"no-media" | "decode-failed" | "unsafe-id"`). Cached `read_meta` (`_META`, 256 entries) and short tile reads evict and drop corrupt files under `.waveform.lock` after re-validating on disk; affected requests return 404 `no-store`.
- **Hooks:** Engine hooks (re-exported by service): `schedule_track_waveforms`, `ensure_track_waveforms`, `ensure_project_waveforms(*, sources=True)`, and `schedule_stem_waveforms`. They run after `add_track`, `set_track_media` / `media_import`, `speaker_plans`, ingest/speaker/video-sound consolidation, record landing, final stem renders (`assemble_timeline` / `_render_track_stems`; pass-1 `render_dialogue_stems` passes `waveforms=False`), and `PlayService.ensure_stem`. `ingest_tracks` runs `ensure_project_waveforms` inline (`"N waveforms"` summary).
- **`gc_pyramids(project_path)`:** Once per process per project (retrying on failure, never failing status polls), acquires `.waveform.lock`, refreshes `media_index`, and deletes pyramids whose slug is absent and `mtime` is older than `GC_MIN_AGE_SEC` (7 days).
- **`pcm_block(project_path, ref, key, block)`:** Host deep-zoom block. Compressed blocks use a 32-entry (`_PCM_MAX`, ≤ 8 MiB) LRU keyed by `(abs_path, key, block)` checked before probing media. Misses take a per-block `KeyedLocks` lock (waiting up to `_PCM_WAIT_SEC` = 30 s before raising `WaveformBusyError`), recheck the LRU, probe once (`probe_pcm_source`), and for compressed media acquire one of `PCM_DECODE_MAX_CONCURRENT` (4) process-wide `ConcurrencyGate` slots non-blocking (`WaveformBusyError` → 503 `Retry-After` if full). Decodes run to completion (up to the 30 s watchdog) even if the client disconnects, and only blocks passing the post-read `live_key` check are cached; WAVs bypass both slots and LRU, and no look-ahead is decoded.
- **Social clip energy:** `ClipService.propose` calls `ensure_project_waveforms(project, sources=False)` inline, then `clips/social.py` queries `track_pyramid` + `pyramid_peak` at the coarsest level with `spp <= sample_rate // 16` (0.5 fallback).

## API

`AnalysisService.waveform_snap_window` caps snap-tick windows to ≤ 2 s around `focus` (`snap_tick_decimals = 6`).

Host routes ([`gui/routes/waveform.py`](../src/podcast_mcp/gui/routes/waveform.py)) require host role (`require_host`, `/api/waveform` host-binding prefix) and `resolve_project`:

| Route | Response | Rules |
| --- | --- | --- |
| `GET /api/waveform/status?path=&kind=raw\|stem` | JSON (`WaveformStatusResult`) | `Cache-Control: no-store` |
| `GET /api/waveform/tiles/{key}?path=&ref=&level=&start=&count=` | `application/octet-stream` (`i16 min, max, rms` bins for `[start, start+count)` clipped at level end) | Validates ref grammar, `^[0-9a-f]{20}$` key, level, `start`, `1 <= count <= max_tiles_per_request`; no project parse; `Cache-Control: private, max-age=31536000, immutable` |
| `GET /api/waveform/pcm/{key}?path=&ref=&block=` | `application/octet-stream` (`i16 (min, max)` pairs for `[block·B, min((block+1)·B, total))`, `B = pcm_block_frames`) | `409` on stale key (checked before and after read); `503` + `Retry-After` when decode slots busy; immutable |

Error mapping (all send `Cache-Control: no-store`): `ValueError → 400`, missing/unreadable ref/pyramid/media (`LookupError`/`FileNotFoundError`) → `404`, `StaleWaveformKeyError → 409`, `WaveformBusyError → 503` + `Retry-After`, unhandled → `500`.

Guest routes (`gui/routes/review_share.py`, `gui/routes/review_share_media.py`, `services/collaboration/share_playback.py`) require `view` capability and serve `kind=raw` only (never stems, **never** a guest PCM route):

- **`GET /api/review/{token}/daw/waveform/status`:** Read rate class; queues missing pyramids (deduped in the same build pool, capped at `spare_core_workers(2)` concurrent decodes). Returns masked `artifacts/peaks/shared/` keys where bins outside the share's drawn spans are zeroed ([share-tokens.md § Guest waveforms and audition images](share-tokens.md#guest-waveforms-and-audition-images)).
- **`GET /api/review/{token}/daw/waveform/tiles/{key}?ref=&level=&start=&count=`:** Audio rate/concurrency class (slot held until response completes). Permits only `track:`/`source:` refs and the masked key listed by status (`404` otherwise). Checks live share registry, sidecar policy, and frozen/live review-version membership (16-entry `file_revision` cache; retries twice and refuses busy if racing). Failures project via `gui/routes/guest_errors.py` (`400`/`404`/`409`/`503` + `X-Sharecut-Error-Code`, redacted paths, `no-store`, slot released). Tile responses are `private, max-age=31536000, immutable` (revoking a share blocks new requests only, not cached browser tiles).

## Client

`gui/web/src/waveform/` holds the data layer and rasterizer (`*.test.ts` per module); `timeline/WaveformLayer.tsx` renders clips.

- **Refs & status (`mediaRef.ts`, `statusStore.ts`):** `clipMediaRef(clip, laneTrack, kind)` selects `stem:<lane>` when `kind === "stem"` and `stem_is_fresh`, else `source:<source_id>` or `track:<origin track>`. `clipMediaStartSec` uses source start for raw refs and timeline clock for stems. `mediaSignature(project)` tracks track media/freshness, clip/word `source_id`s, and `history.head_id`. `statusStore.ts` runs one poller per `(project, kind)` via `loadWaveformStatus` with `1 → 2 → 4 s` backoff while `generating` (or transient errors); permanent 4xx (other than `408`/`429`) pauses until refresh or a new subscriber `≥ 5 s` (`STOPPED_RETRY_MS`) later. Refetches immediately on `mediaSignature` change (`WaveformStatusSync`) and once per key after a tile 404. `useWaveformStatus` preserves object identity while unchanged.
- **Data stores & budgets (`budgets.ts`, `pyramidStore.ts`, `pcmStore.ts`, `pyramidMath.ts`):** Desktop budgets: 128 MB bitmaps, 64 MB data tiles, 32 MB PCM; phone shell or `"lite"` mode drops bitmaps to 48 MB and tiles to 32 MB (registered `ByteLru` caches re-trim on shell/tier change). `waveformFetchGate` caps combined tile + PCM fetches at 4 (host), 3 (share), or 2 (`"lite"`), reserving 1 slot when PCM is queued. `pyramidStore.ts` batches visible → overscan → prefetch tiles up to `max_tiles_per_request`, dropping unstarted tiles on view change without aborting in-flight requests (only project change aborts), prefetching coarsest + 2 finer levels if `≤ 8` tiles each; missing bins have `rms = -1`. `pcmStore.ts` (host only) queues ≤ 64 blocks per tile (visible before overscan); `409`/`404` re-polls status. Both hold failed IDs until `Retry-After` on `429`/`503`, else `5 s` (`FAILED_FETCH_BACKOFF_MS`), and `pyramidStore` skips 404/short tiles for 30 s (`MISSING_TILE_RETRY_MS`) or until status updates. `pyramidMath.ts` picks `levelFor` and reduces pyramid and piecewise-linear PCM envelopes.
- **Rendering & raster worker (`renderTiles.ts`, `shade.ts`, `rasterCpu.ts`, `rasterGl.ts`, `raster.worker.ts`, `rasterClient.ts`, `bitmapCache.ts`):**
  - `renderTiles.ts`: Media-anchored tile `k` spans `[k·512/zoom, (k+1)·512/zoom)` at `d = paintDpr(dpr)` with pixel-snapped origin and `±512 px` overscan.
  - `shade.ts`: `displayAmplitude(v, gain, scale)` clamps `|v|·gain` (`linear`) or maps `(dB − log_floor_db) / −log_floor_db` (`log`, floor −54 dB; digital zero → 0). Skips missing/silent pyramid columns (`< 0.15` rows) and thickens thin columns to `1` row (`pyramid`) or `1.5` rows (`pcm`/`line`). Past `coarse_column_sec` (`50 ms`/col), `coarsePeakEdge` scales edge alpha by `coarse_peak_alpha` (`0.35`). Both `rasterCpu.ts` and `rasterGl.ts` (WebGL2 `cols × 1` `RGBA32F` texture, single full-screen triangle) consume `columnGeometry` and premultiplied `core·rc + edge·(pc − rc)` so pixels cannot drift.
  - `raster.worker.ts` / `rasterClient.ts`: Runs WebGL2 on `OffscreenCanvas` when available, falling back to CPU on missing support or context loss; CPU tiles transfer raw RGBA pixels so main-thread `createImageBitmap` avoids WPE WebKit worker crashes (#1110). Caps outstanding worker jobs at `rasterJobsLimit()` (4 standard, 2 `"lite"`), drops unwanted queued jobs, and skips provisional jobs when exact jobs are queued. Restarts crashed workers (`onerror`/`onmessageerror`) up to `RASTER_WORKER_RESTARTS` (2), re-arming (and clearing non-retired crash charges) after `RASTER_RESTART_REARM_TILES` (64) tiles, then falls back to `none` until reload (`Worker` absent → `none` immediately). `subscribeRasterFailed` allows `RASTER_JOB_RETRIES` (1) retry per key before retiring poison keys until reload (`onerror` charges in-flight keys; `onmessageerror` charges none).
  - `bitmapCache.ts`: Indexes by `(group, zoom, k)`, calls `ImageBitmap.close()` on eviction, and supplies nearest-zoom overlapping stand-ins while exact tiles render (coarser-level provisional renders never count as exact hits).
- **Colours & E2E (`timeline/waveformTheme.ts`, `waveform/e2eHook.ts`):** `waveformStyle` derives lighter core/edge tints from the clip fill, falling back to `--color-waveform-peak` (resolved via probe/canvas when `color-mix()`/`oklch()`) at 0.6 edge alpha. In test/`VITE_SHARECUT_E2E=1` builds, `window.__SHARECUT_E2E_WAVEFORM` exposes `{backend, tilesRendered, tilesByMode, workerRestarts, rasterParity(), crashWorker()}`.

### Renderer

`timeline/WaveformLayer.tsx` is a `memo` component (`{mediaRef, kind, mediaStartSec, clipLeftCss, clipWidthCss, zoom, colorVar, role, gainDb, clipGainDb}`), mounted by `ClipBlock` for clips and trim ghosts (omitted below `min_clip_css_px = 6 px`).

- **Subscriptions & geometry (S5):** Subscribes to status, DPR, amp zoom, scale mode, post-fader flag, theme, and string-serialized visible tile range (`"k0:k1"`). Measures layer height via `ResizeObserver` on `.clip-waveform` (never during render). Each `canvas.clip-waveform-tile` covers the intersection of `[k·512 + origin, +512)` with the clip (`sw × round(height·d)` device px).
- **Draw & hold:** Paints exact cached bitmap, else nearest overlapping stand-in, queuing missing bins/PCM and raster jobs (skipping if `hasRaster` is true; re-requesting on `subscribeRasterDropped`/`subscribeRasterFailed`). Mode is `pyramid` (`sppDev >= base_spp` or guests, stretching level 0), `pcm` (`< base_spp`), or `line` (`< 4` frames/device col). Holds the previous ready ref across ref changes (e.g., `source_id` flips) until the new ref is ready; `unavailable` or project changes clear it.
- **Quiet wash & ghosts:** Above `8 px/s`, `timeline/quietWash.ts` (`quietBandsInView`) pools level-0+ peaks over the mounted tile range `± quiet_min_duration_sec` (1 CSS px columns clamped to `≥ 1` level-0 bin, clipped to mounted range) when the eye popover's **Silence shading** chip is on. Move ghosts carry `originTrackId` and always draw raw media. `laneWaveformStatus` (`waveform/statusStore.ts`) reports `generating` if any lane ref is generating, `unavailable` only if all are known and none ready. `TimelineStageContent` mounts `WaveformStatusSync` and sets `data-waveform-backend` on `.timeline-area`.

### Display scale

The eye popover provides **Waveform scale** (**Auto** = `dialogue` in log dB, others linear via `resolveWaveformScale`; **Linear**; **Log (dB)**), amplitude scrub (`×1`–`×16`, `×1.25` step, `Shift+ArrowUp/Down`; pre-mapping gain, so `×2` lifts log shapes by +6 dB), and **Waveforms post-fader** (off by default; adds `trackOutputGainDb` = `gain_db + fader_db`). Clip `Gain` scales raw waveforms and stale-stem fallbacks (`clipWaveformGainDb`, live preview on single-clip Inspector drag, restored on Esc/refusal; multi-clip applies on queue), while fresh stems bake clip gain in (`0 dB` added). Total display dB rounds to `0.5 dB` (`POST_FADER_DISPLAY_STEP_DB` in `postFaderDisplayGain`) and rasterizers clamp columns to lane bounds (`+12 dB` never overflows); join blends scale each side independently. Preferences persist per browser (`localStorage` key `sharecut.waveformView`, `utils/waveformViewPref.ts`, 32-project LRU, last-write-wins across tabs; omitted for share keys). `styleKey` (`v${SHADE_VERSION}|${scale}|${tint}`, `SHADE_VERSION = 2`) busts bitmap cache on scale/shading changes.

### Deep zoom

Zoom spans `0.05`–`12,000 px/s` (12 CSS px/ms, 4 samples/CSS px at 48 kHz, 10 ms finest ruler step), clamped by `clampZoomPxPerSec(zoom, sessionSec)` (`utils/zoom.ts`) so `sessionSec × zoom ≤ 15,000,000 px` (`effectiveMaxZoomPxPerSec`; ~4,167 px/s at 1 hour). When project length changes, `state/dawStore.ts` merges `zoomReclampPatch` (preserving view-centre time) and `fitZoomPatch` (fit zoom + `scrollLeft: 0` when in fit mode) into the same store update. The 15 M px cap stays safely under Blink `LayoutUnit` (~33.5 M px), WebKit `LayoutUnit` (~33.5 M px), and Gecko `nscoord` (~17.9 M px), verified by `gui/web/e2e-compat/deep-zoom.spec.ts`.

- **Modes & precision:** Draws `pyramid` at `≥ 64` frames/device col (and always for guests), host `pcm` below 64, and `line` below `4` frames/device col. Tile geometry is source-anchored (`t = k·512/zoom`); snap ticks round to 1 µs (`snap_tick_decimals = 6`); presence x-fractions carry 6 decimals. Pointer drag thresholds are CSS-px-based (`hooks/gestureConstants.ts`, `edit/dragThreshold.ts`): `HANDLE_DRAG_MIN_PX = 3` (`TOUCH_SLOP_PX = 10` on touch/pen) for timeline handles, `MOVE_THRESHOLD_PX = 5` for clip-body move, `SEAM_DRAG_THRESHOLD_PX = 4` for transcript seam pills (`system/Seam.tsx`, committing non-zero `0.1 ms` steps), and move no-op `min(0.1 ms, 0.5 px / zoom)` (`edit/clipMove.ts`). Domain minimums (`0.05 s` clip edge `MIN_EDGE_SPAN_SEC`, `0.1 s` `MARKER_MIN_SPAN`, `0.01 s` `RULER_MIN_SELECTION`, integer-ms fades) are unchanged.
- **Bounded DOM & tiering:** `TimelineRuler` and `LaneEnvelope` render within `useRulerWindow` (`max(64, round(viewport))`-px chunks with 1 viewport before and 2 after; `system/rulerMath.ts` spaces ticks by `MIN_STEP_REM = 4` rem and caps at `MAX_TICKS = 600`); `ProsodyOverlay` mounts 2048 px chunks (`viewportChunkRange` / `useVisibleChunks`); `WaveformLayer` mounts 512 px tiles + 512 px overscan. Only an actively dragged `LaneEnvelope` point stays mounted off-window to preserve pointer capture.
- **Budgets & `"lite"` mode:** `qualityTier.ts` switches to `"lite"` below the 4-core / 8 GB floor (`hardwareConcurrency < 4` or `deviceMemory < 8`) or on sustained long-task pressure (`≥ 4` `longtask` entries `≥ 50 ms` totaling `≥ 600 ms` in `5,000 ms`, cooling down after `30,000 ms` quiet unless hardware-floored), capping paint DPR to 1, fetch slots to 2, raster jobs to 2, bitmaps to 48 MB, and tiles to 32 MB (§ [Client](#client)). Older webviews lacking `OffscreenCanvas` or losing WebGL2 fall back to CPU worker rendering ([desktop-packaging.md](desktop-packaging.md)).

## Retained transcript recordings

Raw waveform media listings include `source_id` values referenced by clips or retained transcripts so timing repair remains available after removing a recording's last clip (`collect_media_refs`, `track_media_refs`, and `media_watch_paths` share `_retained_source_ids` and apply identical workspace/key checks).

## Create and edit a track volume envelope

Show the envelope (**Show volume envelope** in the track inspector, or **Volume envelope** in the eye popover), then right-click / long-press / `Shift+F10` a lane → **Add volume point** (the new point is selected and **Inspect** opens its **Time** and **Level** in the Inspector or phone inspector sheet; on short phones, raise the inspector sheet grip). Hiding the layer does not alter saved audio; Editors can edit, while Commenters and Viewers can only select and read values.

**Time** spans `0` to episode duration; **Level** spans `0` (silent) to `1.50` (`1.00` = unity). Out-of-range typed values are refused as typed (never clamped); each confirmed gesture (drag, arrow step, Enter-confirmed field) creates one save and one Undo step (unchanged values create none). A single-point saved curve applies uniformly; the GUI's first-point add inserts endpoint anchors at unity (`1.00`), and endpoints hold before the first and after the last point. Automation is independent of track fader/FX. Moving onto an existing point's time is refused with **Select the point there** (existing coincident points keep distinct IDs). **Remove point** (`Delete`/`Backspace`) removes a point, or **Remove volume envelope** on the last point to restore unity. Concurrent edits trigger an alert with **Reload points**; in-flight saves finish even if the view closes.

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
