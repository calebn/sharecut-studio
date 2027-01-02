# Setup

## Requirements

- Python 3.11+
- A matching FFmpeg and FFprobe 9.0.2 or later 9.x pair for source installs. Desktop releases include the pinned 9.0.2 pair.
- [uv](https://github.com/astral-sh/uv) (recommended; `install.sh` falls back to a plain `.venv` + `pip` if not present)
- For the ShareCut Studio viewer only: Node.js 24+ (npm) to build `gui/web`

### Decision: ShareCut is licensed AGPL-3.0-or-later

<!-- decision
id: D-licence-agpl
status: accepted
date: 2026-11-11
decided-by: calebn
evidence:
- #3772
- Owner: "Yes, let’s do it."
manual-review: a change to the licence files or package metadata needs the owner
-->

The project is licensed AGPL-3.0-or-later.

## Full local install

Recommended contributor path (tests + GUI API + relay + prosody):

```bash
git clone https://github.com/calebn/sharecut-studio.git && cd sharecut-studio
./install.sh
# Optional: persist a smaller model, or download Whisper during install
# ./install.sh --whisper-model small.en
# ./install.sh --bootstrap-whisper
# PODCAST_WHISPER_MODEL overrides prefs.yaml (and the pipeline YAML default)
source .venv/bin/activate   # or prefix commands with: uv run
podcast doctor
```

`./install.sh` runs `uv sync --extra dev --extra gui --extra relay --extra prosody` when `uv` is available (pip fallback installs the same extras). It does **not** put `podcast` on your global `PATH` — use the venv or `uv run`.

The `dev` extra requires `coverage[toml]>=7.16.2`; `uv.lock` pins coverage 7.16.2.
Uvicorn's standard extra resolves uvloop 0.23.0 on its existing supported platforms;
this fixes its deprecated coroutine check on Python 3.14 while retaining `auto` loop selection.
To reproduce the required Python CI runtime in an isolated checkout, run:

```bash
uv sync --python 3.14 --extra dev --extra gui --extra relay --extra prosody
COVERAGE_CORE=ctrace uv run --no-sync make test
```

For a packaged Sharecut Studio app on macOS, Linux `.deb`, or AppImage, use the native app menu's **Install or Update Command Line Tools…** to install or refresh `podcast` and `podcast-mcp` in `~/.local/bin`. The app offers this once after its first successful engine start. Add `~/.local/bin` to your shell PATH if the app reports it missing. Commands that already exist are not an error: missing ones are added, ones ShareCut installed earlier are updated, and anything else is kept unless you choose Replace (the original is saved as `<name>.sharecut-backup`). **Command Line Tools Status…** shows what is installed. The same menu removes only commands owned by this app. AppImage installs wrappers that call the absolute `.AppImage` path, so keep the AppImage at that path; after moving it, run Install or Update again from the new path. You can also run `SharecutStudio.AppImage --cli <podcast arguments>` or `SharecutStudio.AppImage --mcp <podcast-mcp arguments>` directly.

The core install includes `filelock` to coordinate transcript-refine status
decisions between local pipeline, CLI, and MCP processes.

If doctor reports missing or unsupported FFmpeg, install a matching supported pair
or use the [prebuilt importer](#acquire-the-pinned-ffmpeg-pair). Run `podcast doctor`
again after setting the executable paths.

Optional next steps:

```bash
podcast bootstrap
cd gui/web && npm ci && npm run build && cd ../..   # ShareCut Studio static assets
make hooks                                          # lint-staged + check-only pre-commit hooks
make worktree-setup                                 # per git worktree: hooks + venv (incl. pre-commit) + gui/web node_modules
podcast gui --project /path/to/episode.sharecut
```

The pre-commit hook and `make worktree-setup` source `scripts/node-env.sh`, which puts the Node major pinned in `.nvmrc` first on `PATH` from nvm's install tree (`$NVM_DIR/versions/node`). Shells that don't load nvm, such as git hooks and agent shells, still get the pinned Node instead of an older default. If that version isn't installed, the script warns; run `nvm install` in the repo.

The opt-in editor profiler also needs the Playwright Chromium install:

```bash
npm --prefix gui/web run test:e2e:install
npm --prefix gui/web run profile:remaining -- --preset small --out /tmp/editor-profile
```

Run GUI browser scenarios through the npm E2E wrapper, which owns private registry
and identity files. `make ux-demo-screens` copies the existing showcase fixture and
prepares guest shares in the same invocation. Run `make ux-demo` separately when
you want to rebuild that fixture.

`profile:remaining` builds disposable media fixtures and serves the production
GUI; `profile:compare` freezes or applies worker-specific diagnostic budgets.
See [editor responsiveness profiling](testing-e2e.md#large-project-browser-profile-opt-in)
for independent repetitions, retained evidence, and cold-cache limits.
`make profile-seek-trim OUT=/tmp/seek-trim` runs the two-task
[seek and trim profile](testing-e2e.md#seek-and-trim-profile-opt-in) and prints a
summary table.

## Maximal install (all extras)

Install **every** pip extra. No extra pulls torch; the download beyond `./install.sh` is the models `podcast bootstrap` fetches: the word aligner, ~360 MB, and the speaker model, ~83 MB. The speaker model downloads from the owner CDN that official builds embed; a source checkout has none and needs one of the [speaker-model](#speaker-model) options.

```bash
git clone https://github.com/calebn/sharecut-studio.git && cd sharecut-studio
uv sync --all-extras
source .venv/bin/activate   # or: uv run …
podcast bootstrap
podcast doctor
# Optional ShareCut Studio UI (Node 24+):
cd gui/web && npm ci && npm run build && cd ../..
```

Without `uv`:

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[all]"
source .venv/bin/activate
podcast bootstrap
podcast doctor
```

## Frontend exporter dependencies

CI's `frontend-suite` uses the `frontend-exporters` dependency group in
`pyproject.toml`. Its six roots share the project's constraints, and `uv.lock`
pins their transitive dependencies. The shared installer selects this group with
`environment: frontend-exporters`, installs the locked export, validates its
closure, and skips editable project installation. The four generated-file checks
run against checked-out source after `npm ci`. Contributor installs and browser
suites keep their existing extras. See [locked Python installation](testing-ci.md#locked-python-installation).
CI places pytest, browser, and extras temporary work in [private disk temporary storage](testing-ci.md#temporary-storage), admitted by the production privacy guard.

## Optional downloads and extras

### Pip extras

| Extra | Adds | When you need it |
|-------|------|------------------|
| *(core)* | typer, faster-whisper ≥ 1.1 (VAD, `hotwords`, `hallucination_silence_threshold`), PyAV ≥ 11 and < 19 (faster-whisper 1.2.1 passes `metadata_errors` to `av.open`, which PyAV 19 rejects), mcp ≥ 2.2 and < 3 (`mcp/args.py`, `mcp/tool_errors.py` and `gui/host_mcp.py` rely on SDK internals; their client tests catch drift on a minor bump), onnxruntime + huggingface-hub ≥ 2.0 (its `httpx2` HTTP stack; used by forced alignment when its optional model is installed), cryptography ≥ 48 (not on iOS; RFC 9180 HPKE with the X-Wing KEM for guest inbox pickup; 48 is the first whose wheels carry ML-KEM), … | Always — `uv sync` with no extras |
| `dev` | pytest, coverage, mypy, basedpyright, ruff, bandit, vulture, deptry, pre-commit, pyaaf2 | Running `make test` / `make lint-py` / `make typecheck`, local `basedpyright` IDE feedback, check-only commit hooks, and AAF export tests |
| `gui` | fastapi ≥0.116.1, starlette ≥0.47, anyio ≥4, uvicorn, httpx, boto3, websockets ≥14 | `podcast gui` / review share host |
| `relay` | fastapi ≥0.116.1, starlette ≥0.47, uvicorn, websockets ≥14, cryptography ≥47 (Ed25519 lease signing) | `podcast-relay` edge process |
| `object-store` | boto3 | Optional S3-compatible review media (also pulled by `gui`) |
| `prosody` | `praat-parselmouth` (Praat in Python; no torch) | `analyze_prosody` pipeline step / `audition_context` prosody window — [pipeline.md § Prosody profile](pipeline.md#prosody-profile) |
| `aaf` | pyaaf2 1.7.1 | Experimental editable AAF export — [daw-editing.md § Experimental AAF export](daw-editing.md#experimental-editable-aaf-export) |
| `all` | union of runtime extras (not `dev`) | Same as `uv sync --all-extras` for product stacks; add `--extra dev` for tooling |

The `dev` extra also includes `basedpyright` (configured in `[tool.basedpyright]` with `typeCheckingMode = "standard"`, matched by `.vscode/settings.json` for local editor and Ruff defaults). Run `uv run basedpyright` locally when desired; it is local developer tooling only and adds no CI jobs.

The `gui`, `relay`, and `all` extras require OpenTelemetry API below 1.46 in the
wheel metadata. FastAPI 0.165.1 uses the older `get_logger` signature, so clean
installs that resolve OpenTelemetry API 1.46 return HTTP 500. Remove the cap when
supported FastAPI releases handle the new signature and a clean wheel install
passes the HTTP smoke check.

`faster-whisper`, `av`, `onnxruntime` and the `gui` extra's `uvicorn[standard]` (uvloop, httptools, watchfiles) carry the marker `sys_platform != 'ios'`, beside a plain `uvicorn` line in `gui`. The markers let an iOS payload resolve from `uv.lock` without the host-only wheels ([cross-platform-byok.md](cross-platform-byok.md), [contributing.md § Host platform](contributing.md#host-platform)).

**Licensing note:** `av` (PyAV) binary wheels bundle a GPL FFmpeg build (including x264/x265), and the optional `prosody` extra (`praat-parselmouth`) is GPLv3. Both are compatible with ShareCut's `AGPL-3.0-or-later` license; see [`THIRD_PARTY_NOTICES`](../THIRD_PARTY_NOTICES) for full third-party model and library notices.

Intel Macs use ONNX Runtime 1.23.2, the latest release with Intel macOS wheels.
The pin lives in `pyproject.toml`'s `[tool.uv] constraint-dependencies`, not in
`[project]` dependencies, so Dependabot keeps updating onnxruntime on other
platforms without proposing an Intel bump that has no wheel. A plain `pip install`
on an Intel Mac also lands on 1.23.2, because later releases ship no Intel wheel.
The ONNX Runtime library requires macOS 13.4 or later. The desktop package
requires macOS 14 or later. Use Python 3.11 through 3.13 for an Intel source
install. The Intel desktop package includes Python 3.12 and accepts verified
models only. Models and `podcast bootstrap` identify the
setting to clear if you configured a custom model.
Unset `PODCAST_MCP_WORD_ALIGNER_MODEL` and `PODCAST_MCP_SPEAKER_ECAPA_MODEL` to
use the verified downloads on Intel. The bundled Silero voice activity model
needs no separate download.

`./install.sh` installs `dev` + `gui` + `relay` + `prosody`. It deliberately skips `object-store` and `all`.

Speaker recognition has no pip extra: it runs the ECAPA ONNX model on core `onnxruntime`. The embedding speaker commands (`enroll`, `score`, `compare`, `label`, `gate-track`, `attribute`, `split`) and the Split prompt on a Prepare Source card report `model_needed` (HTTP 409, with the `podcast bootstrap --component speaker-ecapa` command) when the pinned ONNX model is not downloaded. When a configured `PODCAST_MCP_SPEAKER_ECAPA_MODEL` file is missing or does not load, they report `speaker_backend_unavailable` with advice to repair the file or unset the setting; downloading cannot help while the setting points to a missing file. `podcast setup` shows the model's diagnostic hint beside its existing bootstrap command. A speaker model that matches its pin but cannot load on this machine (for example a broken `onnxruntime`) shows as `unsupported` with the load error. That check is remembered per running process (a separate `podcast setup` or a restarted Studio starts without it). It runs after a download that changed the file or to retry a remembered failure, and when a loader first uses the model, and it clears when the file or `onnxruntime` changes; status checks never load it, and a remembered failure never refuses a run, because the loader tries again. A download that cannot load finishes with a `[warn]` line (and no `[ok]`) in `podcast bootstrap` and the job message "Download finished, but <model> cannot be loaded on this machine"; to retry, run `podcast bootstrap --component <id>` again, because Studio hides **Get** on an `unsupported` row. `podcast setup` prints an unsupported model's hint. The commands do not run on the development mock, while the pipeline's speaker pass skips with "speaker model not downloaded" (the ONNX file is missing) or "speaker recognition unavailable"; `audition_context` leaves `speaker_roles` out. Set `PODCAST_SPEAKER_BACKEND=mock` only to develop against the mock; Split speakers still refuses it (#1999).

Split speakers does not pull apart voices talking at once. By default (the Studio Split prompt and `podcast speaker split`) that stretch plays once, on one track; `--crosstalk both` plays it on every talking speaker's track instead.

**Clean-install check.** `pip install "podcast-mcp[extra]"` ignores `uv.lock`, so an extra can break on a newer transitive release while a locked `uv sync` still works (#1168). `tests/test_extras_import.py` builds a fresh unlocked venv per extra, installs the project with it, and imports the modules the code uses. It is opt-in because it downloads wheels. The path-filtered, weekly `extras-import` workflow runs it; run one extra locally with:

```bash
PODCAST_CHECK_EXTRAS=1 uv run pytest --no-cov -k prosody tests/test_extras_import.py
```

A new extra must be added to `EXTRA_IMPORTS` in that file; a fast test fails otherwise.

### Bootstrap cache downloads (`podcast bootstrap`)

Assets land under `~/.cache/podcast_mcp/` (override with `PODCAST_MCP_CACHE`). The rows below are the model registry (`engines/models/registry.py`); `podcast bootstrap --component` choices, the Studio setup status and `podcast setup` all derive from it. A bare `podcast bootstrap` installs the `required` and `recommended` rows, which is every row (`whisper`, `rnnoise`, `word-aligner`, `speaker-ecapa`, and `video-faces` when video is on). Studio's **Get ready** card downloads the same bundle (about 2 GB with the default Whisper size). `podcast setup` prints each model as ready or missing, with the `podcast bootstrap --component <id>` line that fixes it. The word aligner is reported `unsupported`, with the load error, like the speaker model (see [Speaker model](#speaker-model)) when its pinned files match but the ONNX model cannot load; the same per-process check applies. A bad `vocab.json` is not a model-file load failure and is not remembered. Silero VAD ships inside `faster-whisper`, so it has no row and is not in the bootstrap status; `podcast doctor` reports it on its own line. For every other row doctor prints one line with its state: `installed` (no path) when installed, `not downloaded` with the `podcast bootstrap --component <id>` command when missing, the pin or load message otherwise (a pin mismatch fails the check). When the file is missing because an override variable points at nothing, or the speaker model's build has no download source, the line carries the registry's own advice instead of the bootstrap command, which would not fix it. Whisper keeps its own variant-aware line. Doctor never loads a model, and a file set through an override variable (`PODCAST_MCP_RNNOISE_MODEL`, `PODCAST_MCP_SPEAKER_ECAPA_MODEL`) is only checked for existence, never loaded, so `installed` does not mean it works.

**Import while setup is running.** When a complete Home import needs a transcription
model, the local Studio host queues the episode's first Prepare run. Home Recent and
Prepare show **Waiting for setup**. Studio starts the run when its selected models are
ready and the pipeline slot is free, including while another episode is open. While a
Studio download still has the word aligner to fetch, the run waits for that too, so the
first transcript gets precise word times; if it fails or is cancelled, the run starts
without it. A waiting
episode uses the Whisper variant being downloaded or the current Studio default. Setup
downloads still start only when requested. The queue belongs to the local Studio host
and can resume when it next opens. A Run request through the same Studio host
reports the pending setup intent. If a run stops because a model is still missing, the
episode stops showing **Waiting for setup** and Run works as usual. Studio tries the
queued run again after its next download, or once more when it next starts, and the
episode shows **Waiting for setup** again while that download runs. A model
installed with `podcast bootstrap` is picked up when Studio next restarts or when you
press Run. A queued run that ends for any other reason is removed, so start it again
with Run. A queued run survives an unmounted drive, except that a project file stored directly at the top of a drive is dropped if the drive is unmounted; press Run to start it again. If only the project
file is deleted from a folder that is still there, the run is dropped. If you move the
episode's folder with Studio's Move (Settings, Saved in), the queued run follows it. If the
folder is moved some other way or deleted, the entry stays but never starts: import the
episode again from its new place. Standalone CLI and MCP import and pipeline commands keep their explicit run behavior.

**Download progress and failures.** A download reports bytes against a total when its source gives one: the CDN or upstream stream uses `Content-Length`, a pinned Hugging Face snapshot (the word aligner and the catalog Whisper sizes) sums the files a dry run says it will fetch, and an unpinned Whisper size (CLI only; Studio does not download one) has no byte source, so it shows the registry's size text with no percentage. On a terminal `podcast bootstrap` draws a byte bar; piped, it prints `[get] <id> (<size>)` before each model and `[ok]` / `[fail]` after (see [cli-progress.md](cli-progress.md#podcast-bootstrap)). A failure is one of `http` (with the status), `pin_mismatch`, `network` or `disk`, worded in plain text that names no path, URL or environment variable; the cause with its traceback is logged at warning level (`podcast bootstrap` keeps it off the terminal unless `PODCAST_DEBUG=1`). In the CLI, a `pin_mismatch` ends with the `podcast bootstrap ... --upgrade` command that fetches the model again. Studio reports that the downloaded model is not the expected version and offers an in-app retry. Anything else is a bug: it is logged and reported as "<model> could not be installed." with no detail, in the `[fail]` line, the job and the progress events. A Studio bootstrap job carries `download` (`component`, `bytes`, `total`; null between downloads) and, once a component failed, `failure` (`kind`, `status`, `plain`). For a known failure its `error` is that `plain` text; for an unexpected one `error` is the generic text and `failure` is null. The Models sheet uses the capability name when a failure names a known model. If a job-level error names one known model, other affected rows show the generic download failure. Cancelling a job stops a CDN stream within about a megabyte. Pinned snapshots do not rely on that: only the plain HTTP fallback below is asked to stop at its next byte update, which the library delivers from its download threads. Pinned snapshots download with the fast Xet transport in a child process (`python -m podcast_mcp.util.hf_fetch_child`, started with the same interpreter), because Xet swallows exceptions from the progress callback and reports nothing until a file ends. The parent measures the bar from the size of the repo's `blobs` folder in the cache every 0.25 s, so it moves in bursts (on a fast link `tiny.en` showed about five distinct values and `small.en` about seven) rather than smoothly, and it ends at the total when the child finishes. The `.incomplete` files give no finer signal: measured on Linux, `model.bin`'s partial is not preallocated (allocated bytes equal `st_size`, to the block) and it grows in large steps (`tiny.en` jumped 14, 31, 46 and 67 MB within 30 ms after about 6 s, `small.en` took 29 distinct sizes over about 4 s with plateaus of up to 1 s), so on macOS, where hf_xet writes in even bigger chunks, the bar may sit still and then move in large steps (`tiny.en` may show nothing until it is done). The parent checks for Cancel on every 0.25 s poll, even while no bytes arrive (a stalled hub), and kills the child's process group (its whole tree on Windows) within a fraction of a second, so it also stops a multi-file snapshot at once; the child exits by itself if the app dies, and scratch files a killed app left in the cache folder (`.fetch-child-*`, older than an hour) are removed at the next child download. huggingface_hub 2.4.0 (the version installed here; checked in its `file_download.py`) names every partial blob `<sha>.<random>.incomplete` in the repo's `blobs` folder, for the Xet and the plain HTTP transport alike, and the next download picks a new random suffix, so it never reuses or removes one (a cancelled 335 MB partial once stayed, and a 484 MB model took 783 MB). The in-process download unlinks its own partial when it fails or is cancelled; a killed child cannot, which is why the parent does. An earlier 2.x release may still use the resumable `<sha>.incomplete`; that was not checked. The parent therefore records the repo's `*.incomplete` files before it starts the child and, once the child is dead and reaped after a Cancel, a failure or a death with no result, deletes the ones it did not find (best effort). Nothing from that fetch is left on disk after Cancel, a pre-existing partial is kept, and a retry (or an app restart) starts the file again from the beginning with the bar at zero. At the start of each child fetch it also removes `<sha>.<random>.incomplete` partials of this repo that were not modified for over an hour (left by a SIGKILLed app); a single-dot `<sha>.incomplete` (an older hub's resumable partial) and recently modified files (another live download) are never touched. If the child cannot run (no `hf_xet`, the host cannot start programs, or it leaves no result), or it fails with an hf_xet error, its last 2 KiB of stderr is logged at warning level and the download runs once in the app over plain HTTP in 1 MiB steps with Xet turned off for its length, as before. A network failure's result line also carries `cause`, one word from the closed list in [gui-mobile.md](gui-mobile.md#iphone-model-downloads-trust-roots-and-the-failure-cause-4195) read from the exception types, never its text. The child marks the error with `"xet": true` in its result line when the failing exception is an hf_xet failure: a class defined in the `hf_xet` module (`XetAuthenticationError` and kin), or a `RuntimeError` whose message starts with one of `Task error`, `File reconstruction error`, `CAS Client Error` or `Data processing error`. The second form is the real one: hf_xet's Rust core raises a plain `RuntimeError` with no `hf_xet` frame in its traceback, so a frame or class check never sees it (with huggingface_hub 2.4.0 and a refused Xet token it reads `Task error: File reconstruction error: CAS Client Error: Request error: HTTP status client error (401 Unauthorized), domain: https://cas-server.xethub.hf.co/v2/reconstructions/<hash>`, raised from `session.new_file_download_group`). A class named `Xet*` that is defined elsewhere does not count, and neither does a message with the prefix in the middle. That marker is the only fallback rule; the number of bytes seen does not matter, because a first download fetches the small files over plain HTTP before `model.bin`, and a real Xet transfer reads 0 bytes for its first seconds. Blobs the child already finished stay in the cache; the plain path reuses them when the download is not forced, but a `force_download` run (a forced bootstrap or the refetch after a pin mismatch) fetches every file again. In that fallback the hub writes its partial as `<sha>.<random>.incomplete` like any other and deletes it itself on failure or Cancel. A `disk` error that hf_xet's core raises as a plain `RuntimeError` (its message says `No space left`, `ENOSPC` or `disk full`) is classified as `disk` before the Xet rule, so a full disk never falls back: the child reads every `(os error N)` from the message with the host OS's table (POSIX `ENOSPC`, `EDQUOT`, `EROFS`; on Windows 112 and 39 are a full disk, 1295 quota, 19 read-only, and the same numbers on other OSes mean nothing), so a strong disk code or the text `No space left` or `ENOSPC` usually takes precedence over transport words. An explicit Xet HTTP error response such as HTTP 507 uses the plain HTTP fallback even if its message contains disk error text or numbers. Otherwise, transport wording such as `connection` or `timed out` takes precedence over access denied and bare `disk full`. Only an hf_xet-shaped error is read this way. The person sees the plain disk-full text. When the download does fall back, `podcast bootstrap` prints one `[note] <label>: the fast transfer failed, so it is retrying over the standard connection, which is slower.` line on stderr before the model's `[ok]` line, the install result carries it as `notice`, and a Studio job's events (and `--json-progress`) carry it as a `message` event on the `bootstrap.bytes` task; the text names no path, URL or setting. The `[note]` line is printed only when the install succeeds: a download that fails after the fallback prints the `[fail]` line alone, though a Studio job still gets the `message` event. The notice is raised on the install thread, not the fallback worker. The final progress value after a mid-way fallback is the total, even though the hub skips the blobs the child finished and its own count stops short. An `http` error (the hub said no, including a 404 or 403 the hub library wraps in `LocalEntryNotFoundError`, found through `__cause__`), a `disk` error (full or unwritable), a pin mismatch and a plain `network` error never fall back: plain HTTP would only repeat the http, disk and pin failures, and an unreachable hub is not waited on twice. A force or pin-mismatch refetch within one download does not start the child again after it failed on Xet (a child that merely could not start, or left no result, is tried again). Every plain HTTP download that reports progress, including that refetch, runs on the worker thread with the heartbeat below. The bar never moves backwards across the fallback: the parent reports the highest value shown so far. Cancel during the fallback is honoured: the in-process download runs on a worker thread while the caller ticks the progress callback every 0.25 s, so Cancel (or a `KeyboardInterrupt` while waiting) returns at once even if the hub is paused, and the worker stops at its next byte update. Until then the worker keeps the process-wide plain HTTP settings and the hub's blob lock, so that bound is the hub's next byte or its socket timeout, not the Cancel; the bar moves smoothly there, but a larger model downloads more slowly. Set `PODCAST_HF_IN_PROCESS=1` to force that path. Measured on one fast link (one run each): `small.en` took 9.3 s in the child against 18.9 s over plain HTTP; `tiny.en` about 6 s in the child. `tests/test_hf_fetch_child.py` checks the child, its progress, Cancel and the fallback against a local hub, `tests/test_hf_xet_fallback.py` the hf_xet fallback rules, `tests/test_hf_cancel.py` the plain HTTP path, and `tests/test_hf_real_tiny.py` both against the real `tiny.en` repo (run by hand with `PODCAST_TEST_NETWORK=1 .venv/bin/python -m pytest --no-cov -m e2e_real tests/test_hf_real_tiny.py`; no CI job runs it yet).

| Component | What it fetches | Needed for |
|-----------|------------------|------------|
| `whisper` | A `faster-whisper` model (`--whisper-model large-v3-turbo` by default) | Required before pipeline/transcribe runs. Pipeline Run will not auto-download; use bootstrap, the ShareCut Studio Setup card on Home (or the Models sheet), or the Pipeline picker. Smaller sizes (`tiny.en` … `medium.en`, `large-v3`) trade accuracy for disk. The `.en` sizes and `distil-large-v2`/`distil-large-v3` read English only: asking one to transcribe another language is refused with `transcription_language_unsupported` ("The transcription model <size> reads English only, so it can't transcribe language 'de'. Set the language to English or use a multilingual model."), the same wording as on the iPhone, instead of returning English text. The refusal comes before any model load or cache read; a language of none, `auto` or `en` is unaffected. On the iPhone host the row is a whisper.cpp file instead: `small.en-q5_1` (190 MB, default) or `base.en-q5_1` (60 MB, less accurate), downloaded from Hugging Face with a sha256 and size pin ([transcribe-backends.md](transcribe-backends.md#iphone-models)); a file counts as installed when its size equals the pin (a stat, no hash), and a file of another size reads as missing until Get downloads it again; the pinning paragraph below does not apply to them. Catalog sizes are pinned: `podcast_mcp.engines.models.whisper.WHISPER_PINS` records the Hugging Face revision and every file's sha256. They are hashed uncached at download, by the pre-run gate and at load (each about 1–3 s for the large models, on every run that transcribes), and memoised per file in status checks (Pipeline badge, bootstrap status, the catalog picker, Studio's early Run check, `podcast doctor`). A mismatch that survives the download reports `[fail] whisper: Whisper speech model downloaded but isn't the expected version. Run: podcast bootstrap --component whisper --whisper-model <model> --upgrade` (status checks name the same command); any download (`--upgrade`, a plain bootstrap, or a Studio **Download**) re-fetches a cached snapshot that fails its pin. A catalog snapshot cached at another revision reads as not downloaded until bootstrap fetches the pin. Other faster-whisper sizes (`tiny`, `base`, `large-v2`, `distil-*`, …) are unpinned. Studio (Get ready, `POST /api/bootstrap/run`, the Studio-hosted MCP `model_download`) downloads only the six catalog sizes and refuses any other with HTTP 400 `bootstrap_whisper_unsupported_size`, including a size set by `PODCAST_WHISPER_MODEL` or saved preferences; download another size from a terminal with `podcast bootstrap --component whisper --whisper-model <size>`. The Models picker offers three sizes today; the API accepts the six catalog sizes. In a bundle such as Get ready, an unsupported saved size is skipped: the other models still download, the Whisper row stays missing, and its own Get shows why. |
| `rnnoise` | An RNNoise `.rnnn` model | `noise_reduction_rnnoise` FX preset, or the `arnndn` effect without `params.model`: adding either to a track without the model is refused (`model_needed`) instead of failing at render. A default-path file that is not the pinned sha256 (truncated or wrong) shows **Update** and is re-downloaded by a plain `podcast bootstrap --component rnnoise`; a file supplied through `PODCAST_MCP_RNNOISE_MODEL` is never hashed. A custom model you want to keep belongs there, because a different file at the default path shows **Update** and is refused until replaced |
| `word-aligner` | Pinned wav2vec2-base CTC ONNX snapshot (~360 MB, English; **recommended**: installed by a bare `podcast bootstrap` and by Studio's **Get ready**, or by name; once downloaded, `transcribe.forced_alignment.enabled` (default unset) turns forced alignment on by itself. Without the snapshot, unset remains unavailable and an explicit `true` blocks the run with this command; Studio shows that saved request checked and lets a person turn it off. #780. Every snapshot file (`vocab.json`, `config.json`, `preprocessor_config.json`, the ONNX) is checked against a pinned per-file sha256 manifest at download, at load (before `vocab.json` is read) and in status checks (Pipeline badge, bootstrap status, `podcast doctor`; memoised per file on path/size/mtime) and, uncached, in bootstrap's cache check, so a corrupt or swapped snapshot is re-fetched instead of skipped (and reports [fail] if the fresh download still does not match), and any download (including Studio's **Get** action for Word timing) re-fetches it; a failed load is not retried for the rest of that run) | `transcribe.forced_alignment.enabled`; `PODCAST_MCP_WORD_ALIGNER_MODEL` points at a local snapshot dir. Studio: **Get** on the Word timing row of the Models sheet or the approximate-timing row in Prepare (`POST /api/bootstrap/run` `components: ["word-aligner"]`); `GET /api/bootstrap/status` lists it in `models` (`id: "word-aligner"`, `tier: "recommended"`, so never in `ready`). The status check hashes an unchanged snapshot once per process, keyed by path/size/mtime/pin, and remembers a pin mismatch the same way until a re-download changes the file. |
| `speaker-ecapa` | Pinned ONNX build of the SpeechBrain ECAPA speaker-embedding network (~83 MB, Apache-2.0; **recommended**: installed by a bare `podcast bootstrap` and by Studio's **Get ready**, or by name). Runs on `onnxruntime`, so it needs no torch and works in the packaged app. It is the only speaker model. Checked against its pinned sha256 at download and in status checks, and against its pinned size_bytes after download. | Speaker enroll, score, attribute, gate-track and split. `resolve_speaker_backend()` returns it (`ecapa-onnx`); its embeddings match SpeechBrain ECAPA (cosine 1.0, `scripts/export_ecapa_onnx.py`), so profiles enrolled with SpeechBrain keep matching. `PODCAST_MCP_SPEAKER_ECAPA_MODEL` points at a local ONNX file. Official builds embed the first-party CDN origin at build time and download the file from it; a source or fork build has no origin until you set one (see [Speaker model](#speaker-model)). The sha256 pin rejects any other bytes. |
| `video-faces` | YuNet, the small face finder of the OpenCV Zoo (~0.2 MB, MIT) | **Auto-frame** in Reframe and on the phone, and **Auto-frame all shots**. Listed, and part of a bare `podcast bootstrap`, only where video is on (`PODCAST_VIDEO`). Auto-frame without it answers `model_needed`, and Studio offers it with one press. `PODCAST_MCP_YUNET_MODEL=/path/model.onnx` uses a file you hold (not pin-checked) |

Pinned Hugging Face downloads started by ShareCut share one lock per repository in each local cache. If the initial size lookup is slow, Setup shows progress without a byte total and you can cancel before file transfer starts. A retry for the same repository waits for the pending lookup to finish and can also be cancelled. Cancelling a plain HTTP fallback returns promptly, and the next install waits until the first worker stops writing. Separate repositories and caches can download independently.

**Word aligner tiers.** `word-aligner` bootstraps the single pinned tier the
pipeline uses (`onnx-base`); `scripts/benchmark_forced_aligners.py` benchmarks
ONNX candidates only (the torch `torch-large` comparison backend was removed in
#2257; its #641 measurement stays in the test-results record). The
shipped `onnx-base` tier's measured cost and accuracy on real audio are in
[docs/testing.md § Shipped pass results (#715)](test-results.md#shipped-pass-results-715).

**Pinned model manifests (#728).** The word aligner (`onnx-base`) and the
Whisper catalog sizes (below) are pinned to a Hugging Face revision plus a
per-file sha256 manifest (`util/model_manifest.py`, a shared
`FileManifest`/`PinnedSnapshot`/`manifest_mismatch` used by both catalogs).
Every downloaded file is verified, not just the model weights, so a swapped
`vocab.json` or tokenizer config is caught before it can silently shift
transcript or alignment output. Pins live in `engines/models/word_aligner.py`
(`WordAlignerModel.file_sha256`) and `engines/models/whisper.py` (`WHISPER_PINS`).
Hashes were obtained from a clean download of the pinned revisions on
2026-09-28: LFS files (weights) use the hub's LFS sha256
(`HfApi().model_info(..., files_metadata=True)`); small non-LFS files are the
sha256 of the bytes at that revision, whose git blob id and size were checked
against the same call. To re-pin (a new upstream revision or a compromised
pin), bump the revision and every file's hash together in one change — for
the word aligner, also update `tests/fixtures/word_boundary/candidates.json`,
which a test asserts equals the production catalog. gitleaks-history reads a
sha256 on a line that names a token (for example `tokenizer.json`) as a
generic API key; `.gitleaks.toml` allowlists the two pin shapes in
`engines/models/whisper.py` and `engines/models/word_aligner.py` (`_…_SHA256 = "…"` constants
and `("<file>", "…")` manifest entries), so keep new pins in one of those
shapes ([docs/testing.md § Credential history
scanning](testing.md#credential-history-scanning)).
A pinned repo that moves on Hugging Face keeps its commit and files, so its
`PinnedSnapshot` names the new repo in `hf_repo` and the old ones in `former_repos`
(#3773: `large-v3-turbo` moved from `mobiuslabsgmbh/faster-whisper-large-v3-turbo` to
`dropbox-dash/faster-whisper-large-v3-turbo`). Before any local lookup or download,
`adopt_former_cache` renames a `models--<old>` cache folder that holds the pinned revision to
`models--<new>`, as long as the new folder does not exist yet; snapshot links are relative,
so they still resolve (a linked folder is renamed as a link), and every file is still
checked against the manifest. A folder that
cannot be renamed (for example in use on Windows) is left in place and the model downloads
under its new name; **Remove** frees both folders.
`GET /api/bootstrap/status` and the Pipeline tab's component badges read one record per registry model
(`model_status`): `id`, `label`, `purpose`, `tier` (`required` or `recommended`), `model`
(the variant), `size` and `size_bytes` (`null` when unpinned; the word aligner carries its approximate size, the speaker model its pinned size; Whisper follows `?whisper_model=`),
`state` (`installed`, `missing` or `update_needed`), `path`, and for a model that is not installed a
`hint` and a `bootstrap` command. A pin mismatch (Whisper, word aligner or speaker model) is `update_needed`, the
mismatch is the `hint`, and the `--upgrade` `bootstrap` command names the model. The bootstrap route
lists the records as `models`, in registry order, and puts FFmpeg under `tools.ffmpeg`
(`state`, `source`, `hint`, `version_problem`); `version_problem` is `null` unless a discovered or explicit FFmpeg or FFprobe runs, or an in-process build reports a leading version outside the FFmpeg policy, and it is the wrong release (never for a desktop bundle or a non-versioned or unreadable build id), then `{kind: "unsupported" | "mismatch", found: {ffmpeg, ffprobe}, needed}` with parsed versions only (for `unsupported`, a tool that is fine or an in-process `ffprobe` is `null`; for `mismatch` both versions are set) and no path; `ready` is FFmpeg plus every `required` model installed. The Pipeline
config `components` map is the same record keyed by id. `ok`, `pin_mismatch`, `required_for_first_run`,
`opt_in` and the `components`, `default_components`, `optional_components` and `opt_in_components`
lists are gone. `sharecut setup` prints `update needed` for an `update_needed` model.

**A missing model.** An action that needs a model that is not installed (or is `update_needed`) stops before it starts and says so the same way everywhere, naming the model, its size and the command that installs it: the CLI prints `Error: needs <label> (<size>); run `podcast bootstrap --component <id>` (code model_needed)` and exits 1, a Studio route answers 409 `model_needed` with the model's record so the app can offer the download, and an MCP tool returns the same text with `error_code: "model_needed"`. Nothing is downloaded until you ask: the CLI offers `Download <label> (<size>)? [y/N]` on a terminal and downloads only on `y` or `yes` and then runs the command again from its start (work done before the refusal repeats), while a pipe, `--json-progress` or `--no-input` gets the line alone ([cli-progress.md](cli-progress.md#a-missing-model)); a Studio route or an MCP tool never downloads on its own. A client should poll `GET /api/bootstrap/status` or the bootstrap job before offering a second download, since a model that is mid-download still reads as missing.

To check the shipped pins against a clean download (network; bootstrap hashes every
file uncached and exits 1 on a mismatch):

```bash
PODCAST_MCP_CACHE="$(mktemp -d)" uv run podcast bootstrap --component whisper --whisper-model small.en
PODCAST_MCP_CACHE="$(mktemp -d)" uv run podcast bootstrap --component word-aligner
```

To derive a new pin, download exactly the manifest's files at the new revision and hash
each one (repeat per catalog size):

```bash
uv run hf download Systran/faster-whisper-small.en config.json model.bin tokenizer.json vocabulary.txt \
  --revision <new-commit-sha> --local-dir /tmp/pin-check
shasum -a 256 /tmp/pin-check/config.json /tmp/pin-check/model.bin /tmp/pin-check/tokenizer.json /tmp/pin-check/vocabulary.txt
```

Optional asset mirror: set `PODCAST_BOOTSTRAP_CDN_BASE` (public HTTPS base, no trailing slash) so RNNoise tries CDN object keys from [`contracts/bootstrap-assets.json`](../contracts/bootstrap-assets.json) before upstream fallbacks. CDN bytes are only used for assets with a `sha256` pin; RNNoise is pinned, so the CDN is tried first and falls back to the commit-pinned GitHub URL on a miss. To re-pin RNNoise, run `curl -L <url> | tee f | shasum -a 256; wc -c f`, then update `url`, `sha256` and `size_bytes` together. `GET /api/bootstrap/status` lists the catalog Whisper sizes as `whisper_models` and reports whether an environment override or non-null manifest `cdn_base_default` configured a mirror. It also reports a `host` object (`name`, `can_spawn_processes`, `loopback_is_trusted`, `media_tools`, `transcription`, `folder_picker` (whether the host has an OS folder dialog; Home draws Open other and Find only when it does), from [`HostPlatform`](contributing.md#host-platform), and `video`, true when the host set `PODCAST_VIDEO` (see [video-editing.md](video-editing.md))); on a host that cannot run a component, `tools.ffmpeg` and the `whisper` row read `state: "unsupported"` with a one-sentence `hint`. Installer manifests and publishing configuration belong to the operator. Whisper still uses `faster-whisper` / Hugging Face until the mirror ships those weights (the catalog sizes at their pinned revisions). The word aligner is not in the manifest and always downloads from upstream.


#### Speaker model

The speaker model (`speaker-ecapa`) has no upstream download. Its only default source is
the owner CDN (`cdn.sharecut.studio`), a documented first-party exception to the rule that generic runtime
carries no owner host, and it is a build-time default: official builds embed the CDN
origin (`PODCAST_OWNER_CDN_BASE` at build time, recorded in the generated
`contracts/owner-cdn.json`); a source or fork build has none. Every download is
verified against the pinned sha256 in
[`contracts/bootstrap-assets.json`](../contracts/bootstrap-assets.json). Without a
base, `podcast bootstrap` reports the missing source for this component, finishes the
others and exits non-zero. In a source build, pick one:

- `PODCAST_MCP_SPEAKER_ECAPA_MODEL=/path/model.onnx` uses a file you hold (not pin-checked).
- `PODCAST_OWNER_CDN_BASE=https://your-host` (an origin that serves `models/speaker-ecapa/ecapa-voxceleb-embedding.onnx`; the file must match the pinned sha256, and `scripts/export_ecapa_onnx.py` produces a model that does not, so use it only with `PODCAST_MCP_SPEAKER_ECAPA_MODEL`).
- `PODCAST_BOOTSTRAP_CDN_BASE` (the optional asset mirror below) with the same file under its `models/speaker-ecapa/` prefix.

The environment variable beats the generated file. The base must be HTTPS on a public
host, with no user, query or fragment. An official build (`PODCAST_REQUIRE_OWNER_CDN=1`)
also fails unless the base names the documented first-party host. `scripts/owner_cdn.py write --base <origin>` records one for a build you package, and
`--cdn-base` on `scripts/ffmpeg_payload.py` wins over the environment variable. A value that
is not HTTPS, names a private host or carries a user, query or fragment is rejected and
reads as no base.

#### Check a public bootstrap mirror

Operators can check availability without downloading model payloads or writing a
mirror tree. Supply the public HTTPS base explicitly. The example hostname is a
placeholder; replace it with the operator's public base.

```sh
uv run python scripts/check_bootstrap_mirror.py --base-url https://mirror.example.test/bootstrap
```

The checker reads `contracts/bootstrap-assets.json`, or `--manifest /tmp/assets.json`.
It checks every entry with a `cdn_prefix` and fails if none remain. HTTP entries use
that prefix and their filename, or the upstream URL's basename when no filename is
specified. The checker never requests an HTTP asset's upstream URL.

For each declared Hugging Face repository and revision it sends an anonymous GET
to the fixed `huggingface.co/api/models/.../revision/...` metadata endpoint. It
requires a resolved commit SHA and the complete nonempty sibling list, including
README and metadata files. Each JSON input is capped at 256 KiB and the complete
plan at 64 objects. It validates every local field before metadata requests and
resolves the entire inventory before any CDN HEAD. It prints resolved SHA receipts
and each asset's encoded mirror path, HTTP status or safe error category.

Only metadata uses GET. Each CDN object receives one HEAD, with no response body
read, retries, GET fallback, or redirects. A redirect is unverifiable and fails.
Redirect responses close without parsing their Location headers, and malformed
HTTP responses report a safe transport error. All 2xx statuses establish
availability at check time only. They do not establish
hashes, byte integrity, or agreement with a resolved repository revision. A 403 or
405 means access is unavailable to this check; it does not prove an object is
absent. DNS names are checked syntactically and against the shared blocked-host
policy; the checker does not resolve them to prove that every DNS address is public.

The command does not consult the production private profile, Hugging Face tokens,
netrc, application Authorization headers or cookies. It preserves inherited managed
proxy and CA routing. `--timeout` is a positive finite socket timeout of at most
60 seconds, with a 10-second default. It is not a hard total deadline for DNS or
all requests. There are no upload, download-output, or production configuration
options.

Exit 0 means the full inventory was available. Exit 1 means at least one CDN
object was unavailable. Exit 2 means the arguments or inventory were invalid or
unresolved; no CDN HEAD requests occur in that case. Unknown kinds, malformed or
oversized metadata, duplicate paths and unavailable metadata all fail closed.

The checked-in manifest's two Hugging Face repositories do not match the runtime
Whisper pin repositories. The checker uses the declared repositories directly and
never substitutes a runtime pin. On 2026-11-04 the declared turbo repository's
anonymous metadata endpoint returned HTTP 401, so the full checked-in inventory
was unresolved. That outcome does not establish mirror readiness. RNNoise CDN
upload remains operator work under [#2016](https://github.com/calebn/sharecut-studio/issues/2016);
this command changes neither uploads nor runtime pins and upstream fallbacks.

```bash
podcast bootstrap                     # every model in the table: whisper, rnnoise, word-aligner and speaker-ecapa (video-faces too where video is on)
podcast bootstrap --component whisper --whisper-model small.en
podcast setup --whisper-model medium.en   # persist without downloading
# Use another downloaded model for one standalone transcription run.
podcast transcribe --project /path/to/episode.sharecut --model small.en
podcast bootstrap --component word-aligner  # precise word boundaries turn on by default once downloaded (transcribe.forced_alignment.enabled)
```

### npm (ShareCut Studio viewer)

Not fetched by Python bootstrap. After the `gui` extra:

```bash
cd gui/web && npm ci && npm run build
```

Produces `gui/web/dist/` (`index.html` + assets). Required for `podcast gui` HTML UI; CLI/MCP editing works without it. A wheel built after this step includes it; one built without it does not (see [Web build in wheels](#web-build-in-wheels)).

The development-only component catalog uses the same frontend dependencies:

```bash
cd gui/web && npm ci
npm run storybook        # local catalog on :6006
npm run build-storybook  # static storybook-static/
```

See [design-system.md](design-system.md) for story conventions and the GitHub
Pages prerequisite. Storybook is separate from the app and desktop bundles.

### ShareCut Studio first-run (GUI)

On the host home screen (no `?project=`), ShareCut Studio checks `GET /api/bootstrap/status`
and reports audio-tool readiness. It can download Whisper via `POST /api/bootstrap/run` (progress on
`GET /api/bootstrap/events` — same progress plane as pipeline jobs; see [progress.md](progress.md)). A request the running download already covers (a subset of its components, the same Whisper size when Whisper is asked for, and `force` only if it runs forced) joins that job: the response is the same `{job, adopted: true}`, and cancelling from either tab cancels it for both. A Whisper-only request for a size outside the six catalog sizes is a 400 `bootstrap_whisper_unsupported_size`; in a bundle the job drops Whisper and the job snapshot lists only the remaining components. Any other request while one runs, or while it is stopping, is a 409 `bootstrap_job_running` whose `detail` object carries `detail` (the message), `running` (its components) and `cancelling`. The Setup card downloads the default bundle and **Choose…** opens the Models sheet, where the Whisper size is picked; default is
**large-v3-turbo** (lowest practical WER, ~1.6 GB). Same assets as `podcast bootstrap`;
Contributor CLI path is unchanged.

Native window (optional): [`gui/desktop/`](../gui/desktop/) — see
[desktop-packaging.md](desktop-packaging.md). Local CI mirror:
`make test-desktop` (needs rustup + rustfmt/clippy); full installer:
`make desktop-build` (freezes sidecar; unsigned unless `APPLE_*` env is set). Both run scripts in
[`scripts/desktop/`](../scripts/desktop/) (`check_desktop.sh`, `build_desktop.sh`; the
Linux AppImage wrapper is `build_linux_appimage_docker.sh`), which share `scripts/desktop/lib.sh`
([desktop-packaging.md § Desktop shell scripts](desktop-packaging.md#desktop-shell-scripts)).
Win/Linux/mac-x64 installers are produced by the reusable `release-desktop-build.yml` workflow. A caller repository supplies an immutable source SHA and may set `sign=true` only when its `desktop-signing` environment is complete; unsigned dogfood callers leave signing disabled.

## iOS app toolchain (Simulator build)

`make ios-sim` needs Xcode, `brew install xcodegen`, `rustup target add aarch64-apple-ios-sim
aarch64-apple-ios`, Node (for the Tauri CLI), `uv` and `cmake` (`brew install cmake`, used by `make ios-whisper-sim`). Put the rustup toolchain's `bin` ahead of
Homebrew's `rustc` (`scripts/ios/build_payload.py` does this, and `scripts/ios/ios_sim.sh` reuses
its answer), because Homebrew's has no iOS standard library, and keep Apple's `/usr/bin/rsync`
ahead of Homebrew's 3.5.1, which hangs in the Python.xcframework install phase. See [desktop-packaging.md](desktop-packaging.md#ios-app-3810).

A signed TestFlight build adds an Apple Developer team signed in to Xcode and, for validate and
upload, an App Store Connect API key (Developer role). They go in a private `0600` file outside the
repository (the documented way); environment variables of the same names override the file, for
automation. Nothing prints them. `make ios-release-rehearsal` needs neither. See
[desktop-packaging.md § iOS release](desktop-packaging.md#ios-release).

## macOS (or any OS with a package manager)

```bash
brew install ffmpeg
./install.sh
source .venv/bin/activate
podcast doctor
```

## Acquire the pinned FFmpeg pair

Desktop packaging uses the same prebuilt importer as CI. Official builds and CI
get the owner CDN origin from the `SHARECUT_OWNER_CDN_BASE` repository variable. A
source checkout has no origin, so the command below needs one first: set
`PODCAST_OWNER_CDN_BASE` (or pass `--cdn-base`; the flag wins over the variable) to a
host you control, or pass `--archive` with an archive you already hold. Otherwise
install FFmpeg from a system package and point `PODCAST_MCP_FFMPEG` and
`PODCAST_MCP_FFPROBE` at it. A fork that builds releases sets its own
`SHARECUT_OWNER_CDN_BASE` and serves the pinned archives (the archives must be the
pinned bytes: build them with `scripts/build_ffmpeg.py` only if you also repin the
catalog). The official release workflow hard-codes `PODCAST_REQUIRE_OWNER_CDN=1`, which
accepts only the documented first-party host, so a fork that publishes its own releases
removes that line from its copy of the workflow.

With an origin set, a source checkout can select the pair explicitly after
acquiring it:

```bash
python scripts/ffmpeg_payload.py --output /absolute/path/sharecut-ffmpeg
export PODCAST_MCP_FFMPEG=/absolute/path/sharecut-ffmpeg/bin/ffmpeg
export PODCAST_MCP_FFPROBE=/absolute/path/sharecut-ffmpeg/bin/ffprobe
podcast doctor
```

Use the `.exe` paths on Windows. No compiler or source download is required by
the consumer. The production catalog pins hosted archives and their original
producer manifests. Acquisition fails closed if either digest or native proof fails.

The catalog holds relative paths, not hosts. Official builds and the official CI
and release workflows supply the owner CDN origin (the first-party host the
catalog's sha256 values were published to) through `PODCAST_OWNER_CDN_BASE` or
`--cdn-base`. A plain source checkout has no base, so
`python scripts/ffmpeg_payload.py` alone fails and names its options: pass
`--archive` with an archive you already hold, `--catalog` with your own full-URL
catalog, or set `PODCAST_OWNER_CDN_BASE` to a host you control that serves the
pinned bytes. Nothing downloaded from any base is trusted without its pinned
sha256. `PODCAST_MCP_FFMPEG` and `PODCAST_MCP_FFPROBE` bypass the importer.

An offline dependency archive still requires the selected catalog hashes:

```bash
python scripts/ffmpeg_payload.py --output /absolute/path/sharecut-ffmpeg --catalog /absolute/path/catalog.json --archive /absolute/path/payload.tar.xz
```

The importer verifies the complete archive SHA256 before extraction. It also
checks explicit archives before existing payload reuse. Wrong or damaged input
never falls back to another supplier. The existing native source builder is for
producing a new dependency release when inputs change. It requires native build
tools and is absent from ordinary CI and sidecar call graphs.

### FFmpeg version and pair policy

#### Decision: Bundle the pinned FFmpeg 9 pair

<!-- decision
id: D-bundled-ffmpeg9
status: accepted
date: 2026-10-09
decided-by: calebn
evidence:
- Owner instruction to bundle a pinned prebuilt FFmpeg 9 pair in desktop releases, use the same pair in CI and drop FFmpeg 6 support
enforced-by:
- tests/test_binaries.py::test_unsupported_release_fails_before_return
- tests/test_ffmpeg_payload.py::test_corrupt_archive_fails_before_tar_open_or_execution
- tests/test_build_sidecar.py::test_payload_is_ensured_before_runtime_completion
-->

The shared resolver validates both executables with bounded version probes.
Supported source-use releases have major version 9 and are at least 9.0.2.
Both executables must report the same numeric release. Old majors, prereleases,
development identifiers and unequal releases fail with an installation hint.

Explicit constructor paths win over their matching environment overrides.
An explicit partial path uses its actual executable sibling, including a bare
command resolved through PATH. It never mixes with an unrelated installation.
Selected command paths become absolute before any media work starts.

Without explicit overrides, `PODCAST_MCP_FFMPEG_BUNDLE` declares the desktop
pair's executable directory. That directory must contain exact 9.0.2. A missing,
corrupt or unsupported declared bundle fails instead of falling back to PATH.
Otherwise automatic discovery checks the native macOS Homebrew keg, complete
PATH directories, then the existing source-use cache. Discovery reads candidates
in order and creates no cache directories. Inaccessible optional directories are
unavailable candidates. Unsupported automatic candidates are rejected before a
later supported candidate can be selected.
Single-command helpers use the same validated pair.
After a successful admission, a process reuses that result only while the
effective selectors, search precedence, and candidate executable identities
remain unchanged. Failed pair admission is retried rather than cached.
Explicit health checks, including GUI bootstrap and Pipeline readiness, run fresh
bounded version probes even when admission is cached.

The authoritative [source recipe](../contracts/ffmpeg-build.json) pins FFmpeg
9.0.2, static LAME 4.0, static zlib 1.3.2 and static Opus 1.6.1 by independently
expected SHA256.
The recipe keeps built-in media codecs and filters, enables MP3 through LAME and
PNG through zlib and Opus through libopus. It enables neither GPL nor nonfree
dependencies. Static pkg-config resolution includes private system libraries
required by dependencies, such as Opus’s math library on Linux. Standalone
x86 assembly is disabled. `scripts/build_ffmpeg.py` is the native dependency
producer for a new release, rather than an ordinary CI or sidecar prerequisite.

For video (#6029), `desktop_ffmpeg_configure` adds two things on each system. The first is
the computer's own H.264 encoder: VideoToolbox on macOS, Media Foundation on Windows and
NVENC on Linux, where the pair needs NVIDIA's driver 570 or later, and only when it encodes. The second is
libass, with FreeType, FriBidi and HarfBuzz, which draws captions and name titles.
`video_proof` in `scripts/ffmpeg_payload.py` refuses a pair without them. The Linux pair has
no fontconfig, so captions there use only the Inter font that comes with ShareCut, and a
script Inter does not have shows as boxes. A Linux computer without an NVIDIA card, and
Windows N, need Cisco's OpenH264, which this pair does not have yet.

#### Build and publish a new pair

Three settings in the recipe look odd and have a reason. `ac_cv_header_hvf_Scaler_h=no` keeps
FreeType from linking a library that only macOS 15.4 and later have; it can go once the app
needs 15.4. `ac_cv_header_iconv_h=no` keeps libass from picking up whatever iconv the computer
has. `SUBDIRS=gen.tab lib` builds only FriBidi's library, since its man page needs `help2man`.

After a change to the recipe the published archives no longer match it, and CI and the
desktop build refuse them until new ones are up. On one computer of each kind (Apple silicon
Mac, Intel Mac, Windows x64, Linux x64) with a C and a C++ compiler, `make`, `curl` and
`pkgconf`. On Windows that is an MSYS2 MINGW64 shell with `make`, `mingw-w64-x86_64-gcc`,
`mingw-w64-x86_64-pkgconf` and Python:

```bash
python scripts/build_ffmpeg.py --output /absolute/path/ffmpeg-new --pack /absolute/path/ffmpeg-9.0.2-macos-arm64.tar.xz
```

It downloads the pinned sources, builds the pair, checks that it encodes sound, lists the
computer's H.264 encoder and draws a caption, and prints the two hashes for that computer.
HarfBuzz's source is not in the archive, so a later build from it takes `--source-cache` with
its `sources/` folder, which downloads what is missing. Linux goes first on the oldest system to support, since the pair needs at
least the glibc it was built with. Then:

1. Upload the four archives to a new folder on the owner CDN, such as
   `sharecut/dependencies/ffmpeg/9.0.2/prebuilt-2/`. Never replace the old ones: released
   apps and older commits still ask for them.
2. Put each archive's path and hashes into `contracts/ffmpeg-artifacts.json`, in the same
   pull request as the recipe.
3. Run the audio acceptance suite below with the new pair. The audio it makes has to stay the
   same.

Each project makes its playback proxies again after a recipe change, because their cache key
holds the whole recipe.

CI and the sidecar use `scripts/ffmpeg_payload.py` to acquire the same target
archive from `contracts/ffmpeg-artifacts.json`. Archive SHA256 admission precedes
extraction or executable execution. The catalog also pins the original producer
manifest. Its closed inventory covers the pair, source archives, notices and
rebuild materials. Known source pins and semantic configure inputs are checked
independently. Consumer admission preserves historical producer hashes and does
not require the current builder script to match them.

The production catalog selects the hosted archive for each supported target.
Offline validation can supply `--catalog` and `--archive` to the same importer. Sidecar builds forward `PODCAST_FFMPEG_CATALOG` and
`PODCAST_FFMPEG_ARCHIVE` for this offline workflow. An explicit corrupt archive
fails even if the installed payload is intact. No consumer source-build fallback
exists. These environment variables affect build tooling only.

Windows linkage validation admits audited direct imports from Windows SDK DLLs,
including GDI, OLE Automation, Shell utilities and AVICap used by FFmpeg's native
capture inputs. API-set imports must be complete DLL basenames with their level
and version numbers. Paths, malformed names and external codec or toolchain DLLs
fail validation. The importer reads the PE import table without a compiler toolchain and prints the direct inventory before
validation, so CI logs retain it on success or failure. PE import inspection checks
names. The subsequent media proof executes both programs with only Windows
System32 on PATH to detect missing runtime dependencies and confirm the required
codecs and filters.

`podcast bootstrap` downloads model assets only. FFmpeg is a readiness check and
is absent from CLI and GUI download component lists. Keep supported system tools,
use explicit paths from the prebuilt importer, or reinstall a damaged desktop bundle.

Run the selected build's media acceptance suite with the
[`scripts/verify_ffmpeg_baseline.py`](../scripts/verify_ffmpeg_baseline.py).
It records both command paths and releases, passes that pair to the test child,
writes JSON and fresh JUnit evidence, and
fails if any acceptance test skips. Pass `--expected-version 9.0.2` to reject an
unknown or different release before tests start. The runner removes inherited
`PYTEST_ADDOPTS` from its child and fails if pytest reports deselected cases.
Cross-platform behavioral resolver tests mock OS selection and executable
lookup policy while keeping the test host's real path semantics. Focused
resolver/readiness tests run on real Windows in the desktop workflow, but do
not constitute Windows media acceptance. Native payload jobs separately acquire
and verify the pinned prebuilt archive on every release target. These consumer
checks do not compile the source recipe. Full media acceptance must name the
exact pair and preserve the runner's JSON and JUnit evidence.

## Reproducible installs

All Python dependencies are declared in [pyproject.toml](../pyproject.toml) (the
equivalent of `package.json`) and pinned exactly in [uv.lock](../uv.lock) (the
equivalent of `package-lock.json`). Nothing the codebase imports should ever rely on a
package that merely *happens* to be present in some other environment (e.g. a
system/base Python) — every third-party import is declared here.

```bash
# Match install.sh (recommended contributor set)
uv sync --extra dev --extra gui --extra relay --extra prosody

# Every extra
uv sync --all-extras

uv run make test       # or: .venv/bin/pytest
```

`uv sync` (no flags) installs only the core runtime dependencies. See [Optional downloads and extras](#optional-downloads-and-extras) for the full extras table.

Note: transcription (`faster-whisper`, core dependency) already ships
`onnxruntime` and a bundled Silero VAD model. Whisper **weights** are not
auto-pulled by pipeline Run or transcription — download them via
`podcast bootstrap --component whisper`, the Setup card on ShareCut Studio's Home, the Models sheet, or
the Pipeline picker before running those steps. Source installs
require a supported FFmpeg pair as described above. Whisper weights are still
required for ASR.

Regenerate the lock file after changing `pyproject.toml` dependencies:

```bash
uv lock
```

Without `uv`, `install.sh` creates a plain `.venv` and runs
`pip install -e ".[dev,gui,relay,prosody]"`.

## MCP and agents

### Impeccable design hooks

The repo includes the upstream Impeccable skill in
`.agents/skills/impeccable/` and Codex `PostToolUse` / `Stop` definitions in
`.codex/hooks.json`. Shared `.impeccable/config.json` enables design checks.
Review and trust both definitions in Codex Settings → Hooks, or `/hooks` in
the CLI, then reload Codex to discover the `$impeccable` skill. Changed hook
definitions require trust again. Installing files alone does not grant Codex trust.

From the repo root, verify the runtime and configuration:

```bash
.agents/skills/impeccable/scripts/impeccable engine-probe
.agents/skills/impeccable/scripts/impeccable hooks status
.agents/skills/impeccable/scripts/impeccable doctor
```

The launcher pins its engine version in `scripts/VERSION`. The first run on a
fresh clone downloads that platform's binary into `~/.impeccable/bin/<version>/`
and verifies its SHA-256 sidecar. Run `engine-probe` in a terminal with network
and cache write access before using sandboxed hooks. A preinstalled engine can
also be supplied through `IMPECCABLE_BIN`. Platform binaries, local consent,
and hook caches are ignored by Git.

Claude Code reads project skills from `.claude/skills`, a committed symlink
to `.agents/skills`, so `/impeccable` and the podcast skills load in a new
Claude Code session. The automatic design hooks are Codex-only; in Claude Code,
run `/impeccable` (for example a critique or audit) explicitly. On Windows,
clone with `core.symlinks=true` so the link checks out as a directory.

Supported web edits get focused feedback after a write and a broader check
at turn completion. These are agent design checks; existing Git hooks,
Stylelint, accessibility tests, and CI still apply. Do not suppress a finding
without the approval required by this repo's engineering rules. Product and
design context remain in `docs/ui-philosophy.md`, `docs/design-tokens.md`, and
`ux/pages/brand.md`; installation does not generate `PRODUCT.md` or `DESIGN.md`.

To refresh the upstream installation, use Node.js 22.18 or later:

```bash
npx impeccable update --scope=project
.agents/skills/impeccable/scripts/impeccable doctor
```

Review upstream changes, the pinned engine version, and the generated hook
definitions on a feature branch. Enable or disable checks with
`.agents/skills/impeccable/scripts/impeccable hooks on` / `hooks off`.
See the [upstream hook documentation](https://impeccable.style/docs/hooks/).

### MCP configuration

After `./install.sh`, use `source .venv/bin/activate` (or `uv run`) so `podcast` /
`podcast-mcp` resolve. Agent config lives under [.agents/](../.agents/):

| Path | Purpose |
|------|---------|
| [mcp.json](../.agents/mcp.json) | MCP server entry for your client |
| [rules/engineering-standards.md](../.agents/rules/engineering-standards.md) | SOLID/DRY, tests, docs |
| [Poteto Git policy](../.agents/skills/sharecut-poteto/references/git-workflow.md) | Feature branch → PR → the base branch (`config/branches.json`) |
| [rules/gui-styling.md](../.agents/rules/gui-styling.md) | Theme tokens, rem, `@container`, consent-gated CSS exceptions |
| [skills/](../.agents/skills/) | Episode workflows |

Clients that load project agents from `.agents/` (including Cursor) pick up rules, skills, and MCP from there. Reload MCP after install if your IDE was already open. Point the MCP `command` at the venv binary if the client does not inherit your shell PATH (e.g. `.venv/bin/podcast-mcp`).

**Connecting an external agent?** Copy-paste configurations for Claude Code,
Claude Desktop, Cursor, Windsurf, and Cline: [mcp-setup.md](mcp-setup.md).

**Local connection address (recommended when the DAW is open).** Run `podcast gui` and open an episode. Open **Connect agent…** from the Project menu, or use **Connect agent** in the ShareCut app menu on Home to copy the address before opening an episode. Choose **Copy address** and paste it into your AI app's MCP or connector settings. The default is `http://127.0.0.1:8765/mcp`. If Studio serves the page directly on IPv6 loopback, the copied address uses `[::1]` with the local port. The Vite development page uses the configured IPv4 backend. Keep ShareCut Studio running. Host MCP is loopback-only, accepts POST (GET/HEAD return 405), and does not use a sticky `Mcp-Session-Id` header; stdio and guest/share-token MCP are unchanged. Details: [gui-integration.md](gui-integration.md) § Local host MCP.

### Transcription vocabulary

Use `podcast transcript context show --project PATH` to read context. `context set` adds entries with `--term` / `--guest-name` and removes them with
`--remove-term` / `--remove-guest-name`. Host MCP vocabulary tools provide the
same limits with revision-checked replacement writes; see
[transcript-workflow.md](transcript-workflow.md). Each change is one History step; the app keeps it in
`episode.sharecut` and never writes `transcript_context.yaml`.

### Commands in a coding agent's terminal

A `podcast` command runs as an assistant when `PODCAST_ACTOR` is `agent` or `agent:<name>`, or,
with `PODCAST_ACTOR` unset, when one of these variables is set (blank, `0` and `false` do not
count):

| Variable | Assistant |
|----------|-----------|
| `CLAUDECODE` | `claude-code` |
| `CODEX_THREAD_ID`, `CODEX_CI`, `CODEX_SANDBOX`, `CODEX_SANDBOX_NETWORK_DISABLED` | `codex` |
| `CURSOR_AGENT` | `cursor` |
| `GEMINI_CLI` | `gemini-cli` |
| `COPILOT_CLI`, `COPILOT_AGENT`, `COPILOT_AGENT_SESSION_ID` | `copilot` |
| `GOOSE_TERMINAL` | `goose` |
| `CLINE_ACTIVE` | `cline` |
| `OPENCODE` | `opencode` |
| `AUGMENT_AGENT` | `augment` |
| `ANTIGRAVITY_AGENT` | `antigravity` |
| `AI_AGENT` | named by its value |

While the episode's agent review is `required` (the default), an assistant's command follows the
rules its MCP tools follow:

- A document command is judged as its MCP tool is: it runs, waits for the host or is refused.
  `Held for host review:` is a success (exit 0).
- Commands that read run. So do making, pausing and ending links, running a recording session,
  and writes of derived files or of new files at a path the command names. That path is not
  checked for being inside the episode folder. A link it makes carries its limits, and
  `review list-shares` shows it no token for a link a person made
  ([share-tokens.md](share-tokens.md#proposed-decision-a-link-an-assistant-made-carries-the-assistants-limits)).
- An export writes new files. One that would replace a file is refused, and so are
  `pipeline export-audio` formats that carry `extra_args`. `video captions --file` counts as an
  export.
- A command that names a file or folder to write replaces nothing: `--out` of `segment export`,
  `kit export`, `ingest report`, `suggest` and `verify`; a new or empty `--diag-dir`; and
  `episode init` in a folder without another episode's `history/` or `artifacts/session/`.
  A link counts as a file. `ingest import` and `ingest_import_folder_tool` also leave an existing
  manifest, at either setting.
- These commands wait for the host, as their MCP tools do, while agent review is `required`: `align done` and `waive`;
  `transcript refine-done`, `refine-waive`, `context set`, `glossary add` and `remove`;
  `speaker set-speaker-count`, `move-lane-span` and `merge-lane`; `speaker attribute`, `gate-track` and `split`
  with `--apply`; `edit debleed` and `set-debleed`; and `gui --host`, `review deliver
  --lan-host` or `review deliver-record --lan-host` off loopback without an active approval ([share-tokens.md](share-tokens.md#decision-host-agent-edits-wait-for-the-host-by-default)).
  A vocabulary or glossary call, or
  `gate-track` or `attribute --apply`, that would change nothing is answered at once. `context set` waits only for terms and guest names: one that would also change
  another setting is refused whole. Put all the terms in one `context set`, because approving one
  waiting update makes another read from the same vocabulary refuse as changed.
- Other commands that change the project are refused (`actor_not_permitted`), for example
  `transcribe`, `pipeline run`, `feed write`, `storage sync`, `episode add-track`
  and `video camera import`. The message names the MCP tool to use when there is one.
- A refused command still runs with arguments that write nothing that waits: a `--dry-run` of
  `kit apply`; `storage collect`,
  `release-local`, `clear-other-previews` or `set-mode` without `--apply`; `storage sync` or `restore-local` with
  `--verify-only`; `feed set` or `unset` of a key outside
  `channel.`; and `review publish-version --no-activate` when no link would move.

`storage byo add` and `byo remove`, `relay bucket-setup` (except `--dry-run`), `kit remove` and
`segment remove` belong to no episode, so an assistant is always refused. So is replacing a file
with a command that names no episode, such as `kit export`.

At either setting an assistant still asks before anything Undo cannot reverse
([decision](share-tokens.md#decision-host-agent-edits-wait-for-the-host-by-default)):

- These wait for the host: `gui --host`,
  `review deliver --lan-host` or `review deliver-record --lan-host` with a network address (unless a scoped host approval is active).
- These are refused: `feed write`, `review set-active` and `review approval clear` (their MCP
  tools ask the host instead); replacing a file (and export formats with `extra_args`); `review
  update-listen-link`, and `publish-version` when a link would play it; `record discard-take`,
  `refuse-removed-audio` and `video-delete`; `storage collect`, `release-local` and
  `set-mode` with `--apply`; `feed set` or `unset` of a `channel.` key; `feed copy accept` and
  `reject`; `review backup-registry`; `fixture seed-transcript`; `episode mark-streams-current`; and the
  commands above that belong to no episode.
- At `off`, `pipeline run` runs its other steps and then exports only new files: a taken name is
  refused and the command exits 1. At `required` the whole command is refused.

With agent review `off`, the other refusals above are gone, except those that always apply. The
command still runs as the assistant, not as the host:

- A document command follows the rules the assistant has over MCP at `off`. Most apply at once
  under its name. It cannot run `set-agent-review` or `history restore`. `undo` and `redo` move
  only a step it wrote or undid, and it can approve, change or delete only its own items: not the
  host's comment, snapshot or edit.
- What it records about who did it names the assistant: `set-speaker-count` saves an agent count,
  which a split does not trust, and `edit join-label` saves `source: agent`.
- As over MCP, `feed set show` links an existing show and does not create one, and
  `feed copy propose --replace-pending` keeps the host's proposals.
- The other commands refused at `required` run, also where the MCP tool is refused at both settings,
  for example `episode add-track`.

A command an extension adds is not in these lists and runs at either setting. The extension answers
for what it writes, as it does for its MCP tools.

If you type in a terminal that sets one of these variables, set `PODCAST_ACTOR=host`. An assistant
must not set it, or unset those variables, to get past a refusal.

This is not a security boundary. An assistant can remove the variable, set `PODCAST_ACTOR=host`
or write the project files itself.

Restart Studio after updating. A Studio running an older build, or gone back to one, does not
limit links an assistant made, and links made through it are not marked.

## Global skills (optional)

```bash
podcast setup --global-skills
```

Symlinks `.agents/skills/*` into `~/.agents/skills/` for clients that only read a global skills directory.

## Cache

All bootstrapped/downloaded assets live under `~/.cache/podcast_mcp/`
(override the base with `PODCAST_MCP_CACHE`):

| Path | Contents |
|------|----------|
| `whisper/` | `faster-whisper` model weights |
| `prefs.yaml` | Machine Whisper model preference (setup / bootstrap / Models sheet) |
| `bin/` | Existing source-use location for a locally supplied supported `ffmpeg`/`ffprobe` pair |
| `models/` | Bootstrapped model assets (RNNoise `.rnnn`, the speaker ECAPA ONNX file) |
| `word-aligner/` | Forced-aligner Hugging Face snapshot (recommended: installed by Get ready and a bare bootstrap) |

Model weights stay outside the repository and installed package. Fetch models
with `podcast bootstrap` or the ShareCut Studio Setup card / Models sheet. Pipeline
Run and transcription do not auto-download Whisper weights. Desktop releases
include their pinned audio tools inside `sharecut-runtime/ffmpeg`, separate from
this user cache. Source installs supply a supported pair through explicit paths,
a system installation, or the existing `bin/` directory.

## Play segments

Audition timeline ranges or transcript matches:

```bash
# Processed solo track (edits + FX; uses stem if fresh and not longer than timeline,
# else segment render). Play-cache keys include stem mtime so reassemble invalidates extracts.
podcast play --project /path/to/episode.sharecut --source processed:host --start 0 --end 10

# Raw source (alignment checks, no FX). A clip from another recording plays that recording;
# a range reads one recording and stops where a clip from another recording takes over.
podcast play --project ... --source track:host --start 0 --end 10

# Full mix (requires render-preview or --rerender)
podcast play --project ... --source premix --start 30 --end 45 --rerender

podcast play --project ... --query "keyword" --padding 1.5
# Dialogue captions, cue placements, clip skew, and stem freshness (timeline seconds)
podcast play context --project ... --start 924 --end 930
podcast play context --project ... --start 924 --end 930 --detail visual

# Before/after history A/B (extract both first, play A→gap→B in one shot; default gap 0.4s)
podcast play ab --project ... --before-index 53 --after-index 55 \
  --source processed:host --start 74 --end 83 --gap 0.4
```

Use `--dry-run` to write `artifacts/play_cache/*.wav` without opening a player (`afplay` on macOS, `ffplay` elsewhere). Response JSON includes `tier`: `raw`, `stem`, `segment_render`, `premix`, or `ab_concat` (history/WAV A/B). Extracts and processed segments are written whole or not at all, and a processed segment is served only when it is a complete WAV of exactly the window's length, so a failed, killed or truncated file is redone on the next play. A processed `--rerender` re-renders its own window and keeps the track's other cached windows only when the fresh window is byte-identical to the one it replaces under the same cache key, and no source file was rewritten since or while it rendered; otherwise it deletes that track's own cache files. The key covers the track's media, edits, clips, effects and, for a clip with timing holes, the room-tone pool and recorded bed they fill from, so a change to either moves it. Files are matched by track id, not by substring, but extract names cut the id to 40 characters, so a track whose id shares those characters (or whose non-slug id maps to the same name) can lose its extracts and rebuild them; a stale file is never served for it. A rerender whose render fails, or whose compared file a concurrent rerender removed, takes the same path and deletes the track's own files. `--rerender` on `track:` re-extracts the raw window. `render_busy: true` (tier `premix`) means a `--rerender` lost the race for the render lock (another export/Refresh) and played the premix already on disk, which may be the previous render. A processed `--rerender` that loses the race plays a `segment_render` of the current edits and leaves `render_busy` false. Known limit: a source rewritten in place with the same size and modification time while a sibling window was rendering is not noticed for that window until the track's cache is flushed (the same gap an ordinary play has).

Full-file transport reports a missing premix with `no_mix` and a missing processed stem with `file_not_found`. Both remain `FileNotFoundError` exceptions for host callers.

Studio's [Wordbar](daw-editing.md#wordbar-source-timing) previews the selected original recording in source seconds. Its local preview holds the timeline in place until **Stop preview** or **Close timing** returns control. This uses the existing audio controller without adding a public play mode.

Playback cache cleanup runs when a new audition path is resolved. It removes WAVs older than seven days and, above 512 WAVs, the oldest entries written at least an hour ago; a 4096-WAV hard cap also bounds a burst of new previews. This includes composed, A/B, and pending previews. Non-WAV files are retained. Transcript gating of PCM16 stems streams one second at a time, preserving their channels and changing only samples inside the requested window; unsupported WAV formats raise an error.

## ShareCut Studio Extensions (self-hosted collaboration / optional provider)

Share, record, remote-MCP, and guest `/r/{token}` routes load through the public [Extensions API](extensions.md). The FOSS `collaboration` extension is enabled by default and does not require an account. A separately installed `online` provider extension can add account/auth surfaces.

```bash
# Pure local ShareCut Studio (no share routes, no share MCP mint tool, no `podcast review share*`)
export PODCAST_EXTENSIONS=
podcast gui --project episode.sharecut

# FOSS self-hosted collaboration only
export PODCAST_EXTENSIONS=collaboration

# Provider build (provider package installed separately)
export PODCAST_EXTENSIONS=collaboration,online
```

See [extension-seams.md](extension-seams.md). Self-host relay: [host-online-relay.md](host-online-relay.md) (`podcast-relay` package).
Removed extension, config and deep-link names, and the few compatibility paths still kept, are listed in [compatibility-paths.md](compatibility-paths.md).

## Configuration boundary

Local editing works without a relay, service account, object store, CDN, or
distribution profile. Configuration is split by responsibility:

| Mode | You provide | ShareCut/FOSS provides |
|------|-------------|------------------------|
| Local | Project files and optional machine preferences | Loopback GUI, editing, pipeline, export, development desktop profile |
| Self-hosted collaboration | Relay domain/TLS, strong host token, and optionally an S3-compatible store | Relay/tunnel protocol, guest UI, local media-proxy fallback, redacted example |
| Desktop distributor | Public identity/trust profile, private signing and deployment credentials, an updater key pair, and feed hosting (for example on `cdn.sharecut.studio`) | Validated schema, Tauri overlay generator, reusable build scripts, update feed builder (`scripts/build_update_feed.py`) |

Host runtime configuration (validated by `src/podcast_mcp/config/runtime.py`; the distribution profile by `src/podcast_mcp/config/distribution.py`) lives at `~/.config/podcast_mcp/relay.yaml`; copy
[`config/relay.example.yaml`](../config/relay.example.yaml). Relay-field precedence
is explicit CLI/API argument, environment, YAML, then a safe loopback default.
The tunnel identity `host_id` (`PODCAST_RELAY_HOST_ID` / YAML `host_id`) defaults to
a uuid minted once and persisted as `relay_host_id` next to `relay.yaml`; it must
match the `host_id:` prefix when the relay pins this host's secret (see
[host-online-relay.md](host-online-relay.md) § Security notes).
`podcast config check --mode self-hosted` loads the config the same way, so it also
creates `relay_host_id` next to the checked file when no `host_id` is set; copy the
example before checking it, and the checkout stays clean.
Object-store precedence is environment, YAML, then disabled. The only
object-store environment names are
`PODCAST_OBJECT_STORE_ENDPOINT_URL`, `PODCAST_OBJECT_STORE_REGION`,
`PODCAST_OBJECT_STORE_BUCKET`, `PODCAST_OBJECT_STORE_ACCESS_KEY_ID`,
`PODCAST_OBJECT_STORE_SECRET_ACCESS_KEY`, and optional
`PODCAST_OBJECT_STORE_CDN_ENDPOINT`. Omitting the block keeps media on the host
and proxies it through the tunnel.

Desktop identity is build-time public data. Copy
[`config/distribution.dev.json`](../config/distribution.dev.json), keep it free
of credentials, and set `PODCAST_DISTRIBUTION_PROFILE` while building. The
profile controls product name, bundle identifier, custom schemes, exact HTTPS
share origins, support/privacy/repository URLs, release manifest URL, the
optional bootstrap CDN base, and the in-app updater endpoint and public key
(both `null` to disable updates; the private updater key is a CI secret,
never a profile field). Rust and Tauri consume generated values from the
same file; the Tauri host injects the public support, privacy, repository, and
release-manifest values into its Python sidecar. Sidecar links accept only public
HTTPS URLs and do not read relay configuration or preferences. Unlisted HTTPS
origins remain rejected.

Validate a mode without contacting any service or printing credentials:

```bash
podcast config check --mode local
podcast config check --mode self-hosted --relay-config ~/.config/podcast_mcp/relay.yaml
podcast config check --mode distributor --distribution-profile ./distribution.json
```

Local mode does not require a distribution profile, so it also works from an
installed wheel that does not include the contributor development profile. Pass
`--distribution-profile` to local mode only when you want that explicit profile
validated.

## Environment variables

Every environment variable the package reads is declared once in `src/podcast_mcp/settings.py`; nothing else under `src/podcast_mcp` touches `os.environ`. Reads are live, so a variable changed after start-up applies on the next call. The `relay.yaml` keys and the `~/.config/podcast_mcp` file names are unchanged; the `PODCAST_RELAY_*` and `PODCAST_OBJECT_STORE_*` rows are the environment overrides of those keys. Regenerate this table with `python -m podcast_mcp.settings`; a test fails when it drifts.

The pipeline defaults YAML root must be a mapping or null. Invalid YAML blocks
new runs. Saved exports remain readable; variants and transcripts report
`current=false` when their currentness cannot be established. Each comparison uses only
its consumed settings. Invalid mix inputs do not invalidate transcript comparisons, and
invalid caption inputs do not invalidate audio comparisons. Restoring valid settings
restores currentness when the saved output still matches. Saved-file downloads do not
read pipeline settings.

<!-- settings:start -->
**Paths and caches**

| Variable | Default | Meaning |
| --- | --- | --- |
| `PODCAST_MCP_CACHE` | `~/.cache/podcast_mcp` | Base for downloaded models, FFmpeg and caches. |
| `PODCAST_CONFIG_DIR` | `~/.config/podcast_mcp` | Directory for the OAuth client files, the recent episodes list, the podcast show files (`shows/`), the segment library (`segments/`) and the show kit library (`kits/`, see [segments](segments.md#show-kit)). |
| `PODCAST_WORKSPACE_ROOT` | `~/ShareCut` | Folder that holds episodes Home creates when no folder is named. It must be a full path (`~` is expanded); a relative one is refused when Home creates an episode. |
| `PODCAST_MCP_PROJECT` |  | Project path the MCP tools use when none is passed. |
| `PODCAST_MCP_PROFILE` | `full` | Default MCP tool profile (edit, transcript, review, pipeline, full). |
| `PODCAST_MCP_PIPELINE_DEFAULTS` |  | Pipeline defaults YAML replacing the shipped one. A file that is missing or can't be read stops the command, with the line of the mistake. |
| `PODCAST_SHARE_REGISTRY` | `~/.podcast_mcp/share_registry.sqlite` | Share registry database file. |
| `PODCAST_SHARE_IDENTITY` | `~/.podcast_mcp/share_identity.sqlite` | Share identity database file. |
| `PODCAST_E2E_PROJECT` |  | Project the end-to-end fixture serves instead of the built-in one. |
| `PODCAST_EXTENSIONS` |  | Comma-separated extension allowlist; set and blank loads none, unset loads all. |
| `LOCALAPPDATA` |  | Windows per-user data root (sidecar log lookup). |
| `XDG_STATE_HOME` |  | XDG state root (sidecar log lookup). |
| `XDG_CURRENT_DESKTOP` |  | Linux desktop (how a long job keeps the computer awake). |
| `PATH` |  | Executable search path (FFmpeg lookup). |

**Models and engines**

| Variable | Default | Meaning |
| --- | --- | --- |
| `OMP_NUM_THREADS` |  | When set, leave the default serial CPU Whisper thread count to CTranslate2. |
| `PODCAST_WHISPER_MODEL` |  | Whisper model name; overrides preferences and the pipeline default. |
| `PODCAST_ACCELERATOR` | `auto` | auto or cpu (support override). Speech-to-text uses an NVIDIA GPU that CTranslate2 and the CUDA libraries can use and that has enough memory, unless this is cpu; other steps do not use a GPU yet. |
| `PODCAST_MCP_WORD_ALIGNER_MODEL` |  | Local word-aligner snapshot directory. |
| `PODCAST_MCP_RNNOISE_MODEL` |  | RNNoise model file. |
| `PODCAST_MCP_SPEAKER_ECAPA_MODEL` |  | Speaker-recognition ONNX model file. |
| `PODCAST_MCP_YUNET_MODEL` |  | YuNet face-detection ONNX model file. |
| `PODCAST_MCP_FFMPEG` |  | Explicit ffmpeg executable (set together with PODCAST_MCP_FFPROBE). |
| `PODCAST_MCP_FFPROBE` |  | Explicit ffprobe executable. |
| `PODCAST_MCP_FFMPEG_BUNDLE` |  | Directory holding the desktop app's bundled FFmpeg pair. |
| `PODCAST_BOOTSTRAP_CDN_BASE` |  | Public HTTPS mirror base for bootstrap assets. |
| `PODCAST_HF_IN_PROCESS` |  | 1 downloads pinned Hugging Face models inside the app over plain HTTP instead of in a killable Xet child process. |
| `PODCAST_OWNER_CDN_BASE` |  | HTTPS origin that serves the pinned speaker model and FFmpeg archives; official builds embed it, a source build has none. |
| `WHISPER_CPP_BIN` |  | whisper-cli executable. |
| `WHISPER_CPP_MODEL` |  | whisper.cpp model file. |
| `WHISPER_CPP_MODEL_NAME` | `ggml-base.en.bin` | whisper.cpp model name inside its cache. |

**Behavior flags**

| Variable | Default | Meaning |
| --- | --- | --- |
| `PODCAST_ACTOR` |  | Who a CLI command runs as: host, agent or agent:<name>. Unset: the coding agent whose terminal this is, else host. |
| `PODCAST_BATCH` |  | Treat the run as unattended (1, true, yes). |
| `PODCAST_DEBUG` |  | Show the original traceback for CLI errors (1, true, yes, on). |
| `PODCAST_PROGRESS` | `1` | Progress output; 0, false or no turns it off. |
| `PODCAST_PROGRESS_COMPLIANCE` |  | Progress compliance checks (diagnostics only). |
| `PODCAST_SPEAKER_BACKEND` |  | Set to mock to opt in to the development speaker mock (tests, development). |
| `PODCAST_NO_STUDIO_HANDOFF` |  | Run CLI commands and stdio MCP tool calls directly instead of through the Studio serving the project. |
| `PODCAST_PACKAGED_CLI` |  | Set to 1 by the installed app's CLI shim. |
| `PODCAST_GUEST_RENDER` |  | Allow guest render previews (1, true, yes, on). |
| `PODCAST_SHARE_ACCOUNTS` |  | Enable restricted shares with sign-in (1, true, yes, on). |
| `PODCAST_VIDEO` |  | Turn on video editing, which is still being built (1, true, yes, on). |
| `PODCAST_WINDOWS_N` |  | Treat this Windows host as Windows N without Media Foundation (1, true, yes, on). |
| `PODCAST_VERDICT_CACHE` | `1` | Reuse the apply-time check of a cut whose neighbourhood was already checked; 0, false, no or off disables. |
| `PODCAST_VERDICT_VERIFY` |  | On every verdict cache hit, run the full check too and fail if it differs (tests, lab). Also re-decodes on every decode memo hit and fails if the bits differ. |
| `PODCAST_DECODE_MEMO_MB` | `768` | Megabytes of decoded raw recordings kept for the life of the process (least recently used out first); 0 keeps none. |
| `PODCAST_DECODE_MEMO_IDLE_S` | `90` | Seconds without a decode memo hit or store, and no decode running, before the memo releases its recordings (about twice that if a decode overlaps the deadline; capped at 86400); 0 never releases. |
| `PODCAST_DECODE_MEMO_SPILL_MB` | `1536` | Megabytes of disk where a released or evicted decode memo entry is kept as a read-only map of a temp file, so Approve after a pause does not decode again (least recently used out first; at most 64 entries; not on tmpfs or Windows); 0 keeps none. |
| `PODCAST_DECODE_MEMO_SPILL_IDLE_S` | `2700` | Seconds without a hit on a spilled decode memo entry before the spilled tier is dropped and its temp files are freed (capped at 86400); 0 never drops. |
| `PODCAST_EVIDENCE_KEEP_MB` | `3072` | Megabytes of disk for track evidence kept between batches, so Approve reuses what propose built (least recently used out first; temp files read through the page cache, no resident memory); 0 keeps none and also turns off the records of it under the project's artifacts/track_evidence. |
| `PODCAST_EVIDENCE_KEEP_IDLE_S` | `2700` | Seconds without a kept-evidence hit or store, and no build running, before it is released and its temp files are freed (capped at 86400); 0 never releases. |
| `PODCAST_EVIDENCE_VERIFY` |  | On every cache hit, rebuild the track evidence and fail if it differs from the cached copy (tests, lab). Also re-decodes on every decode memo hit. |

**Studio server**

| Variable | Default | Meaning |
| --- | --- | --- |
| `PODCAST_GUI_DIST` |  | Built web UI directory (frozen sidecars point it at web-dist). |
| `PODCAST_ENGINE_DEBUG_BUILD` |  | Set to 1 by a debug build of the iOS app; the request audit refuses to run without it. |
| `PODCAST_ENGINE_REQUEST_AUDIT` |  | Set to 1 by a debug build of the iOS app: log each request's method, path without query, status and whether the query was empty. |
| `PODCAST_APPROVE_WINDOW_LOG` |  | Set to 1 to append one JSON line per approval call to `approve-windows.jsonl` in the first log folder (`~/Library/Logs/ShareCut Studio` on a desktop host): how each cut's audio check was served (carried, windowed with its window, reach and state key, rebuilt, or whole), each cut's outcome and the held rate. It holds edit ids and digests only (a track as a short unsalted digest of its id), no paths or text, and changes nothing Approve decides. |
| `PODCAST_IOS_INBOX_DIR` |  | Set by the iOS app: the folder holding files opened with Open in ShareCut until the page imports them. |
| `PODCAST_GUI_OPENAPI` | `1` | Serve OpenAPI/Swagger; 0, false or no turns it off. |
| `PODCAST_REVIEW_CORS_ORIGINS` |  | Extra exact CORS origins, comma-separated. |
| `PODCAST_SESSION_AUTHZ` |  | Session authorization mode; 1, true or strict enforces the token. |
| `PODCAST_SESSION_TOKEN` |  | Session token for remote clients (generated off-loopback when unset). Not accepted on a host whose loopback is not trusted (iOS), which uses a session cookie. |
| `PODCAST_SIDECAR_BOOT_TOKEN` |  | Boot token the desktop host requires on health checks. |
| `PODCAST_SIDECAR_EPHEMERAL` |  | Bind an ephemeral port (1, true, yes, on). |
| `PODCAST_SIDECAR_LISTEN_FILE` |  | File the bound port is written to. |
| `PODCAST_PUBLIC_ORIGIN` |  | Public origin used for OAuth redirect URIs. |
| `PODCAST_AUTH_COOKIE_SECURE` |  | Mark the sign-in cookie Secure (1, true, yes). |
| `PODCAST_MAGIC_LINK_PRINT` | `0` | Print magic sign-in links to the log and return them to loopback callers; 1 prints. |
| `PODCAST_WEBAUTHN_RP_ID` | `localhost` | Passkey relying-party id. |
| `PODCAST_WEBAUTHN_TEST_MODE` | `0` | Skip WebAuthn signature checks; 1 skips them. |
| `PODCAST_GOOGLE_OAUTH_CLIENT_ID` |  | Google OAuth client id. |
| `PODCAST_GOOGLE_OAUTH_CLIENT_SECRET` |  | Google OAuth client secret. |
| `PODCAST_GOOGLE_OAUTH_CLIENT_FILE` |  | Google OAuth client JSON file. |
| `PODCAST_GOOGLE_OAUTH_REDIRECT_URI` |  | Google OAuth redirect URI. |
| `PODCAST_GITHUB_OAUTH_CLIENT_ID` |  | GitHub OAuth client id. |
| `PODCAST_GITHUB_OAUTH_CLIENT_SECRET` |  | GitHub OAuth client secret. |
| `PODCAST_GITHUB_OAUTH_CLIENT_FILE` |  | GitHub OAuth client JSON file. |
| `PODCAST_GITHUB_OAUTH_REDIRECT_URI` |  | GitHub OAuth redirect URI. |

**Relay and object store**

| Variable | Default | Meaning |
| --- | --- | --- |
| `PODCAST_RELAY_CONFIG` | `~/.config/podcast_mcp/relay.yaml` | relay.yaml path. |
| `PODCAST_RELAY_URL` |  | Relay tunnel URL. |
| `PODCAST_RELAY_HOST_TOKEN` |  | Relay host token. |
| `PODCAST_RELAY_HOST_ID` |  | Relay host id (persisted next to relay.yaml when unset). |
| `PODCAST_RELAY_PUBLIC_BASE_URL` |  | Public base URL guests open. |
| `PODCAST_RELAY_LOCAL_GUI_URL` |  | Local Studio URL `podcast tunnel` forwards to. A Studio's own tunnel ignores it. |
| `PODCAST_REPORT_RELAY_URL` |  | Relay origin that accepts diagnostics reports. |
| `PODCAST_OBJECT_STORE_ENDPOINT_URL` |  | Object store endpoint. |
| `PODCAST_OBJECT_STORE_REGION` |  | Object store region. |
| `PODCAST_OBJECT_STORE_BUCKET` |  | Object store bucket. |
| `PODCAST_OBJECT_STORE_ACCESS_KEY_ID` |  | Object store access key id. |
| `PODCAST_OBJECT_STORE_SECRET_ACCESS_KEY` |  | Object store secret key. |
| `PODCAST_STORAGE_ACCESS_KEY_ID` |  | Access key id that `podcast storage byo add` uses when `--access-key-id` is not given. |
| `PODCAST_STORAGE_SECRET_ACCESS_KEY` |  | Secret key that `podcast storage byo add` uses instead of prompting. Never a command-line option. |
| `PODCAST_OBJECT_STORE_CDN_ENDPOINT` |  | Optional CDN endpoint for object-store media. |
| `PODCAST_OBJECT_STORE_ADMIN_ACCESS_KEY_ID` |  | Admin key id for `podcast relay bucket-setup`. |
| `PODCAST_OBJECT_STORE_ADMIN_SECRET_ACCESS_KEY` |  | Admin secret for `podcast relay bucket-setup`. |
| `PODCAST_RELAY_HOST_TOKENS` |  | Relay-side map of host_id:secret entries (relay process). |
| `PODCAST_RELAY_RATE_LIMIT` |  | Relay-side rate limiting; 0 disables (relay process). |
| `PODCAST_RELAY_SIGNING_KEY` |  | Path to the relay's Ed25519 private key (PEM). Setting it turns on enrollment and leases; unset, the relay accepts host tokens only (relay process). |
| `PODCAST_RELAY_SIGNING_KID` | `k1` | Key id stamped on new leases (relay process). |
| `PODCAST_RELAY_PUBLIC_KEYS` |  | Extra kid:base64url public keys whose leases the relay still accepts, for key rotation overlap (relay process). |
| `PODCAST_RELAY_MASTER_KEY` |  | Secret of at least 32 characters the per-install share-claim keys derive from; required when a signing key is set, and keep it when the key rotates (relay process). |
| `PODCAST_RELAY_EPOCH` | `1` | Lease epoch the relay accepts; raise it to cut off every older lease (relay process). |
| `PODCAST_RELAY_MIN_BUILD` |  | Oldest app build (dotted number) allowed to enroll or connect (relay process). |
| `PODCAST_RELAY_DENY_FILE` |  | File of denied install ids, one per line; reread every 5 s and live tunnels of denied installs are closed (relay process). |
| `PODCAST_RELAY_ENROLL_POW_BITS` | `20` | Leading zero bits of the enrollment proof of work (relay process). |
| `PODCAST_RELAY_USAGE_DB` |  | SQLite file for the relay's monthly usage counters, for example beside the deny file. Unset keeps them in memory and a restart forgets them (relay process). |
| `PODCAST_RELAY_INSTALL_MAX_SHARES` | `5` | Live shares one enrolled install may advertise; 0 is no cap (relay process). |
| `PODCAST_RELAY_INSTALL_MAX_RECORDING_LINKS` | `1000` | Recording links one enrolled install may advertise, counted apart from its live shares; 0 is no cap (relay process). |
| `PODCAST_RELAY_INSTALL_MONTHLY_BYTES` | `20000000000` | Bytes one enrolled install may proxy per calendar month, both directions; recording takes are not counted and recording still reaches the host once it is used up; 0 is no cap (relay process). |
| `PODCAST_RELAY_SOUND_RESERVE_PERCENT` | `50` | Part of each monthly allowance kept for everything but review video: past the rest, video pauses for guests and sound plays on; 0 lets video use it all (relay process). |
| `PODCAST_RELAY_SESSION_BYTES_PER_SEC` | `4194304` | Byte rate one host connection may sustain toward guests; 0 is no cap (relay process). |
| `PODCAST_RELAY_GLOBAL_BYTES_PER_SEC` | `67108864` | Byte rate the whole relay may sustain, so many identities cannot starve real ones; 0 is no cap (relay process). |
| `PODCAST_RELAY_IDLE_SEC` | `120` | Seconds with no traffic before the relay ends a guest stream; 0 is no cutoff (relay process). |
| `PODCAST_RELAY_LEGACY_TIER` | `1` | With a signing key set, 0 refuses hosts that still present a host token (relay process). |
| `PODCAST_RELAY_LEGACY_MAX_SHARES` | `1` | Live shares a legacy host-token host may advertise when a signing key is set (relay process). |
| `PODCAST_RELAY_LEGACY_MAX_RECORDING_LINKS` | `1000` | Recording links a legacy host-token host may advertise when a signing key is set (relay process). |
| `PODCAST_RELAY_LEGACY_MAX_TUNNELS` | `4` | Concurrent tunnels one legacy host token may hold when a signing key is set; 0 is no cap (relay process). |
| `PODCAST_RELAY_LEGACY_MONTHLY_BYTES` | `2000000000` | Bytes all tunnels of one legacy host token may proxy per calendar month; 0 is no cap (relay process). |
| `PODCAST_RELAY_LEGACY_IP_MONTHLY_BYTES` | `4000000000` | Bytes all legacy hosts behind one address may proxy per calendar month; 0 is no cap (relay process). |
| `PODCAST_RELAY_CSP_ENFORCE` |  | 1 sends the guest page Content-Security-Policy instead of Report-Only (relay process). |
| `PODCAST_RELAY_CSP_CONNECT_SRC` |  | Comma- or space-separated extra origins allowed in guest CSP connect-src, e.g. a local object store (relay process). |
| `PODCAST_RELAY_ALLOW_OPEN_TUNNEL` |  | Let the relay start with no host tokens, local/dev only (1, true, yes, on). |
| `PODCAST_RELAY_HOST` | `0.0.0.0` | Interface the relay binds. |
| `PODCAST_RELAY_PORT` | `8081` | Port the relay binds. |
| `PODCAST_RELAY_FORWARDED_ALLOW_IPS` | `127.0.0.1` | Proxy addresses whose forwarded headers the relay trusts. |
| `PODCAST_RELAY_VERSION` |  | Relay version baked into the Docker image. |
| `PODCAST_RELAY_GIT_SHA` |  | Relay build commit baked into the Docker image. |
| `PODCAST_REPORT_STORE` |  | Writable directory where the relay keeps submitted diagnostics reports. |
| `PODCAST_REPORT_PUBLIC_BASE_URL` |  | The relay's public HTTPS origin, used in report links. |
| `PODCAST_REPORT_GITHUB_TOKEN` |  | Server-only token that files report issues. |

**Recording and ICE**

| Variable | Default | Meaning |
| --- | --- | --- |
| `PODCAST_GUEST_INBOX_ORIGIN` |  | Origin of the guest upload service, https only except on loopback; empty turns it off. |
| `PODCAST_ICE_STUN_URLS` | `stun:stun.l.google.com:19302` | Comma-separated STUN URLs (stun:/stuns:) for recording WebRTC monitor audio. |
| `PODCAST_TURN_URLS` |  | Comma-separated TURN URLs (turn:/turns:, e.g. UDP/TCP 3478 and TLS 443) for NAT-traversed monitor audio. |
| `PODCAST_TURN_SECRET` |  | Shared secret for short-lived RFC 5389 / coturn TURN REST HMAC-SHA1 monitor credentials. |
| `PODCAST_TURN_TTL_SECONDS` | `3600` | Lifetime in seconds for minted TURN monitor credentials (clamped to 60..86400). |
| `PODCAST_TURN_PROVIDER_URL` |  | Optional HTTPS credential-fetch URL (e.g. Cloudflare Realtime TURN) that returns short-lived ICE servers. |
| `PODCAST_TURN_PROVIDER_TOKEN` |  | Optional Bearer token sent server-side to PODCAST_TURN_PROVIDER_URL. |
| `PODCAST_LIVE_MEDIA_PROVIDER` |  | Media server for record rooms' live audio and video: cloudflare, or empty for peer to peer (4 people at most). |
| `PODCAST_CLOUDFLARE_SFU_APP_ID` |  | Cloudflare Realtime SFU app id, used when PODCAST_LIVE_MEDIA_PROVIDER is cloudflare. |
| `PODCAST_CLOUDFLARE_SFU_APP_SECRET` |  | Cloudflare Realtime SFU app secret; stays on the host and is never sent to guests. |

**Distribution metadata**

| Variable | Default | Meaning |
| --- | --- | --- |
| `PODCAST_DISTRIBUTION_SUPPORT_URL` |  | Support link injected by the desktop host. |
| `PODCAST_DISTRIBUTION_ENTITLEMENT_KEYS` |  | Entitlement lease public keys injected by the desktop host and packaged launchers. |
| `PODCAST_DISTRIBUTION_PRIVACY_URL` |  | Privacy link injected by the desktop host. |
| `PODCAST_DISTRIBUTION_REPOSITORY_URL` |  | Repository link injected by the desktop host. |
| `PODCAST_DISTRIBUTION_RELEASE_MANIFEST_URL` |  | Release manifest URL injected by the desktop host. |

**Limits**

| Variable | Default | Meaning |
| --- | --- | --- |
| `PODCAST_RATE_LIMIT` | `1` | Host rate limiting; 0, false, no or off disables. |
| `PODCAST_REVIEW_CHUNK_RPM` | `1200` | Audio chunk requests per minute, per review link. |
| `PODCAST_REVIEW_CHUNK_BURST` | `240` | Burst for those chunk requests. |
| `PODCAST_REVIEW_FRAME_RPM` | `300` | Small pictures beside comments per minute, per review link. |
| `PODCAST_REVIEW_FRAME_BURST` | `60` | Burst for those small pictures. |
| `PODCAST_REVIEW_FRAME_CONCURRENT` | `4` | Of them drawn at once, per review link. |
| `PODCAST_REVIEW_OVER_RPM` | `900` | Titles, stills and captions drawn over the picture per minute, per review link. |
| `PODCAST_REVIEW_OVER_BURST` | `90` | Burst for those. |
| `PODCAST_REVIEW_OVER_CONCURRENT` | `4` | Of them drawn at once, per review link. |
| `PODCAST_REVIEW_PICTURE_RPM` | `1200` | Requests for camera previews per minute, per review link. |
| `PODCAST_REVIEW_PICTURE_BURST` | `240` | Burst for those previews. |
| `PODCAST_REVIEW_PICTURE_CONCURRENT` | `36` | Of them sent at once, per review link. |
| `PODCAST_RATE_LIMIT_AUDIO_CONCURRENT` | `8` | In-flight audio requests allowed. |
| `PODCAST_REVIEW_PICTURE_BYTES_BURST` | `5000000000` | Video bytes one review link may send before its guests get stills. |
| `PODCAST_REVIEW_PICTURE_BYTES_RPM` | `3500000` | Video bytes per minute a review link earns back. |
| `PODCAST_GUEST_WS_RECORD_LIVE_BYTES_BURST` | `4194304` | Media server Live frame bytes one recording participant may send at once. |
| `PODCAST_GUEST_WS_RECORD_LIVE_BYTES_RPM` | `4194304` | Live frame bytes per minute a recording participant earns back. |
| `PODCAST_GUEST_WS_CONCURRENT` | `8` | Concurrent guest websockets per review share token. |
| `PODCAST_GUEST_WS_RECORD_CONCURRENT` | `18` | Concurrent guest websockets per recording link. |
| `PODCAST_RELAY_TOKEN_CONCURRENT` | `24` | Relay in-flight requests per share token. |
| `PODCAST_RELAY_HOST_CONCURRENT` | `96` | Relay in-flight requests per host. |
| `PODCAST_RELAY_AUDIO_CONCURRENT` | `8` | Relay in-flight audio requests. |
| `PODCAST_RELAY_WS_CONCURRENT` | `8` | Relay concurrent websockets per review share token. |
| `PODCAST_RELAY_WS_RECORD_CONCURRENT` | `18` | Relay concurrent websockets per recording link. |
| `PODCAST_RELAY_WS_RECORD_BYTES_BURST` | `8388608` | Tunnel backlog bytes one recording link's guests may queue at once on the relay. |
| `PODCAST_RELAY_WS_RECORD_BYTES_RPM` | `16777216` | Tunnel backlog bytes per minute a recording link earns back on the relay. |
| `PODCAST_GUI_MAX_BODY_BYTES` |  | Largest Studio request body. |
| `PODCAST_GUI_MEDIA_MAX_BYTES` |  | Largest media upload. |
| `PODCAST_GUI_MEDIA_CHUNK_MAX_BYTES` |  | Largest media upload chunk. |
| `PODCAST_REMOTE_MCP_MAX_BODY_BYTES` |  | Largest remote MCP request body. |
| `PODCAST_RECORD_UPLOAD_MAX_PART_BYTES` |  | Largest recording upload part. |
| `PODCAST_RELAY_MAX_BODY_BYTES` |  | Largest relayed request body. |
| `PODCAST_RELAY_WS_MAX_SIZE` |  | Largest relayed websocket frame. |

**limits**

| Variable | Default | Meaning |
| --- | --- | --- |
| `PODCAST_RATE_LIMIT_READ_RPM` | `300` | Requests per minute allowed for host read requests. |
| `PODCAST_RATE_LIMIT_READ_BURST` | `60` | Burst allowance for host read requests. |
| `PODCAST_RATE_LIMIT_MUTATE_RPM` | `60` | Requests per minute allowed for host mutating requests. |
| `PODCAST_RATE_LIMIT_MUTATE_BURST` | `20` | Burst allowance for host mutating requests. |
| `PODCAST_RATE_LIMIT_VIDEO_UPLOAD_RPM` | `120` | Requests per minute allowed for one recording person's video uploads. |
| `PODCAST_RATE_LIMIT_VIDEO_UPLOAD_BURST` | `40` | Burst allowance for one recording person's video uploads. |
| `PODCAST_RATE_LIMIT_RECORD_READ_RPM` | `300` | Requests per minute allowed for one recording person's upload status reads. |
| `PODCAST_RATE_LIMIT_RECORD_READ_BURST` | `60` | Burst allowance for one recording person's upload status reads. |
| `PODCAST_RATE_LIMIT_RECORD_MUTATE_RPM` | `60` | Requests per minute allowed for one recording person's audio upload requests. |
| `PODCAST_RATE_LIMIT_RECORD_MUTATE_BURST` | `20` | Burst allowance for one recording person's audio upload requests. |
| `PODCAST_RATE_LIMIT_RECORD_LINK_READ_RPM` | `2700` | Requests per minute allowed for upload status reads on one record link. |
| `PODCAST_RATE_LIMIT_RECORD_LINK_READ_BURST` | `540` | Burst allowance for upload status reads on one record link. |
| `PODCAST_RATE_LIMIT_RECORD_LINK_MUTATE_RPM` | `540` | Requests per minute allowed for audio upload requests on one record link. |
| `PODCAST_RATE_LIMIT_RECORD_LINK_MUTATE_BURST` | `180` | Burst allowance for audio upload requests on one record link. |
| `PODCAST_RATE_LIMIT_RECORD_LINK_VIDEO_UPLOAD_RPM` | `1080` | Requests per minute allowed for video upload requests on one record link. |
| `PODCAST_RATE_LIMIT_RECORD_LINK_VIDEO_UPLOAD_BURST` | `360` | Burst allowance for video upload requests on one record link. |
| `PODCAST_GUEST_WS_PRESENCE_RPM` | `900` | Requests per minute allowed for guest presence websocket messages. |
| `PODCAST_GUEST_WS_PRESENCE_BURST` | `60` | Burst allowance for guest presence websocket messages. |
| `PODCAST_GUEST_WS_PRESENCE_TOKEN_RPM` | `3600` | Requests per minute allowed for guest presence messages per share token. |
| `PODCAST_GUEST_WS_PRESENCE_TOKEN_BURST` | `200` | Burst allowance for guest presence messages per share token. |
| `PODCAST_WS_ROSTER_REQUEST_RPM` | `60` | Requests per minute allowed for roster requests. |
| `PODCAST_WS_ROSTER_REQUEST_BURST` | `1` | Burst allowance for roster requests. |
| `PODCAST_GUEST_WS_RECORD_RPM` | `600` | Requests per minute allowed for recording websocket messages. |
| `PODCAST_GUEST_WS_RECORD_BURST` | `10` | Burst allowance for recording websocket messages. |
| `PODCAST_GUEST_WS_RECORD_TOKEN_RPM` | `3000` | Requests per minute allowed for recording messages per share token. |
| `PODCAST_GUEST_WS_RECORD_TOKEN_BURST` | `50` | Burst allowance for recording messages per share token. |
| `PODCAST_GUEST_WS_RECORD_SIGNAL_RPM` | `1800` | Requests per minute allowed for recording signal messages. |
| `PODCAST_GUEST_WS_RECORD_SIGNAL_BURST` | `80` | Burst allowance for recording signal messages. |
| `PODCAST_GUEST_WS_RECORD_SIGNAL_TOKEN_RPM` | `6000` | Requests per minute allowed for recording signals per share token. |
| `PODCAST_GUEST_WS_RECORD_SIGNAL_TOKEN_BURST` | `480` | Burst allowance for recording signals per share token. |
| `PODCAST_AUTH_MAGIC_REQUEST_RPM` | `30` | Requests per minute allowed for magic-link requests per client address. |
| `PODCAST_AUTH_MAGIC_REQUEST_BURST` | `10` | Burst allowance for magic-link requests per client address. |
| `PODCAST_AUTH_MAGIC_EMAIL_RPM` | `6` | Requests per minute allowed for magic-link requests per email address. |
| `PODCAST_AUTH_MAGIC_EMAIL_BURST` | `3` | Burst allowance for magic-link requests per email address. |
| `PODCAST_AUTH_MAGIC_CONSUME_RPM` | `60` | Requests per minute allowed for magic-link sign-ins per client address. |
| `PODCAST_AUTH_MAGIC_CONSUME_BURST` | `20` | Burst allowance for magic-link sign-ins per client address. |
| `PODCAST_AUTH_PASSWORD_LOGIN_RPM` | `30` | Requests per minute allowed for password sign-ins per client address. |
| `PODCAST_AUTH_PASSWORD_LOGIN_BURST` | `10` | Burst allowance for password sign-ins per client address. |
| `PODCAST_AUTH_PASSWORD_ACCOUNT_RPM` | `6` | Requests per minute allowed for password sign-ins per account email. |
| `PODCAST_AUTH_PASSWORD_ACCOUNT_BURST` | `3` | Burst allowance for password sign-ins per account email. |
| `PODCAST_AUTH_PASSKEY_BEGIN_RPM` | `30` | Requests per minute allowed for passkey sign-in starts per client address. |
| `PODCAST_AUTH_PASSKEY_BEGIN_BURST` | `10` | Burst allowance for passkey sign-in starts per client address. |
| `PODCAST_AUTH_PASSKEY_FINISH_RPM` | `30` | Requests per minute allowed for passkey sign-in completions per client address. |
| `PODCAST_AUTH_PASSKEY_FINISH_BURST` | `10` | Burst allowance for passkey sign-in completions per client address. |
| `PODCAST_AUTH_AGENT_CREDENTIAL_RPM` | `30` | Requests per minute allowed for agent credential requests per client address. |
| `PODCAST_AUTH_AGENT_CREDENTIAL_BURST` | `10` | Burst allowance for agent credential requests per client address. |
| `PODCAST_RELAY_TOKEN_RPM` | `600` | Requests per minute allowed for relay requests per share token. |
| `PODCAST_RELAY_TOKEN_BURST` | `80` | Burst allowance for relay requests per share token. |
| `PODCAST_RELAY_IP_RPM` | `1200` | Requests per minute allowed for relay requests per client address. |
| `PODCAST_RELAY_IP_BURST` | `120` | Burst allowance for relay requests per client address. |
| `PODCAST_RELAY_WS_MSG_RPM` | `120` | Requests per minute allowed for relay review websocket messages. |
| `PODCAST_RELAY_WS_MSG_BURST` | `30` | Burst allowance for relay review websocket messages. |
| `PODCAST_RELAY_WS_PRESENCE_RPM` | `900` | Requests per minute allowed for relay presence messages. |
| `PODCAST_RELAY_WS_PRESENCE_BURST` | `60` | Burst allowance for relay presence messages. |
| `PODCAST_RELAY_WS_RECORD_MSG_RPM` | `9000` | Requests per minute allowed for relay recording websocket messages. |
| `PODCAST_RELAY_WS_RECORD_MSG_BURST` | `530` | Burst allowance for relay recording websocket messages. |
| `PODCAST_RELAY_REGISTER_RPM` | `60` | Requests per minute allowed for relay tunnel registrations. |
| `PODCAST_RELAY_REGISTER_BURST` | `20` | Burst allowance for relay tunnel registrations. |
| `PODCAST_RELAY_ENROLL_SUBNET_RPM` | `0.0035` | Requests per minute allowed for relay enrollments per client subnet (/24, or /48 for IPv6). |
| `PODCAST_RELAY_ENROLL_SUBNET_BURST` | `5` | Burst allowance for relay enrollments per client subnet (/24, or /48 for IPv6). |
| `PODCAST_RELAY_ENROLL_GLOBAL_RPM` | `10` | Requests per minute allowed for relay enrollments across all clients. |
| `PODCAST_RELAY_ENROLL_GLOBAL_BURST` | `60` | Burst allowance for relay enrollments across all clients. |
| `PODCAST_RELAY_RENEW_RPM` | `6` | Requests per minute allowed for relay lease renewals per install. |
| `PODCAST_RELAY_RENEW_BURST` | `6` | Burst allowance for relay lease renewals per install. |
| `PODCAST_RELAY_NOTICE_CONTINUE_RPM` | `30` | Requests per minute allowed for the first-visit notice Continue button per client address. |
| `PODCAST_RELAY_NOTICE_CONTINUE_BURST` | `10` | Burst allowance for the first-visit notice Continue button per client address. |
| `PODCAST_RELAY_CSP_REPORT_RPM` | `30` | Requests per minute allowed for guest page CSP violation reports per client address. |
| `PODCAST_RELAY_CSP_REPORT_BURST` | `20` | Burst allowance for guest page CSP violation reports per client address. |
<!-- settings:end -->

## Read-only GUI viewer

ShareCut Studio is the full editor, not only a viewer. Install the optional `gui` extra (included in `./install.sh`), build the web UI once, then launch:

```bash
cd gui/web && npm ci && npm run build && cd ../..
podcast gui --project /path/to/episode.sharecut
# or background (same as MCP open_gui_tool):
podcast gui --project /path/to/episode.sharecut --background
# loopback without --project opens New/Open home (Pass 8)
# with a project pinned, / redirects to it; /?home=1 shows home without unpinning
# Open other… on Home uses a host OS file dialog (a path field when there is none); Mod+O opens Home
podcast gui
```

### Web build in wheels

A wheel ships the web build when `gui/web/dist` exists at build time. The custom
hatch hook in `hatch_build.py` adds it then, and only then, because a static
`force-include` of a missing `gui/web/dist` fails every `uv build` and `uv sync`
in a tree without an npm build. Paths live in `[tool.hatch.build.hooks.custom]`
in `pyproject.toml`:

| Build | Web build |
| --- | --- |
| `uv build` after `npm run build` | wheel `podcast_mcp/gui/web_dist/`; sdist `gui/web/dist/`, so a wheel built from the sdist keeps it |
| `uv build` with no `gui/web/dist` | absent; the build succeeds |
| `uv sync` / editable install | never copied; the checkout's `gui/web/dist` is served live |

The web build adds about 0.8 MB to a wheel of about 1.2 MB. The
[`release-wheel`](../.github/workflows/release-wheel.yml) workflow runs
`npm ci && npm run build`, then `uv build`. It expects one `.whl` in `dist/` and
reports the count if the directory contains zero or several wheels. It installs
and checks the same wheel in a clean venv using
`scripts/check_wheel_web_build.py --podcast <venv>/bin/podcast`. The script
fails unless the wheel holds `index.html` plus every file it references, ships
`contracts/` as `podcast_mcp/contracts` and `.agents/defaults/` as `podcast_mcp/defaults`
(the installed package loads both), has no `podcast_online*` entries, lists only
`collaboration` under `podcast_mcp.extensions`, ships the `podcast_relay/static` files, and
`podcast gui` serves that same `index.html` at `/`. With `--podcast`, it also runs the installed
package with `podcast_online` blocked: the CLI starts, the MCP tools register, the extension loader
loads only collaboration (a venv that also has the private provider fails this by design) and the
GUI app builds. Run it on a local wheel:

```bash
(cd gui/web && npm ci && npm run build)
uv build --wheel
python scripts/check_wheel_web_build.py dist/podcast_mcp-*.whl
```

The server resolves its static root in this order (`gui/static_assets.py`:
`resolve_gui_static_root`): `create_app(static_dir=...)`, then `PODCAST_GUI_DIST`,
then the wheel's `podcast_mcp/gui/web_dist` (`packaged_gui_dist`), then the
checkout's `gui/web/dist`.

When none of them holds `index.html` (a source tree before `npm run build`, or a
wheel built without one), the product says so:

- `podcast gui` prints one `Warning: ShareCut Studio web build not found at <dir>. ...`
  line on stderr before `Viewer: <url>` and keeps serving the API and host MCP.
- `GET /` returns a short HTML page (HTTP 503, `Cache-Control: no-store`) with
  the same guidance instead of a 404. `/api/*` and `/mcp` are unaffected.
- MCP `open_gui_tool` / `podcast gui --background` return `static_built: false`
  and the same text as `hint`.

To add the UI to such a wheel install, build it from a source checkout and point
the launcher at it:

```bash
cd sharecut-studio/gui/web   # a clone of the source repository
npm ci && npm run build
PODCAST_GUI_DIST="$PWD/dist" podcast gui
```

The check is "`index.html` exists in the resolved static root"
(`static_bundle_ready`, `missing_bundle_message`, `missing_bundle_response`).

Agents can call MCP `open_gui_tool` (skill `podcast-open-gui`) instead of blocking on a foreground server.
Background CLI launch and MCP `open_gui_tool` use `services.app.ensure_viewer`.
The binding auth helper in `services.session_sync` enables strict auth on every
non-loopback bind. If `PODCAST_SESSION_AUTHZ` is set to a non-strict value there, the
launch is refused with a message that names it; a loopback bind keeps the value.
Non-loopback launch URLs include the session token, except those returned to an assistant.

Development with hot reload:

```bash
# Terminal 1 — API on :8765
podcast gui --project /path/to/episode.sharecut --dev --no-open
# or: podcast gui --dev --no-open   # New/Open home on loopback

# Terminal 2 — Vite on :5173 (proxies /api to :8765)
cd gui/web && npm run dev
```

Open `http://127.0.0.1:5173/?project=/absolute/path/to/episode.sharecut` (or omit `?project=` for host New/Open).

See [gui-integration.md](gui-integration.md) for layout, ingest, API details, and **local host MCP** (`http://127.0.0.1:8765/mcp`).

### Compiled de-bleed kernel

Three de-bleed loops have C twins in
`src/podcast_mcp/engines/_debleed_ckernels.c`: the band correlation, the Wiener
filter's covariance and cross-correlation sums (the solve stays in numpy), and
the spectral postfilter's frame-by-frame gain. The NLMS tracker has none: numpy's
complex multiply is fused on CPUs with FMA, and C without fused operations does
not return its bytes. The build is opt-in and needs a C
compiler (gcc or clang; on Windows, MSVC build tools) and Python's headers:

```bash
PODCAST_BUILD_KERNELS=1 uv build --wheel                      # cp311-abi3-<platform> wheel
PODCAST_BUILD_KERNELS=1 pip install --no-deps -e .            # binary lands beside the source
PODCAST_BUILD_KERNELS=1 uv sync --extra dev --extra gui       # same, for a uv checkout
```

| Build | Result |
|---|---|
| `PODCAST_BUILD_KERNELS=1` | compiled, or the build fails |
| unset (PyPI wheel, `install.sh`) | pure Python; numpy runs |
| desktop sidecar freeze (`scripts/build_sidecar.py`) | compiled, or the freeze fails; it sets the variable to `1` |
| iOS payload script (`scripts/ios/build_payload.py`) | pure Python; it sets the variable to `0` |

A pure wheel still carries the `.c` source, uncompiled. On Linux the opt-in
wheel is tagged for the host (`linux_x86_64`, say), not `manylinux`, so it is for
local use and PyPI would refuse it. On macOS the tag follows `ARCHFLAGS` and
`MACOSX_DEPLOYMENT_TARGET`. Free-threaded CPython (3.13t) cannot compile the
kernel, which uses the limited API, so an opt-in build fails there.

The hook compiles with `-O3 -ffp-contract=off` and fast math turned off
(`-fno-fast-math` and its parts, which override your `CFLAGS`; `/O2 /fp:precise`
on MSVC) and no `-march`, with setuptools fetched only for an opt-in build. Your
`CFLAGS` also reach the link line, where fast math can add start-up code that
changes float behaviour for the whole process, so gcc and clang get
`-O3 -fno-fast-math -fno-unsafe-math-optimizations` there too. At import,
`engines/debleed_kernels.py` runs each kernel and its numpy body on a probe and
keeps each C one only if its own bytes match. A missing module or an array it does not
take means numpy, and so does a module that cannot load or does not match, with a
warning in the log.

On Apple Silicon numpy fuses multiply-add in the Wiener sums, so the C sums,
which do not, fail the probe and numpy runs them. The other two kernels run
compiled. Because that is expected, it is logged at info level, and only when the
C sums return the bytes of a plain in-order sum and numpy does not. A C kernel
that is wrong itself still warns.

Two differences from numpy's bytes remain possible: when an
input has NaN or infinity, a NaN in the output may differ in its sign or payload
bits, and with a minimum gain of zero a zero gain may differ in sign. To go back
to numpy, reinstall a wheel install without the variable; in an editable checkout,
delete
`src/podcast_mcp/engines/_debleed_ckernels*.so` (`.pyd` on Windows). A plain
reinstall or a `git pull` leaves that in-tree binary in place, stale if the `.c`
changed, so delete it or rebuild with the variable.
`[tool.uv] cache-keys` lists the variable and the `.c`
file, so uv rebuilds when either changes.

`podcast doctor` prints which run (`engines/debleed_kernel_report.py`):

| `de-bleed kernels:` line | Status | Meaning |
|---|---|---|
| `compiled` | ok | all three run in C |
| `compiled; Wiener sums on numpy (expected on Apple Silicon)` | ok | the case above |
| `numpy (not built)` | ok | a pure install; warn in the desktop app, where the binary is missing |
| each kernel with its state | warn | a built kernel is not in use: `does not load`, `rejected` by its probe, or `numpy differs` off Apple Silicon |

### Public review share (optional)

Default bind is loopback (`127.0.0.1`). Prefer the **host-online Docker relay** so you do not bind the laptop publicly — [host-online-relay.md](host-online-relay.md).

LAN-only alternative (prefer the relay when possible):

```bash
export PODCAST_REVIEW_CORS_ORIGINS=https://your-origin.example
# Binding off-loopback enables PODCAST_SESSION_AUTHZ=strict (a non-strict value stops
# the launch) and generates PODCAST_SESSION_TOKEN if unset.
# "Viewer:" is the address for this computer, "On your network:" the one for other devices.
podcast gui --host 0.0.0.0 --port 8765 --project episode.sharecut
podcast review publish-version --project episode.sharecut --label "Guest v1"
podcast review share --project episode.sharecut \
  --role commenter --base-url http://YOUR_HOST:8765
```

While a Studio bound off-loopback serves a project, the stdio MCP server refuses tool calls for it with a message instead of writing behind Studio. A Studio bound to a wildcard address (`0.0.0.0`, `::`) still takes CLI commands on `127.0.0.1`. A Studio bound to `127.0.0.2` or a LAN address cannot take handoff at all, so the stdio MCP server and every CLI command that names `--project` (reads too) refuse with a message and nothing runs. Restart Studio with `--host 127.0.0.1`, or set `PODCAST_NO_STUDIO_HANDOFF=1` to write directly (this may overwrite what Studio is holding). The message names the Studio's `artifacts/studio-host.json`; delete it if no Studio is running.

The global share index / registry is written mode `0600` (see [share-tokens.md](share-tokens.md)).
`podcast review backup-registry` creates a standalone backup with a new generated
name. `--dest` requires an unused filename in an existing trusted private directory;
existing files and SQLite sidecar names are refused. A coding agent's terminal is refused it,
because the copy holds every link. See [backup and offline
restore](share-tokens.md#backup--restore) before moving registry data.

`PODCAST_REVIEW_CORS_ORIGINS` is a comma-separated list of **exact origins** (`https://host[:port]`, or `http://` on loopback only) added to the loopback defaults (`127.0.0.1` / `localhost` on ports `5173` and `8765`). The GUI allows credentialed cross-origin requests from these origins, so `*`, wildcards, paths, query strings, fragments, user info, and non-loopback `http://` entries are refused and `podcast gui` fails to start with an error naming the variable. A trailing slash and letter case are normalized (`https://A.example/` becomes `https://a.example`). Unset or blank keeps the defaults. Same-origin pages (the GUI's own host) need no entry.

Guests use `/r/{token}` or `/rec/{token}` only (no `?project=` paths). `--role viewer|commenter|editor` picks the review-link role (default Commenter). Every role opens ShareCut Studio. Mint a recording room with `--kind record` (prints guest + producer `/rec/` URLs; the `--kind record` mint warns if the current room has a stopped take not yet saved to the episode, and `--land-first` lands it before minting). Grant `--with-mcp` for capability-scoped remote MCP at `{base}/mcp/{token}/mcp` — host usually needs `podcast tunnel`. (`/r/{token}/mcp` is an accepted alias of the MCP bridge.) Restricted ACL + Google/GitHub login: [share-tokens.md](share-tokens.md) § Identity. See [timeline-comments.md](timeline-comments.md) § Public review share and [host-online-relay.md](host-online-relay.md) § Remote MCP. `podcast tunnel` prints one timestamped stderr line per state change (connecting, connected with the public URL and share count, disconnected with the reason, reconnecting with backoff) and exits `1` on a rejected host token or bad relay URL instead of retrying; Share says whether guests can open your links (or nothing on a local-only host) — see [host-online-relay.md](host-online-relay.md) § Tunnel status. Share/MCP traffic is rate-limited by default (generous budgets; `PODCAST_RATE_LIMIT=0` / `PODCAST_RELAY_RATE_LIMIT=0` to disable) — see [host-online-relay.md](host-online-relay.md) § Rate limiting. With an object store configured, `podcast relay bucket-check` says whether guests can read its media and `podcast relay bucket-setup` adds the CORS rule they need and the cleanup rules for staged uploads (abort unfinished multipart uploads after 3 days, expire `rec-uploads/` after 14 days) with an admin key, safe to run again — see [host-online-relay.md](host-online-relay.md) § Object-store bucket setup.

`podcast storage` says where a project's media lives. While ShareCut Studio runs, it copies the open episode's new originals to its bucket by itself ([gui-viewer.md § Storage sheet](gui-viewer.md#storage-sheet-originals-in-your-own-bucket)); the CLI and MCP never copy on their own. While Studio is copying, a CLI `sync` or `release-local --apply` is refused with `storage_sync_running`, and so is an assistant's `storage_sync_tool` that runs at once (`verify_only`, or agent review `off`); at `required` its copy waits for the host instead. `podcast storage status PROJECT` shows what the project asks for, what it gets on this computer (and, with `--json`, the `reason` code when that is less), and where its originals stand: not copied, copied, changed since copied, failed to copy, only in the bucket, missing, outside the project, how many copied ones the picture still needs here, and the bytes that can be freed. Imported audio (**Import audio**, `episode add-track`) is an original like a recording. It reads the project, the sync ledger and file sizes only, so it hashes nothing, calls no bucket and does not see a same-size edit. `podcast storage set-mode PROJECT local|hybrid --target byo --profile NAME` shows the change and writes it only with `--apply`. `podcast storage byo add NAME --endpoint URL --bucket B` saves your own S3-compatible bucket (the key is typed at a prompt, or read from `PODCAST_STORAGE_ACCESS_KEY_ID` and `PODCAST_STORAGE_SECRET_ACCESS_KEY`, and kept in a private file in the config folder, never in the project), `byo list`, `byo check NAME` and `byo remove NAME` do the rest. `byo check` writes one small test object, confirms the bucket keeps its `sha256` metadata, reads it back and deletes it (a key that cannot delete still passes). Studio does the same from **Settings** > **Storage**, and checks a new bucket this way before saving it; its **Free up space…** is `release-local --apply` over the copied originals. While originals are freed to a bucket, `byo add --replace` may always change its key. It accepts a new endpoint, region or bucket (a new LAN address, a renamed region, a moved domain) only when a check there with the new key finds every freed file of every project with the same size and sha256; otherwise it changes nothing (`storage_profile_in_use`). The same check applies when the profiles file was removed and you add the name again. An offline `sync --verify-only` leaves good copies recorded as copied and only reports that it could not reach the bucket. `podcast storage sync PROJECT [--verify-only] [--json]` copies a Hybrid project's originals, recorded and imported camera video too, to its bucket and checks each copy by size and sha256; it never changes a local file, and `--verify-only` only re-checks. A file over 64 MB goes up in parts of 16 MB, four at a time, and a stopped copy goes on with the parts that are missing (a file over 160 GB starts over, and so does every file on a bucket whose part ETags are not MD5s, such as one encrypted with SSE-KMS). A stopped copy of a project that then becomes Local keeps its parts in the bucket until the project is back and syncs. A file that was not written since the last copy is not read again. Camera files used from outside the project folder are not copied (`kept_outside`); `podcast storage collect` brings them in. Track audio imported before imports were recorded as sources gets a source first (not an undo step), unless its file is missing, outside the project folder, or under `artifacts/` or `export/`. A new file in `raw/` never takes the name of a file already there or of a source, even one freed from this computer. Only a file written again by its own maker takes the same name: `ingest consolidate` rewriting its earlier output, or a lost recording landing again. One sync or release of a project runs at a time (`storage_sync_running`). It exits 1 when any file fails, and a file that changed while it was uploading has that new copy removed from the bucket and is reported as `storage_sync_source_changed`. `podcast storage restore-local PROJECT [--verify-only] [--json]` brings back the originals this computer lacks from the bucket: each file is streamed to a temporary file beside its target, checked against the recorded sha256 and size, and only then moved into place. An original that came back, was changed and was synced again comes back as last synced, and `release-local` frees that version. A file already here with the recorded bytes is `present`; a file here with other bytes is `local_changed` and is never overwritten; a `reference` source is never touched; a source missing here that was never synced (no `stored` ledger entry and no remote copy record) is `not_synced`. A restored file is staged beside its target and linked into place only if nothing is there, so a file that appears in the meantime is kept and reported `local_changed`. It exits 1 when any file is `local_changed`, `missing_remote`, `checksum_mismatch`, `not_synced` or `failed`, and `--verify-only` writes nothing. `podcast storage release-local PROJECT [--apply] [--source PATH]... [--json]` ("Free up space") deletes originals whose copy in the bucket is verified. It is a dry run unless `--apply`: it lists each source with its status and the bytes that would be, or were, freed. A source is freed only when all of this holds now: the project is Hybrid or Vault on a usable bring-your-own profile; the source is not a `reference` and not a symlink or hard link; the sync ledger holds it `stored`; the local file hashes (full sha256) to the ledger's sha256 and size and does not change while it is read; and a fresh HEAD shows the same size and sha256 in the bucket object's metadata. Like `storage sync`, release trusts that metadata and does not download the object to re-hash it; a content-verified release is a follow-up. Any doubt skips the source with a code and deletes nothing: `storage_release_local_changed`, `storage_release_remote_missing`, `storage_release_checksum_mismatch`, `storage_release_not_synced`, `storage_release_linked`, `storage_release_local_missing`, `storage_release_profile_mismatch`, `storage_release_head_failed`, `storage_release_source_outside_workspace`, `storage_release_no_previews`, `storage_release_in_picture`. `release-local --apply` is refused (`storage_sync_running`) while a sync of the project runs. Each file is recorded and deleted only while the release holds the render lock, which stem, mix and master renders and Studio's background transcript reconcile take; the release waits for the lock (Studio's job says it is waiting, and **Stop** ends the wait; the CLI prints one waiting line to stderr), and only after an hour are the files still on disk kept with `storage_release_render_busy`. Previews, bounce and video export do not take that lock, so one running beside a release can fail on a file just freed; run it again and it fetches the file back. A release also records nothing once the project has left that bucket or the profile was removed or repointed. The project record (`sources[].storage.remote.released`) is saved first and the one verified file is unlinked second; if the process stops between the two, the file is still there and marked released, and the next `release-local` or `restore-local` run heals it (`storage_release_record_failed` and `storage_release_unlink_failed` report a failed step; `storage_restore_record_failed` is a restore that verified the file but could not clear `released`). Proxies, waveforms and every other file stay, and Studio and share guests go on seeing a freed original's waveform (not its sample-level detail at the deepest zoom) if it had been drawn. A camera is freed only once its previews are made (`storage_release_no_previews`), and a picture or b-roll of an overlay never (`storage_release_in_picture`), because the app shows them from the file. Playing and processing sound fetches no camera video; a video export fetches the cameras it shows, and **Get originals back** or `restore-local` everything. A hand-off to another editor and Auto-frame refuse a freed camera with `source_released`. `--apply` exits 1 when any requested source was skipped for a reason other than `skipped_reference`, `skipped_picture`, `local_missing` or `already_released`; a dry run exits 0. A project that is Local is refused (`storage_sync_local`), and an unknown `--source` gives `storage_release_unknown_source`. A render fetches freed originals back first: play, bounce, export, render-preview, render-final, pipeline run, video export and hand-off (unless you name a master audio file), boundary audition, range audio and pending or session previews, including a share guest's range audio and pending previews. It restores every freed audio original of the project, and for a video export the camera files it shows, checked by size and sha256. If that fails the render fails with `source_released` and a reason (`missing_remote`, `checksum_mismatch`, `offline`, `profile_unavailable`, `local_changed`, `disk_full` or `failed`). A ShareCut Studio or share request answers `source_restoring` (HTTP 503 with `Retry-After`) while a fetch job downloads. Studio shows the job's file and byte progress with Cancel, and repeats the request when the job ends. Opening a project downloads nothing: pressing Play or Retry on the transport starts the fetch for the host. A share guest sees that the recording is being prepared and can stop waiting; only the host can cancel the fetch job, and after that a guest's listening request does not start it again. Export, bounce, video export and render jobs download inside the job, and cancelling the job stops the download, after which a guest's listening request does not start it again either, nor does a fetch job a guest's request asked for before that cancel. A guest who cancels a job of their own stops the download only for that share link: a Play pressed on the link after the cancel fetches again (a request resent from an earlier press does not), its other requests are refused with `source_cancelled` until such a Play or another job from the link fetches, and other links' requests still do. A host request or host job that fetches the sound clears every cancel, **Get originals back** included, and so does any request that finds the sound back on this computer, whoever fetched it. An export that uses a master audio file clears none, because it does not fetch the sound. A cancelled or interrupted fetch discards the file in flight and keeps the files already verified; the others stay freed. CLI commands print one line to stderr for each file they fetch (not with `--json-progress` or `--no-progress`). A range selection made while a file was freed stays current after it returns, because it identifies the original by its recorded sha256; a file with other bytes is refused as changed, and a selection made before the first release of that file goes stale. A boundary preview token minted while the file was freed is refused after it returns: the seam sheet's A/B reloads it once, and a trim or roll that still holds it saves nothing. Other commands do not download; one that needs a freed file may fail or skip it. ShareCut Studio does not refresh the mix on its own while any audio original is freed. `release-local --apply` is refused (`storage_release_restoring`) while a restore of that project is running; a release that starts after the restore can still free files a render is using, so do not run the two together. `restore-local` also records `released` false for each freed source it verified back on this computer. `podcast storage set-mode` refuses to change a project to Local, or to another bucket profile, while any source is freed (`storage_released_sources`): restore first. `storage byo remove NAME` is refused the same way (`storage_released_sources`, naming the project files) while any project has freed originals on that profile. Release records a hold for the project in `storage-release-holds.json` in the config folder (project paths only, no secrets, written before the record); `restore-local` drops it when the project has no freed source left, and `byo remove` reads each held project again, drops a hold only when the project file is gone from a folder that still exists or the project has nothing freed, and refuses and names a project it cannot read or reach (an unmounted drive keeps its hold). A project whose folder was deleted or moved outside ShareCut stays held until you run `byo remove NAME --forget-missing` (or `byo add NAME ... --replace --forget-missing` to move the bucket). It names each project it forgets, never one that exists but cannot be read, and `byo remove` forgets nothing while another project still blocks it. A disk that is only unplugged looks the same as a deleted folder, so connect it first. If you moved the project, run `restore-local` on it at its new place before removing the profile, because removing it deletes the key from this computer. The files stay in the bucket. A hold is added and dropped under one lock that reads the project's freed state at that moment, so a release running at the same time never loses its hold. It does not depend on the GUI's recent projects. `storage sync` only re-checks a freed original in the bucket, and a file it stored earlier whose local copy is gone (for example a freed source that undo, redo or a snapshot brought back without its record) is first re-adopted: a fresh HEAD must show the ledger's size and sha256, and then `storage.remote` is recorded as released again (`sync` then verifies it as a freed original, `restore-local` restores it and clears `released`). If the HEAD fails or does not match, the file is reported `missing_local`, stays `stored` in the ledger and is not a failure, and `restore-local` still restores it from the ledger entry. `--verify-only` never writes the record. Adoption does not tell a deliberate deletion from a lost file: a file you deleted on purpose that the ledger holds as `stored` is recorded as released by the next `storage sync`, and `restore-local` brings it back. `podcast storage collect PROJECT` (Collect media) copies files kept in place at import into the project so it moves as one folder; it shows the copy and does it only with `--apply`; originals are never changed or deleted. Hosted storage and Vault are not available yet. See [persistence.md](persistence.md).

`podcast storage previews PROJECT` shows what the camera previews of the episode and of all other episodes on this computer take. `podcast storage clear-other-previews PROJECT` says how much of the others can be cleared, and clears it with `--apply`. Previews that a review link shows, that an open episode uses, or whose camera file isn't here stay ([video-editing.md](video-editing.md)). When a drive doesn't answer, both say how many episodes they couldn't count or reach, as `episodes_not_counted` and `episodes_not_reached` with `--json`.

```bash
podcast gui --project episode.sharecut --no-open
podcast review share --project episode.sharecut \
  --role commenter --with-mcp --mcp-profile edit \
  --base-url https://share.example.com
# Cursor: { "mcpServers": { "podcast-remote": { "url": "<printed MCP URL>" } } }
# Claude.ai: Connectors → paste MCP URL (/mcp/{token}/mcp?profile=edit), leave OAuth blank (authless)
```

Local MCP also supports named **tool profiles** (`edit`, `transcript`, `review`, `pipeline`, `full` default) to keep scoped sessions within Cursor's **40-tool** client limit:

- Stdio: `podcast-mcp --profile edit` or `PODCAST_MCP_PROFILE=edit`
- Studio Streamable HTTP: `http://127.0.0.1:8765/mcp?profile=edit`
- Remote share MCP: `--mcp-profile edit` at mint time or `?profile=edit` query parameter (can only narrow the share's minted profile and role caps, never widen). See [mcp-setup.md](mcp-setup.md#tool-profiles) and `contracts/capabilities.manifest.json` (`mcp_profiles`).

## Debugging the CLI

A domain error (a busy project/render lock, `TranscriptRefineRequiredError`, a bad
`resolve_track` call, ...), a full disk, a read-only folder, or a file that is missing or
not allowed prints one line to stderr and exits 1 instead of a full traceback, in any
`podcast` command (`cli/busy.py`'s `BusyErrorGroup`, the CLI's one choke point). Set `PODCAST_DEBUG=1` to get the original traceback back instead:

```bash
podcast edit suggest-handoff-cut --project episode.sharecut --keep-left-end 10 --keep-right-start 20
# Error: track_id or speaker is required (set PODCAST_DEBUG=1 for the traceback)

PODCAST_DEBUG=1 podcast edit suggest-handoff-cut --project episode.sharecut --keep-left-end 10 --keep-right-start 20
# full traceback
```

Accepted truthy values are `1` / `true` / `yes` / `on` (case-insensitive); anything else,
including unset, keeps the one-line message. A bug that is not a domain condition
(`TypeError`, a bad unpack, `NotImplementedError`) always shows its traceback, and
so does a failed FFmpeg that did not run out of disk space.

For a busy project commit or render lock, the host CLI reports the measured
file-lock wait when available. This excludes CLI startup and time spent waiting
for the in-process state lock. On Linux, a readable `/proc/locks` can identify a
single kernel-observed holder PID at timeout. That holder can change immediately.
Other platforms, inaccessible procfs, or an uncertain observation report an unknown
holder. Activity, lock hold duration, and remaining time are unknown.

Wait for ongoing CLI or Studio work to finish, then retry the same command.
If unsure, check Studio progress. Do not delete the lock file or kill a process
to clear the message. Lock ordering and wait limits are unchanged. Guest and
shared error messages retain their fixed text without PID or timing details.

## Troubleshooting

The CLI and host Help share diagnostics-bundle creation through
`podcast_mcp.services.support`. Host Help also uses its report-submission
services. Their implementation is under `src/podcast_mcp/services/support/`.
Pipeline execution, configuration, and component bootstrap use the public
`podcast_mcp.services.pipeline` facade.

If ShareCut Studio or `podcast` misbehaves, create a **sanitized diagnostics zip** on your machine. Nothing is uploaded when the zip is created, and there is **no telemetry**. Home and Studio Help can preview the files and submit the zip with a description after explicit consent when `PODCAST_REPORT_RELAY_URL` points to a configured relay. The description and ZIP link become public; the relay keeps the ZIP for 30 days. The relay does not scrub the zip again, so the zip is scrubbed before it leaves your machine: `sanitize` masks a link token inside any share route path (also when percent-encoded in a query string) and the bundle masks every token the share registry holds, and any prefix of one from 6 characters, and every configured secret it can read, by exact value only so ordinary words stay readable. Configured secrets are the relay host token, `PODCAST_RELAY_MASTER_KEY` and every `PODCAST_RELAY_HOST_TOKENS` secret (bare entries and the part after `host_id:`), object-store keys (also the admin pair in `relay-admin.yaml`), the keys of bring-your-own storage profiles (`storage-profile-secrets.json`), session and boot tokens, the report token and OAuth client secrets, from the environment, `relay.yaml` (its secret lines are still read when the file has a syntax error elsewhere) or an OAuth client JSON file; values under eight characters are skipped, and a host token given only as a `--host-token` flag is not known to it. Masking applies wherever the value appears in a log line or exception text. The uvicorn request and WebSocket lines are filtered when they are written, so the raw `sidecar.log` holds no token either (`gui/log_redaction.py`). Self-hosted installations can keep using Open support and attach the local zip manually.

```bash
podcast doctor --bundle            # writes ~/Downloads/sharecut-diagnostics-<UTC>-<nonce>.zip
podcast doctor --bundle --out DIR  # optional output directory
# prints the zip path and configured support URL; `--open` opens it in a browser
```

In the app: **Home → ShareCut app menu → Help → Report a problem → Export**. The dialog shows the zip path, size, file list, and version. Add a description and approve the public upload to **Submit report**, or reveal the zip in your file manager and use **Open support**. After publication, **Copy issue link** copies the same public GitHub issue address as **Open published issue**.

The zip includes doctor results, versions, sidecar log tails, and counts (tracks/clips/decisions/comments) — not audio, transcripts, project JSON, share tokens, or `shares.json` / `sync.db`. Share logs name a link by its share id, never by its token. If masking a link token decodes other text in a report or log, the bundle checks that text again for private details such as email addresses. Guests / review links cannot create a bundle (host-only). When the episode will not open (folder moved, file damaged, a format this version doesn't read, or any other failure of the open) the zip is still made with no project counts, no project format version, no path, a statement in `README.txt` and `report.json` (`episode_not_opened`, with the code), and the folder is still masked as `<workspace>` in logs and job messages, also when a log line holds it percent-encoded (as a browser sends it in a URL). Values that pydantic quotes from a damaged file (`input_value=`) are replaced in every bundle's logs and job messages, and so is every key of the file in a validation error's location (only numbers and field names stay, the rest is `*`; the rule reads one location line per error, so a key that holds a line break is masked where the project file is read, not here; an error raised on the whole model has no location line and ends the block, so a location after it in the same error is not rewritten). A missing folder gets this zip only when its path is the one this Studio serves; any other missing path still answers 404 and writes nothing.

Creating the zip runs doctor checks and (when a project is open) per-track timebase QC, then packs a log tail. On a large episode that can take tens of seconds; wait for the report step's **Export** button to leave **Exporting…** or for the CLI to print the path. The host API runs the work in a worker thread. The dialog uses a local busy label — it is not a StatusBar/SSE job.

The zip filename is `sharecut-diagnostics-<UTC>-<nonce>.zip` so two bundles in the same second do not overwrite. Host Help shows the local filesystem path so you can attach the file; that path is not uploaded. `GET /api/diagnostics/bundle/{name}` only serves zips registered by a POST in this Studio process.

Redaction replaces home, workspace, and cache roots (`PODCAST_MCP_CACHE`) plus share URL segments after `/r/` and `/rec/` (coolname slugs, including connector words, and legacy `token_urlsafe` values). Bare coolnames in free text are not scrubbed. There is no dry-run: **Create** always writes the zip (`include_logs` only toggles members). Bundle shape is locked by `DiagnosticsService` and tests (no separate `contracts/` schema).

## Docs-sync companions

This page is the owner for its docs-sync row. Also see: [README](../README.md), [ROADMAP](../ROADMAP.md) and the `podcast-setup` skill (`.agents/skills/podcast-setup/`) describe the same install path.
