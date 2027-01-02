# Model and runtime inventory

Which features use a downloaded model or an optional runtime, where setup covers them today, and what is missing. This is the audit for [#1998](https://github.com/calebn/sharecut-studio/issues/1998) against `develop`; update it in the same PR that changes a row. The single authoritative setup catalog it points at is the model registry, `engines/models/registry.py` (`MODELS`). `services/pipeline/bootstrap.py` (`component_status`, `run_bootstrap`) derives from it.

"In GUI setup" means the component is a registry row (listed in `ALL_GUI_COMPONENTS`) and can be installed from the packaged app. The frozen sidecar is built with `--extra gui` only (no torch; see [desktop-packaging.md](desktop-packaging.md) § Frozen sidecar), so a feature whose runtime is a Python extra cannot work in a packaged app by downloading weights alone.

| Feature | Model or runtime | Download path | In GUI setup | Pinned and checked | Packaged app today |
| --- | --- | --- | --- | --- | --- |
| Transcription | Whisper tiers (`faster-whisper` / CTranslate2) | `bootstrap_whisper_model`, pinned HF snapshot | Yes, first-run default | Revision pin, `whisper_model_problem` | Works |
| Voice activity | Silero VAD ONNX, bundled with `faster-whisper` | None | Reported by `podcast doctor` only, not in bootstrap status | n/a | Works |
| Noise reduction | RNNoise `.rnnn` for FFmpeg `arnndn` | `bootstrap_rnnoise_model` | Yes, recommended | `podcast doctor` prints one line for the row; sha256 and size_bytes pinned in contracts/bootstrap-assets.json; GitHub source is a commit-pinned raw URL (GregorR/rnnoise-models@3eee541); CDN copy not yet uploaded | Works |
| Precise word boundaries | Forced word aligner (ONNX, `onnxruntime` is a core dependency) | `bootstrap_word_aligner`, pinned HF snapshot | Yes, recommended (installed by Get ready while the Setup card shows, and by `podcast bootstrap`) | Revision pin, `word_aligner_problem`; `podcast doctor` prints one line for the row (`installed`, not downloaded with the bootstrap command, or the pin or load message); `installed` means the pin matches; a failed load check (`engines/models/load_probe.py`) makes it `unsupported`, remembered per running process, run after a download that changed the file or to retry a remembered failure, and when a loader first uses the model, cleared when the file or `onnxruntime` changes; never refuses a run (the loader retries); retry after an unloadable download is `podcast bootstrap --component <id>` (Studio hides Get on `unsupported`), which prints a `[warn]` line | Works |
| Speaker recognition and split | ECAPA embedding network exported to ONNX (`engines/models/speaker_ecapa.py`), `onnxruntime` | `bootstrap_speaker_ecapa`, sha256-pinned file served from the first-party CDN origin that official builds embed (none in a source build) | Yes, recommended (`speaker-ecapa`; installed by Get ready while the Setup card shows, and by `podcast bootstrap`) | sha256 pin and size_bytes pin (checked after download), `speaker_ecapa_problem`; `podcast doctor` prints one line for the row; `installed` means the pin matches; a failed load check (`engines/models/load_probe.py`) makes it `unsupported`, remembered per running process, run after a download that changed the file or to retry a remembered failure, and when a loader first uses the model, cleared when the file or `onnxruntime` changes; never refuses a run (the loader retries); retry after an unloadable download is `podcast bootstrap --component <id>` (Studio hides Get on `unsupported`), which prints a `[warn]` line | Works once downloaded |
| Auto-frame (video) | YuNet face finder, ONNX (`engines/models/video_faces.py`), `onnxruntime` | `bootstrap_yunet`, commit-pinned file from `opencv/face_detection_yunet` on Hugging Face, sha256 and size checked | Yes, recommended (`video-faces`), listed only where video is on (`registry.video_models`) | sha256 at status time and at download; an override file (`PODCAST_MCP_YUNET_MODEL`) is never hashed | The download has not been run in a packaged app |

## What a registry row does, row by row

Setup tiers come from `ModelSpec.setup` in `engines/models/registry.py`: Whisper is required; RNNoise, the word aligner and the speaker model are recommended, and so is the face finder on a host with video. GUI first run and the MCP and GUI bootstrap jobs install through `run_bootstrap` (`services/pipeline/bootstrap.py`), which reads `component_status` when it finishes; `podcast bootstrap` loops over the rows in `cli/setup_cmd.py` (through `install_and_report`, which calls `install_model`) and passes no `cancel_check`.

Every row has the same shape: `model_status` reports it as `installed`, `update_needed` or `missing` without downloading, and every install runs inside `_ByteRelay`, which publishes a `bootstrap.bytes` child task on the first progress tick (a cached RNNoise, word aligner or speaker model ticks nothing, so no task appears; Whisper always ticks once). The rows differ below that.

While a pinned Hugging Face model's size is still being checked, progress can report zero bytes with an unknown total. The real `tiny.en` tests accept those initial updates and then verify that both transports report the pinned total and count up to it.

| Row | Status check at rest | Install progress | Cancel | Pin checked |
| --- | --- | --- | --- | --- |
| Whisper, catalog size | Pinned snapshot; a mismatch is `update_needed` | Bytes from the cache folder's growth every 0.25 s, in bursts (Xet child; plain HTTP about every 1 MiB if the child cannot start or fails with an hf_xet error (a class from `hf_xet`, or the plain `RuntimeError` it raises with a `Task error`, `File reconstruction error`, `CAS Client Error` or `Data processing error` message; with `force_download` the plain path fetches every file again); an http, disk, pin or plain network error does not fall back, so an unreachable hub is not retried). `tests/test_hf_real_tiny.py` checks the bar takes several steps to the total | The parent kills the child process group when the progress callback raises (`tests/test_hf_fetch_child.py` against a local hub, `tests/test_hf_real_tiny.py` (`e2e_real`) against the real `tiny.en` repo: gone within 3 s, well under the file on disk). After Cancel nothing from that fetch is left on disk: the `<sha>.<random>.incomplete` partials the child wrote are deleted once it is dead (a pre-existing partial and a single-dot `<sha>.incomplete` from an older hub are kept; see [setup.md](setup.md#bootstrap-cache-downloads-podcast-bootstrap)). In the plain HTTP fallback: via the progress callback; `test_pinned_download_stops_when_the_sink_raises` shows the exception propagates out of a faked hub download and `tests/test_hf_cancel.py` stops a real download against a local hub within a couple of MiB | At status time and after download |
| Whisper, size outside the pinned catalog | Weights present on disk | One start tick, no byte count | Only before the download starts | No |
| RNNoise | Default file is sha256-checked and a wrong or truncated one is `update_needed`; an override file via `PODCAST_MCP_RNNOISE_MODEL` is never hashed; set a custom model you want to keep there, because a different file at the default path shows `update_needed` and is refused until replaced | Bytes per 1 MiB | Per 1 MiB chunk | sha256 at status time and at download; a bare bootstrap re-downloads a default file that fails it |
| Word aligner | Pinned snapshot; a mismatch is `update_needed` | Bytes from the cache folder's growth every 0.25 s, in bursts (Xet child; plain HTTP about every 1 MiB if the child cannot start or fails with an hf_xet error (a class from `hf_xet`, or the plain `RuntimeError` it raises with a `Task error`, `File reconstruction error`, `CAS Client Error` or `Data processing error` message; with `force_download` the plain path fetches every file again); an http, disk, pin or plain network error does not fall back, so an unreachable hub is not retried). `tests/test_hf_real_tiny.py` checks the bar takes several steps to the total | The parent kills the child process group when the progress callback raises (`tests/test_hf_fetch_child.py` against a local hub, `tests/test_hf_real_tiny.py` (`e2e_real`) against the real `tiny.en` repo: gone within 3 s, well under the file on disk). After Cancel nothing from that fetch is left on disk: the `<sha>.<random>.incomplete` partials the child wrote are deleted once it is dead (a pre-existing partial and a single-dot `<sha>.incomplete` from an older hub are kept; see [setup.md](setup.md#bootstrap-cache-downloads-podcast-bootstrap)). In the plain HTTP fallback: via the progress callback; `test_pinned_download_stops_when_the_sink_raises` shows the exception propagates out of a faked hub download and `tests/test_hf_cancel.py` stops a real download against a local hub within a couple of MiB | At status time and after download; an override directory skips `verify_word_aligner_snapshot` |
| Speaker model | Default file is sha256-checked; an override file via `PODCAST_MCP_SPEAKER_ECAPA_MODEL` is not | Bytes per 1 MiB | Per 1 MiB chunk | sha256 at status time and at download; with an override set no download is attempted |
| Face finder | Default file is sha256-checked; an override file via `PODCAST_MCP_YUNET_MODEL` is not | Bytes per 1 MiB, so one tick for its 0.2 MB | Before the download starts | sha256 at status time and at download; with an override set no download is attempted |

Between rows, `run_bootstrap` checks `cancel_check` before each component.

Silero VAD has no row (see the table above).

See [setup.md](setup.md) for the user-facing description of the same path.

## iPhone (whisper.cpp host)

On the iPhone host (`host_platform.IOS`: in-process FFmpeg, whisper.cpp transcription, no child processes) the same registry rows report differently. If the in-process FFmpeg is missing or fails its check, every row is `unsupported`. Facts below come from `services/pipeline/bootstrap.py` (`model_status`) and `engines/models/whisper_cpp_models.py`.

| Feature | Model | Status on iPhone | Download path | Pinned and checked |
| --- | --- | --- | --- | --- |
| Transcription | whisper.cpp `small.en-q5_1` (default, 190 MB) or `base.en-q5_1` (60 MB, less accurate); files under `<cache>/whisper-cpp/models/` | `unsupported` until the in-process whisper is present, then `installed` or `missing`; never `update_needed` | `bootstrap_variant`: standard-library `urllib` straight from Hugging Face (not mirrored), one `<file>.<id>.part` then an atomic publish; not resumable | sha256 and `size_bytes` in `contracts/bootstrap-assets.json`; sha256 at download only. `installed` means the file's size equals the pin (one stat, no hashing), so a file of any other size reads `missing` with the hint "not downloaded or its file is incomplete", and Get downloads it again over the old one. A same-size damaged file reads `installed`. The engine's `resolve_model_path` applies the same rule |
| Noise reduction | RNNoise `.rnnn`, same `urllib` path | `installed`, `missing` or `update_needed` as on desktop | `bootstrap_rnnoise_model` | sha256 at status time and at download |
| Precise word boundaries | none | `unsupported`: "ShareCut can't time words or tell speakers apart on this device yet." | none | Status never reads the aligner's files and Studio shows no Get |
| Speaker recognition and split | none | `unsupported`, same sentence | none | same |
| Voice activity | none | no registry row, not reported | none | n/a |

- Progress: one tick when the response opens, then one per 1 MiB, against the server's `Content-Length`, so the bar is a real percentage. A file that is already installed ticks nothing.
- Cancel: reaches the download at the next 1 MiB tick and deletes the `.part`. It cannot interrupt the final sha256 over the file, the publish, or a blocked socket read (up to the 120 s timeout).
- Remove deletes the one variant file, whatever its size.
- A `.part` is never counted, so a download in progress or killed reads `missing`. An app kill leaves up to 190 MB of orphaned `.part`; the next download of the same file (on any host, not only the iPhone) deletes its partials, named `<file>.<32 hex>.part`, older than 10 minutes and never touches a newer one.
- `unsupported` is a status, not a server refusal: `POST /api/bootstrap/run` has no host guard for the aligner or speaker rows.
- A run through the pipeline is stopped before transcribing by the gate on the whisper row; a direct call of the engine for a variant file applies the same size rule on this host (a path given through `WHISPER_CPP_MODEL` or a file name that is not one of the two variants is used as it is, as before). A file of the right size that is damaged inside still reads installed: the check is size only, the sha256 is checked once at download.
- Not verified on iPhone: whether the in-process FFmpeg build has `arnndn` (RNNoise), and whether any Silero VAD or ONNX runtime ships in the iOS bundle. No code or test shows either.

On `develop` at `ad0edfc8c`, the Linux frozen sidecar served its bundled Studio UI. In Chromium, **Get** downloaded the pinned speaker model with live byte progress. The frozen CLI used the installed model to enroll public speech and distinguish held-out samples from two readers. In the Linux source build, **Split speakers…** asked for consent and retried the split after installation. Cancelling another download returned the row to missing and cleared the partial file.

Still open on #1998:

- Running the speaker model download in the native packaged desktop app. A fresh freeze proves `onnxruntime` and the bundled Silero VAD run. Every freeze checks that the packaged FFmpeg has `arnndn`.
- A physical-device check of **Split speakers…** on the Source card in Prepare.
- The frozen-sidecar run of the download child on a Mac (`scripts/check_hf_child.py` against the bundled interpreter, and `sharecut-sidecar --cli bootstrap --component whisper --whisper-model tiny.en`; see [desktop-packaging.md](desktop-packaging.md#download-child)). It has not been run there. The multi-file overrun is gone on the child path (one kill stops every file) but remains in the plain HTTP fallback, which runs up to eight files at once and may run on until each running file's next update; the tests cover one file. An unpinned Whisper size, which Studio does not download, can still use Xet in the app.

### Decision: iPhone transcription defaults to the accurate model

<!-- decision
id: D-iphone-accurate-model-default
status: accepted
date: 2026-11-19
decided-by: calebn
evidence:
- #4017
- Owner: "We want to keep it accurate"
enforced-by:
- tests/test_whisper_cpp_models.py::test_each_variant_maps_to_its_own_file
-->

The more accurate model is the default, and the smaller, less accurate one is
a choice.

## Findings

1. **Join quality has no model.** The WavLM and NISQA-named layer was removed (it never ran in a default install; the bake-off had no real labelled fails to rank it against the numpy detector fusion). Continuity is the numpy detector fusion only, so there is nothing to download or set up for it.
2. **Speaker backends were the real gap.** The torch backends could not run in the packaged app; the ONNX ECAPA component (#1998) fixed that and is now the only speaker model.
3. **(Fixed by #1999.) `resolve_speaker_backend()` with no argument fell back to `MockSpeakerBackend`** when neither real backend imports, so a packaged app silently scored speakers with the development mock. The default raises `speaker_backend_unavailable` (or `model_needed` when the ECAPA ONNX file is the missing piece and no override is set) unless `PODCAST_SPEAKER_BACKEND=mock` is set, so the embedding commands report the missing backend instead of scoring. Setup does not present that as a working backend, and the status payload reports the speaker model as a registry row, so until it is downloaded the feature reads as missing, with a Get row (unavailable only for the mock and override cases).
4. **Resolved: the speaker model is a pinned row.** `speaker-ecapa` is a sha256-pinned registry row, so the lazy first-use download is gone.
5. **Resolved: the RNNoise download is pinned.** The URL is commit-pinned and the sha256 and size are verified. The CDN object upload remains operator work (issue item 1). The read-only [public mirror check](setup.md#check-a-public-bootstrap-mirror) covers item 3 and reports availability without verifying integrity. It resolves the manifest's exact Hugging Face repositories anonymously before any CDN HEAD; the declared turbo metadata endpoint returned HTTP 401 on 2026-11-04, so the current complete inventory fails closed. Runtime pins and fallbacks remain unchanged.

### Decision: Dependencies and models must permit paid hosting

<!-- decision
id: D-licences-permit-paid-hosting
status: accepted
date: 2026-11-12
decided-by: calebn
evidence:
- #3773
- Owner: "I'm never going to sell the direct DAW software"
manual-review: whoever adds a dependency or model checks its licence allows use behind a paid hosting service
-->

The app itself is never sold, but paid hosting is planned, so licences must
allow it. The current speaker and noise reduction models stay unless legal
precedent changes.

## Decisions (closed)

- The ONNX ECAPA embedding on `onnxruntime` was chosen and shipped (#1998); torch is not in the packaged runtime.
- The silent mock fallback was replaced by an explicit unavailable state (#1999).

### Decision: Speaker recognition ships as a light ONNX model offered at setup

<!-- decision
id: D-speaker-model-offered-at-setup
status: accepted
date: 2026-10-21
decided-by: calebn
evidence:
- #1998
- #2046
- Owner: "It should be one of the models offered during set up"
enforced-by:
- tests/test_model_registry.py::test_registry_rows_and_tiers
-->

The desktop app uses a lightweight ONNX speaker model. Setup offers it, and a
bare `podcast bootstrap` installs it with the other models.

### Decision: The app asks before downloading a model

<!-- decision
id: D-ask-before-model-download
status: accepted
date: 2026-10-21
decided-by: calebn
evidence:
- #2046
- Owner: "we should still ask the user if they want to download something"
enforced-by:
- tests/test_model_needed_jobs.py::test_export_failure_carries_the_model
- tests/test_model_needed_jobs.py::test_split_worker_failure_carries_the_speaker_model
manual-review: a new model use is checked to ask first, show progress and mark the unavailable action the same way as the others
-->

Nothing downloads without being asked for, and downloads show progress. A
declined model can be downloaded when an action later needs it, and actions
that wait on a model are marked the same way everywhere.

### Decision: One best model and one runtime for each operation

<!-- decision
id: D-one-model-per-operation
status: accepted
date: 2026-10-24
decided-by: calebn
evidence:
- #2259
- Owner: "I just don’t want multiple models who do the same thing"
manual-review: the reviewer of a new model or runtime checks that it replaces rather than duplicates
-->

There are no duplicate or fallback model chains. Between comparable models the
one that fits the existing framework wins; download size is not the key
factor, and cleanup comes before CPU or GPU tuning.
