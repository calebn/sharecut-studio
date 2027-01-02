# Desktop packaging (ShareCut Studio / Tauri)

Stage 1 host installer: **Tauri 2 + Python sidecar**. The native app manages the window and sidecar process for the React DAW and FastAPI engine.

Mac installers require macOS 14.0 or later on Apple Silicon and Intel (the minimum required by bundled native Python dependencies).

## Boundaries

| Surface | Location |
|---------|----------|
| ShareCut Studio UI + engine | FOSS — `gui/web`, `src/podcast_mcp` |
| FOSS share (mint + guest against **any** relay) | FOSS — share routes / in-process `TunnelSupervisor` client on an ephemeral port (no `podcast tunnel` needed) |
| Generic `podcast-relay` Compose | FOSS — `deploy/relay` (self-host) |
| Tauri **source** | FOSS — [`gui/desktop/`](../gui/desktop/) |
| Reusable installer build [`release-desktop-build.yml`](../.github/workflows/release-desktop-build.yml) | FOSS YAML; secret values stay in caller settings |
| Hosted relay, release publishing, manifests, CDN, and account operations | **Private** operations repo (no runbook in this repo) |

Rule: offline editing belongs in the `.app`; internet guest access hits a relay while share HTTP stays on the host laptop.

## Distribution profile

Product identity and trust policy come from a validated JSON profile ([`contracts/distribution-profile.schema.json`](../contracts/distribution-profile.schema.json)), defaulting to [`config/distribution.dev.json`](../config/distribution.dev.json). Supply a custom profile via `PODCAST_DISTRIBUTION_PROFILE`. Signing keys and deployment credentials stay in environment or CI secret stores and are rejected as profile fields.

[`scripts/generate_distribution_config.py`](../scripts/generate_distribution_config.py) generates the Tauri overlay and `build.rs` emits Rust constants through the same Python validator ([`distribution.py`](../src/podcast_mcp/config/distribution.py)). The host forwards `PODCAST_DISTRIBUTION_SUPPORT_URL`, `PODCAST_DISTRIBUTION_PRIVACY_URL`, `PODCAST_DISTRIBUTION_REPOSITORY_URL`, and `PODCAST_DISTRIBUTION_RELEASE_MANIFEST_URL` to every sidecar (public HTTPS only, with safe upstream defaults and no `relay.yaml` or preference fallback).

