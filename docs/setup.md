# Setup

## Requirements

- Python 3.11+ (`requires-python = ">=3.11"` in [pyproject.toml](../pyproject.toml))
- A matching FFmpeg and FFprobe 9.0.2 or later 9.x pair for source installs. Desktop releases include the pinned 9.0.2 pair.
- [uv](https://github.com/astral-sh/uv) (recommended; `install.sh` falls back to a plain `.venv` and `pip` if absent)
- For the ShareCut Studio web UI only: Node.js 24+ (`.nvmrc` pins `24`) and npm to build `gui/web`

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

Recommended contributor path (tests, GUI API, relay, and prosody):

```bash
git clone https://github.com/calebn/sharecut-studio.git && cd sharecut-studio
./install.sh
# Optional: persist a smaller model, or download Whisper during install
# ./install.sh --whisper-model small.en
# ./install.sh --bootstrap-whisper
# PODCAST_WHISPER_MODEL overrides prefs.yaml and the pipeline YAML default
source .venv/bin/activate   # or prefix commands with: uv run
podcast doctor
```

`./install.sh` runs `uv sync --extra dev --extra gui --extra relay --extra prosody` (or `.venv/bin/pip install -e ".[dev,gui,relay,prosody]"` without `uv`). It does **not** put `podcast` on your global `PATH`.

To reproduce the required Python CI runtime in an isolated checkout:

```bash
uv sync --python 3.14 --extra dev --extra gui --extra relay --extra prosody
COVERAGE_CORE=ctrace uv run --no-sync make test
```

For a packaged ShareCut Studio app on macOS, Linux `.deb`, or AppImage, use the native app menu's **Install or Update Command Line Tools…** to install or refresh `podcast` and `podcast-mcp` in `~/.local/bin` (**Command Line Tools Status…** inspects or removes app-owned shims). AppImage wrappers call the absolute `.AppImage` path, so rerun Install or Update if you move the AppImage, or invoke `SharecutStudio.AppImage --cli <args>` / `--mcp <args>` directly.

If `podcast doctor` reports missing or unsupported FFmpeg, install a matching 9.0.2+ pair or use the [prebuilt importer](#acquire-the-pinned-ffmpeg-pair), then rerun `podcast doctor`.

Optional next steps:

```bash
podcast bootstrap
cd gui/web && npm ci && npm run build && cd ../..   # ShareCut Studio static assets
make hooks                                          # lint-staged + check-only pre-commit hooks
make worktree-setup                                 # per git worktree: hooks + venv + gui/web node_modules
podcast gui --project /path/to/episode.sharecut
```

`.githooks/pre-commit` and `make worktree-setup` source `scripts/node-env.sh`, which prepends the `.nvmrc` Node major from `$NVM_DIR/versions/node` so shells without nvm still use the pinned Node version.

Browser E2E and editor profiling commands:

```bash
npm --prefix gui/web run test:e2e:install
npm --prefix gui/web run profile:remaining -- --preset small --out /tmp/editor-profile
make profile-seek-trim OUT=/tmp/seek-trim
make ux-demo-screens   # copies showcase fixture and prepares guest shares (make ux-demo rebuilds fixture)
```

Run GUI browser scenarios through `npm --prefix gui/web run test:e2e` (which owns private registry and identity files). See [testing-e2e.md](testing-e2e.md#large-project-browser-profile-opt-in) and [seek and trim profile](testing-e2e.md#seek-and-trim-profile-opt-in) for profiler contracts.

## Maximal install (all extras)

Install **every** runtime pip extra (no extra pulls torch; `podcast bootstrap` downloads models separately, including ~360 MB for the word aligner and ~83 MB for the speaker model; see [Speaker model](#speaker-model) for source builds):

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

CI's `frontend-suite` uses the `frontend-exporters` dependency group in `pyproject.toml` (locked in `uv.lock`) without editable project installation. See [locked Python installation](testing-ci.md#locked-python-installation) and [temporary storage](testing-ci.md#temporary-storage).

## Optional downloads and extras

### Pip extras

Declared in `[project.optional-dependencies]` in [pyproject.toml](../pyproject.toml):

| Extra | Key packages | When you need it |
|-------|--------------|------------------|
| *(core)* | `typer`, `pydantic`, `pyyaml`, `mcp>=2.2,<3`, `httpx2`, `faster-whisper>=1.1`, `av>=11,<19`, `onnxruntime>=1.17`, `huggingface-hub>=2.0`, `numpy`, `rich`, `coolname`, `filelock`, `certifi`, `cryptography>=48` | Always (`uv sync` with no extras) |
| `dev` | `pytest`, `coverage[toml]>=7.16.2`, `mypy`, `basedpyright`, `ruff`, `bandit`, `vulture`, `deptry`, `pre-commit`, `hatchling`, `editables`, `pyaaf2==1.7.1` | `make test`, `make lint-py`, `make typecheck`, local `basedpyright`, hooks, and AAF tests |
| `gui` | `fastapi>=0.116.1`, `starlette>=1.11.2`, `anyio>=4`, `uvicorn`, `httpx`, `boto3`, `websockets>=14`, `opentelemetry-api<1.46` | `podcast gui` / review share host |
| `relay` | `fastapi>=0.116.1`, `starlette>=0.47`, `uvicorn[standard]`, `websockets>=14`, `cryptography>=47`, `opentelemetry-api<1.46` | `podcast-relay` edge process |
| `object-store` | `boto3`, `botocore` | Optional S3-compatible review media (also in `gui`) |
| `prosody` | `praat-parselmouth>=0.4.7` | `analyze_prosody` step / `audition_context` prosody window ([pipeline.md § Prosody profile](pipeline.md#prosody-profile)) |
| `aaf` | `pyaaf2==1.7.1` | Experimental editable AAF export ([daw-editing.md § Experimental AAF export](daw-editing.md#experimental-editable-aaf-export)) |
| `all` | Union of runtime extras (not `dev`) | Full runtime stack (`pip install -e ".[all]"`; `uv sync --all-extras` also installs `dev` by default) |

Operational notes on dependencies:

- `./install.sh` installs `dev`, `gui`, `relay`, and `prosody` (deliberately skipping `object-store` and `all`).
- `basedpyright` (`dev` extra, `[tool.basedpyright]` `typeCheckingMode = "standard"`) is local developer tooling only and adds no CI jobs.
- `gui`, `relay`, and `all` cap `opentelemetry-api<1.46` until supported FastAPI releases support the 1.46 `get_logger` signature.
- `faster-whisper`, `av`, `onnxruntime`, `cryptography>=48`, and `uvicorn[standard]` carry `sys_platform != 'ios'` markers so iOS resolves from `uv.lock` alongside plain `uvicorn` ([cross-platform-byok.md](cross-platform-byok.md), [contributing.md § Host platform](contributing.md#host-platform)).
- **Licensing:** `av` binary wheels bundle GPL FFmpeg (x264/x265) and `praat-parselmouth` (`prosody`) is GPLv3, both compatible with `AGPL-3.0-or-later`; see [`THIRD_PARTY_NOTICES`](../THIRD_PARTY_NOTICES).
- **Intel Macs:** `[tool.uv] constraint-dependencies` pins `onnxruntime==1.23.2` on `darwin`/`x86_64` (the last release with Intel macOS wheels; requires macOS 13.4+, desktop app requires macOS 14+). Use Python 3.11–3.13 for Intel source installs, and unset `PODCAST_MCP_WORD_ALIGNER_MODEL` / `PODCAST_MCP_SPEAKER_ECAPA_MODEL` to use verified downloads.
- **Speaker recognition (`ecapa-onnx`):** Runs on core `onnxruntime` (no extra). Missing or unloadable models fail closed with `model_needed` / `speaker_backend_unavailable` rather than falling back to a mock; set `PODCAST_SPEAKER_BACKEND=mock` only for development (Split speakers still refuses it). By default `speaker split` places overlapping speech on one track; pass `--crosstalk both` to keep it on every talking speaker's track.
- **Clean-install check:** `tests/test_extras_import.py` verifies each extra installs cleanly without `uv.lock`. Add any new extra to `EXTRA_IMPORTS` there. Run one extra locally with:

```bash
PODCAST_CHECK_EXTRAS=1 uv run pytest --no-cov -k prosody tests/test_extras_import.py
```

### Bootstrap cache downloads (`podcast bootstrap`)

Model assets live under `~/.cache/podcast_mcp/` (override with `PODCAST_MCP_CACHE`). The registry in `src/podcast_mcp/engines/models/registry.py` drives `podcast bootstrap --component`, `podcast setup`, `podcast doctor`, and Studio setup status. A bare `podcast bootstrap` (and Studio's **Get ready**) installs all `required` and `recommended` rows (`whisper`, `rnnoise`, `word-aligner`, `speaker-ecapa`, plus `video-faces` when `PODCAST_VIDEO` is enabled). Silero VAD ships inside `faster-whisper` and needs no download.

| Component | What it fetches | Needed for / overrides |
|-----------|-----------------|------------------------|
| `whisper` | `faster-whisper` weights (`large-v3-turbo` default; 6 catalog sizes pinned in `WHISPER_PINS`, others unpinned; iPhone uses pinned `whisper.cpp` models in [transcribe-backends.md](transcribe-backends.md#iphone-models)) | Required before transcription/pipeline runs (`PODCAST_WHISPER_MODEL`; Studio downloads catalog sizes only). `.en` and `distil-large-*` models refuse non-English languages with `transcription_language_unsupported`. |
| `rnnoise` | Pinned RNNoise `.rnnn` model | `noise_reduction_rnnoise` preset / `arnndn` without `params.model`; override with `PODCAST_MCP_RNNOISE_MODEL` (not pin-checked). |
| `word-aligner` | Pinned wav2vec2-base CTC ONNX snapshot (`onnx-base`, ~360 MB, `recommended`) | Enables `transcribe.forced_alignment.enabled` by default once present; override dir with `PODCAST_MCP_WORD_ALIGNER_MODEL`. |
| `speaker-ecapa` | Pinned SpeechBrain ECAPA ONNX model (~83 MB, `recommended`, Apache-2.0) | Speaker `enroll`, `score`, `attribute`, `gate-track`, `split`; override file with `PODCAST_MCP_SPEAKER_ECAPA_MODEL` (not pin-checked; see [Speaker model](#speaker-model)). |
| `video-faces` | OpenCV Zoo YuNet ONNX (~0.2 MB, MIT) | **Auto-frame** when `PODCAST_VIDEO` is on; override file with `PODCAST_MCP_YUNET_MODEL` (not pin-checked). |

Operational rules:

- **No implicit downloads:** Neither pipeline runs nor `podcast doctor` download models; missing/mismatched models refuse with `model_needed` ([cli-progress.md](cli-progress.md#a-missing-model)).
- **Import while setup runs:** Home can queue an episode's first Prepare run (**Waiting for setup**) until Studio finishes its active download bundle; standalone CLI and MCP runs keep explicit immediate execution.
- **Xet child fetch vs plain HTTP fallback:** Pinned Hugging Face snapshots download in a killable child process (`podcast_mcp.util.hf_fetch_child`) and fall back once to plain HTTP on `hf_xet` transport failures; set `PODCAST_HF_IN_PROCESS=1` to force in-process plain HTTP. Real-hub smoke test: `PODCAST_TEST_NETWORK=1 .venv/bin/python -m pytest --no-cov -m e2e_real tests/test_hf_real_tiny.py`.
- **Pinned model manifests (#728):** `src/podcast_mcp/util/model_manifest.py` verifies every file in `word_aligner.py` and `WHISPER_PINS` by SHA-256 (`former_repos` handles upstream repo moves). When re-pinning, bump the revision and every file's hash together, update `tests/fixtures/word_boundary/candidates.json` for `word-aligner`, and keep `.gitleaks.toml` pin line shapes (`_…_SHA256 = "…"` or `("<file>", "…")`, see [testing.md § Credential history scanning](testing.md#credential-history-scanning)). Verify clean pins or derive new hashes with:

```bash
PODCAST_MCP_CACHE="$(mktemp -d)" uv run podcast bootstrap --component whisper --whisper-model small.en
PODCAST_MCP_CACHE="$(mktemp -d)" uv run podcast bootstrap --component word-aligner
uv run hf download Systran/faster-whisper-small.en config.json model.bin tokenizer.json vocabulary.txt   --revision <new-commit-sha> --local-dir /tmp/pin-check
shasum -a 256 /tmp/pin-check/config.json /tmp/pin-check/model.bin /tmp/pin-check/tokenizer.json /tmp/pin-check/vocabulary.txt
```

- **Optional asset mirror:** Set `PODCAST_BOOTSTRAP_CDN_BASE` (public HTTPS origin, no trailing slash) to try CDN keys from [`contracts/bootstrap-assets.json`](../contracts/bootstrap-assets.json) before upstream fallbacks for SHA-256-pinned HTTP assets (`rnnoise`, `speaker-ecapa`). Whisper and `word-aligner` remain on Hugging Face until mirrored. To re-pin RNNoise: `curl -L <url> | tee f | shasum -a 256; wc -c f`, then update `url`, `sha256`, and `size_bytes` together.

#### Speaker model

`speaker-ecapa` has no upstream download; official builds embed `PODCAST_OWNER_CDN_BASE` (`cdn.sharecut.studio`) at build time in `contracts/owner-cdn.json` (`PODCAST_REQUIRE_OWNER_CDN=1` enforces that host). A source or fork build has no default base (`podcast bootstrap` reports the missing source and exits non-zero unless supplied):

- `PODCAST_MCP_SPEAKER_ECAPA_MODEL=/path/model.onnx`: local file (not pin-checked; use this with `scripts/export_ecapa_onnx.py` outputs, whose hash differs from the shipped pin).
- `PODCAST_OWNER_CDN_BASE=https://your-host`: HTTPS origin serving `models/speaker-ecapa/ecapa-voxceleb-embedding.onnx` matching the pinned `sha256` in `contracts/bootstrap-assets.json`.
- `PODCAST_BOOTSTRAP_CDN_BASE=https://your-host`: mirror serving the same pinned file under `models/speaker-ecapa/`.

Env overrides beat `contracts/owner-cdn.json`, and `--cdn-base` on `scripts/ffmpeg_payload.py` beats env. Use `scripts/owner_cdn.py write --base <origin>` when packaging builds. Non-HTTPS, private-host, userinfo, query, or fragment bases are rejected.

#### Check a public bootstrap mirror

Operators can check mirror availability (not byte integrity) against `contracts/bootstrap-assets.json` (or `--manifest`) without downloading payloads:

```sh
uv run python scripts/check_bootstrap_mirror.py --base-url https://mirror.example.test/bootstrap
```

Exit codes: `0` all objects returned 2xx HEAD, `1` at least one CDN object unavailable, `2` invalid/unresolved inventory or arguments. Note: on 2026-11-04 the checked-in manifest's `whisper-large-v3-turbo` anonymous metadata check returned HTTP 401, and RNNoise CDN upload remains operator work under [#2016](https://github.com/calebn/sharecut-studio/issues/2016).

```bash
podcast bootstrap                     # all required + recommended models
podcast bootstrap --component whisper --whisper-model small.en
podcast setup --whisper-model medium.en   # persist without downloading
podcast transcribe --project /path/to/episode.sharecut --model small.en
podcast bootstrap --component word-aligner
```

### npm (ShareCut Studio viewer)

Frontend assets are built separately from Python bootstrap (required for `podcast gui` HTML UI; CLI/MCP editing works without it):

```bash
cd gui/web && npm ci && npm run build
```

Storybook (separate from app and desktop bundles; see [design-system.md](design-system.md)):

```bash
cd gui/web && npm ci
npm run storybook        # local catalog on :6006
npm run build-storybook  # static storybook-static/
```

### ShareCut Studio first-run (GUI)

On Home without `?project=`, ShareCut Studio checks `GET /api/bootstrap/status` and triggers downloads via `POST /api/bootstrap/run` (`GET /api/bootstrap/events` SSE; see [progress.md](progress.md)). The Setup card downloads the default bundle and **Choose…** opens the Models sheet (default `large-v3-turbo`, ~1.6 GB; GUI accepts only the six `WHISPER_MODEL_CATALOG` sizes, returning `400 bootstrap_whisper_unsupported_size` otherwise and `409 bootstrap_job_running` for conflicting concurrent jobs).

Native desktop wrapper: [`gui/desktop/`](../gui/desktop/) (see [desktop-packaging.md](desktop-packaging.md)). Local checks and builds use [`scripts/desktop/`](../scripts/desktop/) (`make test-desktop`, `make desktop-build`; Linux AppImage via `build_linux_appimage_docker.sh`). Release builds use `release-desktop-build.yml` (`sign=true` requires a populated `desktop-signing` environment).

## iOS app toolchain (Simulator build)

`make ios-sim` requires Xcode, `brew install xcodegen`, `rustup target add aarch64-apple-ios-sim aarch64-apple-ios`, Node (for Tauri CLI), `uv`, and `cmake` (`brew install cmake`). Keep rustup's `bin` ahead of Homebrew's `rustc` (no iOS stdlib) and keep Apple's `/usr/bin/rsync` ahead of Homebrew's 3.5.1 (hangs during `Python.xcframework` install).

Signed TestFlight builds also need an Apple Developer team in Xcode and an App Store Connect API key in a private `0600` file (or matching env vars); `make ios-release-rehearsal` needs neither. See [desktop-packaging.md § iOS app](desktop-packaging.md#ios-app-3810) and [§ iOS release](desktop-packaging.md#ios-release).

## macOS (or any OS with a package manager)

```bash
brew install ffmpeg
./install.sh
source .venv/bin/activate
podcast doctor
```

## Acquire the pinned FFmpeg pair

Official builds and CI get the owner CDN origin from `SHARECUT_OWNER_CDN_BASE`. A plain source checkout has no base; either set `PODCAST_OWNER_CDN_BASE` (or pass `--cdn-base`), pass `--archive` / `--catalog` with local files, or point `PODCAST_MCP_FFMPEG` and `PODCAST_MCP_FFPROBE` at a system FFmpeg 9.0.2+ pair. Official release workflows hard-code `PODCAST_REQUIRE_OWNER_CDN=1` (forks remove that line when using their own host).

```bash
python scripts/ffmpeg_payload.py --output /absolute/path/sharecut-ffmpeg
export PODCAST_MCP_FFMPEG=/absolute/path/sharecut-ffmpeg/bin/ffmpeg
export PODCAST_MCP_FFPROBE=/absolute/path/sharecut-ffmpeg/bin/ffprobe
podcast doctor
```

Offline archive verification (`scripts/ffmpeg_payload.py` verifies archive SHA-256 and `contracts/ffmpeg-artifacts.json` before extraction, with no fallback on corrupt input):

```bash
python scripts/ffmpeg_payload.py --output /absolute/path/sharecut-ffmpeg --catalog /absolute/path/catalog.json --archive /absolute/path/payload.tar.xz
```

Use `.exe` paths on Windows.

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

Selection rules (`src/podcast_mcp/util/binaries.py`):

- **Supported releases:** major version `9` and at least `9.0.2`; both `ffmpeg` and `ffprobe` must report the same numeric release (no prereleases/dev identifiers).
- **Precedence:** explicit constructor args > `PODCAST_MCP_FFMPEG` / `PODCAST_MCP_FFPROBE` > `PODCAST_MCP_FFMPEG_BUNDLE` (desktop bundle, must be exact `9.0.2`, fail-closed without falling back to `PATH`) > native macOS Homebrew keg > complete `PATH` directories > `~/.cache/podcast_mcp/bin/`.
- **Source recipe ([`contracts/ffmpeg-build.json`](../contracts/ffmpeg-build.json)):** pins FFmpeg `9.0.2`, static LAME `4.0`, static zlib `1.3.2`, and static Opus `1.6.1` (non-GPL, non-nonfree). For video (#6029), `desktop_ffmpeg_configure` enables hardware H.264 encoders (VideoToolbox on macOS, Media Foundation on Windows, NVENC on Linux requiring NVIDIA driver 570+ when encoding) and `libass` (FreeType, FriBidi, HarfBuzz). The Linux pair lacks fontconfig (captions use bundled Inter only), and Linux without NVIDIA or Windows N lacks Cisco OpenH264.

#### Build and publish a new pair

Non-obvious `configure` overrides in `scripts/build_ffmpeg.py`: `ac_cv_header_hvf_Scaler_h=no` avoids linking macOS 15.4+ only symbols in FreeType; `ac_cv_header_iconv_h=no` avoids host `iconv` drift in `libass`; `SUBDIRS=gen.tab lib` skips FriBidi man pages (`help2man`).

Build on each target host (Apple silicon Mac, Intel Mac, Linux x64 on oldest supported glibc, Windows x64 MSYS2 MINGW64 with `make`, `mingw-w64-x86_64-gcc`, `mingw-w64-x86_64-pkgconf`, and Python):

```bash
python scripts/build_ffmpeg.py --output /absolute/path/ffmpeg-new --pack /absolute/path/ffmpeg-9.0.2-macos-arm64.tar.xz
```

(Pass `--source-cache <dir>/sources` on later hosts to reuse downloaded sources; HarfBuzz source is excluded from archives.)

Publishing checklist:

1. Upload the four archives to a new CDN folder (for example `sharecut/dependencies/ffmpeg/9.0.2/prebuilt-2/`). Never overwrite existing folders used by released builds.
2. Update `contracts/ffmpeg-artifacts.json` with the new paths and SHA-256 hashes in the same PR as any recipe change (note: recipe changes invalidate playback proxies because the recipe keys their cache).
3. Run media acceptance against the pair (`scripts/verify_ffmpeg_baseline.py --expected-version 9.0.2`), retaining its JSON and JUnit output; `verify_ffmpeg_baseline.py` strips inherited `PYTEST_ADDOPTS` and fails on skipped or deselected tests.

## Reproducible installs

All Python dependencies are declared in [pyproject.toml](../pyproject.toml) and pinned in [uv.lock](../uv.lock). Every third-party import must be declared there.

```bash
uv sync --extra dev --extra gui --extra relay --extra prosody   # matches ./install.sh
uv sync --all-extras                                            # all runtime extras
uv run make test                                                # or: .venv/bin/pytest
uv lock                                                         # regenerate lockfile after editing pyproject.toml
```

Without `uv`, `install.sh` creates `.venv` and runs `.venv/bin/pip install -e ".[dev,gui,relay,prosody]"`. Transcription (`faster-whisper`) bundles `onnxruntime` and Silero VAD, while Whisper weights must still be fetched via `podcast bootstrap --component whisper` or Studio.

## MCP and agents

### Impeccable design hooks

The repo includes `.agents/skills/impeccable/`, Codex hooks in `.codex/hooks.json`, and `.impeccable/config.json`. Review and trust `.codex/hooks.json` in Codex Settings → Hooks (or `/hooks`), then reload Codex to discover `$impeccable`. Changed hook definitions require re-trusting.

```bash
.agents/skills/impeccable/scripts/impeccable engine-probe
.agents/skills/impeccable/scripts/impeccable hooks status
.agents/skills/impeccable/scripts/impeccable doctor
```

First run caches the pinned binary (`scripts/VERSION`) in `~/.impeccable/bin/<version>/` (override with `IMPECCABLE_BIN`); run `engine-probe` outside sandboxes before using hooks. Claude Code reads `.claude/skills` (symlinked to `.agents/skills`; clone with `core.symlinks=true` on Windows) for manual `/impeccable` runs. Refresh upstream with Node 22.18+: `npx impeccable update --scope=project`. Toggle hooks with `impeccable hooks on` / `hooks off`. See [Impeccable hook docs](https://impeccable.style/docs/hooks/). Product and CSS rules in `docs/ui-philosophy.md`, `docs/design-tokens.md`, and `ux/pages/brand.md` remain authoritative.

### MCP configuration

After `./install.sh`, agent config lives under [`.agents/`](../.agents/):

| Path | Purpose |
|------|---------|
| [mcp.json](../.agents/mcp.json) | MCP server entry (`podcast-mcp`; point at `.venv/bin/podcast-mcp` if client lacks venv `PATH`) |
| [rules/engineering-standards.md](../.agents/rules/engineering-standards.md) | SOLID/DRY, tests, docs |
| [Poteto Git policy](../.agents/skills/sharecut-poteto/references/git-workflow.md) | Feature branch → PR → base branch (`config/branches.json`) |
| [rules/gui-styling.md](../.agents/rules/gui-styling.md) | Theme tokens, rem, `@container`, consent-gated CSS exceptions |
| [skills/](../.agents/skills/) | Episode workflows |

External MCP client setups (Claude Code, Claude Desktop, Cursor, Windsurf, Cline): [mcp-setup.md](mcp-setup.md).

**Local host MCP (recommended when Studio is open):** Start `podcast gui`, open **Connect agent…** (Project menu) or **Connect agent** (Home menu), and copy the loopback URL (`http://127.0.0.1:8765/mcp`, or `[::1]` on IPv6 loopback). Host MCP is loopback-only, accepts `POST` (`GET`/`HEAD` return `405`), and uses no sticky `Mcp-Session-Id`; see [gui-integration.md § Local host MCP](gui-integration.md#local-host-mcp).

### Transcription vocabulary

Read context with `podcast transcript context show --project PATH`; update with `context set --term` / `--guest-name` / `--remove-term` / `--remove-guest-name`. Host MCP vocabulary tools enforce the same limits with revision-checked replacements; see [transcript-workflow.md](transcript-workflow.md). Each change is one History step stored in `episode.sharecut` (never `transcript_context.yaml`).

### Commands in a coding agent's terminal

A `podcast` CLI command runs as an assistant when `PODCAST_ACTOR` is `agent` or `agent:<name>`, or (when `PODCAST_ACTOR` is unset) when one of `AGENT_MARKERS` (`src/podcast_mcp/cli/actor_boundary.py`) is set to a truthy non-`0`/non-`false` value:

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

When `agent_review` is `required` (the default), CLI commands follow the same actor-policy boundaries as MCP tools (`src/podcast_mcp/cli/agent_policy.py` and `document_command_schema_tool`): read and non-destructive commands run, held edits queue with `Held for host review:` (exit 0), and host-only or un-undoable commands refuse (`actor_not_permitted`, or wait/refuse per [share-tokens.md](share-tokens.md#decision-host-agent-edits-wait-for-the-host-by-default)). Extension commands run at either setting and enforce their own permissions.

To run CLI commands as the host inside an agent-marked terminal, set `PODCAST_ACTOR=host`. Assistants must not set `PODCAST_ACTOR=host` or unset those variables to bypass review; this gate is an audit/workflow guard, not a security boundary. Restart Studio after updating so running host policies match.

## Global skills (optional)

```bash
podcast setup --global-skills
```

Symlinks `.agents/skills/*` into `~/.agents/skills/` for clients that only read a global skills directory.

## Cache

Bootstrapped and downloaded assets live under `~/.cache/podcast_mcp/` (override with `PODCAST_MCP_CACHE`, see `src/podcast_mcp/config/defaults.py`):

| Path | Contents |
|------|----------|
| `whisper/` | `faster-whisper` model weights |
| `prefs.yaml` | Machine Whisper model preference |
| `bin/` | Locally supplied `ffmpeg`/`ffprobe` pair for source installs |
| `models/` | Bootstrapped assets (RNNoise `.rnnn`, `speaker-ecapa` ONNX, YuNet ONNX) |
| `word-aligner/` | Forced-aligner Hugging Face snapshot |

Desktop releases bundle their pinned FFmpeg pair under `sharecut-runtime/ffmpeg`, separate from this user cache.

## Play segments

Audition timeline ranges or transcript matches (`src/podcast_mcp/cli/play.py`, `PlayService`):

```bash
podcast play --project /path/to/episode.sharecut --source processed:host --start 0 --end 10
podcast play --project ... --source track:host --start 0 --end 10
podcast play --project ... --source premix --start 30 --end 45 --rerender
podcast play --project ... --query "keyword" --padding 1.5
podcast play context --project ... --start 924 --end 930 [--detail visual]
podcast play ab --project ... --before-index 53 --after-index 55 --source processed:host --start 74 --end 83 --gap 0.4
```

- `--dry-run` writes `artifacts/play_cache/*.wav` without launching a player (`afplay` on macOS, `ffplay` elsewhere) and prints JSON including `tier` (`raw`, `stem`, `segment_render`, `premix`, or `ab_concat`).
- `render_busy: true` (tier `premix`) means `--rerender` lost the render lock race and played the existing premix on disk. Full-file transport raises `FileNotFoundError` (`no_mix` / `file_not_found`) when premix or processed stem is missing.
- Studio's [Wordbar](daw-editing.md#wordbar-source-timing) previews source seconds locally without adding a public play mode.
- Play cache cleanup prunes WAVs older than 7 days, trims above 512 WAVs (entries at least 1 hour old), and enforces a 4096-WAV cap.

## ShareCut Studio Extensions (self-hosted collaboration / optional provider)

Share, record, remote-MCP, and guest `/r/{token}` routes load through the public [Extensions API](extensions.md). The FOSS `collaboration` extension is enabled by default without an account; a separately installed `online` provider adds account/auth surfaces.

```bash
# Pure local ShareCut Studio (no share routes, no share MCP mint tool, no `podcast review share*`)
export PODCAST_EXTENSIONS=
podcast gui --project episode.sharecut

# FOSS self-hosted collaboration only
export PODCAST_EXTENSIONS=collaboration

# Provider build (provider package installed separately)
export PODCAST_EXTENSIONS=collaboration,online
```

See [extension-seams.md](extension-seams.md), [host-online-relay.md](host-online-relay.md), and [compatibility-paths.md](compatibility-paths.md).

## Configuration boundary

Local editing works without a relay, service account, object store, CDN, or distribution profile:

| Mode | You provide | ShareCut/FOSS provides |
|------|-------------|------------------------|
| Local | Project files and optional machine preferences | Loopback GUI, editing, pipeline, export, development desktop profile |
| Self-hosted collaboration | Relay domain/TLS, strong host token, optional S3-compatible store | Relay/tunnel protocol, guest UI, local media-proxy fallback, redacted example |
| Desktop distributor | Public identity/trust profile, private signing/deploy credentials, updater key pair, feed hosting | Validated schema, Tauri overlay generator, reusable build scripts, `scripts/build_update_feed.py` |

- **Host relay config:** `~/.config/podcast_mcp/relay.yaml` (template: [`config/relay.example.yaml`](../config/relay.example.yaml); validated by `src/podcast_mcp/config/runtime.py`). Precedence: CLI/API arg > env > YAML > loopback default (`object_store`: env > YAML > disabled). `podcast config check --mode self-hosted` creates `relay_host_id` next to `relay.yaml` if `host_id` is unset (copy the example before checking to keep the repo clean).
- **Distribution profile:** Build-time public JSON copied from [`config/distribution.dev.json`](../config/distribution.dev.json) (no secrets) via `PODCAST_DISTRIBUTION_PROFILE`, validated by `src/podcast_mcp/config/distribution.py`. Sidecar links allow only public HTTPS URLs. Local mode needs no distribution profile unless `--distribution-profile` is passed.

Validate configuration offline without printing secrets:

```bash
podcast config check --mode local
podcast config check --mode self-hosted --relay-config ~/.config/podcast_mcp/relay.yaml
podcast config check --mode distributor --distribution-profile ./distribution.json
```

## Environment variables

Every environment variable the package reads is declared in `src/podcast_mcp/settings.py` (no other module under `src/podcast_mcp` or `src/podcast_relay` reads `os.environ` directly). Reads are live. Regenerate this table with `python -m podcast_mcp.settings` (`tests/test_settings.py` fails on drift). Invalid pipeline defaults YAML blocks new runs while saved exports remain readable.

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

ShareCut Studio is the full editor, not only a viewer. After installing `gui` and building `gui/web`:

```bash
cd gui/web && npm ci && npm run build && cd ../..
podcast gui --project /path/to/episode.sharecut
podcast gui --project /path/to/episode.sharecut --background   # same as MCP open_gui_tool
podcast gui                                                    # loopback without --project opens Home (/?home=1, Mod+O)
```

Development hot reload:

```bash
# Terminal 1: API on :8765
podcast gui --project /path/to/episode.sharecut --dev --no-open
# Terminal 2: Vite on :5173 (proxies /api to :8765)
cd gui/web && npm run dev
```

Open `http://127.0.0.1:5173/?project=/absolute/path/to/episode.sharecut`. See [gui-integration.md](gui-integration.md) for layout, ingest, API details, and local host MCP.

### Web build in wheels

`hatch_build.py` (configured via `[tool.hatch.build.hooks.custom]` in `pyproject.toml`) bundles `gui/web/dist` only when `index.html` exists at build time:

| Build | Web build |
| --- | --- |
| `uv build` after `npm run build` | wheel `podcast_mcp/gui/web_dist/`; sdist `gui/web/dist/` |
| `uv build` with no `gui/web/dist` | absent; the build succeeds |
| `uv sync` / editable install | never copied; serves checkout `gui/web/dist` live |

Verify a built wheel (assets, contracts, defaults, FOSS boundary, and `/` serving):

```bash
(cd gui/web && npm ci && npm run build)
uv build --wheel
python scripts/check_wheel_web_build.py dist/podcast_mcp-*.whl
```

Static root precedence (`gui/static_assets.py` / `services/app`): `create_app(static_dir=...)` > `PODCAST_GUI_DIST` > packaged `podcast_mcp/gui/web_dist` > checkout `gui/web/dist`. If no `index.html` is found, `/api/*` and `/mcp` stay up while `/` returns HTTP 503 (`Cache-Control: no-store`) and `open_gui_tool` / `--background` return `static_built: false`.

Agents can launch Studio in the background via MCP `open_gui_tool` (`podcast-open-gui` skill). Non-loopback binds enforce `PODCAST_SESSION_AUTHZ=strict` and fail if set to a non-strict value; non-loopback URLs omit the session token when returned to an assistant.

### Compiled de-bleed kernel

`hatch_build.py` compiles `src/podcast_mcp/engines/_debleed_ckernels.c` only when `PODCAST_BUILD_KERNELS=1` (desktop freezes set `1`; iOS builds set `0`; default wheels and `install.sh` run pure numpy):

```bash
PODCAST_BUILD_KERNELS=1 uv build --wheel
PODCAST_BUILD_KERNELS=1 pip install --no-deps -e .
PODCAST_BUILD_KERNELS=1 uv sync --extra dev --extra gui
```

At import, `engines/debleed_kernels.py` probes each kernel against numpy and falls back to numpy on mismatch or load failure. On Apple Silicon, numpy fuses multiply-add in the Wiener sums, so only the other two kernels run compiled (`compiled; Wiener sums on numpy (expected on Apple Silicon)`). To revert an editable checkout to pure numpy, delete `src/podcast_mcp/engines/_debleed_ckernels*.so` (`.pyd` on Windows). `podcast doctor` reports the active mode (`engines/debleed_kernel_report.py`):

| `de-bleed kernels:` line | Status | Meaning |
|---|---|---|
| `compiled` | ok | All three run in C |
| `compiled; Wiener sums on numpy (expected on Apple Silicon)` | ok | Expected Apple Silicon fallback |
| `numpy (not built)` | ok | Pure Python install (warns in desktop builds) |
| `<kernel>: <state>` | warn | Built kernel unavailable (`does not load`, `rejected`, or `numpy differs` off Apple Silicon) |

### Public review share (optional)

Default bind is loopback (`127.0.0.1`). Prefer the **host-online Docker relay** (`podcast tunnel`) over binding publicly; see [host-online-relay.md](host-online-relay.md).

LAN-only alternative:

```bash
export PODCAST_REVIEW_CORS_ORIGINS=https://your-origin.example
# Off-loopback binds enforce PODCAST_SESSION_AUTHZ=strict and generate PODCAST_SESSION_TOKEN if unset
podcast gui --host 0.0.0.0 --port 8765 --project episode.sharecut
podcast review publish-version --project episode.sharecut --label "Guest v1"
podcast review share --project episode.sharecut --role commenter --base-url http://YOUR_HOST:8765
```

- **Studio handoff:** While an off-loopback Studio serves a project, stdio MCP refuses writes. Wildcard binds (`0.0.0.0`, `::`) still accept CLI commands on `127.0.0.1`; specific non-`127.0.0.1` binds refuse handoff for both CLI and stdio MCP (`PODCAST_NO_STUDIO_HANDOFF=1` bypasses at your own risk; stale `artifacts/studio-host.json` can be deleted if no Studio is running).
- **CORS (`PODCAST_REVIEW_CORS_ORIGINS`):** Comma-separated exact origins (`https://host[:port]`, or `http://` on loopback only); wildcards, paths, queries, fragments, and userinfo fail startup.
- **Registry & backup:** Global registry files are written mode `0600`. `podcast review backup-registry --dest ...` requires an unused filename in a private directory (refused in coding-agent terminals; see [share-tokens.md#backup--restore](share-tokens.md#backup--restore)).
- **Guest links & remote MCP:** Guests open `/r/{token}` or `/rec/{token}` (`--kind record`; `--land-first` lands an unsaved take first). Add `--with-mcp` (`--mcp-profile edit|transcript|review|pipeline|full`) to expose capability-scoped remote MCP at `/mcp/{token}/mcp`. Local MCP also supports named **tool profiles** (`edit`, `transcript`, `review`, `pipeline`, `full` default) to stay within the 40-tool cap (`podcast-mcp --profile edit`, `PODCAST_MCP_PROFILE=edit`, or `http://127.0.0.1:8765/mcp?profile=edit`; see [mcp-setup.md](mcp-setup.md#tool-profiles) and `contracts/capabilities.manifest.json`).
- **Relay buckets:** With an object store configured, `podcast relay bucket-check` verifies guest read access and `podcast relay bucket-setup` configures CORS and lifecycle rules.
- **BYO media storage (`podcast storage`):** Manage hybrid bucket offloading via `src/podcast_mcp/cli/storage.py` (`status`, `set-mode`, `byo add|list|check|remove`, `sync`, `restore-local`, `release-local`, `collect`, `previews`, `clear-other-previews`). Bucket keys are stored in private config (`PODCAST_STORAGE_ACCESS_KEY_ID` / `PODCAST_STORAGE_SECRET_ACCESS_KEY` or interactive prompt), never in the episode project. `release-local` is a dry run unless `--apply`, acquires the render lock, records `released` before unlinking verified bucket copies, and tracks project holds in `storage-release-holds.json` (`byo remove NAME --forget-missing` and `byo add NAME ... --replace --forget-missing` clear unrecoverable project paths). `restore-local` verifies size/SHA-256 and never overwrites `local_changed` files. Hosted storage and Vault are not available yet; see [persistence.md](persistence.md) and [video-editing.md](video-editing.md).

## Debugging the CLI

`cli/busy.py`'s `BusyErrorGroup` catches domain guards (`CodedError`, `ValueError`, `RuntimeError`), busy project/render locks, and disk/path `OSError`s, printing a one-line `Error: <message>` to stderr and exiting 1. Set `PODCAST_DEBUG=1` (`1`, `true`, `yes`, `on`) to print the full traceback instead:

```bash
podcast edit suggest-handoff-cut --project episode.sharecut --keep-left-end 10 --keep-right-start 20
# Error: track_id or speaker is required (set PODCAST_DEBUG=1 for the traceback)

PODCAST_DEBUG=1 podcast edit suggest-handoff-cut --project episode.sharecut --keep-left-end 10 --keep-right-start 20
# full traceback
```

Unhandled bugs (`TypeError`, `NotImplementedError`, etc.) and non-disk FFmpeg failures always print their traceback. On Linux, lock-timeout messages may report a single kernel-observed holder PID from `/proc/locks` when readable. Wait for ongoing CLI or Studio work to finish rather than deleting lock files or killing processes; guest/shared errors never include PIDs or lock timings.

## Troubleshooting

Create a **sanitized diagnostics zip** (`sharecut-diagnostics-<UTC>-<nonce>.zip`) via `podcast_mcp.services.support` (`src/podcast_mcp/services/support/`). Nothing is uploaded automatically and there is **no telemetry**:

```bash
podcast doctor --bundle            # writes ~/Downloads/sharecut-diagnostics-<UTC>-<nonce>.zip
podcast doctor --bundle --out DIR  # optional output directory (--open opens configured support URL)
```

In the app: **Home → ShareCut app menu → Help → Report a problem → Export** (when `PODCAST_REPORT_RELAY_URL` is configured, **Submit report** uploads the zip publicly with 30-day retention after explicit consent).

- **Contents:** Doctor checks, versions, sidecar log tails, and entity counts, never audio, transcripts, project JSON, share tokens, or `shares.json` / `sync.db`. Host-only (guests cannot create bundles).
- **Redaction:** `sanitize` scrubs home, workspace, and cache roots, share URL segments after `/r/` and `/rec/`, share registry tokens, configured secrets (8+ chars from env/`relay.yaml`/OAuth/BYO profiles), and pydantic validation `input_value=` / location keys when an episode fails to open.

## Docs-sync companions

This page is the owner for its docs-sync row. Also see: [README](../README.md), [ROADMAP](../ROADMAP.md) and the `podcast-setup` skill (`.agents/skills/podcast-setup/`) describe the same install path.