Key optional/trust fields:
- `updater_endpoint` and `updater_public_key`: both `null` or both set ([§ In-app updates](#in-app-updates)).
- `project_file_association`: boolean, default `false` (omitted from `distribution.dev.json`). When `true`, release builds register `.sharecut`: macOS derives a document icon from the app icon; Windows NSIS registers the executable icon while MSI ProgId names none (unverified on Windows); Linux has no shared MIME glob so association is best-effort while CLI paths still open.
- `entitlement_keys`: `null` in both checked-in profiles, or a map of `prod-lease-N` / `dev-lease-N` to an unpadded base64url 65-byte uncompressed P-256 point for [entitlement leases](extensions.md#entitlement-lease). Invalid curve points and published test keys are refused; `dev-lease-N` requires `bundle_identifier` ending in `.dev`. Forwarded as `PODCAST_DISTRIBUTION_ENTITLEMENT_KEYS` (unsetting any inherited value when `null`) by both the Tauri host and compiled `podcast`/`podcast-mcp` launchers.

```bash
podcast config check --mode distributor --distribution-profile ./distribution.json
PODCAST_DISTRIBUTION_PROFILE=./distribution.json make desktop-build
```

## Local checks (CI mirror)

```bash
make test-desktop    # scaffold + sidecar launcher (rustfmt/clippy/rustc --test) + rustfmt + clippy --lib + cargo test --lib
make desktop-build   # freeze sidecar, then platform bundles (.app/.dmg, .msi/.nsis, AppImage/.deb); signs+notarizes on macOS if APPLE_* set
```

`make test-desktop` runs [`scripts/desktop/check_desktop.sh`](../scripts/desktop/check_desktop.sh), matching the `.github/workflows/desktop.yml` scaffold job. It requires [rustup](https://rustup.rs/) (`rustfmt`, `clippy`), runs `cargo ... --lib --no-default-features` without GTK/WebKit, and type-checks `--bin sharecut --features app` on macOS. Rust has no coverage % gate; Python keeps ≥95%. See [Native workload selection](testing-ci.md#native-workload-selection) for PR job selection.

### Desktop shell scripts

All scripts in [`scripts/desktop/`](../scripts/desktop/) source [`lib.sh`](../scripts/desktop/lib.sh) (`tests/test_desktop_scripts_lib.py` enforces this) and must stay bash 3.2 compatible. `lib.sh` provides `set -euo pipefail`, `ROOT`, `CALLER_DIR`, ordered `on_exit` cleanup preserving exit status, `resolve_distribution_profile`, `desktop_arch`, `tauri_version`, `run_notarytool` (`NOTARY_WAIT_SEC`, default `2700`), and `staple_with_retries` (`STAPLE_ATTEMPTS`, `STAPLE_RETRY_DELAY`, output to stderr). Build and launcher helpers live in `scripts/` (called by workflows and shell scripts). `contracts/bootstrap-assets.json` has one copy, packaged into the wheel.

## First-run assets

Home shows a Setup card ("Get ShareCut ready") when FFmpeg or Whisper is missing; see [setup.md](setup.md#bootstrap-cache-downloads-podcast-bootstrap) for bootstrap CLI/cache details.

- `GET /api/bootstrap/status`: returns `ready`, `whisper_model`, `whisper_models`, `host`, `tools.ffmpeg`, and `models`.
- `POST /api/bootstrap/run`: accepts `whisper_model`, returns `{job, adopted}`; conflicting live jobs return `409` `bootstrap_job_running`.
- `GET /api/bootstrap/events`: SSE job stream.
- `DELETE /api/bootstrap/models/{id}` (`?whisper_model=` for one Whisper size): removes Studio downloads and returns `{ok, freed_bytes, model}`, or `409` while a download or pipeline job runs.

Default speech model is **large-v3-turbo** (overridable in Models sheet, `./install.sh --whisper-model`, or `podcast bootstrap --whisper-model`). First run checks bundled FFmpeg without auto-downloading; Get ready or bare `podcast bootstrap` downloads Whisper, RNNoise, `word-aligner`, and `speaker-ecapa` (plus `video-faces` when video is enabled). The frozen sidecar includes `--extra gui --extra aaf` and verifies `aaf2` import during freeze.

**Open project:** Home's **Open other…** calls `POST /api/project/pick` (fallback path input when no OS dialog exists). When `host.folder_picker` is `false` (iOS), Open other and Find are hidden, `Mod+O` is ignored, and moved cards prompt removal. `tauri-plugin-dialog` is reserved for native host dialogs from Rust, not project picking.

**Open a project file from the system:** `.sharecut` paths arrive via launch argv, second-launch focus, or macOS file-open events. [`project_file.rs`](../gui/desktop/src-tauri/src/project_file.rs) filters local files (latest pending path wins before page load) and the engine re-validates every path, accepting `episode.sharecut` (and adopting the retired entry name); renamed copies show `Open failed: ...`.

**Pinned bootstrap assets:** [`contracts/bootstrap-assets.json`](../contracts/bootstrap-assets.json) commit-pins upstream/mirror assets (`rnnoise` on GitHub raw, `video-faces` and `whisper-large-v3-turbo` on Hugging Face) except the two iPhone `whisper.cpp` binaries (which track `main` under `sha256` and `size_bytes` pins). `speaker-ecapa` uses `owner_path` on the [owner CDN](#owner-cdn-base) (no default in source builds; mirror optional). `word-aligner` is omitted and resolves from its upstream pin via `podcast bootstrap --component word-aligner` or `/api/bootstrap/run`. Third-party notices live in [`THIRD_PARTY_NOTICES`](../THIRD_PARTY_NOTICES).

## Closing while recording

Closing or quitting requires confirmation while a host or guest full-quality recording is active or finalizing, the page holds camera video or an orphaned removed-guest take, or an earlier finalization/disposal failed (a successful retry clears only the current recording's finalization warning; an older session's failed disposal stays armed). Producers and guests who declined recording do not trigger the guard from room state alone.

The web client encodes `sc_close_guard` into its loopback URL ([`useDesktopCloseGuard.ts`](../gui/web/src/desktop/useDesktopCloseGuard.ts)) for [`close_guard.rs`](../gui/desktop/src-tauri/src/close_guard.rs); unreadable or malformed markers still prompt. New and Open project navigation is blocked while armed. Dock Quit and OS shutdown remain best-effort paths.

Security boundary: the loopback page receives no Tauri capability, no native IPC, and no window-destroy permission. Never widen `capabilities/default.json` or add `remote.urls`.

## Owner CDN base

`speaker-ecapa` and prebuilt FFmpeg archives use `PODCAST_OWNER_CDN_BASE` embedded at build time (`scripts/build_sidecar.py` writes gitignored `contracts/owner-cdn.json` into the frozen wheel). Official release builds set `PODCAST_OWNER_CDN_BASE` from repository variable `SHARECUT_OWNER_CDN_BASE` and `PODCAST_REQUIRE_OWNER_CDN=1` (fail build if missing). Source and fork builds have no base unless explicitly set; see [setup.md § Speaker model](setup.md#speaker-model) and [§ Acquire the pinned FFmpeg pair](setup.md#acquire-the-pinned-ffmpeg-pair).

### Decision: The owner download CDN is a build-time default of official builds only

<!-- decision
id: D-owner-cdn-build-time-default
status: accepted
date: 2026-11-24
decided-by: calebn
evidence:
- owner, 2026-11-24: "build time default is what I want"; no backup source is built
enforced-by:
- tests/test_owner_cdn.py::test_no_base_without_env_or_generated_file
- tests/test_owner_cdn.py::test_release_build_passes_the_variable_and_requires_a_base
-->

Official builds record the first-party download origin at build time. It is not a default in the public code, and there is no fallback download source.

## Platforms

| OS | Bundle | WebView |
|----|--------|---------|
| macOS | `.app` / `.dmg` | WKWebView |
| Windows | `.msi` / NSIS | WebView2 |
| Linux | AppImage / `.deb` | WebKitGTK |

The Python sidecar and bundled `ffmpeg` CLI are **desktop-only**; see [cross-platform-byok.md](cross-platform-byok.md) for the deferred mobile/BYOK constraints. Intel Macs use locked `onnxruntime==1.23.2` (requires macOS 13.4+); full desktop installers require macOS 14.0+ ([setup.md § Pip extras](setup.md#pip-extras)).

<a id="ios-app-3810"></a>
**iOS app.** Builds for iOS 17.0+ with embedded Python, FFmpeg, and whisper.cpp frameworks (no sidecar process). `make ios-sim` builds and launches on Simulator after `make ios-ffmpeg-sim` and `make ios-whisper-sim` (`cmake` required). Projects live in `Documents` (visible in Files); Simulator builds take a placeholder `APPLE_DEVELOPMENT_TEAM`.

- **Missing FFmpeg framework:** status reports tools `missing` and models `unsupported`; Home refuses Import audio and Record.
- **Models:** `word-aligner` and `speaker-ecapa` stay `unsupported` (no `onnxruntime`). `whisper.cpp` runs in-process with the two models in [transcribe-backends.md](transcribe-backends.md#iphone-models) using token times; RNNoise works once in-process FFmpeg is installed; Whisper requires `Whisper.framework`.
- **Not yet built:** recording, Universal Links, CI signing.
- **Received files:** claims `.sharecutseg` and `.sharecutkit` (not `.zip`). `Documents/Inbox` copies from Mail/AirDrop are not yet swept. [`open_bundle.rs`](../gui/desktop/src-tauri/src/open_bundle.rs) copies bundles to a temporary inbox and re-offers the newest `16` under `1` hour old across reload/restart ([gui-mobile.md](gui-mobile.md)).
- **Private state:** share registry and identity store live under `Library/Application Support/ShareCut/state` ([persistence.md](persistence.md#decision-share-tokens-stay-in-private-storage)). [`lifecycle.rs`](../gui/desktop/src-tauri/src/lifecycle.rs) owns startup and foreground-recheck deadlines.
- **Privacy and Info.plist:** sets `ITSAppUsesNonExemptEncryption=false` (system/Python TLS only). Icon label uses `short_name` if set, else `product_name`. [`PrivacyInfo.xcprivacy`](../gui/desktop/src-tauri/ios/PrivacyInfo.xcprivacy) declares no tracking/collection and three required-reason categories (`C617.1`, `35F9.1`, `E174.1`), unconfirmed against Apple's site per `contracts/ios-privacy.json` (`Python.xcframework`/wheels ship none; App Store validation is the check). Desktop mic/camera usage strings are merged harmlessly.
- **Build pieces:** `scripts/ios/ios_sim.sh`, `scripts/ios/build_payload.py` (`contracts/ios-runtime.json`), `make ios-ffmpeg-device`/`-sim`, `make ios-whisper-device`/`-sim`, [`gui/desktop/src-tauri/ios/project.yml`](../gui/desktop/src-tauri/ios/project.yml) (`assemble` preserves prior slices; release Rust path remapping lives in Xcode's script phase, not `CARGO_TARGET_AARCH64_APPLE_IOS_RUSTFLAGS`).
- **Path hygiene & proof:** `python3 scripts/ios/private_paths.py scan <app-or-ipa>...` fails on leaked machine paths; never ship `dSYM`. `make ios-sim-proof` runs [`sim_proof.py`](../scripts/ios/sim_proof.py) (`results.json` statuses: `observed`, `partly_observed`, `not_observed`, `failed`) reading `Library/Logs/ShareCut/request-audit.jsonl` ([`request_audit.py`](../src/podcast_mcp/gui/request_audit.py)); see [testing.md § iOS Simulator lane](testing.md#ios-simulator-lane).

<a id="ios-native-ffmpeg-abi"></a>
**iOS native FFmpeg ABI.** [`native_ffmpeg.py`](../src/podcast_mcp/util/native_ffmpeg.py) calls five `sc_ffmpeg_*` exports from `FFmpeg.framework` declared in [`sc_ffmpeg_core.h`](../gui/desktop/src-tauri/ios/ffmpeg/sc_ffmpeg_core.h) ([`ios/ffmpeg/README.md`](../gui/desktop/src-tauri/ios/ffmpeg/README.md), pinned by `tests/test_ios_ffmpeg_shim.py`, `tests/test_native_ffmpeg.py`, and [`tests/test_ffmpeg_engine_in_process.py`](../tests/test_ffmpeg_engine_in_process.py); mark tests `@desktop_ffmpeg("reason")` only when real encoded output or desktop binaries are required).

<a id="ios-native-whisper-abi"></a>
**iOS native whisper ABI.** [`native_whisper.py`](../src/podcast_mcp/util/native_whisper.py) calls four `sc_whisper_*` exports from `Whisper.framework` declared in [`sc_whisper_core.h`](../gui/desktop/src-tauri/ios/whisper/sc_whisper_core.h) ([`ios/whisper/README.md`](../gui/desktop/src-tauri/ios/whisper/README.md)).

<a id="ios-native-whisper-framework"></a>
**Building and embedding Whisper.framework.** `make ios-whisper-device` and `make ios-whisper-sim` build slices into `ios-payload/Whisper.xcframework`; `make ios-whisper` runs both sequentially (shared extracted source tree, so never run in parallel). Pins live in `contracts/whisper-build.json`, notices in `LICENSES/WHISPER-SOURCE.txt`.

**Not proved here:** iOS compile/`xcrun nm`/Simulator load, cancel latency within `_KILL_GRACE_SEC`, `-Wl,-export_dynamic` for `CDLL(None)` (`bundle_checks.py` checks exports only), device memory, and App Store Connect validation.

<a id="ios-release"></a>
**iOS release.** [`scripts/ios/ios_release.py`](../scripts/ios/ios_release.py) runs `build [--unsigned]`, `validate`, and `upload --confirm <build>:<sha12>` (`--dry-run` redacts secrets/paths). `make ios-testflight` runs `build` + `validate` without uploading. `make ios-release-rehearsal` runs `build --unsigned` offline (pre-fetched SwiftPM deps and Python env required; rebuilds FFmpeg from source).

- **Inputs:** `PODCAST_DISTRIBUTION_PROFILE` (refuses `.dev`; `short_name` 1–15 chars or `product_name` ≤15 chars) and a `0600` owner-only file at `SHARECUT_IOS_RELEASE_ENV` or `~/.config/sharecut/ios-release.env` (`APPLE_DEVELOPMENT_TEAM`, `APPLE_API_KEY`, `APPLE_API_ISSUER`, `APPLE_API_KEY_PATH` default `~/.appstoreconnect/private_keys/AuthKey_<id>.p8`; env overrides; `--unsigned` skips).
- **Manual export:** optional `APPLE_PROVISIONING_PROFILE` and `APPLE_SIGNING_CERTIFICATE` (default `Apple Distribution`); searches `~/Library/MobileDevice/Provisioning Profiles` and `~/Library/Developer/Xcode/UserData/Provisioning Profiles`. API key remains required for archive; refuses multiple/unusable/missing profiles.
- **Outputs & upload guard:** build number is UTC `year.(month*100+day).(hour*10000+minute*100+second)` (must exceed prior recorded numbers for that marketing version); artifacts and `release.json` land in `gui/desktop/src-tauri/target/ios-release/<build>/`. `upload` requires matching `<build>:<sha12>`, clean `HEAD` matching build commit, passing local + Apple validation, and no finished/unresolved prior upload for that file (`--retry-unknown-upload` overrides unresolved attempts after checking TestFlight; [`release_classify.py`](../scripts/ios/release_classify.py) classifies Apple responses). Note: `altool`/export arguments expose key id, issuer, and key path to same-user `ps`.
- **Owner runbook:** (1) local `ios-release-rehearsal` passes on merged code; (2) write `0600` env file and inspect `uv run python scripts/ios/ios_release.py build --dry-run`; (3) `ios_release.py build` (contacts Apple); (4) `ios_release.py validate`; (5) `ios_release.py upload --confirm <build>:<sha12>`; (6) assign internal tester in App Store Connect; (7) install and verify on device.

Public workflows:

| Workflow | Trigger | Scope |
|----------|---------|-------|
| [`.github/workflows/desktop.yml`](../.github/workflows/desktop.yml) | PR job selection, manual | Scaffold, Windows, de-bleed, FFmpeg checks (no installer; manual `packaged-cli=true` runs [packaged CLI smoke](#packaged-cli)). |
| [`.github/workflows/release-desktop-build.yml`](../.github/workflows/release-desktop-build.yml) | Reusable `workflow_call` | Builds installers for authorized callers; private ops repo handles publishing/manifests. |
| [`.github/workflows/release-desktop.yml`](../.github/workflows/release-desktop.yml) | Manual dispatch from `main` only | Calls reusable build with production profile; retains installers/updater bundles 1 day when `sign` or `sign_updater` succeeds, deletes all other artifacts ([§ Release builds in the public repo](#release-builds-in-the-public-repo)). |

No certs, `.p8` files, or `APPLE_*` / Authenticode values belong in this tree. Both macOS legs (`macos-15-intel`, `macos-15`) build unsigned unless `sign=true` on trusted `main`. For local Apple Silicon notarization, see [§ Local codesign and notarization](#local-codesign-and-notarization).

### Decision: The iOS app is tested through TestFlight during beta

<!-- decision
id: D-ios-beta-through-testflight
status: accepted
date: 2026-11-13
decided-by: calebn
evidence:
- #3810
- owner, 2026-11-13: "we should get one built"; Android is wanted in beta too, and is not being built yet
manual-review: calebn installs each TestFlight build on his phone; only a device shows it works
-->

The native iOS app is part of the beta as a TestFlight build, with the release tool described under [iOS release](#ios-release). Android is planned for beta later and is not built.

### Decision: The phone app shows its projects in Files, needs iOS 17 and has no MCP or CLI

<!-- decision
id: D-ios-files-ios17-no-agent-server
status: accepted
date: 2026-11-13
decided-by: calebn
evidence:
- #3810
- owner, 2026-11-13: agreed to project files in the Files app and iOS 17 as the minimum, and that a phone has no way to connect an agent server or CLI
enforced-by:
- tests/test_ios_template.py::test_the_plist_lets_files_show_projects_and_loopback_work
- tests/test_ios_template.py::test_minimum_os_is_one_value_everywhere
-->

The app keeps projects in its Documents folder, which the Files app shows, and runs on iOS 17.0 or later. It ships neither the MCP server nor the CLI.

## App icons

Packaged icons come from the ShareCut lockup masters; see [`deploy/brand/logo/PROVENANCE.md`](../deploy/brand/logo/PROVENANCE.md).

## Linux AppImage in Docker (before GHA)

```bash
PODCAST_DISTRIBUTION_PROFILE=../<your-overlay>/config/distribution.production.json \
  make desktop-linux-appimage-docker
```

Builds [`gui/desktop/Dockerfile.linux-appimage`](../gui/desktop/Dockerfile.linux-appimage) (`ubuntu:22.04` / `linux/amd64`), runs [`scripts/desktop/build_linux_appimage.sh`](../scripts/desktop/build_linux_appimage.sh), and copies the AppImage to gitignored `gui/desktop/dist-linux/`. Set `REBUILD_SIDECAR=1` to redo the sidecar Docker volume freeze; `SKIP_APPIMAGE_SMOKE=1` skips smoke only when calling `build_linux_appimage.sh` directly. Offline builds can supply `PODCAST_FFMPEG_ARCHIVE` and `PODCAST_FFMPEG_CATALOG` ([setup.md](setup.md#acquire-the-pinned-ffmpeg-pair)).

## Frozen sidecar

[`scripts/build_sidecar.py`](../scripts/build_sidecar.py) freezes standalone CPython, `--extra gui --extra aaf` (no torch), web dist, pinned FFmpeg pair, and compiled launchers per OS (requires `rustc` and a C compiler for [de-bleed kernels](setup.md#compiled-de-bleed-kernel)).

- `python scripts/build_sidecar.py --check-launcher --out <dir>` compiles and tests the native launcher without freezing.
- `--ensure` reuses `.freeze-complete` (delete `.freeze-complete` or set `REBUILD_SIDECAR=1` after kernel changes); `--codesign-only` re-signs an existing Mac freeze (`APPLE_SIGNING_IDENTITY` signs nested Mach-O binaries in `sharecut-runtime`).
- The freeze rejects web builds containing recording E2E markers (`make test-web-e2e`).
- Packaged Tauri starts the engine on an OS-assigned loopback port; `podcast gui`, `tauri dev`, and AppImage smoke stay on **8765**. Local MCP connect copies the WebView origin (`/mcp`).
- Mac bundle layout: `Contents/MacOS/sharecut`, `Contents/MacOS/{sharecut-sidecar,podcast,podcast-mcp}` (`bundle.externalBin`), and `Contents/Resources/sharecut-runtime/` (`bundle.resources`).
- Splash (`gui/desktop/splash/`) stays shown until sidecar PID/port/health pass; release builds never fall back to PATH `podcast`/`uv` on `:8765`.
- Sidecar stdout/stderr append to `%LOCALAPPDATA%\SharecutStudio\sidecar.log` (Windows), `~/Library/Logs/ShareCut Studio/sidecar.log` (macOS), or `$XDG_STATE_HOME/SharecutStudio/sidecar.log` / `~/.local/state/SharecutStudio/sidecar.log` (Linux), rotating files over 10 MB to `sidecar.old.log` at launch (diagnostics zip tails both). Keep splash CSP in [`tauri.conf.json`](../gui/desktop/src-tauri/tauri.conf.json) in sync with `GUI_CSP` in [`middleware_security_headers.py`](../src/podcast_mcp/gui/middleware_security_headers.py).

### Download child

Pinned Hugging Face snapshots (Whisper catalog and word aligner) download in a child process with plain-HTTP fallback ([setup.md](setup.md#bootstrap-cache-downloads-podcast-bootstrap); unused on iOS). Mac frozen-sidecar verification (unrun on Mac):

```bash
.venv/bin/python scripts/check_hf_child.py --python <runtime>/venv/bin/python --python-home <pythonhome>
sharecut-sidecar --cli bootstrap --component whisper --whisper-model tiny.en
```

`<runtime>/venv/bin/python` is the interpreter (`<runtime>/python` only holds `cpython-*`), and `<pythonhome>` is the directory named in `<runtime>/.python-home`. `check_hf_child.py` cancels a cold Xet fetch on `model.bin`'s `.incomplete` blob, requiring exit within 3s and zero leftover blobs (`0` pass, `1` fail, `2` inconclusive on too-fast link, `64` bad flag).

### De-bleed workers

With >1 block, ≥2 usable cores, sufficient free RAM for two children, and subprocess support, de-bleed runs `sys.executable -P -m podcast_mcp.engines.debleed_workers` ([audio-engineering.md](audio-engineering.md#de-bleed-child-processes)), falling back in-process with a `de-bleed worker` warning on child failure. Mac and Windows packaged verification is pending: run >30s audio through the launcher and compare WAVs against 1-core mode.

### Packaged CLI

[`smoke_packaged_cli.py`](../scripts/desktop/smoke_packaged_cli.py) smoke-tests DMG/NSIS installers with a read-only token and no signing secrets; trigger manually on unsigned builds via `gh workflow run desktop.yml --ref <branch> -f packaged-cli=true`.

- **Linux `.deb` / AppImage:** `.deb` installs `podcast` and `podcast-mcp` in `/usr/bin`; AppImage dispatches `--cli <args>` and `--mcp <args>` before GUI startup, preserving CWD, stdio, and exit status.
- **Windows NSIS:** optional per-user PATH prompt (default **No**, skipped in silent installs; uninstall removes only if added by this installer). Windows GUI-subsystem `sharecut-sidecar` rejects `--cli` with exit `2`; use `podcast.exe` / `podcast-mcp.exe`.
- **Native menu & `~/.local/bin` wrappers (macOS / Linux):** **Settings…** (`Cmd+,` / `Ctrl+,`) opens Settings on Home or a host project. First healthy packaged launch offers once (`cli-tools-prompted-v1` in Tauri app config dir) to install `~/.local/bin/{podcast,podcast-mcp}` wrappers; **Install or Update Command Line Tools…**, **Command Line Tools Status…**, and **Remove Command Line Tools…** stay in the menu. Non-ShareCut files prompt **Replace** (backs up to `<name>.sharecut-backup`) or **Skip**; removal deletes only ShareCut-owned wrappers ([`cli_links.rs`](../gui/desktop/src-tauri/src/cli_links.rs); same-user `~/.local/bin` writes remain outside an inter-user security boundary).
- **Environment:** CLI mode uses bundled `PYTHONHOME` (ignoring shell Python, never adding CWD to `sys.path`), sets `PODCAST_GUI_DIST`, `PODCAST_MCP_FFMPEG_BUNDLE`, `PODCAST_PACKAGED_CLI`, and replaces `PODCAST_DISTRIBUTION_ENTITLEMENT_KEYS` from compiled keys. Unlike app-spawned sidecars, packaged CLI does not receive `PODCAST_DISTRIBUTION_*` links or `PODCAST_BOOTSTRAP_CDN_BASE` (it uses default metadata and upstream hash-pinned model URLs, plus built-in owner CDN for `speaker-ecapa`). Packaged CLI refuses `gui` with exit `2`.

## DMG / `hdiutil` “Resource busy”

`make desktop-build` notarizes the **`.app` once** and [`pack_macos_dmg.sh`](../scripts/desktop/pack_macos_dmg.sh) retries only `hdiutil` on DiskArbitration **Resource busy** failures.

## Local codesign and notarization

Direct-download DMGs require a **Developer ID Application** cert in the **login** keychain and Apple notarization credentials:

```bash
export APPLE_SIGNING_IDENTITY='Developer ID Application: Your Name (TEAMID)'
export APPLE_TEAM_ID='TEAMID'
export APPLE_API_KEY='KeyID'   # AuthKey_<KeyID>.p8
export APPLE_API_ISSUER='xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx'
# export APPLE_API_KEY_PATH="$HOME/.appstoreconnect/private_keys/AuthKey_<KeyID>.p8"
make desktop-build
```

Tauri signs/notarizes the `.app`, then `pack_macos_dmg.sh` builds, signs, notarizes, and staples the DMG. If Keychain shows the leaf cert untrusted, install Apple's [Developer ID G2 CA](https://www.apple.com/certificateauthority/DeveloperIDG2CA.cer) and [Apple Root CA - G2](https://www.apple.com/certificateauthority/AppleRootCA-G2.cer) (never set the leaf to Always Trust). Verify after build:

```bash
APP=$(ls -d gui/desktop/src-tauri/target/release/bundle/macos/*.app | head -1)
DMG=$(ls -1 gui/desktop/src-tauri/target/release/bundle/dmg/*.dmg | head -1)
codesign --verify --deep --strict --verbose=2 "$APP"
spctl --assess --type execute --verbose "$APP"
xcrun stapler validate "$APP"
xcrun stapler validate "$DMG"
shasum -a 256 "$DMG"
```

Expect Gatekeeper **accepted**. Mac App Store and Associated Domains stay deferred; CI secrets belong in Environment `desktop-signing` ([§ CI signing funnel](#ci-signing-funnel)).

## Beta signing status

### Decision: Mac builds are signed and notarized, and Windows ships unsigned until v1

<!-- decision
id: D-beta-mac-signed-windows-unsigned
status: accepted
date: 2026-10-17
decided-by: calebn
evidence:
- #962
- owner, 2026-10-17: "We'll wait on the code-signing till v1"
- owner, 2026-10-17: "we need to sign the mac apps"
manual-review: calebn checks the signing of each tester build before sharing it, because the certificates are outside this repository
-->

macOS installers ship Developer ID signed and notarized; Windows NSIS and Linux AppImage ship **unsigned** for beta (Windows testers see SmartScreen "unknown publisher"). The reusable signing hooks remain wired so enabling Authenticode later requires only secrets. See [setup.md § Configuration boundary](setup.md#configuration-boundary) for the distributor/repo responsibility split.

## CI signing funnel

[`release-desktop-build.yml`](../.github/workflows/release-desktop-build.yml) is a reusable `workflow_call` invoked by [`release-desktop.yml`](../.github/workflows/release-desktop.yml) or a private operations caller. Default `sign=false` builds unsigned artifacts from any branch; `sign=true` or `sign_updater=true` requires a `calebn/sharecut-studio` 40-hex SHA reachable from protected `main` and Environment `desktop-signing` secrets.

| Input | Type | Role |
|-------|------|------|
| `version` | string | Informational label (`tauri.conf.json` holds bundle version). |
| `sign` | boolean | Requires `main`-reachable SHA and platform signing secrets (`require_windows_signing` gates Windows). Also signs all four updater bundles if profile has an updater key (needs `TAURI_SIGNING_PRIVATE_KEY` on Linux too). |
| `sign_updater` | boolean | Default `false`. Signs only Windows NSIS and Linux AppImage updater bundles (requires updater profile, `main`-reachable SHA, `TAURI_SIGNING_PRIVATE_KEY`). |
| `require_windows_signing` | boolean | Default `true`. Fails Windows leg under `sign=true` if Authenticode secrets are missing. |
| `platforms` | string | Default `all` (or comma list of `linux`, `windows`, `macos-intel`, `macos-arm64`). Unknown name fails before runners start. |
| `source_repository` / `source_ref` | string | Must resolve to `calebn/sharecut-studio` and a 40-hex SHA. |
| `distribution_profile_json` | string | Public JSON profile (empty = dev profile; secret fields rejected). Written only to runner temp dir. |
| `extension_artifact_name` / `extension_wheel_sha256` | string | Optional private extension wheel artifact + exact SHA-256; frozen in unsigned no-permissions prepare jobs. |
| `extension_from_store` / `extension_environment` | boolean / string | Default `false`. When `true` on `main`-reachable SHA, attaches reviewer-gated environment holding `EXTENSION_STORE_*` secrets and fetches wheel via `EXTENSION_STORE_OBJECT_KEY` (relative `.whl` path, masked before download; wheel never uploaded as run artifact). |

Secrets on caller Environment `desktop-signing` (or `extension_environment` for `EXTENSION_STORE_*`; Environment secrets override repo secrets under `secrets: inherit`, so restrict `desktop-signing` to `main`/tags):

| Secret | Used for |
|--------|----------|
| `EXTENSION_STORE_ACCESS_KEY_ID` / `EXTENSION_STORE_SECRET_ACCESS_KEY` / `EXTENSION_STORE_REGION` / `EXTENSION_STORE_ENDPOINT_URL` / `EXTENSION_STORE_BUCKET` / `EXTENSION_STORE_OBJECT_KEY` | Read-only private wheel bucket access and relative `.whl` object key in `extension_environment` (fetch step only). |
| `SOURCE_REPOSITORY_SSH_KEY` | Optional read-only deploy key for `source_repository`; removed via `persist-credentials: false` before wheel install or signing. |
| `APPLE_SIGNING_IDENTITY` / `APPLE_CERTIFICATE` / `APPLE_CERTIFICATE_PASSWORD` / `APPLE_TEAM_ID` | Developer ID cert + temp keychain (deleted at job end). |
| `APPLE_API_KEY` / `APPLE_API_ISSUER` / `APPLE_API_KEY_P8` | App Store Connect notarization key. |
| `WINDOWS_SIGN_CERT_PFX_B64` / `WINDOWS_SIGN_CERT_PASSWORD` | Authenticode PFX (OV/EV). |
| `TAURI_SIGNING_PRIVATE_KEY` / `TAURI_SIGNING_PRIVATE_KEY_PASSWORD` | Tauri updater minisign private key + password ([§ In-app updates](#in-app-updates); never Apple/Authenticode keys). |

Platform behavior:
- **macOS:** native `macos-15` (`sharecut-macos-arm64-dmg`) and `macos-15-intel` (`sharecut-macos-x64-dmg`) legs (no Rosetta).
- **Windows:** [`sign_windows_authenticode.sh`](../scripts/desktop/sign_windows_authenticode.sh) signs launchers before `tauri build` and NSIS `*_x64-setup.exe` after (`sharecut-windows-nsis`). Inner `sharecut.exe` stays unsigned (`windows.certificateThumbprint` is unset in FOSS `tauri.conf.json`; DigiCert HTTP timestamp is accepted here; Azure Trusted Signing is not wired).
- **Linux:** `sharecut-linux-appimage` and `sharecut-linux-deb`.
- **Logs & matrix:** `fail-fast: false`; job summaries record `signed: yes|attempted|no` (plus `windows payload exe: unsigned`). Artifacts expire after 1 day (callers must publish within 24h; ops repo requires all 4 platforms via `release_upload --required-platform` or local Mac DMGs via `scripts/publish_desktop_release.sh`). Required checks must not name skippable `bundle` or `prepare-extension-runtime` legs.

Private funnel caller example (pin `@<40-hex-sha>`, never `@main`, and set `concurrency` to avoid artifact clobbering):

```yaml
jobs:
  bundle:
    permissions:
      contents: read
      actions: write
    uses: calebn/sharecut-studio/.github/workflows/release-desktop-build.yml@0123456789abcdef0123456789abcdef01234567
    with:
      version: "0.1.0"
      sign: true
      source_repository: calebn/sharecut-studio
      source_ref: abc1234567890abcdef1234567890abcdef12345
      distribution_profile_json: ${{ vars.DISTRIBUTION_PROFILE_JSON }}
      extension_artifact_name: private-extension-wheel
      extension_wheel_sha256: 0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
    secrets: inherit
```

## In-app updates

Tauri 2 updater checks a static feed quietly after engine health and via **Check for Updates…** (app menu on macOS/Linux, **Help** on Windows; becomes **Update to vX Available…**).

- **Profile fields:** `updater_endpoint` (HTTPS URL) and `updater_public_key` (one-line `.key.pub` base64, ≤2048 chars; secret/private keys refused) must both be `null` (as in `distribution.dev.json`) or both set. Keep `bundle_identifier` stable across releases or the OS treats updates as a different app.
- **Host guards ([`update.rs`](../gui/desktop/src-tauri/src/update.rs)):** refuses install/relaunch while `sc_close_guard` is active or unreadable; shows notice instead of elevating on unwritable/read-only locations (DMGs, other users' `/Applications`); restarts old engine on install failure (**Update failed — retry…**); shows **Restart to Finish Update…** once files swap. Linux `.deb` installs show a notice only; AppImage replaces itself. Updates are full downloads (no delta).
- **Key rotation:** private key loss requires manual user reinstall with a new key; key rotation requires shipping one release signed by the **old** key that embeds the **new** public key before switching signing keys. Generate once on operator machine:

```bash
npm --prefix gui/desktop run tauri -- signer generate -w ~/.tauri/sharecut-updater.key
```

**Signing & CI artifacts:** [`sign_updater_artifacts.sh`](../scripts/desktop/sign_updater_artifacts.sh) signs shipped bytes after build so builds never hold the key. In CI, `sign=true` signs all four; `sign_updater=true` (with `sign=false`) signs only Windows and Linux (unsigned `.app` bundles must never enter the feed; operator signs macOS locally). Set `require_windows_signing: false` to ship unsigned Windows with signed macOS + updater bundles.

| Leg | Updater artifact | Contents |
|-----|------------------|----------|
| macOS Intel | `sharecut-macos-x64-updater` | `<Product>_<version>_x64.app.tar.gz` + `.sig` |
| macOS Apple Silicon | `sharecut-macos-arm64-updater` | `<Product>_<version>_aarch64.app.tar.gz` + `.sig` |
| Windows | `sharecut-windows-nsis-updater` | NSIS `*-setup.exe` + `.sig` |
| Linux | `sharecut-linux-appimage-updater` | `*.AppImage` + `.sig` |

**Feed format (`latest.json`):** Tauri validates every platform entry before comparing versions. Assemble/merge with [`scripts/build_update_feed.py`](../scripts/build_update_feed.py) (does not verify minisign signatures itself; verify by round-trip update against the live feed and upload bundles before `latest.json`):

```json
{
  "version": "0.2.0",
  "notes": "Release notes",
  "pub_date": "2026-10-17T12:00:00Z",
  "platforms": {
    "darwin-aarch64": { "signature": "<contents of the .sig>", "url": "https://cdn.sharecut.studio/desktop/0.2.0/ShareCutStudio_0.2.0_aarch64.app.tar.gz" },
    "darwin-x86_64": { "signature": "…", "url": "…" },
    "windows-x86_64": { "signature": "…", "url": "…" },
    "linux-x86_64": { "signature": "…", "url": "…" }
  }
}
```

**Local operator build:** `make desktop-build` passes `TAURI_SIGNING_PRIVATE_KEY` only to `sign_updater_artifacts.sh` (or set `SHARECUT_SKIP_UPDATER_ARTIFACTS=1` to skip). Merge local bundles with `scripts/build_update_feed.py --merge latest.json`; sign Docker AppImages via `scripts/desktop/sign_updater_bundle.sh <file>`.

### Decision: Desktop apps update from the menu

<!-- decision
id: D-desktop-updates-from-menu
status: accepted
date: 2026-10-17
decided-by: calebn
evidence:
- #1701
- owner, 2026-10-17: asked for updates to install from the menu rather than a reinstall, as "really useful for the beta"
manual-review: calebn updates an installed tester build from the menu on each release; the signed feed is outside this repository
-->

An installed app checks for updates and installs them from its menu, so a tester does not go back to the website to reinstall.

## Version bumps

Routine version-only refreshes still require full final-head validation ([testing-ci.md § Release refreshes and final validation](testing-ci.md#release-refreshes-and-final-validation)). Versions bump once per tester build (not per merge) because the updater compares feed vs installed version.

[release-please](../.github/workflows/release-please.yml) runs by manual `workflow_dispatch` from the base branch (`develop`, `gh workflow run release-please.yml --ref develop`), refusing to run if the last commit touching `.release-please-manifest.json` on `develop` is not yet on `main`. Run 1 opens/updates the release PR on `develop`; after it promotes to `main`, Run 2 creates the `vX.Y.Z` tag and GitHub release (builds nothing). Requires `RELEASE_PLEASE_TOKEN` (PAT/app token with contents + pull-requests write) so CI runs on the release PR.

- **Plain `MAJOR.MINOR.PATCH` only:** MSI and macOS bundle versions reject suffixes like `-beta.1`.
- **Stays 0.x:** `release-please-config.json` sets `bump-minor-pre-major` and `bump-patch-for-minor-pre-major` (`feat` -> patch, `!` breaking -> minor). `scripts/version_policy.py` (`tests/test_version_policy.py`) fails if version files disagree or major exceeds `MAX_MAJOR` (`0`), blocking `Release-As: 1.0.0`.
- **Conventional Commits:** `scripts/check_conventional_commits.py` enforces parseable subjects across rebase-merged commits.

### Decision: Versions come from semantic commits and stay below 1.0

<!-- decision
id: D-versions-semantic-and-below-one
status: accepted
date: 2026-10-17
decided-by: calebn
evidence:
- PR #1723
- owner, 2026-10-17: "How do we keep it from going to version 1 until we’re ready"
enforced-by:
- tests/test_version_policy.py::test_repo_versions_agree_and_stay_below_one
- tests/test_version_policy.py::test_release_config_keeps_pre_major_bumps_below_one
-->

The next beta version is worked out from Conventional Commit subjects. It does not reach 1.0 until the owner decides it should.

## Freeze the project format before tester delivery

Before sharing each beta tester build (even with the same persisted project version):

1. Build from the recorded producer commit with a committed, current `schemas/episode.project.shape.lock.json`.
2. Save a miniature project in that build with populated editable sections and complete undo/redo history (cursor below tip so redo state is captured), then stop editing.
3. From that unchanged checkout, run `scripts/freeze_project_fixture.py` per the [capture command](project-format.md#capture-a-tester-build).
4. Review and commit the saved bytes, shape lock, and `tests/fixtures/project_compat/releases.json` entry; run the compatibility check against the delivery branch's trusted base.
5. Confirm the capture is committed before delivering the installer (private delivery activates the [format policy](project-format.md#compatibility-boundary) even without a GitHub Release; never mark dev-generated JSON as released evidence).

## Identity / testers

Bundle identifiers, deep-link schemes, and trust URLs come from the distribution profile; testers should remove superseded builds when an identifier changes. Loopback ownership (exclusive bind, ephemeral port, boot-token health, socket-to-process verification, WebView allowlisting) is required before sharing installers.

## Waveforms in the WebView

WebView2 and macOS WKWebView support the module worker, `OffscreenCanvas`, and WebGL2 used by waveforms with CPU fallback ([waveform.md § Renderer](waveform.md#renderer)).

## Menu panels in the WebView

Menu panels use the Popover API with a fixed-position fallback ([gui-mobile.md § Menu popover support](gui-mobile.md#menu-popover-support)), supported on WKWebView (macOS 14+) and WebView2.

## Record microphone and camera (WebView)

Packaged recording uses the same Worklet path as browser guests, plus host camera behind `PODCAST_VIDEO`. [`Info.plist`](../gui/desktop/src-tauri/Info.plist) sets `NSMicrophoneUsageDescription` and `NSCameraUsageDescription`; [`Entitlements.plist`](../gui/desktop/src-tauri/Entitlements.plist) sets `com.apple.security.device.audio-input`, `com.apple.security.device.camera`, and hardened-runtime CS flags (`allow-jit`, `allow-unsigned-executable-memory`, `disable-library-validation`; not App Sandbox).

[`media_capture.rs`](../gui/desktop/src-tauri/src/media_capture.rs) allows mic/camera only for `http://127.0.0.1:{port}` (logs `Sharecut Studio: failed to install WebView media handler` on setup failure; Windows denies all other permission kinds; Linux/AppImage has no `webkit_permission_request` allowlist and uses WebKitGTK's default prompt, so record-in-browser is the supported Linux guest path). Deny-by-default on other WebViews remains [v1](../ROADMAP.md#packaging--trust). Never widen `capabilities/default.json` or add `remote.urls`.

## Deep links

Review and record links stay HTTPS `/r/{token}` and `/rec/{token}` (browser-first, coolname slugs). [`share_url.rs`](../gui/desktop/src-tauri/src/share_url.rs) parses and allowlists custom schemes and exact HTTPS origins from the profile (zero Tauri imports for future mobile reuse), stripping queries/fragments and opening the validated URL in the system browser, never as a local project and never inside the packaged WebView.

- **macOS:** schemes register via bundled `Info.plist` `CFBundleURLTypes` (test an installed `/Applications` `.app` via `open 'example-studio://r/{token}'`; `tauri dev` skips full registration; second launch focuses the existing window).
- **iOS / Android:** generated overlay keeps `appLink: false` on HTTPS `/r/`, `/rec/`, and custom schemes until site-root AASA and Associated Domains are live (ROADMAP).

## Project files

Projects are folders with an `episode.sharecut` JSON entry file. Release builds with `project_file_association: true` claim `.sharecut` (dev `studio.sharecut.dev` never claims it); see **Open a project file from the system** under [First-run assets](#first-run-assets).

### Decision: A .sharecut file opens the app and has its own icon

<!-- decision
id: D-sharecut-file-opens-app
status: accepted
date: 2026-12-17
decided-by: calebn
evidence:
- #2691
- #6013
- owner, 2026-12-17: "It should yes", to whether double-clicking a .sharecut file should open the app
manual-review: calebn double-clicks a project file on a packaged build; only an installed app registers the file type
-->

Release builds register `.sharecut`, so double-clicking one opens the app, and the file is drawn with a ShareCut document icon. On Windows only the NSIS installer names the icon.

## Related

- [`gui/desktop/README.md`](../gui/desktop/README.md)
- [`docs/setup.md`](setup.md) — contributor bootstrap
- [`docs/extension-seams.md`](extension-seams.md) — FOSS collaboration vs hosted provider
- [`docs/host-online-relay.md`](host-online-relay.md) — self-host relay
- [`ROADMAP.md`](../ROADMAP.md) — CDN / sidecar / notarization rows

### Bundled native audio tools

Sidecar freezes bundle `sharecut-runtime/ffmpeg/bin/{ffmpeg,ffprobe}` (`.exe` on Windows) via [`scripts/ffmpeg_payload.py`](../scripts/ffmpeg_payload.py) and `contracts/ffmpeg-artifacts.json` (using the [owner CDN base](#owner-cdn-base)). The importer verifies SHA-256 before extraction, clears `.freeze-complete` on failure, and relies on two renames during replacement (brief missing-path interval, not power-loss durable). Normal startup does not fetch. `scripts/build_ffmpeg.py` produces new dependency releases with retained provenance, notices, and configure logs.

Launchers export `PODCAST_MCP_FFMPEG_BUNDLE` for GUI and packaged `podcast`/`podcast-mcp` while preserving explicit user executable overrides ([setup.md § FFmpeg version and pair policy](setup.md#ffmpeg-version-and-pair-policy)).

#### Decision: The iPhone app uses an ffmpeg-kit-next the project builds itself

<!-- decision
id: D-ios-ffmpeg-built-from-source
status: accepted
date: 2026-11-18
decided-by: calebn
evidence:
- #4013
- owner, 2026-11-18, chose "Build ffmpeg-kit-next ourselves" over a prebuilt kit or a smaller hand-built libav
enforced-by:
- tests/test_ios_ffmpeg_build.py::test_contract_keeps_the_desktop_pins_the_ios_script_reads
- tests/test_ios_ffmpeg_build.py::test_contract_pins_the_patches_by_sha256
-->

On iPhone, FFmpeg comes from an ffmpeg-kit-next build made from pinned sources, at the same FFmpeg version as the desktop ([iOS native FFmpeg ABI](#ios-native-ffmpeg-abi)).

## Release builds in the public repo

[`.github/workflows/release-desktop.yml`](../.github/workflows/release-desktop.yml) dispatches manually from `main` only using `config/distribution.production.json` (builds installers; publishes nothing).

- **Environments:** `desktop-signing` (signing secrets) and `desktop-extension` (`EXTENSION_STORE_OBJECT_KEY` + S3 read-only secrets) both require reviewer approval per prepare/signed leg.
- **Provider wheel:** fetched in the prepare job for `main`-reachable SHAs only, verified against `extension_wheel_sha256`, never cached (to block fork cache poisoning) and never uploaded as a wheel artifact (though the frozen sidecar and installers contain the extension runtime, downloadable by signed-in GitHub users).
- **Artifacts:** expire after 1 day (including approval wait time). `cleanup-artifacts` (`actions: write`) deletes prepared sidecars and smoke harnesses on every finish, and deletes installers/updater bundles unless the whole build succeeded with `sign` or `sign_updater` (`sign_updater` defaults to `true` in `release-desktop.yml`). Publish kept runs within 24h; after a failure/cancel, use **Re-run all jobs** (artifacts are gone), except when only `cleanup-artifacts` failed after a green signed build (**Re-run failed jobs**).
- **Public logs:** keep `set +x` on secret-bearing steps; never print secrets or wheel key/URL/name. Fetch masks the key, filename, distribution name variants, and version before `uv` runs.

### Decision: Releases are started by hand and built only from tested main

<!-- decision
id: D-releases-started-by-hand
status: accepted
date: 2026-11-05
decided-by: calebn
evidence:
- #3241
- PR #1935
- owner, 2026-11-05: "I only want releases triggered manually for now."
- #3268
- owner, 2026-11-05: agreed that releasing from main is what makes sense, with the release pull request on develop
enforced-by:
- tests/test_release_desktop_workflows.py::test_public_release_entry_builds_only_from_main_dispatch
- tests/test_workflow_triggers.py::test_release_please_targets_the_base_branch_and_waits_for_promotion
manual-review: calebn reviews any change to the triggers of the release workflows
-->

No schedule or push starts a release: release-please and the installer build run only when someone dispatches them. The release pull request targets `develop`, and installers are built only from `main`, which moves by promoting tested commits.

### Decision: App builds and signing run in the public repository

<!-- decision
id: D-app-builds-in-public-repo
status: accepted
date: 2026-12-21
decided-by: calebn
evidence:
- PR #6506
- owner, 2026-12-21: agreed to move build and signing here to save Actions minutes, while uploads and server deploys stay private
enforced-by:
- tests/test_release_desktop_workflows.py::test_signing_secrets_are_only_injected_for_trusted_signed_builds
- tests/test_release_desktop_workflows.py::test_public_reusable_workflow_has_no_hosted_release_operations
-->

Installers are built and signed by workflows in this repository, with signing secrets only in the signing environment. Publishing uploads and server deploys are not run here.
