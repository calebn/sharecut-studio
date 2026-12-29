# Desktop packaging (ShareCut Studio / Tauri)

Stage 1 host installer: **Tauri 2 + Python sidecar**. The React DAW and FastAPI
engine run in the desktop app. The native app manages the window and sidecar
process.

Mac installers require macOS 14.0 or later on Apple Silicon and Intel. The
bundled native Python dependencies require this minimum.

## Boundaries

| Surface | Location |
|---------|----------|
| ShareCut Studio UI + engine | FOSS — `gui/web`, `src/podcast_mcp` |
| FOSS share (mint + guest against **any** relay) | FOSS — share routes / tunnel **client**; the packaged app runs the tunnel client in-process (`TunnelSupervisor`) against its own ephemeral listen port, so no `podcast tunnel` is needed |
| Generic `podcast-relay` Compose | FOSS — `deploy/relay` (self-host) |
| Tauri **source** | FOSS — [`gui/desktop/`](../gui/desktop/) |
| Reusable installer build [`release-desktop-build.yml`](../.github/workflows/release-desktop-build.yml) | FOSS YAML; Environment `desktop-signing` secret **values** stay funnel |
| Hosted relay, release publishing, download pages, and account operations | **Private** operations repo |

Rule: if Maya can edit offline, it belongs in the `.app`. If a guest on the
internet needs a public URL, they hit **a** relay (theirs or yours); share HTTP
still runs on the laptop.

## Distribution profile

Desktop product identity and trust policy come from a validated public JSON
profile. The checked-in [`config/distribution.dev.json`](../config/distribution.dev.json)
is safe for contributor builds. A distributor supplies its own profile through
`PODCAST_DISTRIBUTION_PROFILE`; signing keys and deployment credentials stay in
the environment or CI secret store and are rejected as profile fields.

The profile sets the product name, bundle identifier, custom deep-link schemes,
exact allowed HTTPS share origins, support/privacy/repository URLs, optional
release manifest, optional bootstrap CDN, and the in-app updater endpoint and
public key (both `null` to disable updates; see [§ In-app updates](#in-app-updates)). `scripts/generate_distribution_config.py`
produces the Tauri overlay, while `build.rs` emits the Rust constants used for
deep-link validation and bootstrap fallback. The Tauri host passes the profile's
support, privacy, repository, and optional release-manifest URLs to every Python
sidecar as `PODCAST_DISTRIBUTION_*` values. The sidecar accepts only public HTTPS
values and falls back to safe upstream links (or no release manifest); it never
loads build identity from `relay.yaml` or user preferences. Direct Cargo builds
run the same Python validator before emitting those constants. This keeps the
platform manifest and runtime allowlist in sync.

The optional boolean `project_file_association` (default `false`, left out of
`config/distribution.dev.json`) makes a release claim `.sharecut` project files, so
double-clicking one opens it in the app. Only when it is `true` does the generated
overlay add `bundle.fileAssociations` (extension `sharecut`, role Editor, a vendor MIME
type, and an exported type whose identifier is the profile's `bundle_identifier` plus
`.project`, so a fork never exports the same type as upstream). The overlay is a merge
patch, so the base `bundle` keys stay. The shared `gui/desktop/src-tauri/Info.plist` is
not touched, because it also ships in development builds, which must not claim the
extension. Tauri's `fileAssociations` has no document icon option, so Finder would show
`.sharecut` files with a blank icon. For a release that claims the extension the
generator also writes a property list beside the overlay (`<overlay>.Info.plist`) and
names it in the overlay's `bundle.macOS.infoPlist` by absolute path, since the Tauri CLI
resolves that path from `src-tauri`, not from the overlay, and merges it after the
shared `Info.plist`. It repeats the `CFBundleDocumentTypes` entry Tauri writes (a merged
key replaces the whole array) and adds `CFBundleTypeIconSystemGenerated`, so macOS draws
the document icon from the app icon, the approved Two tracks tile, as Apple recommends
since macOS 11 (#6013). On Windows the NSIS installer registers the executable's icon
for the extension; the MSI installer's ProgId names no icon, so an MSI install may still
show a blank one (not yet checked on Windows). Linux association is best effort, since
the bundler registers no shared MIME glob for the extension; the app still opens a path
passed on its command line. Signed-build proof (cold launch, launch while running,
update over an installed copy, Windows registry and Launch Services checks) belongs to
the Mac and Windows lane.

The optional `entitlement_keys` (`null` in both checked-in profiles) pins the public keys
that verify account [entitlement leases](extensions.md#entitlement-lease): an object from key
id (`prod-lease-1`, `dev-lease-1`) to the 65-byte uncompressed P-256 point in unpadded
base64url. A point that is not on P-256, or one of the public test keys behind the lease
vectors, is refused. A `dev-lease-N` key is refused unless `bundle_identifier` ends in `.dev`, so a
production build never trusts one. The host passes the keys to the sidecar as
`PODCAST_DISTRIBUTION_ENTITLEMENT_KEYS` and removes an inherited value when the profile pins
none. A packaged `podcast` or `podcast-mcp` call does not receive it, so it verifies no lease.

```bash
podcast config check --mode distributor --distribution-profile ./distribution.json
PODCAST_DISTRIBUTION_PROFILE=./distribution.json make desktop-build
```

## Local checks (CI mirror)

```bash
make test-desktop    # scaffold + sidecar launcher (rustfmt/clippy/rustc --test) + rustfmt + clippy --lib + cargo test --lib
make desktop-build   # freeze sidecar, then .dmg/.nsis/AppImage; signs+notarizes on macOS if APPLE_* is set
```

`make test-desktop` matches `.github/workflows/desktop.yml` via
[`scripts/desktop/check_desktop.sh`](../scripts/desktop/check_desktop.sh). Needs
[rustup](https://rustup.rs/) with `rustfmt` and `clippy`. Runs
`cargo … --lib --no-default-features` so GTK/WebKit are not required.
It also checks the standalone sidecar launcher (`scripts/sidecar_launcher.rs`,
not a cargo crate): `rustfmt --check`, `clippy-driver -D warnings`, and its
`rustc --test` unit tests. The Windows CI job compiles and tests the launcher's
`cfg(windows)` arms.
On macOS the same script also `clippy --bin sharecut --features app` so
`media_capture.rs` (WKWebView / WebView2 adapters) is typechecked (uses
`--dev-stub` so Tauri's `externalBin` exists). Ubuntu CI cannot compile those
adapters. No Rust coverage % gate — host glue stays thin; Python stays on the
≥95% gate.

The native policy in `scripts/ci_native.py` selects PR jobs through positive
skip proofs. See [Native workload selection](testing-ci.md#native-workload-selection)
for inputs, failure defaults, contract consumers, and projected execution counts.
The cargo jobs use `frontendDist: ../splash` and run without the web artifact.
Their cargo commands do not invoke Tauri's packaging hooks. The Windows check
still stages its development sidecar stub. Linux and Windows CI qualification
is required for changes to those build dependencies.

### Desktop shell scripts

Every desktop shell script lives in [`scripts/desktop/`](../scripts/desktop/):
`build_desktop.sh`, `check_desktop.sh`, `pack_macos_dmg.sh`,
`stage_updater_bundle.sh`, `sign_updater_bundle.sh`, `sign_updater_artifacts.sh`,
`sign_windows_authenticode.sh`, `build_linux_appimage.sh`,
`build_linux_appimage_docker.sh` and `smoke_linux_appimage.sh`. Each one starts
with `source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"`
([`lib.sh`](../scripts/desktop/lib.sh)), and
`tests/test_desktop_scripts_lib.py` fails when one does not. `lib.sh` owns what
the scripts used to repeat: `set -euo pipefail`, `ROOT`, `on_exit` (cleanup that
runs in registration order and keeps the script's exit status; scripts no longer
define their own `cleanup()` or `trap ... EXIT`; `smoke_linux_appimage.sh` keeps
its own `ERR` trap), `CALLER_DIR` (the directory the script was run from),
`resolve_distribution_profile` (the one place `PODCAST_DISTRIBUTION_PROFILE` is
resolved: relative paths join `CALLER_DIR`; `--must-exist`, used by the Docker
wrapper, fails before the path is made physical), `desktop_arch`, `tauri_version`,
`run_notarytool` (bounded by `NOTARY_WAIT_SEC`, default 2700) and
`staple_with_retries` (`STAPLE_ATTEMPTS`, `STAPLE_RETRY_DELAY`). Stapler output
goes to stderr, so `stage_updater_bundle.sh` still prints only the tarball path on
stdout. `lib.sh` must stay bash 3.2 compatible (macOS runners). `build_desktop.sh`
accepts opt-in CI skip and override flags (`SHARECUT_SKIP_DISTRIBUTION_CONFIG=1`,
`SHARECUT_SKIP_WEB_BUILD=1`, `SHARECUT_SKIP_SIDECAR=1`, `SHARECUT_SKIP_DESKTOP_INSTALL=1`,
`SHARECUT_TAURI_BUNDLES`, `SHARECUT_SKIP_DMG=1`, `SHARECUT_SKIP_UPDATER_ARTIFACTS=1`); when
unset, local `make desktop-build` runs the full pipeline. `release-desktop-build.yml`
calls `./scripts/desktop/build_desktop.sh` with these flags for its Windows NSIS, macOS
`.app`, and Linux `.deb` bundle steps so Tauri build orchestration lives in one script. Python helpers
(`build_sidecar.py`, `generate_distribution_config.py`, `tauri_sidecar_hook.py`)
and the Rust launcher sources stay in `scripts/`; the workflows and the shell
scripts call them rather than reimplementing them. The one exception is the
Windows launcher check in `desktop.yml`, which still calls `rustc` directly to
typecheck and test the `cfg(windows)` arms (it builds with `--test`, which
`build_sidecar.py` does not do). The bootstrap manifest has a single copy,
`contracts/bootstrap-assets.json`; the wheel packages it from there.

## First-run assets

Home shows a Setup card ("Get ShareCut ready") when FFmpeg or Whisper is missing:

- `GET /api/bootstrap/status` (includes the `whisper_models` catalog, the ordered `models` records and `tools.ffmpeg`, whose `version_problem` is always `null` for the bundle)
- `DELETE /api/bootstrap/models/{id}` (`?whisper_model=` for one Whisper size) removes what Studio downloaded → `{ok, freed_bytes, model}`; 409 while a download or job runs.
- `POST /api/bootstrap/run` with `whisper_model` → `{job, adopted}` and SSE `GET /api/bootstrap/events`; a repeat of a request the live job covers joins it, any other is a 409 `bootstrap_job_running`. A Whisper-only request for a size outside the six catalog sizes is a 400 `bootstrap_whisper_unsupported_size`; in a bundle (Get ready) Whisper is dropped from the job and the rest still download. Job snapshots carry `download` and `failure` ([setup.md](setup.md#bootstrap-cache-downloads-podcast-bootstrap))

Default speech model is **large-v3-turbo**. Users can pick a smaller size in the Models sheet or via `./install.sh --whisper-model` / `podcast bootstrap --whisper-model`.

First run checks the bundled FFmpeg pair and downloads Whisper, with the recommended RNNoise, word aligner and speaker model offered by Get ready.

The desktop sidecar includes the locked AAF writer for editable session export in Deliver. The freeze verifies that the writer imports. Linux and macOS supply the required atomic directory publication.

**Open project:** Home's **Open other…** calls `POST /api/project/pick` on the Python sidecar (OS dialog), the same API as a system browser on `http://127.0.0.1:8765`, and Mod+O opens Home. A path field replaces the dialog when no dialog tool is available. A device with no folder picker (`host.folder_picker` false in `GET /api/bootstrap/status`, the iOS app) shows neither Open other nor Find, ignores Mod+O, and tells the person to remove a moved card. The desktop `tauri-plugin-dialog` is reserved for native close confirmation; it is not used as a project picker.

**Open a project file from the system:** a `.sharecut` path reaches the app from the command line at launch, from a second launch while the app runs (the single-instance callback, which always focuses the window first), and from macOS `RunEvent::Opened` (`file:` URLs only). `gui/desktop/src-tauri/src/project_file.rs` filters it: no flags, `file:` command-line URLs (such as Linux `%u` `file:///...` or `file://localhost/...`, case-insensitive scheme) decode through `project_file_from_file_url` while remote-host `file://server/...` and other URL schemes are refused, no `..` components, no control characters or non-UTF-8, no network paths (`\\server\...`, `//server/...`, `file://localhost//server/...`, or `\\?\UNC\...`, checked in both raw arg parsing and `validated_project_file`, while local `\\?\C:\...` verbatim disk paths are allowed), a relative path resolves against the launching process's directory, and the target must be a regular file (after following symlinks) whose extension is `.sharecut`. One slot (`ProjectFileSlot`) in `gui/desktop/src-tauri/src/main.rs` keeps the latest path while the engine page is not ready; `take_for_navigation` hands over the pending path as `#open-project=<percent-encoded path>` (out of requests to the engine) and keeps the slot not-ready. `on_page_load` on `"main"` handles both phases without any Tauri IPC from the loopback page: `PageLoadEvent::Started` calls `mark_navigating` so opens arriving mid-navigation buffer instead of targeting an outgoing page, and `PageLoadEvent::Finished` checks `engine::is_engine_page_url` (ignoring splash origins and unknown/zero ports), calls `on_page_finished` (`mark_ready_and_take`), drops the slot lock, and evaluates `open_project_script` to push any buffered path onto `window.__sharecutOpenQueue` and fire `sharecut:open-project-file`. When the React host (`OpenProjectFileHost`) mounts, it reads and clears the fragment, registers `project.open`, drains `window.__sharecutOpenQueue`, and listens for `sharecut:open-project-file` — so buffered opens arrive whether `PageLoadEvent::Finished` fires before or after React mounts. While the page is ready, `forward_project_file` pushes onto `window.__sharecutOpenQueue` and fires `sharecut:open-project-file`. `projectMedia.ts` serializes `project.open` with strict latest-wins semantics: while an open is in flight, a distinct path replaces the single queued slot (`A -> B -> A` clears `B` so in-flight `A` wins; requesting the currently open episode `X` while `A` is in flight queues `X` so `A` does not navigate and `X` re-pins the server before announcing `"Episode already open"`), empty picker repeats are ignored, superseded picker outcomes and open errors stay silent, and if a superseded open moved the server's `served_project` pin and the chain ends without navigating, Studio re-pins the displayed local episode (or calls `closeEpisodeProject` when Home is displayed). When idle, requesting the currently open episode path (or a path the engine resolves to it) skips navigation and announces `"Episode already open"`. The OS filter admits only a `.sharecut` extension; the engine accepts a file named `episode.sharecut`, and it also adopts the retired entry file name as `episode.sharecut`. A renamed copy says `Open failed: ...` in the status line. File paths never reach `shell().open`, and the deep-link plugin ignores `file:` URLs. The extension is spelled once in Python (`PROJECT_FILE_EXTENSION` in `util/project_file_extension.py`, which has no dependencies so the config generator can import it) and once in `project_file.rs`; a test compares the two and the overlay.

## Closing while recording

While a host or guest full-quality recording is active or finalizing, the web client
writes `sc_close_guard=host|guest` into its loopback URL. The native Tauri host
reads that marker during `CloseRequested` and `ExitRequested`, prevents the
request synchronously, and displays a role-aware native confirmation dialog.
Host Start arms the marker synchronously before its HTTP request, covering a
server transition that precedes the response. If both Start and its status
check have an uncertain outcome, the guard stays armed until a subsequent
recording command verifies the room state. A newer snapshot timestamp alone
cannot prove that the Start request has finished.
After confirmation it calls `WebviewWindow.destroy()` and exits the app; a
cancel keeps the window and recording open. An unreadable, malformed, or
duplicated marker is treated conservatively and still requires confirmation.
The marker survives a WebView reload until a room snapshot confirms it is safe
to clear, and a failed full-quality recording finalization leaves confirmation armed.
If the microphone disappears as Stop arrives, the guard remains armed until
the local WAV and metadata flush completes. If the main WebView handle is
unavailable, native close and exit requests are blocked conservatively.
An unguarded window close routes through app exit while its WebView is still
available for a final guard check. Guest producers and guests who declined
recording do not receive a full-quality recording warning from room state alone.
A successful retry clears a current full-quality recording finalization warning; an older
session's failed disposal stays armed because a new session cannot repair its
WAV. New/Open project navigation is blocked while the marker is armed (and, in a plain browser tab, which gets no marker, while that tab reports the same recording risk in page memory), and
Home does not clear a marker carried from a recording room. The sidecar starts unpinned, so the first window shows Home; once a project is open, reloading `/` returns to it (the pinned-root redirect keeps `sc_close_guard`), and only Studio New project unpins. If a
confirmed native destroy fails, a dialog explains that the room remains open
and offers a retry through the normal Quit control.
On macOS the app menu mirrors Tauri's default items but replaces its native
Quit item with a `Cmd+Q` menu command that calls `AppHandle::exit(0)`, so
the app menu and Cmd+Q take the `ExitRequested` confirmation path. Dock Quit
and OS shutdown can bypass the app menu; they remain best-effort paths.

The loopback page receives no Tauri plugin capability, performs no native IPC,
and never gets permission to destroy a window. `tauri-plugin-dialog` is used
only by Rust for the confirmation dialog. Do not widen
`capabilities/default.json` or add `remote.urls` to support this guard.

Pinned bootstrap assets, when a distributor elects to mirror them, are described
by [`contracts/bootstrap-assets.json`](../contracts/bootstrap-assets.json). Every
Hugging Face row in that manifest is commit-pinned (no unpinned `"main"` rows),
and third-party model and library licenses are summarized in
[`THIRD_PARTY_NOTICES`](../THIRD_PARTY_NOTICES). The
manifest lists only assets a consumer build requires, plus the recommended
speaker model, which carries an `owner_path` on the owner CDN instead of a host:
official builds embed the CDN origin at build time (see
[Owner CDN base](#owner-cdn-base)), so they download it with no mirror (a mirror
copy is optional) and a source build has no default; the recommended word
aligner is intentionally absent and downloads from its upstream pin via
`podcast bootstrap --component word-aligner`; Studio's Get ready card and Pipeline tab
also download `word-aligner` through `/api/bootstrap/run`.

## Owner CDN base

The speaker model and the prebuilt FFmpeg archives are served from the owner CDN
(`cdn.sharecut.studio`), a documented first-party exception. Their contracts hold relative
paths and sha256 pins only. The origin is a build-time default: it comes from
`PODCAST_OWNER_CDN_BASE`, which `scripts/build_sidecar.py` records with
`scripts/owner_cdn.py write` in the gitignored `contracts/owner-cdn.json` just before the
frozen wheel is installed. A source or fork build has no base unless it sets one, and
`docs/setup.md#speaker-model` and `#acquire-the-pinned-ffmpeg-pair` say how.

An official release build sets `PODCAST_OWNER_CDN_BASE` (from the repository variable
`SHARECUT_OWNER_CDN_BASE`) and `PODCAST_REQUIRE_OWNER_CDN=1`; with the latter the build
fails, naming the missing base, instead of shipping a sidecar whose speaker download
cannot work. The CI steps that run `scripts/ffmpeg_payload.py` pass the same variable.
No Rust or distribution-profile field is involved.

## Platforms

| OS | Bundle | WebView |
|----|--------|---------|
| macOS | `.app` / `.dmg` | WKWebView |
| Windows | `.msi` / NSIS | WebView2 |
| Linux | AppImage / `.deb` | WebKitGTK |

The Python sidecar and bundled `ffmpeg` CLI are **desktop-only**. A later native
iOS/Android app is not an `externalBin` port — in-process libav, same React UI.
Deferred path and interim constraints: [cross-platform-byok.md](cross-platform-byok.md).

<a id="ios-app-3810"></a>
**iOS app (#3810, stage 1).** `make ios-sim` builds the Simulator app and launches it. It
needs `make ios-ffmpeg-sim` and `make ios-whisper-sim` first (the second needs `cmake`, for example from Homebrew); with the FFmpeg framework linked and its backend installed at engine start the audio tools report
installed (linked without the backend they read missing with their own sentence), and an app built without it shows the Audio tools card as missing, and its model rows
read "ShareCut can't process audio on this device yet." Once the backend is installed, only the noise-reduction model (RNNoise, which runs through FFmpeg) can be offered: the word aligner and speaker model are ONNX models and the phone has no onnxruntime, so they stay unsupported with their own sentence, "ShareCut can't time words or tell speakers apart on this device yet." (the same sentence also covers a host that can process audio but not transcribe). RNNoise is offered only once the in-process FFmpeg backend is installed, not merely linked. Whisper is unsupported ("ShareCut can't transcribe audio on this device yet.") until `Whisper.framework` is linked and the engine start has installed its backend (`_install_whisper_backend`, beside the FFmpeg install); after that the phone transcribes in-process through whisper.cpp (the iPhone row's `transcription` is `whisper_cpp`) and the Whisper row leaves `unsupported`: it then offers the two whisper.cpp model files ([transcribe-backends.md](transcribe-backends.md#iphone-models)), not the faster-whisper sizes. Its words take whisper.cpp's token times, with subword tokens merged into words, and no word aligner re-times them. The app is the `sharecut` lib (a `staticlib`) with Python.xcframework, FFmpeg.xcframework and Whisper.xcframework linked
into it; there is no sidecar process.

- **Build.** `scripts/ios/ios_sim.sh run` first ensures the payload (`build_payload.py --ensure`;
  the generated Xcode project needs `ios-payload/` at init), checks that
  `ios-payload/FFmpeg.xcframework` and `ios-payload/Whisper.xcframework` have a Simulator slice
  (`ffmpeg_framework.py check --sdk iphonesimulator` and the same with `--framework whisper`; run
  `make ios-ffmpeg-sim` or `make ios-whisper-sim` once if it stops there), then runs `tauri ios init`, then
  `tauri ios build --target aarch64-sim --debug`; `launch` and `proof` take the product of this
  checkout's own generated Xcode project (`xcodebuild -showBuildSettings`), never the newest
  `sharecut-*` DerivedData folder, which can belong to another worktree. The overlay
  `src-tauri/tauri.ios.conf.json` drops the sidecar
  `externalBin` and `resources`, sets the minimum iOS version to 17.0 and points
  `bundle.iOS.template` at `src-tauri/ios/project.yml` (tauri-cli's XcodeGen template plus the
  Python.xcframework dependency, the payload folder, `ENABLE_USER_SCRIPT_SANDBOXING: NO`, the
  `install_python` phase that turns every binary module into its own framework, and the
  Info.plist keys `UIFileSharingEnabled`, `LSSupportsOpeningDocumentsInPlace`,
  `NSAllowsLocalNetworking`, `CFBundleDocumentTypes` and `UTExportedTypeDeclarations`; the last two
  declare the exported types `studio.sharecut.bundle.segment` and `studio.sharecut.bundle.kit`
  for `.sharecutseg` and `.sharecutkit`). Both are zip archives, and each carries its own
  `application/vnd.sharecut.*+zip` MIME type, which Studio also sends when it exports one
  (`SEGMENT_FILE_TYPE` and `KIT_FILE_TYPE` in `gui/routes/bundle_files.py` and in the web's
  `classifyBundle.ts`; `tests/test_ios_template.py` checks both copies against the
  declaration), so a shared file names its kind as well as its extension. The declaration is what lets Files, Mail and AirDrop offer
  ShareCut; `.zip` is not claimed. The document type's role is Viewer (the app only reads and
  copies) with rank Owner. `tests/test_ios_template.py` pins the entries the engine needs. Mail and
  AirDrop copies can land in `Documents/Inbox` and are not swept yet (a known follow-up).
  `gen/` is regenerated each run and stays untracked. No team ID, certificate or profile is in
  the repo: the Simulator build takes the placeholder team `AAAAAAAAAA` from
  `APPLE_DEVELOPMENT_TEAM`.
- **Payload.** `scripts/ios/build_payload.py --ensure|--rebuild|--plan --sdk
  iphonesimulator|iphoneos` writes `src-tauri/ios-payload/` (untracked): the
  `Python.xcframework`, `app_packages` and a `manifest.json` whose input-only digest makes
  `--ensure` a no-op when nothing changed. The script puts the rustup toolchain ahead of other
  `rustc`s itself and stops with one sentence when rustup or the SDK's Rust target is missing;
  `--toolchain-bin` prints that directory for `ios_sim.sh`. `tauri.ios.conf.json` runs `--ensure`
  again before `ios build`, so a hand-run `tauri ios build` never ships without a payload. Pins live in `contracts/ios-runtime.json`: the
  Python-Apple-support release (https url and sha256), the BeeWare numpy wheel per SDK (sha256), the
  pydantic-core cross-build (maturin `--locked`, versions recorded in the manifest) and a pure
  copy of PyYAML's `yaml` package. Every other version and hash comes from `uv.lock` through
  `uv export`, with markers evaluated against a complete iOS marker environment. Each package
  lands in exactly one class (pure wheel, BeeWare wheel, cross-build, pure source, excluded) or
  the script fails, as it does for a contract row the lock no longer needs. The engine goes in
  as the real wheel (`uv build --wheel`). The payload drops `mcp` and `boto3` and the packages
  only they need (rpds-py, botocore and others), and also `cryptography` and `cffi`, which the
  engine requires only off iOS (guest inbox pickup): host MCP is off on iOS and
  `tests/test_ios_boot_imports.py` boots the engine and creates a project with those modules
  unimportable. It keeps `numpy`, `pydantic-core` and PyYAML as the only non-wheel packages.
  It must keep `certifi`: the embedded Python has no OpenSSL trust roots, and model downloads
  verify against `certifi/cacert.pem` (`asset_sources.https_context`). The build fails when
  certifi is missing or excluded, or when the staged PEM is absent, unreadable or holds fewer
  than 50 certificates; the release's `trust store` check repeats that on the `.app`
  ([gui-mobile.md](gui-mobile.md#iphone-model-downloads-trust-roots-and-the-failure-cause-4195)).
  Nothing about the build machine ships: the cross-build remaps the home, cache, cargo and
  source directories out of the compiled code (the flags are part of the cache key), the
  binary's debug map and install name are rewritten, SBOMs are dropped, and every build and
  `--ensure` scans the whole payload for the home directory, the user name as a path segment and
  the cache directory. A hit fails the build; the manifest's `private_path_scan` records
  `clean` and `files_scanned`.
  The two cached artifacts the script makes itself, the unpacked `Python.xcframework` and the
  cross-built wheel, each have a sha256 recorded beside them and are rebuilt when it no longer
  matches.
- **FFmpeg framework.** `make ios-ffmpeg-device` and `make ios-ffmpeg-sim` run
  `build_ffmpeg.sh` and then `scripts/ios/ffmpeg_framework.py assemble`. The build
  script requires valid option lists for LAME, Opus, FFmpeg and the iOS-only FFmpeg options
  (`ios_ffmpeg_configure`: no network and only the `file`, `pipe` and `fd` protocols; the desktop
  build does not read it) in `contracts/ffmpeg-build.json` before it runs any configure step.
  It refuses two inputs early: a source archive sha256 pin that is not 64 lowercase hex digits
  stops before the download, and a repo, SDK or clang path containing whitespace stops before
  configure, naming the variable. It
  reuses the LAME and Opus prefix only while a stamp of their inputs (pin, options, compiler,
  forced headers) matches, and logs `reusing` or `building` for each. The assemble builds
  `src-tauri/ios-payload/FFmpeg.xcframework` (untracked) from whichever of
  `ios-ffmpeg/out/{device,sim}/FFmpeg.framework` exist. It copies each framework to a staging
  folder, adds the framework's own `PrivacyInfo.xcprivacy`
  (`gui/desktop/src-tauri/ios/ffmpeg/PrivacyInfo.xcprivacy`; its categories and reason codes are
  copied from the app manifest, not read from the framework's imports, and are unconfirmed like
  `contracts/ios-privacy.json`), runs `xcodebuild -create-xcframework`
  and swaps the result in with two renames, so an xcodebuild failure or a failed final rename keeps
  the previous xcframework. An interruption between the renames leaves the payload without
  `FFmpeg.xcframework` until `make ios-ffmpeg-device` or `make ios-ffmpeg-sim` runs again; the old
  copy stays hidden as `.FFmpeg.xcframework.old.<pid>`. The assemble holds an exclusive `flock` on
  `ios-payload/.native-frameworks.lock`, shared with the Whisper assemble, so `make -j ios-ffmpeg`
  runs the two assembles one after the other, never together. A device-only
  assemble drops the Simulator slice until `make ios-ffmpeg-sim` runs again. A slice counts as
  built only when its binary and its `Info.plist` are both there (the build scripts write
  `Info.plist` last), so a build that stopped part way is left out like one never built, and
  `check` fails a slice without its `Info.plist`. `ffmpeg_framework.py
  check --sdk iphoneos|iphonesimulator` finds the slice through the xcframework's `Info.plist`
  (slice names are never guessed) and is what the template's "Check FFmpeg framework" pre-build
  phase and `ios_sim.sh` call: a missing slice stops the build with the `make` target to run,
  before the Rust build starts.
- **Whisper framework.** See [Building and embedding Whisper.framework](#ios-native-whisper-framework).
- **Release build hygiene.** A release build of the Rust library carried 1364 strings naming
  the build machine's home directory (1303 cargo registry paths in tokio's panic locations, 61
  Swift build paths). The template's "Build Rust Code" phase evals `scripts/ios/private_paths.py
  rust-env` when `CONFIGURATION` is `release`: `--remap-path-prefix` for the home, build cache,
  cargo home and repository (appended to any `RUSTFLAGS` already set), and cargo's
  `CARGO_PROFILE_RELEASE_DEBUG=0` and `CARGO_PROFILE_RELEASE_STRIP=symbols` as environment, so the
  `[profile.release]` that desktop builds share is untouched. The phase is where it must live:
  Xcode hands a script phase only its own build settings, never the caller's `RUSTFLAGS`
  (measured). This supersedes the stage 2 spec line that put the remap flags only in
  `CARGO_TARGET_AARCH64_APPLE_IOS_RUSTFLAGS`; the release tool does not set that variable. A debug
  or Simulator build skips the block (`CONFIGURATION` is `debug`) and is unchanged. 94
  strings remain in the static library, all DWARF written by Swift for tauri's own `ios-api`
  package (33 cargo registry paths, 61 build-directory paths); rustc's remap cannot reach them and
  the final link drops them. `python3 scripts/ios/private_paths.py scan <app-or-ipa>...` runs the
  payload's own scanner (the same module, `scripts/ios/private_paths.py`) over an `.app` folder
  or an unpacked `.ipa` and fails on any hit; an unsigned device build (`tauri ios build --target
  aarch64 --no-sign`) scans clean at 0 of 6099 files. The `dSYM` Xcode writes beside the archive
  still names the machine and is not part of the app or the `.ipa`; never ship it. With no
  signing identity the `install_python` phase signs the frameworks it makes ad hoc, because
  `codesign` refuses an empty identity.
- **Nested framework plists (#3955).** BeeWare's `install_dylib` gives every module framework an
  application Info.plist (`CFBundlePackageType` `APPL`, minimum OS 13.0, identifiers such as
  `studio.sharecut.app.numpy.random.-pcg64`), so `altool` read each one as a second app and
  rejected the upload. After `install_python`, the same phase runs `scripts/ios/framework_plists.py
  fix`, which makes each such plist `FMWK`, repairs a malformed identifier (a segment starting
  with `-` gets a `p`), aligns the minimum OS to 17.0 (only where it changed the packaging type), and the phase re-signs every framework `fix` rewrote plus each generated one, when its signature no longer verifies, so a failed earlier build cannot leave a stale seal.
  `fix` creates a missing plist from the executable, validates every framework before writing anything (all or nothing), then writes each plist on its own, so a run that dies partway leaves some frameworks fixed and is repaired by rerunning (`fix` is idempotent; it also removes a stale `.Info.plist.*.tmp` left by a killed write, and `check_layout` reports one), refuses a symlinked framework or plist, and writes each plist atomically (temporary file, then rename).
  A framework that already has a valid `FMWK` plist, `Python.framework` included, is untouched and keeps its `MinimumOSVersion` 13.0.
  `list`, `fix` and `check` refuse a control character (any Unicode C* category, or a line or paragraph separator) in any component of a framework's path inside the app (a newline could split a line in the build phase loop). `check_layout` runs the same `check`, so the release build and the upload both fail on a
  nested plist that is not `FMWK`, malformed, duplicated or equal to the app's identifier. The
  phase needs `python3` on the build machine in every configuration.
  `check_layout` flags a symlinked `Info.plist` wherever it sits, and also denies by default any other `Info.plist`: only the app root, `Frameworks/<name>.framework/`, and a compiled storyboard (`<name>.storyboardc/` at the app root or inside an `*.lproj` directory) may hold one.
- **Store metadata and privacy.** The template's Info.plist sets `ITSAppUsesNonExemptEncryption`
  to `false`; the name under the icon is the build's `productName` (the release tool sets it from
  the profile's `short_name`) (owner declaration, 2026-11-14: the
  app uses only the system and Python TLS stacks for HTTPS and ships no other cryptography). The
  minimum iOS version is 17.0 (the overlay). `src-tauri/ios/PrivacyInfo.xcprivacy` is the
  app-level privacy manifest: no tracking, no collected data, and three required-reason API
  categories, each found by `nm -u` over every Mach-O file of an unsigned device release `.app`
  (90 files): file timestamp (`stat`, `fstat`, `lstat`, `fstatat` in the app executable, Python
  and the extension modules; reason `C617.1`, the app reads timestamps only inside its own
  container), system boot time (`mach_absolute_time` in Python, behind `time.monotonic`; `35F9.1`,
  elapsed time between events) and disk space (`statfs`, `fstatfs` in Python, behind `os.statvfs`;
  `E174.1`). No UserDefaults or active-keyboard symbol is present. Neither Python.xcframework nor
  any wheel ships its own `.xcprivacy`, so none is moved into a framework. The reason codes were
  written from memory; `contracts/ios-privacy.json` records that they are not confirmed against
  Apple's page (it would not load as text), so validate and Apple's processing mail are the check.
  The desktop `Info.plist`'s `NSMicrophoneUsageDescription` and `NSCameraUsageDescription` are
  merged into the iOS app by tauri and ship: an unused usage string is harmless, and recording
  arrives in a later stage.
- **Lifecycle.** `src/lifecycle.rs` is a pure reducer (`Starting`, `Serving`, `Rechecking`,
  `Failed`; events `Bound`, `Healthy`, `Unhealthy` (both carry the probe's generation, and a
  result older than the current recheck is ignored), `StartFailed`, `NavigationFailed`, `Tick`,
  `Resumed`, `RetryRequested`; effects `ProbeHealth`, `Navigate`, `ShowFailure`, `StartEngine`) with a total
  table test. `src/ios/` wires it up: the interpreter environment and boot token are set before
  any thread exists, `podcast_mcp.gui.embedded_boot.boot_line()` runs on its own thread, the
  first navigation is `/api/session/exchange` (the single-use code; never logged), and
  `WindowEvent::Resumed` rechecks health on the same port. A served engine is never restarted:
  if it stops answering the splash says to reopen the app. A start that failed shows its
  sentence on the splash with a Try again link, and an engine that finishes starting after the
  deadline still serves. The host allows navigation to the engine's port when it applies
  `Navigate`, and a navigation that cannot be made fails the start instead of leaving the splash
  on Starting.
- **Layout.** `src/ios/webview.rs` sets the WebView's scroll view to
  `contentInsetAdjustmentBehavior = never`. WKWebView's default lays the page out in the screen
  minus the status bar and home indicator (759 of 852 points on an iPhone 15 Pro) while it paints
  from the top edge, which left an empty band at the bottom. With `never` the Studio fills the
  screen and pads itself with `env(safe-area-inset-*)`. The proof checks that the last screen row
  is the colour of the first.
- **Start time.** Measured on the Simulator, the engine reports Serving 4.5 to 5.5 seconds after
  launch on a quiet Mac, 20.7 seconds once while other work loaded it, and the earlier prototype
  saw about 40 seconds. The reducer's start deadline is 120 seconds (`START_DEADLINE`), a
  generous multiple of the worst measurement; a start that passes it shows the retryable failure.
  A recheck after returning to the foreground has 20 seconds (`RECHECK_DEADLINE`); the prototype's
  listener answered again about 5 seconds after the return.
- **Not there yet.** Transcription, recording, Universal Links and CI signing. Audio tools run in-process through `FFmpeg.framework`; in a build where that framework is not linked, status reports the tools `missing` and every model `unsupported` with one sentence. A signed build in TestFlight is the release tool below; a run on a device is the owner's. Home's Import audio and Record are refused while audio tools are unavailable, so a build without the framework cannot make a project in the UI. Projects live in the app's Documents folder and show in the Files app. Recent entries are stored relative to it ([persistence.md](persistence.md)).
- **Request audit (debug builds only).** `podcast_mcp.gui.request_audit` appends one JSON line per
  HTTP response and WebSocket outcome to `Library/Logs/ShareCut/request-audit.jsonl`: the method,
  the path without its query string and with any share-link token replaced by `<share-token>`, the status and whether the query was empty. It never reads a
  query string, header, cookie or body, so the exchange code cannot reach it. It runs only when
  `PODCAST_ENGINE_DEBUG_BUILD` and `PODCAST_ENGINE_REQUEST_AUDIT` are both `1`: the Rust host
  clears both in every build and sets them only under `cfg!(debug_assertions)`
  (`ios_engine_environment`), and Python ignores the request without the marker.
- **Received files.** The iOS app takes `.sharecutseg`, `.sharecutkit` and `.zip` files from `RunEvent::Opened`
  (`file:` URLs only; `project.yml` declares the two own extensions as one document type, Viewer with rank Owner, which is what lets Files, Mail and AirDrop offer ShareCut for them). `BUNDLE_EXTENSIONS` and `bundle_from_file_url` still accept a `.zip` if iOS ever hands one over, but `project.yml` claims only the two own types, so Open in never offers ShareCut for a plain `.zip`. The Import button is a page-side file input that never touches the inbox route. `src/open_bundle.rs` holds the
  logic and compiles off-device. `src/ios/mod.rs` runs the copy on its own thread inside
  `startAccessingSecurityScopedResource` (`src/ios/scope.rs`) and refuses a symlink, a non-file or more than
  1 GiB. The copy goes to `<temporary directory>/sharecut-inbox/<uuid>/<sanitised name>`, and the host removes entries over an hour old at launch. The
  host exports that folder as `PODCAST_IOS_INBOX_DIR` (`ios_engine_environment`). A slot (`BundleSlot`) keeps what arrives before the engine page
  has loaded and replays it when the page finishes loading; the host then pushes `{id, name, size}` onto
  `window.__sharecutOpenBundleQueue` and fires `sharecut:open-bundle`. The slot also remembers what it gave a page (the newest 16), and when the page loads again (a reload or an engine restart) it offers each of those again, oldest first, while its `<uuid>` folder is under an hour old and still holds exactly the one regular file the route serves (`in_inbox`), so a file the page had not yet handed to an import sheet is not lost; the page drops that folder once it hands the file over or refuses it. Only files handed out in this run come back: copies left from before a relaunch wait for the launch sweep. On the page, a file it took from the queue but has not finished with is kept in a list outside the component (`desktop/openBundleQueue.ts`, read with `waitingOpenBundles`), so if `OpenBundleHost` unmounts and mounts again (guest mode flipping at runtime) it reads that file again by id and offers it; a file already handed over or refused leaves the list and is not offered again. The page (`OpenBundleHost`, [gui-mobile.md](gui-mobile.md)) reads the bytes with
  `GET /api/import/inbox/{id}` and removes the copy with `DELETE` once any hold clears and the file is handed to `choose()` (not while held), or when the file is refused (over 256 MiB) or fails with a permanent non-404 4xx refusal (transient failures — network errors, timeouts, 408, 429, 5xx — and 404 send no `DELETE`, leaving the copy until retried or swept on age), both host-only (a relayed request gets 403), `Cache-Control: no-store`, and 404 when the id is not a version-4 uuid, the entry is gone or the variable is unset. The route
  serves the one regular file in the entry; the staged import re-validates it.
- **Proof.** `make ios-sim-proof` launches the app and asserts what it can from the Mac, reading
  the audit for the exchange (answered 200 once; made-up codes get 403 and no cookie), the page's
  socket, event stream and media requests; the Home screen and project checks are made in the
  Simulator UI ([testing.md § iOS Simulator lane](testing.md#ios-simulator-lane)).
  `results.json` is `{"schema": 2, "device", "assertions": {key: {"status", "gap", ...}}}`; `status`
  is `observed`, `partly_observed` (`gap` names what the script cannot see), `not_observed` (not
  driven from here) or `failed`, and only `failed` makes the run exit non-zero. The audit shows
  the page's socket and event-stream URLs carry non-secret parameters (project path, client ids,
  job id), so `query_empty` is false for them; that no token is in them rests on the engine
  accepting only the session cookie on this host (`tests/test_gui_embedded_session.py`).
- **Where share links live.** The share registry and the share identity store sit under
  `Library/Application Support/ShareCut/state`, never in Documents (the Files-visible folder), and
  the registry names a project relative to the container so links survive a reinstall that moves
  it ([persistence.md](persistence.md#decision-share-tokens-stay-in-private-storage)). Assertion 8
  of the proof reads the container from the Mac: Documents holds no registry, identity store or
  relay config and no sqlite file with an `active_shares` table, and the registry file is mode
  0600 in a 0700 directory. It is `partly_observed` until the engine has opened the registry.

<a id="ios-native-ffmpeg-abi"></a>
**iOS native FFmpeg ABI (#3974, stage 3 slice 6a).** `src/podcast_mcp/util/native_ffmpeg.py`
holds `NativeFFmpegBackend`, the `InProcessBackend` that runs `in-process:ffmpeg` and
`in-process:ffprobe` argv on five C functions the app exports. The portable session core
(`gui/desktop/src-tauri/ios/ffmpeg/sc_ffmpeg_core.c`) and the FFmpeg glue are in tree; the iOS row uses the backend, `gui/embedded.py` installs it at engine start when the
library is linked, and `bundle_checks.check_ffmpeg_framework` checks that the framework exports
exactly the five functions. The Whisper backend has its own framework and its own check (see
[iOS native whisper ABI](#ios-native-whisper-abi)).

The [in-process FFmpeg tests](../tests/test_ffmpeg_engine_in_process.py) replay the
shared engine cases with a fake backend installed on the iOS host row. An unexpected
skip or subprocess call fails the suite. Annotate a source test with
`@desktop_ffmpeg("reason")` only when it needs real encoded output or desktop
executable resolution. Ordinary command and stream tests use local fake inputs.
Device smoke testing verifies the compiled framework.

```c
int      sc_ffmpeg_abi_version(void);   /* must return 2 */
const char *sc_ffmpeg_build_id(void);   /* static, never NULL, [A-Za-z0-9._+-]{1,128} */
int64_t  sc_ffmpeg_start(int argc, const char* const* argv, int in_fd, int out_fd, int err_fd);
int      sc_ffmpeg_wait(int64_t session);
void     sc_ffmpeg_cancel(int64_t session);
```

- **Binding.** ctypes `CDLL(None)` is the standard loader; it only finds the symbols. Python
  rebuilds each prototype with `CFUNCTYPE` from the function's address, so that `start` returns a
  full `int64` and no shared `CDLL` function object has its `restype` or `argtypes` changed. A call
  through a `CDLL` function or a `CFUNCTYPE` prototype releases the GIL, so a blocked `wait` does
  not stop the cancel watcher. The module loads nothing at import. `is_available()` returns `False`
  on a host whose `media_tools` is not `in_process` before any ctypes call; elsewhere it looks the
  five names up in this process (`dlopen(NULL)`) and calls `sc_ffmpeg_abi_version` only. A missing
  symbol or a version other than 2 is unavailable, and nothing is installed. `native_ffmpeg.py`
  expects ABI version 2 and binds `sc_ffmpeg_build_id` as well as the four tool names; the version
  is checked before `sc_ffmpeg_build_id` is bound, so a version 1 core that exports the four tool
  names is reported as a version mismatch, not a missing symbol.
- **Build id.** `sc_ffmpeg_build_id` returns a pointer to a static NUL-terminated string that is
  never freed and never changes for the life of the process; it takes no lock and may be called
  from any thread. The charset is `[A-Za-z0-9._+-]`, 1 to 128 bytes, and it is never NULL. The
  content is the FFmpeg release, `+`, and the first 16 hex of a sha256 over what decides the
  binary: the build script, the glue and core sources, the pinned archives, patches and configure
  options, the platform, and the compiler and SDK versions (`scripts/ios/build_ffmpeg.sh` passes it
  to the core as `-DSC_BUILD_ID`). Two different binaries do not return the same string and a
  rebuild with identical inputs returns the same one. If the build cannot compute it, `unknown` is
  baked in, and a caller must not use that as a cache key.
- **Reading the build id (Python).** `native_ffmpeg.build_id()` refuses `unknown`, NULL, non-ASCII
  text and anything outside the charset or length, and the in-process pair is then unavailable
  with "reports no valid build id". The version is the leading `major.minor.patch` of the id
  (`9.0.2+…` is 9.0.2); an id with no leading version parses to `(0, 0, 0)`. That version must
  pass the same policy as a desktop pair (`contracts/ffmpeg-build.json`: major 9, at least 9.0.2),
  or the pair is unavailable with "names no supported FFmpeg release", so an id with no leading
  version is refused too. The decode and evidence cache key reads the id once and takes its
  version from that same read, and `doctor` reports it as `build_id` only while the pair can run.
- **argv.** `argv[0]` is the tool name, `ffmpeg` or `ffprobe` (Python maps the sentinel). The array
  has `argc` strings and a NULL slot. Native copies every string before `start` returns.
- **Sessions.** `start` returns an id >= 1 (never reused in a process) or `-errno`, and leaves no
  dup behind on failure. It returns `-errno` from the `open`, `F_DUPFD` or `fdopen` that creates the
  discard stream (typically `-EMFILE`) and retries on every start until that stream exists. At most
  16 sessions wait in the queue (the running one is not counted): a further `start` returns
  `-EAGAIN`. `start` registers the session and returns; it never waits for the tool (it holds the
  core mutex only briefly), because the bridge starts its cancel watcher only after `start` returns.
  Sessions run one at a time in start order. All five functions may be called from any thread,
  exactly one `wait` per id succeeds (a second returns `-ESRCH`), and `cancel` may run at any time,
  during or after `wait`. `wait` returns an exit code in 0..255 or `-errno` (`-ESRCH` for an unknown
  or already-waited id). `cancel` is idempotent and a no-op for an unknown id. It asks the session
  to stop, closes the session's original dups of the caller's in, out and err fds, and returns
  without waiting for the tool. `cancel` of a queued session removes it from the queue, so its
  `wait` returns 255 and the tool never runs; a rejected session cancelled while queued returns 255
  too, because cancel wins. A cancelled running ffmpeg session returns the tool's own code (it may
  be 0), not 255, and a code outside 0..255 becomes `1`. Python reports `-9` for a cancelled
  session in all three cases. From that moment the session's stdout and stderr streams (`sc_out()`,
  `sc_err()`) are redirected to a discard stream, so no new output reaches the caller. The streams
  the worker already holds stay open until the tool returns. For a running session `cancel` also
  sends `SIGUSR2` once to the worker thread, which unblocks `SIGUSR2` in its own signal mask at
  start. A running session rejected by the argv policy is the exception: cancelling it sets no
  latch, redirects nothing and sends no `SIGUSR2`, and it still reports `1`. The core installs a
  no-op `SIGUSR2` handler without `SA_RESTART` at the first `start`. The handler is process-wide,
  so the host must not use `SIGUSR2` for anything else, and a host thread that receives it sees
  `EINTR` from interruptible calls. The signal makes a `read(2)` or `write(2)` blocked on a pipe on
  the worker
  thread fail with `EINTR`, and libav's retry loop then checks the interrupt latch and returns. The
  kick is best effort only. It reaches the worker thread alone: real ffmpeg runs demux and mux I/O
  on its own scheduler threads, so a read blocked there is not woken by the kick. The kick is sent
  once per cancel and is lost if it lands just before the tool enters the blocking call, and a tool
  blocked in something other than a pipe read or write is not woken. On the Simulator, ffmpeg on a
  blocked `pipe:0` or a long lavfi job returned from `wait` about 1 s after cancel, but ffprobe on
  `pipe:0` that is never written did not return until the caller closed its write end, because
  ffprobe sets no libav interrupt callback and retries the read. Simulator timings are measurements,
  not a guarantee. One rule sets the timing: `cancel` returns at once, and the tool has
  `_KILL_GRACE_SEC` (`process.py`), counted from Python's `kill`, to return from `wait`. If it has
  not, Python reports `-9`, closes the caller's stdin write end and stops waiting, whatever the tool
  is doing; the stdout and stderr read ends stay open. That release is the backstop. It frees only
  the caller's stdin pipe: a demux or mux thread blocked on a stdout or stderr write is not covered
  by any path until the caller reads or the native returns. A write the tool makes through the
  discard stream never blocks. A caller's reader of a pipe sees EOF only when the native's dups are
  closed (when the tool returns) and the caller-side write end is released. `wait` does not release
  a caller's stdin writer: the caller closes it (`communicate` and `__exit__` do), or the backstop
  does. The release never waits on a caller's write or flush that is blocked on a full pipe: such a
  call stays blocked until the native reads or returns. A caller's `close` of the stdin writer
  likewise does not wait for a write in flight (after its own flush): it points the descriptor at
  /dev/null and returns, and the descriptor number is freed only when that write has returned, so a
  write never lands on a reused descriptor. A write started after the close raises `ValueError`, or
  `BrokenPipeError` once the backstop has released the pipe (the broken flag is checked first). A
  native that ignores `cancel` does not hang `run` or `wait` (Python reports `-9` when the backstop
  fires) but a stdout or stderr reader gets no EOF until its session ends (a stdin reader gets it
  from the backstop). Limitations: two overlapping sessions must not be given the same pipe, and a
  thread of a finished session must not call the tool's exit path later. There are no callbacks. A
  NUL in argv is rejected only inside the backend (exit 1, where `subprocess` raises `ValueError`):
  an accepted, fail-closed divergence.
- **Argv policy.** Python passes argv through unchanged except for `argv[0]`; native does every `-`,
  `pipe:N` and `fd:N` rewrite, so a caller passes `-` or `pipe:0/1/2`, never a real descriptor
  number. For `ffmpeg` the core inserts `-nostdin` at `argv[1]`. A bare `-` is mapped by position:
  after `-i` it is the input, after `-progress` the output, and as the last argument it is the
  output for `ffmpeg` and the input for `ffprobe`. `pipe:N` / `fd:N` (N = 0, 1 or 2) in those
  positions are rewritten the same way to a private dup numbered >= 3, never 0..2, and a `-`
  anywhere else is rejected. The last argument is rewritten even right after `-metadata`. Each other
  argument is normalised for scanning: backslashes and quotes are dropped, ASCII is lower-cased,
  runs of `/` collapse to one and `/./` segments are removed. On that copy the core rejects:
  - `-stdin`, `-stdin:<spec>`, `-filter_script[:spec]`, `-filter_complex_script*` and every
    `-/...` option except exactly `-/filter_complex`, whose file operand is scanned like any other
    argument (the render engine emits it for long graphs).
  - a `..` path component (leading, middle or trailing).
  - the text `pattern_type`, `movie=`, `amovie=` or `format_opts`, which stops option strings
    smuggled into a filtergraph.
  - `dev/` or `proc/` at the start of the argument (after an optional `./` and one `/`) or after
    one of `= : , ; [ ] ( ) |` or a space (one optional `/` may sit between that delimiter and
    the directory, and `+` counts as a delimiter only before that `/`), and the text `dev/std`
    or `proc/self`. `/dev/fd/3`, `proc/1/fd/1` and `amovie=dev/fd/3` are rejected; `/srv/x/dev/notes.wav` and
    `/srv/me/mydev/fdr/a.wav` pass.
  - `pipe:`, `fd:` or `file:` at the start of the argument or right after one of
    `= , ; [ ] ( ) | : +` or `/`, but not after a space, `-` or `_` or inside a word (`Gold file: draft.wav`,
    `Sub-file:2.wav`, `profile:1.wav` pass; `amovie=pipe:3`, `[f=wav]pipe:3`, `;file:x` and
    `/pipe:3` do not; `./pipe:3` is a plain relative file and passes).

  The token directly after exactly `-metadata` or `-metadata:<spec>` is scanned only up to its
  first `=`, so titles and albums pass; a token with no `=` is scanned in full, and
  `-metadatax` or `-metadata=v` exempt nothing. A stream that was not provided is rejected too.

  This is hygiene against accidental fd and stdin use for argv built by the app's engines. It is not
  a security boundary against free-form argv: `export` `extra_args` from MCP or the CLI is the one
  free-form route. The host controls it: over MCP, an assistant at agent review `required` is refused them. `unix:` and `tcp:` URLs and global options
  such as `-protocol_whitelist`, `-safe`, `-allowed_extensions` and `-report` are not policed, so
  the glue must never widen ffmpeg's defaults. A blocking read on `fd:N` / `pipe:N` is woken by the
  `SIGUSR2` kick of `cancel` (best effort, see Sessions); the bridge still closes the writer. A
  rejected session still returns a valid id; its `wait` returns `1` after one `sc_ffmpeg: ...` line
  on stderr and the tool never runs, unless it is cancelled while queued, when `wait` returns `255`
  (cancel wins). An exit code outside 0..255 becomes `1`, and `sc_tool_exit` codes are masked with
  `0xff`. `start` returns `-EINVAL` for `argc < 1`, `argc > 4096`, a NULL entry or an `argv[0]` that
  is not `ffmpeg` or `ffprobe`, and `-EBADF` for an fd below -1 (a closed fd >= 0 fails the dup with
  `-EBADF` too). The first `start` sets `SIGPIPE` to ignored for the whole process and leaves it
  that way.
- **File descriptors.** `-1` means none. Native `dup()`s each fd >= 0 before `start` returns and
  closes its dups when the session ends; the caller owns and closes its own fds and native never
  closes them. libav closes the `pipe:N` copy it opens, so at the end of a session native closes a
  copy only if its number still names the same file and no other session holds that number as an
  original or a copy. A dup shares the file offset, so a caller reading a tempfile stderr back must
  `seek(0)` first. `out_fd` and `err_fd` may be the same descriptor: native dups each separately,
  both dups share one file offset, and stdout is buffered while stderr is not, so the order of lines
  between them is not preserved. With `in_fd == -1` ffmpeg still runs; only an argument that names a
  stream that was not provided is rejected. A stream without a usable `fileno()` (or whose `flush()`
  fails) is exit code `1` with one stderr line, and nothing starts.
- **Log level.** `-loglevel` sets only libav's process-global log level; native installs the log
  callback in `sc_glue_reset`. Native resets the level to info and reinstalls the callback at the
  start of each session that is not rejected, so a session's `-loglevel` does not carry into the
  next one, but any other libav use in the process sees the change meanwhile.
- **Errors.** A `start` that returns 0 or less, a `wait` outside 0..255 or an unknown tool is exit code `1` with
  one line on stderr. A native error is never reported as success, and the backend never starts
  a program.
- **Linking.** The app target's existing `settings: base:` block in
  `gui/desktop/src-tauri/ios/project.yml` carries `OTHER_LDFLAGS: ["$(inherited)",
  "-Wl,-export_dynamic"]`. For ld64 that flag keeps the global symbols of the app executable
  itself from being removed by LTO; it does not name the framework's symbols.
  Whether it is what lets `CDLL(None)` find them on a device is not yet proved; that needs a Mac
  (see "Not proved here" below).
  The five `sc_ffmpeg_*` names are not in the app executable. They come from `FFmpeg.framework`,
  which is linked with `-exported_symbols_list` naming exactly those five
  (`scripts/ios/build_ffmpeg.sh`), so the framework exports nothing else: `sc_out`, `sc_err`
  and `sc_tool_exit` are hidden by construction, and `bundle_checks.check_ffmpeg_framework` fails
  on any extra export. Do not add a second `settings:` key to that target: YAML silently keeps
  only the last.
- **FFmpeg framework.** The template links and embeds `ios-payload/FFmpeg.xcframework` with
  `embed: true`, `codeSign: true` and `link: true`, exactly as it does Python, so one dependency
  line serves the device and the Simulator and the framework is a load-time dependency of the
  app. The five symbols are reached through `CDLL(None)`; whether that finds them in a linked
  framework on a device, and whether the flag above is needed for it, is proved on a Mac. The
  framework is arm64 only, so the Simulator target
  excludes `x86_64` (`EXCLUDED_ARCHS[sdk=iphonesimulator*]`, beside the existing device line).
  `ios-payload/Whisper.xcframework` is linked, embedded and signed the same way, on the line after
  FFmpeg's.

<a id="ios-native-whisper-abi"></a>
**iOS native whisper ABI (#4021, stage 3 slice 6c-1).** `src/podcast_mcp/util/native_whisper.py`
holds `NativeWhisperBackend`, the `InProcessBackend` that runs `in-process:whisper-cli` argv on
four C functions the app is to export. It shares its ctypes code with the FFmpeg backend
(`src/podcast_mcp/util/native_abi.py`). The Python seam is what 6c-1 added. The C glue, the build
and the framework are slice 6c-2 (#4024; see [Building and embedding
Whisper.framework](#ios-native-whisper-framework)). A bare Python or host build that does not load
`Whisper.framework` exports no `sc_whisper_` symbol, and the backend is then unavailable. An iOS
build does not get that far: its pre-build check fails when the framework slice is missing.

```c
int      sc_whisper_abi_version(void);   /* must return 1 */
int64_t  sc_whisper_start(int argc, const char* const* argv, int in_fd, int out_fd, int err_fd);
int      sc_whisper_wait(int64_t session);
void     sc_whisper_cancel(int64_t session);
```

- **Slot.** The backend has its own process-wide slot, `process.using_in_process_whisper_backend`,
  separate from the FFmpeg one (`using_in_process_backend`). Installing one does not make the
  other available. The sentinel `in-process:whisper-cli` goes to it, and raises
  `SpawnUnavailableError` on a host whose `media_tools` is not `in_process` or with no backend
  installed. A second install raises `RuntimeError`.
- **Binding.** The same as for FFmpeg: nothing loads at import, `is_available()` returns `False`
  before any ctypes call on a host whose `media_tools` is not `in_process`, and elsewhere it
  looks the four names up with `CDLL(None)` and calls `sc_whisper_abi_version` only. A missing
  symbol or a version other than 1 is unavailable.
- **argv.** `argv[0]` is `whisper-cli` (Python maps the sentinel). The rest are whisper-cli flags
  passed through unchanged, such as `-m`, `-f`, `-ojf`, `-of`, `-np`, `-l` and `-t`. The array
  has `argc` strings and a NULL slot.
  The core accepts only those flags (no positional argument), and refuses `-`, an empty string,
  `@...`, a path that begins with a `dev` or `proc` directory (or has one right after a delimiter such as a space, `=` or `;`) and a `..` component as the value of `-m`, `-f`
  or `-of`, so no accepted path spells fd 0 (the check reads the path text and does not resolve
  symlinks); a refused argv is exit `1` with one `sc_whisper:` line.
- **Sessions.** `start` returns an id >= 1 or `-errno`; `wait` returns an exit code in 0..255 or
  `-errno`; `cancel` is called once by Python when the caller cancels. It is the same code as
  FFmpeg's session core, a separate instance in this framework, so the fd rules (`-1` means no fd),
  the queue and the Errors rule are those of the FFmpeg bullets above: a `start` that returns 0 or
  less, a `wait` outside 0..255 or an unknown tool is exit code `1` with one `whisper: <reason>`
  line on stderr, and a native error is never reported as success. The cancel exit code differs:
  `sc_whisper_core.c` sets `SC_CANCEL_FORCES_255` to 1, so a cancelled running whisper session
  returns `255`, where a cancelled running ffmpeg session returns the tool's own code. Python
  reports `-9` in both cases.
- **Which framework.** The four symbols come from `Whisper.framework`
  (`studio.sharecut.whisper`), a separate framework from `FFmpeg.framework`. It exports exactly
  those four names and nothing else (`bundle_checks.check_whisper_framework` fails on a missing or
  an extra export, so no `whisper_*` or `ggml_*` symbol is visible), and FFmpeg's five symbols are
  not exported from it. The two frameworks are loaded in the same process and each backend finds
  its own names through `CDLL(None)`.
- **Ids and cancel.** Session ids are never reused in a process. `cancel` on a session that has
  already finished is a harmless no-op, and so is one for an unknown id. A second `cancel` on a
  session that is still running is harmless too: the latch is already set, and it only sends the
  worker another `SIGUSR2`. A running session rejected by the argv policy is the exception:
  cancelling it sets no latch and sends no `SIGUSR2`, and it still reports `1`. Cancelling a queued
  session makes `wait` return `255` and the tool never runs, a rejected one included: cancel wins
  over its `1`.
- **Threads.** Python's `run` calls `start` and `wait` for one session from one worker thread and
  forwards a cancel from its watcher thread. The native functions accept any thread, as for FFmpeg,
  and a second `wait` for one id gives `-ESRCH`.
- **Cancel deadline.** After `cancel` the native tool must return from `wait` within
  `_KILL_GRACE_SEC` (`process.py`), counted from Python's `kill`. At that point Python reports `-9`
  and detaches the session, but the native worker is still running the tool: the single worker stays
  busy and the next session waits in the queue behind it. A tool that cannot be interrupted inside
  that time therefore delays every later session, not only its own.
- **Capacity.** At most 16 sessions wait in the queue; a further `start` returns `-EAGAIN`, which
  Python reports as exit `1` with `whisper: sc_whisper_start failed: ...`.
- **argv[0].** `start` returns `-EINVAL` unless `argv[0]` is exactly `whisper-cli` (as for `argc <
  1`, `argc > 4096` or a NULL entry); Python's sentinel mapping always supplies it.
- **NUL bytes.** A NUL byte in any argv string never reaches native code. `run` raises
  `ValueError` before `start`, and the in-process child turns that into exit code `1` with a
  log line and no `whisper:` line on the caller's stderr (a divergence from `subprocess`, which
  raises, and fail-closed).

<a id="ios-native-whisper-framework"></a>
**Building and embedding Whisper.framework (#4024, stage 3 slice 6c-2).** whisper.cpp is built
from a pinned source archive by `scripts/ios/build_whisper.sh device|sim` (pin and checksums in
`contracts/whisper-build.json`, notice in `LICENSES/WHISPER-SOURCE.txt`; the C sources are under
`gui/desktop/src-tauri/ios/whisper/`). The script writes
`gui/desktop/src-tauri/ios-whisper/out/{device,sim}/Whisper.framework` (untracked; its `src/`
and `build/` folders are untracked too), for arm64 and iOS 17.0 or later, with the four exports
above and nothing else.

- **Make targets.** `make ios-whisper-device` and `make ios-whisper-sim` build one slice and then
  run `scripts/ios/ffmpeg_framework.py --framework whisper assemble`, which writes
  `ios-payload/Whisper.xcframework` from whichever slices exist, the same way as for FFmpeg
  (staging folder, `xcodebuild -create-xcframework`, a swap that keeps the previous xcframework on
  failure). `make ios-whisper` builds both, one after the other: the two slices share one extracted source tree, so
  do not run `ios-whisper-device` and `ios-whisper-sim` at the same time. Without `--framework` the script means FFmpeg, so
  every FFmpeg command is unchanged. The one assemble lock, `ios-payload/.native-frameworks.lock`,
  covers both frameworks.
- **Privacy manifest.** Each slice gets
  `gui/desktop/src-tauri/ios/whisper/PrivacyInfo.xcprivacy` as its own
  `PrivacyInfo.xcprivacy`. Its two categories (file timestamp `C617.1`, system boot time
  `35F9.1`) and their reason codes are unconfirmed: they were not read from Apple's page or from
  the built binary's imports, which is said in the manifest and in `contracts/ios-privacy.json`.
  Compare them with `xcrun nm -u` over the built framework before relying on them.
- **Embedding.** The template links, embeds and signs `ios-payload/Whisper.xcframework`
  (`link: true`, because `CDLL(None)` sees only what is loaded at launch). Its pre-build phase
  "Check Whisper framework" runs `ffmpeg_framework.py --framework whisper check --sdk
  "$PLATFORM_NAME"` right after FFmpeg's guard, and `ios_sim.sh build` runs the same check before
  `tauri ios init`; a missing slice stops the build and names `make ios-whisper-device` or
  `make ios-whisper-sim`.
- **Release.** The release plan builds and assembles Whisper (`build_whisper.sh device`, then
  `ffmpeg_framework.py --framework whisper assemble`) after FFmpeg and before the device payload,
  and the IPA checks include a "whisper framework" step beside the FFmpeg one:
  `Frameworks/Whisper.framework/Whisper` must be a Mach-O file of at most 12 MiB (a budget to be
  measured), export exactly the four `sc_whisper_` symbols, and have
  `Frameworks/Whisper.framework/PrivacyInfo.xcprivacy` as a property list dictionary.
  For either native framework, the binary must be a thin arm64 Mach-O whose `LC_BUILD_VERSION`
  says platform iOS (2, not the Simulator's 7) and minos 17.0, the same value as
  `MINIMUM_OS`. `bundle_checks.py` reads that from the header in pure Python, so the check runs
  in CI and does not need `vtool`. A fat binary or one with only `LC_VERSION_MIN_IPHONEOS` fails.
  The framework manifest must have a boolean `NSPrivacyTracking`. If it has
  `NSPrivacyAccessedAPITypes`, that must be a list of dictionaries, each with a string
  `NSPrivacyAccessedAPIType` and a nonempty list of string reasons. The shape is checked; the
  reason codes are not. A symlinked `Frameworks` folder or `*.framework` folder fails the check
  as one problem, before the binary is read.
  A second Mach-O regular file anywhere inside either native framework folder fails the same
  check; symlinks are not followed.
  `WHISPER_EMBEDDED` in `scripts/ios/bundle_checks.py` turns the requirement off, and then a
  `Whisper.framework` in the bundle fails.
- **Not proved here.** The iOS compile, `xcrun nm` over the slices, loading both frameworks in the
  Simulator, cancel latency inside the `_KILL_GRACE_SEC` grace, whether `-Wl,-export_dynamic`
  on the app target is needed for `CDLL(None)` to find the framework symbols (the framework export
  lists are checked by `bundle_checks.py`, the dynamic lookup is not), memory on a device
  and App Store validation need a Mac and an owner key.

<a id="ios-release"></a>
**iOS release (#3810, stage 2).** `scripts/ios/ios_release.py` builds a release `.ipa` for the
owner's bundle identifier, checks it, validates it with App Store Connect and uploads it to
TestFlight only with a confirmation bound to that file. `make ios-testflight` runs `build` then
`validate` and can never upload. `make ios-release-rehearsal` is `build --unsigned`: every local
check, and it never contacts Apple. It was run with outside network access denied (loopback
allowed, because the Tauri CLI binds a local WebSocket), and its steps, including the
`xcodebuild archive`, contacted no outside host. The one step that run did not cover is the Swift
package compile inside cargo's build, since SwiftPM applies its own sandbox and cannot run inside
another; it needs its dependencies already built or fetched. A cold checkout needs the documented
`uv sync` and dependency installs first, which do use the network. Each subcommand takes
`--dry-run`, which prints the exact steps (secrets as `<team>` and so on, private directories as
`<home>`, `<checkout>`) and runs none.

- **Inputs.** `PODCAST_DISTRIBUTION_PROFILE` names a distribution profile outside the repository
  (the checked-in dev profile is refused). Its `bundle_identifier` is the app's identifier and
  its optional `short_name` (1 to 15 characters) is the name under the icon; with no
  `short_name` the `product_name` must itself fit 15 characters. The team, App Store Connect key
  id, issuer and key path come from a private file, mode `0600`, owned by you and outside the
  repository: `SHARECUT_IOS_RELEASE_ENV`, else `~/.config/sharecut/ios-release.env`, lines
  `APPLE_DEVELOPMENT_TEAM=`, `APPLE_API_KEY=`, `APPLE_API_ISSUER=`, `APPLE_API_KEY_PATH=` (the
  key path defaults to `~/.appstoreconnect/private_keys/AuthKey_<id>.p8`). The environment
  overrides the file. The tool checks the key file's mode and location and never opens it. Every
  problem is reported together, before anything runs. When the file is missing and a value the
  command needs is unset, the report starts with one line naming the file (the path
  `SHARECUT_IOS_RELEASE_ENV` gave, or the default location and how to change it) and then lists each
  unset value: the team, key id and issuer for a signed `build`, the key id and issuer for
  `validate` and `upload` (a missing key id is one problem; the key path defaults from it and is
  checked once the id is there, in the same report as every other input). `build --unsigned` needs
  none of them and never reads the key.
- **Manual export profile.** Two more optional names, accepted in the same private file and
  overridden by the environment:
  - `APPLE_PROVISIONING_PROFILE=` is the installed App Store profile's name. It accepts letters,
    digits, spaces and `. _ : -`, with at least two characters after trimming.
    `APPLE_SIGNING_CERTIFICATE=` defaults to `Apple Distribution` and is
    validated (up to 100 characters of letters, digits, space and `. , _ : ( ) ' -`).
  - A signed `build` (never the rehearsal) reads `~/Library/MobileDevice/Provisioning Profiles`
    and `~/Library/Developer/Xcode/UserData/Provisioning Profiles`, never Downloads. One valid
    App Store profile for the team and bundle identifier, or the one named, switches the export
    to manual signing with that profile and none of the API-key flags.
  - Automatic discovery ignores wildcard and development profiles. If no candidate or unreadable
    file remains, the export stays automatic.
  - The build refuses with counts and reasons if multiple valid profiles remain, if all candidates
    are unusable, or if unreadable files leave it without a candidate. The profile must support
    iOS. If you name a profile, it must be valid for the app and installed once.
  - A corrupt file or a decode that times out or exceeds the read limit counts as unreadable.
    The tool omits profile names from diagnostics and redacts the selected names in export logs.
  - The API key is still required and checked for a signed build, because the archive uses it.
- **Identity and build number.** A three-key overlay (`identifier`, `productName` from
  `short_name`, `bundle.iOS.bundleVersion`) goes to both `tauri ios init` and `tauri ios build`.
  Tauri's `--build-number` is never used: it appends a fourth component to the version. The build
  number is `year.(month*100+day).(hour*10000+minute*100+second)` in UTC (`2026.1114.153045`),
  three integers in time order, and must be newer than every number recorded for this marketing
  version; a clock set into the future makes later numbers look older, and only a new marketing
  version fixes that. The marketing version is the repository's own, after
  `scripts/version_policy.py` agrees.
- **What a build does.** Web build, the FFmpeg framework (`build_ffmpeg.sh device`, then
  `ffmpeg_framework.py assemble`; FFmpeg is rebuilt from source each run, lame and opus are
  reused, so this step is long), the Whisper framework (`build_whisper.sh device`, then
  `ffmpeg_framework.py --framework whisper assemble`), payload for `iphoneos`, a fresh `gen/apple`, `tauri ios init`,
  `tauri ios build --archive-only` (Tauri adds `-allowProvisioningUpdates` itself; `--no-sign`
  for the rehearsal). A signed archive gets `APPLE_API_KEY`, `APPLE_API_ISSUER` and
  `APPLE_API_KEY_PATH` in its environment, which Tauri turns into the `-authentication*` flags;
  without them Xcode needs a signed-in account and fails with "No Accounts". Then, signed, the
  tool runs `xcodebuild -exportArchive` with a private `ExportOptions.plist` (method `app-store-connect`).
  Automatic export adds `-allowProvisioningUpdates` and the `-authentication*` flags.
  Manual export uses the installed profile and certificate in the plist.
  `uploadSymbols` is false because dSYMs carry build paths,
  and `manageAppVersionAndBuildNumber` false so Xcode cannot rewrite the build number). The
  archive and export directories are deleted once the IPA is collected. Child processes get an
  explicit environment allowlist (`PATH` with the rustup toolchain first, `HOME`, `USER`,
  `LOGNAME`, `TMPDIR`, a UTF-8 `LANG`, `DEVELOPER_DIR`, `CARGO_HOME`, `RUSTUP_HOME`,
  `CARGO_BUILD_JOBS`, proxy and CA variables when set, and the team): manual-signing variables,
  `RUSTFLAGS` and the desktop release secrets are absent, and the App Store Connect key is added
  to the signed archive step alone, from the resolved key and never from the caller's environment
  (`tests/test_ios_release.py`). A proxy URL can carry a password, so the dry run prints only the
  path and count settings (`DEVELOPER_DIR`, `CARGO_HOME`, `RUSTUP_HOME`, `CARGO_BUILD_JOBS`) with
  their values and every other variable by name, as `HTTPS_PROXY=<set>`. The team reaches
  `tauri ios init`, so it sits in the untracked `gen/apple` files and the archive; both stay
  local. The key id, issuer and key path reach the archive step, though Mac `DerivedData` scans
  found no hits (Xcode writes its own logs there and under `gen/apple/build`); the tool's logs
  and recorded arguments hold only redacted tokens.
- **Checks on the built IPA.** The path scan decompresses every member, opens nested archives and
  names the Mach-O section of each hit. The plist check wants the identifier, name, marketing
  version, three-part build number, `MinimumOSVersion` 17.0 and `ITSAppUsesNonExemptEncryption`
  false (the microphone string is allowed). The layout check wants no `.a`, no loose `.so` or
  `.dylib` and every Mach-O the main binary or inside a framework. The privacy check reads the
  imported symbols of every Mach-O against the manifest inside the built bundle and the dated
  table `contracts/ios-privacy.json`: used but undeclared fails, declared but unused warns. A
  signed build also checks the signature and that the embedded profile is an App Store profile.
  Each build lands in `gui/desktop/src-tauri/target/ios-release/<build>/` with redacted logs and
  `release.json` (public facts only), built in `<build>.partial/` and renamed when every check
  passed. One run at a time holds a lock on that directory.
- **Order and signing.** `validate` and `upload` take the newest build (or `--build`) and refuse an unsigned rehearsal with one sentence before any child process starts. Their plan runs every local step (stage, checks, the upload guard) before the first step that contacts Apple, so a local refusal never costs an Apple call; the app record lookup comes after them.
- **Upload guard.** `validate` prints `upload --confirm <build>:<first 12 hex of the IPA's
  sha256>`. `upload` copies the IPA into a private `0700` directory (symlinks refused) and checks
  and uploads that copy. It refuses unless the token matches the copy, the tree is clean and
  `HEAD` is the record's commit, signing and the build number are re-derived from the IPA, every
  local check passes again, Apple validates the copy, and no earlier attempt for that file
  delivered or was reported as a duplicate. The attempt is written to the record and synced to disk
  before the upload command starts. An attempt with no recorded answer blocks a later `upload` for
  that file with one sentence telling you to check TestFlight for that build number. That covers a
  run that was interrupted and an upload that got no answer from Apple, because the bytes may
  already have left; the second keeps what Apple's tool said in `last_answer` on the attempt and
  leaves its outcome empty. An upload attempt is finished only by an answer Apple itself gave.
  Three things can finish it: `altool` exits 0 with a non-empty JSON object that has no
  `product-errors` entries (`{"product-errors": []}` counts as none); `altool` prints a
  duplicate answer; or it prints structured `product-errors` where at least one entry has a known Apple
  shape and the output has no transport wording. The known shapes (`apple_shaped` in
  `scripts/ios/release_classify.py`) are an `ITMS-<digits>` token in any string of the entry, an
  App Store Connect API code that is the whole of the entry's `code` (`ENTITY_ERROR`,
  `ENTITY_UNPROCESSABLE`, `STATE_ERROR`, `PARAMETER_ERROR`, `NOT_AUTHORIZED`, `FORBIDDEN`,
  `UNAUTHORIZED`, `RESOURCE_NOT_FOUND`, `CONFLICT`, with an optional dotted suffix), and an Apple
  service domain (`ITunes*`, `ContentDelivery*`, `AppStoreConnect*`) in the entry's `domain`,
  its `userInfo.domain` or an `Error Domain=` text.
  The JSON object is located one way. It starts at the first output line that begins with `{`
  in column 0. Lines before it are tolerated only when none of them looks like JSON (a line
  that begins, after spaces, with `{`, `}`, `[`, `]` or `"` refuses the output); altool's stderr
  is merged into the output, so a warning line may come first. Everything from that line to the
  end must parse as that one object: text after it, a truncated object, a second object, a
  nested `{` on a later line of a truncated object and output as long as the captured tail
  (1 MiB, which was cut at its head) are no document. There is one parse and no search, so
  the cost is linear. Input the parser cannot take (nesting deep enough to exhaust the stack, an
  integer past Python's digit limit) is no document, never a traceback.
  What each exit-0 output counts as on `upload`: a non-empty object, finished; `{}`, `[]`, `null`
  or any other scalar, a list, empty or unparseable output, or text around the object, none of
  them an answer. An empty object carries no success evidence, so it stays unresolved. The
  tool does not require altool's `success-message` key, because the key's presence in every
  altool version could not be confirmed without running altool. Transport wording anywhere in
  the output (a warning line before an exit-0 object included) leaves the attempt unresolved
  and wins over every Apple shape. `TRANSPORT` lists network, SSL, TLS, DNS, proxy, gateway,
  host, connection refused or closed, socket closed, "internal server error" and "temporarily
  unavailable" wordings, the `NSURLErrorDomain`, `NSPOSIXErrorDomain` and `NSCocoaErrorDomain`
  names, and an HTTP 5xx status when `HTTP`, `status`, `status code`, `server error` or
  `error code` precedes it (a bare three-digit number never counts). The one exception is a
  duplicate: duplicate wording is looked for in every string value of each entry and its
  `userInfo`, and in the whole output when no entry has one (a malformed `product-errors`
  included), and it is always recorded as a duplicate (a planted phrase can only block a second upload, never allow one). Everything
  else leaves the attempt unresolved: death by a signal, an exit 0 whose output is not Apple's
  JSON answer (check TestFlight for that build number, because the build may have arrived),
  empty or unparseable output, plain-text errors, malformed or empty `product-errors`, a
  structured error with no Apple shape (a bare HTTP status, a system error domain, an
  authentication refusal with no Apple code), and a structured error that also carries transport
  wording. What is stored of an answer, finished or not, is at most 5 messages of 200 characters
  each. `validate` accepts exit 0 with no error message. For a failed validation, it
  uses the wording to distinguish a rejection, a duplicate, an authentication refusal,
  and a network failure. A nonzero app record lookup always stops with exit 6, even
  when its message says Apple could not be reached. On exit 0, the lookup reads the
  top-level array from `altool --list-apps` or an object whose only key is
  `applications`. Every entry needs a nonempty string `bundleId`, and the bundle
  identifier must match exactly. Only a valid list without that identifier means the
  app record is missing (exit 6). With no valid list, the lookup stops with exit 8.
  It names a refused key or Apple server error when it recognizes one, and otherwise
  says Apple could not be reached. Real list-apps output begins
  with a banner line and may include altool's own retry `ERROR` lines before the array; the
  lookup reads past them. A rejection with no readable message
  prints "Apple rejected the build and gave no readable reason" and names the step log.
  `--retry-unknown-upload` goes past the block and is recorded on the new
  attempt (`retried_unknown_upload`). An unresolved attempt is never closed, so after a retry that
  Apple then rejects, the next plain `upload` still needs the flag. The record can only block an
  upload, never allow one.
  An "already uploaded" answer from Apple is recorded as `apple_reports_duplicate`; check
  TestFlight, and run `build` again for a new number if the build is not there. Exit codes: 3
  inputs, 4 signing, 5 a local check, 6 Apple rejected, 7 duplicate, 8 other tool failure or no
  answer from Apple to the app record lookup, 9 another run holds the lock, 10 the guard refused
  (argparse keeps 2).
- **Secrets never print.** `Secret` cannot be printed, formatted, serialized or pickled; one
  function, `release_run.spawn`, reveals it, and an AST test fails on a second caller. Output is
  redacted line by line with carry-over across reads, for each secret and private directory as
  written, JSON-escaped, percent-encoded and resolved, and by shape for signing identity names,
  profile UUIDs, certificate fingerprints and the `user:password@` of any URL. `main()` prints a
  redacted one-line failure for any exception. Private files made for a command (the export
  options), the per-step logs and the rehearsal's recorded `xcodebuild` arguments
  (`logs/xcodebuild-args.log`) are created without following links. A stale file or planted link
  at that path is replaced (files) or refused (logs), and the mode is set to `0600`.
  The arguments to altool and automatic export show the key id, issuer and key path to the
  same user in `ps` for the length of one call.
- **Signing failures.** An export that fails with `No signing certificate "iOS Distribution"
  found` or `Cloud signing permission error` is an account problem: the API key's role cannot use
  cloud-managed distribution certificates and the login keychain has none. Create the Apple
  Distribution certificate once in Xcode (Settings > Accounts > Manage Certificates), or raise the
  key's role; the tool prints this as its one-sentence hint. When the certificate already exists
  and the export still fails with a `No profiles for '<bundle id>' were found` line together with
  either `Cloud signing permission error` or `FORBIDDEN_ERROR`, the key's role most likely cannot
  create the App Store profile (observed as `FORBIDDEN_ERROR` in the Xcode log). The tool prints
  a two-sentence hint (`scripts/ios/release_classify.py`): give the key the Admin role for
  automatic signing, or install an App Store profile from developer.apple.com and set
  `APPLE_PROVISIONING_PROFILE` to its name for manual export.
- **Rehearsal.** `make ios-release-rehearsal` with a profile shaped like the owner's passes every
  local check (`gui/desktop/src-tauri/target/ios-release/<build>/`). The unsigned archive signs
  the Python frameworks ad hoc (the template's install phase). It proves the payload and the
  checks, not signing.

Owner runbook. A step marked Apple contacts Apple.

1. Local. The rehearsal has passed on the merged code.
2. Local. Write the private file with the team, key id, issuer and key path (`chmod 600`), then
   `uv run python scripts/ios/ios_release.py build --dry-run` and read the plan. It reports the
   export signing style. Automatic export may create an Apple Distribution certificate and an
   App Store profile. Manual export uses the local profile and certificate.
3. Apple (the signed archive contacts Apple): `ios_release.py build`.
4. Apple, read-only: `ios_release.py validate`.
5. Apple, writes: `ios_release.py upload --confirm <build>:<sha12>`. If a run was interrupted or the upload could not reach Apple, check TestFlight for the build number before you use `--retry-unknown-upload`.
6. By hand in App Store Connect: wait for processing and assign the build to yourself as an
   internal tester.
7. On the device: install from TestFlight, run it, and write down what only a device shows.

Honest limits. Remapping does not cover host-built build scripts and proc macros; the scan is the
guarantee, and it covers the home, user name, build cache, cargo and rustup homes, the checkout
and `TMPDIR`. DWARF and dSYMs are not scanned and are never uploaded. What the scan cannot read is
`Assets.car` (lzfse) and a few members inside bundled Python test archives (unreadable test
certificates, a sparse archive part); they are listed as `unseen` in the record and shown as a
warning. The privacy check sees C symbols only, not Objective-C selectors
or `NSURL...Key` constants, so validate and Apple's processing mail are the second signal. The
reason codes and the symbol table in `contracts/ios-privacy.json` are from memory, not from Apple's
page. The altool JSON shapes and xcodebuild phrases the classifiers read are not yet seen against a
signed run. A signed build, Apple's validation and a run on a device are unproven until the owner's
session; the unsigned rehearsal does not touch them.

The public check workflow is deliberately limited:

| Workflow | When it runs | What it does |
|----------|----------------|--------------|
| [`.github/workflows/desktop.yml`](../.github/workflows/desktop.yml) | PR job selection; full nightly and manual | The `debleed-kernels` build and equality matrix ([setup.md § Compiled de-bleed kernel](setup.md#compiled-de-bleed-kernel)), a portable scaffold (`make test-desktop` / clippy `--lib`) plus a Windows `cargo check` for the WebView2 desktop binary, `tests/test_pinned_media.py` on Windows at the Python floor and sidecar version, and `tests/test_project_commit_lock.py` / `tests/test_history.py` / `tests/test_review_versions.py` on Windows (`project-commit-lock-windows`; staging tests skip via `tests/review_platform.py`). An explicit manual option also runs the [unsigned packaged CLI smoke](#packaged-cli). |
| [`.github/workflows/release-desktop-build.yml`](../.github/workflows/release-desktop-build.yml) | Reusable `workflow_call` | Builds installer artifacts for a caller. A private operations repository owns production publishing and manifests. |
| [`.github/workflows/release-desktop.yml`](../.github/workflows/release-desktop.yml) | Manual dispatch from `main` only | Public release entry point. Calls the reusable build with the production profile and builds only; it publishes nothing and deletes its own run artifacts. See [§ Release builds in the public repo](#release-builds-in-the-public-repo). |

Do not put certs, `.p8` files, or `APPLE_*` / Authenticode **values** in this FOSS tree. Both macOS legs (Intel on `macos-15-intel`, Apple Silicon on `macos-15`) stay unsigned unless the funnel secrets are present. An operator can still build and notarize an Apple Silicon DMG locally (see [§ Local codesign and notarization](#local-codesign-and-notarization)).

The Intel sidecar uses the locked Intel wheel of ONNX Runtime 1.23.2. The
ONNX Runtime library requires macOS 13.4 or later. The full desktop package
requires macOS 14 or later. Word alignment and speaker recognition require
the verified models. See
[Setup](setup.md#pip-extras) for the Intel model settings.

## App icons

The packaged icons come from the ShareCut Two tracks symbol, not from hand-drawn art.
`deploy/brand/logo/` holds the approved lockup masters and their provenance, and
`scripts/build_brand_assets.py` derives `gui/desktop/src-tauri/app-icon.svg` (rounded
tile: Windows, Linux, favicon) and `app-icon-macos.svg` (tile inset to Apple's 824 px
grid) from them. `icons/` is generated with `npx tauri icon` from a 1024 px render of
`app-icon.svg`; `icons/icon.icns` is generated from the macOS variant instead, so the
Dock icon matches the size of other macOS apps. The steps are in
`deploy/brand/logo/PROVENANCE.md`. The `ios/` and `android/` folders are regenerated by
the same command but belong to platforms the bundle `targets` do not build.

## Linux AppImage in Docker (before GHA)

`linuxdeploy` failed twice on GitHub-hosted `ubuntu-22.04` (missing square PNG, then a swallowed `failed to run linuxdeploy`). Docker `--verbose` showed the real error: **`xdg-mime` missing**. Iterate on the same WebKitGTK 4.1 stack locally instead of re-dispatching the expensive workflow:

```bash
make desktop-linux-appimage-docker
```

To exercise a distributor build, pass the same profile used for macOS. The
wrapper resolves a relative path from the caller's directory and mounts an
external profile read-only inside the container:

```bash
PODCAST_DISTRIBUTION_PROFILE=../<your-overlay>/config/distribution.production.json \
  make desktop-linux-appimage-docker
```

That builds [`gui/desktop/Dockerfile.linux-appimage`](../gui/desktop/Dockerfile.linux-appimage) (`ubuntu:22.04`) and runs [`scripts/desktop/build_linux_appimage.sh`](../scripts/desktop/build_linux_appimage.sh): generate a compact product-name overlay from the selected distribution profile, freeze the sidecar, then run with `NO_STRIP=true` and `APPIMAGE_EXTRACT_AND_RUN=1`. Spaces in product names break AppDir names, so the Linux overlay removes them. The freeze and Cargo target live on **Docker volumes** (Linux case-sensitive FS). Bind-mounting the runtime onto macOS APFS drops `terminfo/N` vs `n` and Tauri’s resource walk fails. Freeze output is slimmed (`--slim-only`) so linuxdeploy does not try to deploy Tcl/Tk from uv CPython. Manylinux wheel `*.libs` dirs are prepended to `LD_LIBRARY_PATH` so linuxdeploy/`ldd` can resolve hashed sibling `.so` files (e.g. ctranslate2’s `libgomp-*.so`). AppImages copy to gitignored `gui/desktop/dist-linux/`. Set `REBUILD_SIDECAR=1` on that make target to redo the volume freeze (new `sidecar_launcher` / `PYTHONHOME` / `.python-home`); otherwise a complete freeze is reused. Skipping smoke with `SKIP_APPIMAGE_SMOKE=1` is for local iteration only — a reused freeze can still ship a stale launcher that never rewrites `pyvenv.cfg`.

If `docker pull ubuntu:22.04` hangs, the wrapper imports Ubuntu’s published jammy rootfs via curl and builds `FROM` that local tag.

The Docker wrapper selects `linux/amd64` for image import, build and run. Apple Silicon uses Docker emulation to match the Linux x64 release dependency. Image, cache and volume names include `amd64`, so existing ARM resources are not reused or removed. Explicit base images and cached AppImage images must report `amd64`. The builder installs a managed Python 3.12 when its system Python lacks `tomllib`. A temporary Tauri tool cache gives AppRun executable permissions. On an emulated host, it clears the AppImage marker from temporary tool and smoke-test copies so Docker can run them. The output AppImage retains its original bytes. The Linux x64 CI release path calls the same `build_linux_appimage.sh`.


CI acquires a catalog-pinned prebuilt payload through the same importer as the
sidecar. Release preparation still follows the exact repository and SHA emitted
by `verify-source`. Unsigned extension preparation acquires and freezes its
payload before the signing job consumes the prepared runtime. The optional
extension job may be skipped for an ordinary bundle.

Offline builds may supply `PODCAST_FFMPEG_ARCHIVE` and
`PODCAST_FFMPEG_CATALOG` to the importer. Explicit archive damage fails before
installed payload reuse, with no download or compilation fallback. These build
inputs are absent from packaged launchers and runtime selection. Sources,
notices and rebuild materials remain inside the payload. See
[Acquire the pinned FFmpeg pair](setup.md#acquire-the-pinned-ffmpeg-pair).

## Frozen sidecar

Run `python scripts/build_sidecar.py --check-launcher --out <temporary-directory>` to compile the native sidecar and compile and run its Rust tests without freezing a runtime. The Windows desktop check uses this command on `windows-latest`. Both check builds use the shared `compile_rust_launcher` path with the existing unoptimized check settings. Packaged launchers retain size optimization and their GUI or console configuration.

Testers do not have `podcast` on PATH. [`scripts/build_sidecar.py`](../scripts/build_sidecar.py) freezes **on each OS** (native `faster-whisper` / CTranslate2 wheels):

- Standalone CPython (`uv python install 3.12`) + venv with `--extra gui` (no torch). The pinned prebuilt FFmpeg resource is admitted before completion; first run never downloads FFmpeg. The venv is created from `uv python find --managed-python --no-project 3.12` under `UV_PYTHON_INSTALL_DIR`, not the repo `.venv`. A Homebrew/framework interpreter plus uv `PYTHONHOME` fails with `ModuleNotFoundError: math` (uv standalone keeps `math` builtin; Homebrew expects `lib-dynload/math*.so`). A fresh freeze then imports `math`, `datetime`, `encodings`, and `uvicorn`, checks that the interpreter's OpenSSL is 3.5 or later (the host's tunnel to the relay offers post-quantum X25519MLKEM768 only from 3.5; uv's standalone CPython has shipped 3.5 since its 2025-09-18 release), then runs the bundled Silero VAD on a silent buffer through the venv's `onnxruntime` (with `faster_whisper` importing), before writing `.freeze-complete`. It also checks that the packaged FFmpeg lists the `arnndn` filter, on a reused freeze as well as a fresh one.
- The [compiled de-bleed kernels](setup.md#compiled-de-bleed-kernel). The project is installed with `PODCAST_BUILD_KERNELS=1`, so each build machine needs a C compiler (gcc, Xcode clang or MSVC) and a compile failure fails the freeze. A fresh freeze then requires all three to run compiled, except the Wiener sums on Apple Silicon, where numpy fuses multiply-add. That install drops the shell's `CFLAGS`, `CPPFLAGS`, `LDFLAGS`, `CL`, `_CL_` and `ARCHFLAGS` (`CC` stays), builds for the app's `minimumSystemVersion` on macOS, and takes its build packages at the versions and hashes in `uv.lock`. `--ensure` only checks that a reused freeze holds the kernel binary, and runs none of its Python, since the signing job takes this path too; a freeze without one fails and loses its `.freeze-complete`. It does not notice a stale binary, so freeze again (delete `.freeze-complete`, or `REBUILD_SIDECAR=1` for the Docker AppImage) after changing the kernels. PyPI wheels and the iOS payload stay pure Python.
- Copied `gui/web/dist` as `sharecut-runtime/web-dist`. The freeze and
  `--ensure` reuse paths reject assets containing recording E2E hooks; build
  ordinary web assets after running `make test-web-e2e` before packaging.
- Tiny compiled launchers (`scripts/sidecar_launcher.rs`, **rustc required** for packaged builds) named `sharecut-sidecar-<rustc-host-triple>`, `podcast-<rustc-host-triple>`, and `podcast-mcp-<rustc-host-triple>` (`.exe` on Windows). All three share runtime discovery and Python relocation. The shell/cmd templates in `build_sidecar.py` are GUI-only `--dry-run` placeholders and never ship.

The launcher sets `PODCAST_GUI_DIST`, `PYTHONHOME` (uv standalone CPython under `sharecut-runtime/python/cpython-*`, preferred via freeze marker `sharecut-runtime/.python-home`), `PODCAST_MAGIC_LINK_PRINT=0`, and `PODCAST_GUI_OPENAPI=0`, then starts `python -P -m podcast_mcp.cli.main gui --host 127.0.0.1 --port <port> --no-open`. Packaged Tauri sets `PODCAST_SIDECAR_EPHEMERAL=1` so that port is `0` (OS-assigned); `podcast gui`, `tauri dev`, and AppImage smoke (sidecar run without the parent env) stay on **8765**. Relocate fixes two failures after AppImage/DMG/NSIS copy: (1) compiled prefix `/install` → `ModuleNotFoundError: No module named 'encodings'`; (2) Windows venv stub still pointing at the GHA path → `No Python at 'D:\a\sharecut-studio\...'`. FastAPI honors `PODCAST_GUI_DIST` in [`gui/static_assets.py`](../src/podcast_mcp/gui/static_assets.py) (`resolve_gui_static_root`). It wins over the second copy the freeze carries: the non-editable checkout install runs the `hatch_build.py` hook after `web-dist` is built, so the venv also holds `podcast_mcp/gui/web_dist` ([setup.md § Web build in wheels](setup.md#web-build-in-wheels)). On Windows and Linux, the launcher updates `venv/pyvenv.cfg` to point to the
relocated prefix. Mac launchers use `PYTHONHOME` and leave the signed runtime
files intact. The Mac freeze precompiles the standard library and installed
packages. The launcher disables Python bytecode writes after signing.

Layout inside the Mac app:

- `Contents/MacOS/sharecut` — Tauri
- `Contents/MacOS/sharecut-sidecar`, `podcast`, and `podcast-mcp` — launchers (`bundle.externalBin`)
- `Contents/Resources/sharecut-runtime/` — CPython, venv, web dist (`bundle.resources`)

### Download child

Pinned Hugging Face snapshots (the Whisper catalog sizes and the word aligner) download in a child process, `sys.executable -P -m podcast_mcp.util.hf_fetch_child <spec.json>` (`-P`, like the launcher, so the caller's cwd never shadows `huggingface_hub`), so the parent can poll its byte progress and kill it on Cancel (see [setup.md](setup.md#bootstrap-cache-downloads-podcast-bootstrap)). The command is valid in the frozen sidecar: the launcher runs the venv interpreter `<runtime>/venv/bin/python` (`venv\Scripts\python.exe` on Windows) with `PYTHONHOME` set to the bundled uv CPython, so `sys.executable` is that venv interpreter and `-m podcast_mcp...` finds the package in the frozen venv; `PODCAST_*`, `HF_*` and proxy variables are inherited. The iOS app has no sidecar and no subprocess and does not use this path. `PODCAST_HF_IN_PROCESS=1`, a missing `hf_xet`, or a child that fails with an hf_xet error (a class from `hf_xet`, or the plain `RuntimeError` hf_xet's Rust core raises with a `Task error`, `File reconstruction error`, `CAS Client Error` or `Data processing error` message, for example a firewall that blocks the Xet host or a refused token) falls back to the in-process plain HTTP download. An http, disk, pin or plain network error does not, so an unreachable hub is not retried.

Mac frozen-sidecar check (not yet run on a Mac; the Mac release-candidate lane should run it): with a freeze from `scripts/build_sidecar.py`, run `.venv/bin/python scripts/check_hf_child.py --python <runtime>/venv/bin/python --python-home <pythonhome>`, where `<runtime>/venv/bin/python` is the interpreter the launcher runs (`<runtime>/python` is only the directory holding `cpython-*`) and `<pythonhome>` the `PYTHONHOME` the launcher sets (above), which downloads `tiny.en` through the child, then cancels a second download (through the real fetch path, with a cold Xet chunk cache) the moment `model.bin`'s `<sha>.<random>.incomplete` blob exists in the repo's blobs folder (any size, polled every 10 ms; hf_xet on a Mac writes `model.bin` in a few big chunks, so a byte threshold can fire too late) and requires the child gone within 3 s, no completed `model.bin` blob and no `.incomplete` file of that fetch left on disk. It exits 0 on success, 1 on failure, 2 when the link was so fast that `model.bin` finished before the trigger could fire (inconclusive: run it again on a slower link) and 64 on a usage error (a bad flag). Then confirm the whole path through the launcher: `sharecut-sidecar --cli bootstrap --component whisper --whisper-model tiny.en`, and cancel a Studio download of a larger model to see the bar move and Cancel return.

### De-bleed workers

De-bleed runs its blocks in up to four child processes, `sys.executable -P -m podcast_mcp.engines.debleed_workers`, started the same way as the download child above ([audio-engineering.md § De-bleed child processes](audio-engineering.md#de-bleed-child-processes)). A child that cannot start or dies is replaced by in-process work, so a broken frozen start shows as a slow run and a `de-bleed worker` warning, not a failure. **Not yet run on a packaged Mac or Windows build**: the release-candidate lane should run a de-bleed of more than 30 s of audio through the launcher, confirm the log has no such warning, and compare its WAVs with a run on the same machine that has one usable core.

### Packaged CLI

Fresh native runners download the finished DMG or NSIS installer from the reusable desktop
build and run the [packaged CLI smoke](../scripts/desktop/smoke_packaged_cli.py). The
packaged CLI creates a disposable project (`episode init`), saves a two-word transcript in it
(`fixture seed-transcript`), and reads the words back with `info --json`, so the bundled
runtime writes and reads `objects/`. It then runs `doctor` and requires the
[`de-bleed kernels:` line](setup.md#compiled-de-bleed-kernel) to say `compiled` (on Apple
Silicon the line may also name the Wiener sums as expected on numpy). Doctor's exit code is not
checked, since it covers more than the kernels. A failed download, mount, extraction, launcher,
word or kernel check makes the reusable workflow fail. Each macOS leg mounts its DMG
read-only, runs `Contents/MacOS/sharecut-sidecar --cli`, and detaches the volume. Windows
extracts the NSIS payload into a scratch folder and runs its console `podcast.exe` without
executing installer hooks.

The CLI can load extension code at startup. The smoke runners use a read-only workflow token
and have no signing environment, signing secrets, or checkout credentials. Source verification
uploads the exact script in a separate one-day harness artifact, so the smoke can use the
build's source even when checkout needed the funnel's deploy key. The workflow also uploads
`aligned_dialogue/episode.sharecut` and passes it to the script, which does not read it.

To run the same check on an unsigned public build, select **Build unsigned macOS and Windows
packages and run the packaged CLI smoke** when dispatching the `desktop` workflow on the commit
under test (`gh workflow run desktop.yml --ref <branch> -f packaged-cli=true`). The dedicated job
uses the dev profile, passes no signing secrets, and grants the permissions required by the
reusable bundle job. The default desktop checks keep running without that opt-in build.

The frozen build also compiles and bundles `podcast` and `podcast-mcp` console launchers. `podcast` forwards arguments to `python -P -m podcast_mcp.cli.main`; `podcast-mcp` forwards them to `python -P -m podcast_mcp.mcp.server` with inherited stdio for MCP's stdio transport. They share the packaged CLI environment isolation below. The GUI sidecar remains a GUI-subsystem executable on Windows; the dedicated launchers use the console subsystem so the shell waits and receives their output and exit status. Linux `.deb` installs both under `/usr/bin`; the release workflow uploads a separate `sharecut-linux-deb` artifact after checking those paths. AppImage contains them in its internal `usr/bin`; its outer executable dispatches `--cli <podcast arguments>` and `--mcp <podcast-mcp arguments>` before Tauri startup, preserving the caller's working directory, stdio, arguments, and exit status.

Windows NSIS asks whether to add the install directory (where both console launchers live) to the current user's PATH. The default is No, and silent installs leave PATH alone. It writes its ownership marker before changing PATH, so a failed marker write leaves PATH unchanged; an ordinary registry write failure removes the new marker, while abrupt interruption leaves it for uninstall recovery. On uninstall it removes that exact entry only when this installer added it; an existing entry is preserved. A new terminal is needed to see the changed PATH.

On macOS, Linux `.deb`, and AppImage, the native app menu also offers **Settings…** (`Cmd+,` on macOS, `Ctrl+,` on Linux), which opens the same Settings sheet as the in-app menu; it opens only on a host project or Home, matching the in-app item. The same menu offers **Install or Update Command Line Tools…**, **Command Line Tools Status…** and **Remove Command Line Tools…**. After the bundled engine passes health on the first packaged launch, a one-time native prompt offers installation. The choice is recorded in Tauri's app config directory as `cli-tools-prompted-v1`; the menu remains available afterward.

Installation puts `~/.local/bin/podcast` and `~/.local/bin/podcast-mcp` in place as executable shell wrappers. On macOS and `.deb` they `exec` the two packaged console launchers by absolute path. They are not symlinks: on macOS a launcher started through a symlink looked for `sharecut-runtime` beside the link, and the launcher now also resolves its own symlinks. A `.deb` already provides `/usr/bin` commands; these user wrappers take precedence only when the user's PATH puts `~/.local/bin` first. The AppImage uses wrappers too, because links into its temporary mount would not work. Each invokes the absolute `.AppImage` path with `--cli` or `--mcp`, so after moving the AppImage run Install or Update again; wrappers are recognized by their `# Sharecut Studio` header line, so ones pointing at an old path are updated in place.

Each command is handled on its own. A missing one is added and a current one is left alone. One an earlier ShareCut app installed is refreshed atomically through a temp file and rename. That covers a link to a moved or older ShareCut launcher (an absolute symlink to a `podcast` or `podcast-mcp` inside a `*sharecut*.app` bundle, exactly `/usr/bin/podcast` or `/usr/bin/podcast-mcp` (the `.deb` launchers), or below a directory whose name contains `sharecut` that is a direct child of `/usr/lib` or `/opt`, which Install or Update converts to a wrapper) and an old AppImage wrapper, including one that lost its execute bit. A file or link something else owns, including a developer link into a checkout or venv, is never touched silently. The dialog asks: **Replace** moves the original to `<name>.sharecut-backup` (numbered if that exists; an existing backup is never overwritten) before installing, and **Skip** installs only the other tools. Pressing Esc or closing the dialog counts as Skip, so the other tools still install. Replace applies only to the commands the dialog listed. If installing the wrapper fails after the original was moved aside, the original is moved back and the error names the backup. The Status item lists each command as not installed, up to date, needing an update, or present but not installed by ShareCut. Removal deletes only commands ShareCut installed (current or stale) and leaves foreign ones. A result dialog lists what happened to each command and explains when `~/.local/bin` is absent from the process PATH.

Because `~/.local/bin` is writable by the same user, a concurrent same-user process can still replace entries between ownership checks and removal; this directory is outside an inter-user security boundary.

For packaged diagnostics and maintenance commands, invoke the compiled launcher as `sharecut-sidecar --cli <podcast arguments>` (macOS / Linux), or use the outer AppImage as `SharecutStudio.AppImage --cli <podcast arguments>` (`--mcp` selects the dedicated MCP launcher). The arguments (non-UTF-8 paths included) are forwarded to `python -P -m podcast_mcp.cli.main`; the invoking terminal's working directory is kept but is **not** added to the module search path (`-P`), and stdin/stdout/stderr are inherited. CLI mode always uses the bundled `PYTHONHOME`, removes `PYTHONPATH` / `PYTHONSTARTUP` / `PYTHONUSERBASE` / `VIRTUAL_ENV`, and sets `PYTHONNOUSERSITE=1`; other variables (including `PODCAST_*`) pass through, as with the pip `podcast` CLI.

The launcher sets `PODCAST_PACKAGED_CLI=1` and does not parse the CLI grammar. Python's `gui` command and `ensure_viewer` (`services/app/gui_launch.py`, `packaged_cli_gui_refusal`) then refuse with exit code 2 and an instruction to launch or focus the installed app, wherever root options such as `--no-progress` appear, so a packaged CLI call cannot start a second host on `:8765`.

Differences from the app-spawned sidecar: packaged CLI calls do not receive Tauri's `PODCAST_DISTRIBUTION_*` / `PODCAST_BOOTSTRAP_CDN_BASE`, so `podcast doctor` reports default distribution metadata and `podcast bootstrap` fetches from upstream URLs (content is still hash-pinned). The owner CDN base needs no such forwarding: it is recorded in the wheel's `contracts/owner-cdn.json`, so the packaged CLI downloads the speaker model like the app does. On Windows and Linux, the launcher replaces `pyvenv.cfg` atomically when its prefix changes. On **Windows** the GUI-subsystem sidecar still rejects `--cli` with exit 2; use the dedicated console launchers instead.

Windows puts the launcher next to the exe and the runtime under `resources/sharecut-runtime`. Linux **AppImage** puts the launcher in `usr/bin/` and the freeze at `usr/lib/<productName>/sharecut-runtime` (linuxdeploy). The launcher probes those paths plus macOS `Contents/Resources/`. `spawn_sidecar` looks for `sharecut-sidecar.exe` / `.cmd` (Windows `--dry-run` placeholder only) / bare name. Keep [`gui/desktop/binaries/sharecut-sidecar`](../gui/desktop/binaries/sharecut-sidecar) (bash) in git for `tauri dev`; freeze output under `binaries/sharecut-runtime/` and leftover platform copies (`binaries-linux/`, `binaries-*/`) are gitignored. Slim uses `lib/thread[0-9]*` (Tcl `thread2.*`) rather than `lib/thread*` — on Windows, case-insensitive `Path.glob` would also delete CPython stdlib `Lib/threading.py`. Other `tcl*` / `tk*` slims could still case-fold into unexpected `Lib/` names if the CPython layout changes.

The splash includes a viewport declaration, token-based page padding, and wrapping
for long startup error paths. Its status remains an announced live region.

The native window loads a **splash** (`gui/desktop/splash/`) until the packaged sidecar writes a `0600` listen JSON, the OS LISTEN owner of `127.0.0.1:<port>` is that sidecar (or a Windows child), and `GET /api/health` returns HTTP 200 plus `{"ok": true}` with header `X-Sharecut-Boot-Token`. Then the WebView navigates to `http://127.0.0.1:<discovered-port>/` — never a baked `:8765`. Engine navigation is `127.0.0.1` only (`localhost` / `::1` are denied). Packaged **release** does not fall back to PATH `podcast`/`uv` on `:8765` if the bundled sidecar fails to spawn — splash errors instead (`tauri dev` still may). The Tauri host reads that health response across split TCP segments (Windows uvicorn often sends headers, then the tiny JSON body) rather than a single `read()`. Do not set the WebView URL to the engine on first paint — WebView2 (Windows) shows a sticky `ERR_CONNECTION_REFUSED` Edge page if the sidecar is not listening yet. Sidecar stdout/stderr append to `%LOCALAPPDATA%\SharecutStudio\sidecar.log` (Windows), `~/Library/Logs/Sharecut Studio/sidecar.log` (macOS), or `~/.local/state/SharecutStudio/sidecar.log` (Linux); the listen file sits beside the log as `sidecar.listen.<parent-pid>.json`. After `make desktop-linux-appimage-docker` (or a reusable CI build), [`scripts/desktop/smoke_linux_appimage.sh`](../scripts/desktop/smoke_linux_appimage.sh) extracts the AppImage, runs outer AppImage `--cli --help`, `--mcp --help`, `--cli info --project` against a fixture, and `--cli --no-progress gui` (refused with exit 2), as well as the equivalent sidecar CLI checks, requires outer AppImage `--cli doctor` to print `[ok] de-bleed kernels: compiled`, then curls `/api/health` on **:8765** without the parent token env (skip with `SKIP_APPIMAGE_SMOKE=1`). That does not drive WebKit; it catches a dead sidecar, which is the same user-visible failure as connection refused. Packaged CSP includes `frame-ancestors 'none'`; do not add `remote.urls` — the DAW never `invoke`s, and that grant plus `shell:allow-open` is the squat payoff. Edit splash CSP in [`gui/desktop/src-tauri/tauri.conf.json`](../gui/desktop/src-tauri/tauri.conf.json) together with host GUI `GUI_CSP` in [`src/podcast_mcp/gui/middleware_security_headers.py`](../src/podcast_mcp/gui/middleware_security_headers.py) (`frame-ancestors`, `object-src`, `base-uri`). The launcher always passes `--port 8765`; Python `resolved_bind_port` is the only ephemeral-port policy when `PODCAST_SIDECAR_EPHEMERAL` is set.

`make desktop-build` and reusable CI builds freeze the sidecar **before** `tauri build`. `beforeBuildCommand` is [`scripts/tauri_sidecar_hook.py`](../scripts/tauri_sidecar_hook.py) `--ensure` (walks to the repo root from Tauri’s hook cwd, which is `gui/desktop` — Windows cmd cannot expand POSIX `$(git …)`), which reuses the freeze when `sharecut-runtime/.freeze-complete` exists (so a raw `npm run tauri -- build` still cannot ship an empty runtime) but always recompiles the launchers, so stale or `--dry-run` launchers cannot ship. `rustc` is checked before the freeze starts. `--dry-run` emits GUI-only placeholder launchers (unit tests). `--dev-stub` copies the bash sidecar and writes nonfunctional CLI placeholders to satisfy all three `externalBin` entries during `tauri dev` and `cargo check`; packaged builds compile real binaries. Windows NSIS uses the distribution profile's compact product name so packaging tools do not receive spaces.

On macOS, `APPLE_SIGNING_IDENTITY` also signs nested Mach-O in `sharecut-runtime` (`--options runtime --timestamp`) so Apple notarization accepts the bundled `.so` / `python` binaries. `--codesign-only` re-signs an existing freeze.

Local MCP connect copies the WebView origin: packaged builds use the discovered loopback port; `podcast gui` / `tauri dev` stay `http://127.0.0.1:8765/mcp`.

## DMG / `hdiutil` “Resource busy”

Tauri’s macOS DMG step (and our `hdiutil create -srcfolder`) can fail with
**Resource busy** when DiskArbitration is contended (rapid successive creates,
many attached images such as CoreSimulator runtimes).

`make desktop-build` notarizes the **`.app` once** (`tauri build --bundles app`),
then [`scripts/desktop/pack_macos_dmg.sh`](../scripts/desktop/pack_macos_dmg.sh) retries **only**
`hdiutil` and, if `APPLE_API_*` is set, notarizes the DMG. The temp image path
ends in `.partial.dmg` because `hdiutil create` appends `.dmg` when the dest
has no suffix. Do **not** retry `tauri build --bundles dmg` — that re-signs
the app and re-submits a zip to Apple for several minutes per attempt.

## Build and distribution boundary

`make desktop-build` produces local installer bundles. The reusable
[`release-desktop-build.yml`](../.github/workflows/release-desktop-build.yml) workflow
can produce signed or unsigned artifacts for an authorized caller. Release
publishing, download manifests, CDN configuration, and installer hosting are
operated privately and intentionally have no runbook in this repository.
Private extension runtimes move between preparation and bundle jobs as tar
archives so marker files, executable modes, and symlinks survive artifact
transport. Windows preparation and restore steps convert the runner temp
directory to its Git Bash path before invoking `tar`; native drive paths are
not valid tar targets.

## Local codesign and notarization

Direct-download DMGs need a **Developer ID Application** certificate (not Apple
Development, not App Store Distribution) and Apple notarization. Public CI in
this repo does **not** hold those secrets.

On a Mac that already has the cert in the **login** keychain and an App Store
Connect API `.p8` at `~/.appstoreconnect/private_keys/AuthKey_<KeyID>.p8`:

```bash
export APPLE_SIGNING_IDENTITY='Developer ID Application: Your Name (TEAMID)'
export APPLE_TEAM_ID='TEAMID'
export APPLE_API_KEY='KeyID'   # not the .p8 path; filename is AuthKey_<KeyID>.p8
export APPLE_API_ISSUER='xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx'
# optional if the .p8 is not in the default directory:
# export APPLE_API_KEY_PATH="$HOME/.appstoreconnect/private_keys/AuthKey_<KeyID>.p8"
make desktop-build
```

Tauri codesigns and notarizes the **`.app`**. Then `pack_macos_dmg.sh` builds,
signs, notarizes, and staples the **DMG** ([Tauri macOS signing](https://v2.tauri.app/distribute/sign/macos/)).
Never
commit the `.p8`, `.p12`, or these env values. If Keychain Access shows the leaf
cert as untrusted, install Apple’s [Developer ID G2 CA](https://www.apple.com/certificateauthority/DeveloperIDG2CA.cer)
and [Apple Root CA - G2](https://www.apple.com/certificateauthority/AppleRootCA-G2.cer);
do not set the leaf to Always Trust.

After a successful build:

```bash
APP="gui/desktop/src-tauri/target/release/bundle/macos/Sharecut Studio.app"
DMG=$(ls -1 gui/desktop/src-tauri/target/release/bundle/dmg/Sharecut*Studio*.dmg | head -1)
codesign --verify --deep --strict --verbose=2 "$APP"
spctl --assess --type execute --verbose "$APP"
xcrun stapler validate "$APP"
xcrun stapler validate "$DMG"
shasum -a 256 "$DMG"
```

Expect Gatekeeper **accepted**. The release operator then
publishes the installer and updates its distribution metadata outside this repository.

Mac App Store and Associated Domains entitlement stay deferred. CI signing hooks
are [§ CI signing funnel](#ci-signing-funnel); attaching certs to Environment
`desktop-signing` is owner-only.

## Beta signing status

Decision (owner, 2026-10-17): the beta ships with Apple Developer ID signing
and notarization on both macOS installers, and with the Windows NSIS installer
and Linux AppImage **unsigned**. Windows Authenticode waits for v1. A beta
tester on Windows sees a SmartScreen "unknown publisher" warning, and the
release manifest notes say so. The signing hooks in the funnel below stay in
place, so adding a certificate later changes secrets, not code.

Who provides what for a distributor build (the table in
[setup.md § Configuration boundary](setup.md#configuration-boundary)
has the full split): the distributor provides the identity profile, signing
certificates, notarization credentials, object store and hosting. This tree
provides the validated profile schema, the reusable build workflow and the
packaging scripts.

## CI signing funnel

Release automation lives in **this** (soon-public) repo as a reusable
[`workflow_call`](../.github/workflows/release-desktop-build.yml). This FOSS tree
never stores secret **values**, certs, key paths, or account identifiers.

The private operations caller invokes this reusable workflow. Default
`sign=false` is an unsigned dogfood build (same artifact names). Set **sign**
when Environment `desktop-signing` is populated.

| Input | Type | Role |
|-------|------|------|
| `version` | string | Informational run label. Bundle version stays `tauri.conf.json`. |
| `sign` | boolean | When true, macOS/Windows legs **fail** unless the source SHA is reachable from protected `main` and that platform's secrets are complete. `sign=false` permits unsigned dogfood builds from a feature branch. Linux has no OS code signing. With an updater profile, the Linux leg also needs the `TAURI_SIGNING_PRIVATE_KEY` secret (updater signing, separate from OS code signing), joins `desktop-signing`, and fails closed without it. |
| `platforms` | string | Legs to build. Default `all`; otherwise a comma list of `linux`, `windows`, `macos-intel`, `macos-arm64`. Empty or whitespace-only means `all`. An unknown name fails before any runner starts. |
| `source_repository` / `source_ref` | string | Optional checkout of another `owner/name` + ref so a private funnel can build this tree. When `source_repository` is set, `source_ref` is required (prefer a full commit SHA). |
| `distribution_profile_json` | string | Public, validated distribution profile supplied by a private release caller. Empty uses the checked-in development profile. Secret-shaped fields are rejected. |
| `extension_artifact_name` / `extension_wheel_sha256` | string | Optional private extension wheel artifact and its exact SHA-256. A nonempty artifact name requires the SHA. The wheel is installed and frozen only in an unsigned, no-permissions Linux/Windows/macOS preparation matrix; signing jobs download its prepared runtime and do not install or import the wheel. |
| `extension_from_store` / `extension_environment` | boolean / string | Optional (default `false`). When true and the source SHA is reachable from `main`, the preparation job attaches the named environment (reviewer-gated, holds the `EXTENSION_STORE_*` secrets) and fetches the wheel from the private object store instead of downloading the artifact, so the wheel file is never a run artifact. The object key is the `EXTENSION_STORE_OBJECT_KEY` environment secret, not an input, so the key and wheel name never appear in the public run page; the fetch step masks them before anything else. The key must be a relative `.whl` path. `extension_artifact_name` must still be nonempty to enable the extension runtime. |

Secrets (names only; all optional). Store them on GitHub Environment
**`desktop-signing`** — not in git. The reusable job uses that environment only
when `sign` is true **and** the matrix leg is macOS or Windows, or the Linux leg
when the profile carries an updater key (the AppImage updater artifact needs
the updater signing key). Unsigned dispatches and plain Linux builds do not wait
on protection rules.

| Secret | Used for |
|--------|----------|
| `EXTENSION_STORE_ACCESS_KEY_ID` / `EXTENSION_STORE_SECRET_ACCESS_KEY` / `EXTENSION_STORE_REGION` / `EXTENSION_STORE_ENDPOINT_URL` / `EXTENSION_STORE_BUCKET` / `EXTENSION_STORE_OBJECT_KEY` | Read-only object-store access to the private wheel bucket and the wheel's object key, stored on the environment named by `extension_environment` (not `desktop-signing`). Read only by the one fetch step of the preparation job, and only when `extension_from_store` is true. |
| `SOURCE_REPOSITORY_SSH_KEY` | Optional read-only deploy key for checking out `source_repository` when the caller token cannot read it. Checkout removes it with `persist-credentials: false` before extension-wheel installation or signing. |
| `APPLE_SIGNING_IDENTITY` | Developer ID Application identity string (same as local `make desktop-build`) |
| `APPLE_CERTIFICATE` | Base64 PKCS#12 of that Developer ID cert (imported into a temp keychain) |
| `APPLE_CERTIFICATE_PASSWORD` | PKCS#12 password |
| `APPLE_TEAM_ID` | Team ID |
| `APPLE_API_KEY` / `APPLE_API_ISSUER` / `APPLE_API_KEY_P8` | App Store Connect API key id, issuer UUID, base64 `.p8` (written to a temp `APPLE_API_KEY_PATH`) |
| `WINDOWS_SIGN_CERT_PFX_B64` / `WINDOWS_SIGN_CERT_PASSWORD` | Authenticode PFX (OV or EV) |
| `TAURI_SIGNING_PRIVATE_KEY` / `TAURI_SIGNING_PRIVATE_KEY_PASSWORD` | Tauri updater minisign private key (content or path) and its password (empty when the key has none). Used only when the supplied profile carries an updater public key, and only by the signing step. See [§ In-app updates](#in-app-updates). Never the same material as the Apple or Authenticode credentials. |

**macOS:** when `sign` and the Apple secrets are set, import the PKCS#12 into a
temporary keychain after both `npm ci` steps. `Build Sharecut Studio web dist` and
`Install desktop CLI` run as prep steps beforehand so `gui/web/dist` is ready before
sidecar freezing/signing and desktop JS dependencies are cached and installed before any
signing material is unpacked. Ordinary builds freeze the sidecar afterward; extension
builds download the already-frozen runtime and use only `--codesign-only`, which signs
nested Mach-O without installing or importing the wheel. The `Tauri bundle (macOS app)`,
`Tauri bundle (Windows NSIS)`, and `Linux Debian package` steps all call
[`scripts/desktop/build_desktop.sh`](../scripts/desktop/build_desktop.sh) with
`SHARECUT_SKIP_DISTRIBUTION_CONFIG=1` (reusing the pre-generated
`PODCAST_DISTRIBUTION_TAURI_*` overlay), `SHARECUT_SKIP_WEB_BUILD=1`,
`SHARECUT_SKIP_SIDECAR=1`, `SHARECUT_SKIP_DESKTOP_INSTALL=1`,
`SHARECUT_SKIP_UPDATER_ARTIFACTS=1`, `SHARECUT_TAURI_BUNDLES=app|nsis|deb`, and
`SHARECUT_SKIP_DMG=1` on macOS. That keeps the macOS job on the same path as
`make desktop-build` (`tauri build --bundles app` followed by `pack_macos_dmg.sh` as its
own post-build step). In an ordinary build, nested Mach-O in `sharecut-runtime` is signed during freeze when
`APPLE_SIGNING_IDENTITY` is in the environment. The `.app` is checked with
`codesign --verify --deep --strict`. The keychain is deleted in an `always()`
step. The matrix has a native Apple Silicon leg (`macos-15`, artifact
`sharecut-macos-arm64-dmg`) next to the Intel leg. Each macOS leg checks
`uname -m` against its expected architecture, so neither can be Rosetta-built.
FFmpeg payloads and the sidecar freeze already select their target from the
host triple (`contracts/ffmpeg-artifacts.json` pins `aarch64-apple-darwin`).

**Windows:** [`scripts/desktop/sign_windows_authenticode.sh`](../scripts/desktop/sign_windows_authenticode.sh)
imports the PFX into the current-user store and signs by thumbprint
(`signtool sign /fd sha256 /tr http://timestamp.digicert.com /td sha256 /sha1`)
so the PFX password is not on the `signtool` command line. Sidecar
All three launcher `.exe` files are signed **before** `tauri build`, then the NSIS
`*_x64-setup.exe` after; each call also runs `signtool verify /pa`. The inner
`SharecutStudio.exe` payload stays **unsigned** (this repo does not set
`windows.certificateThumbprint` in `tauri.conf.json`, which would bake a
thumbprint into FOSS config). Installer SmartScreen can pass while the launched
binary is still unknown-publisher — a tester residual until a post-compile
sign+repack exists. Azure Trusted Signing is not wired. The DigiCert HTTP
timestamp URL is acceptable for this release job only. GitHub-hosted VMs discard
leftover PFX/keychain files at job end; that bound does not hold on self-hosted
runners.

Signing steps use `set +x` and never print secret env. Each OS job writes
`signed: yes` (job succeeded after verification), `attempted` (signing was
requested but a later step failed), or `no` to the job summary. Windows signed
jobs also note `windows payload exe: unsigned`. Artifact names
(`sharecut-linux-appimage`, `sharecut-linux-deb`, `sharecut-windows-nsis`, `sharecut-macos-x64-dmg`,
`sharecut-macos-arm64-dmg`) do not change when signing. Matrix `fail-fast: false`, so one green OS does not
mean the whole signed matrix succeeded.

Private funnel caller (pin the reusable workflow `@` to a full SHA, not
`@main`):

```yaml
jobs:
  bundle:
    uses: calebn/sharecut-studio/.github/workflows/release-desktop-build.yml@0123456789abcdef0123456789abcdef01234567
    with:
      version: "0.1.0"
      sign: true
      source_repository: calebn/sharecut-studio
      source_ref: abc1234567890abcdef1234567890abcdef12345678
      distribution_profile_json: ${{ vars.DISTRIBUTION_PROFILE_JSON }}
      extension_artifact_name: private-extension-wheel
      extension_wheel_sha256: 0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
    secrets: inherit
```

`platforms` (default `all`) picks the legs to build: `all`, or a comma list of
`linux`, `windows`, `macos-intel`, `macos-arm64`. An operator who builds and
notarizes both macOS architectures locally passes `platforms: linux,windows` and
spends no macOS runner minutes. An unknown name fails the run before any runner
starts. A skipped leg reports no check names, so a required-check rule must not
name the `bundle` or `prepare-extension-runtime` legs it may skip. The private
operations repo requires all four platforms at publish time
(`release_upload --required-platform`). CI publishing therefore needs
`platforms=all`; with `platforms: linux,windows` the operator adds the locally
built `mac-arm64` and `mac-x64` DMGs through the ops repo's local publish script
(`scripts/publish_desktop_release.sh`).

`source_repository`, when set, must be `calebn/sharecut-studio` and `source_ref`
must be a 40-character commit SHA. Before any checked-out repository code, package install,
or secret-bearing step runs, the workflow checks that exact SHA is reachable from the protected
`main` branch. Checkout uses `persist-credentials: false`; a supplied read-only checkout key is
removed before the unsigned extension preparation installs a wheel. A source SHA outside `main` can build
only with `sign=false`; its artifact job has no signing Environment, while Apple, Windows, and
object-store credential paths remain unavailable. PR builds are unsigned.
The caller supplies its validated distribution profile as build metadata. The
reusable build writes it only to the runner temporary directory before exporting
`PODCAST_DISTRIBUTION_PROFILE`.

The caller must store the secret **values** on Environment **`desktop-signing`**
in the **caller** repo. While `sign=true` binds that environment, GitHub
Environment secrets win over repo secrets — `secrets: inherit` of repo-only
secrets will look empty and the job fails closed. Restrict that Environment to
`main`/tags in GitHub settings (not YAML); a `sign=true` dispatch of a feature
branch fails source trust before checkout, so that branch cannot run with the certs.

Funnel callers should set their own `concurrency` group if overlapping runs
would clobber the same artifact names.

Release callers own installer publishing, distribution metadata, and cache
invalidation. This reusable build workflow stops after its Actions artifacts are
available. They expire after one day, so callers must publish or copy them within
24 hours.

## In-app updates

The desktop app checks a static feed and installs a signed update through the
Tauri 2 updater plugin. The native menu offers **Check for Updates…**, and the item reads
**Update to vX Available…** (with the real version for X) once the host finds a
newer version.

**Profile fields.** `updater_endpoint` (public HTTPS URL of the feed, for
example `https://cdn.sharecut.studio/desktop/latest.json`) and
`updater_public_key` (the base64 text of the `.key.pub` file that
`tauri signer generate` writes; one line, at most 2048 characters). Both are
required keys in the profile, and both are `null` or both are set. The loader
checks that the key decodes to a minisign **public** key file and refuses
anything that decodes to a private or secret key, without echoing the value. The
checked-in development profile has both `null`, so contributor builds never
check for updates. `build.rs` bakes the two fields into the host as Rust
constants, and the host injects the updater plugin config from them at startup;
the Tauri overlay carries no updater data and `tauri.conf.json` has no
`plugins.updater` or `bundle.createUpdaterArtifacts` (Tauri would then need the
private key during the build). `podcast config check --mode
distributor` reports the state (a warning when updates are disabled).

**Guard rule.** A build only takes an update whose signature verifies against
the public key baked into that build. The key is a trust root in the same way as
the Apple Developer ID. Keep `bundle_identifier` stable across releases: the
updater replaces the installed app in place, and a changed identifier makes
the update a different app to the OS.

**Host flow.** The native host drives the updater from Rust; the loopback
page gets no updater command. A quiet check runs after the engine is healthy,
and **Check for Updates…** (the app menu on macOS and Linux, **Help** on
Windows) runs one on request. The steps are: download and verify the
signature, re-read the recording guard, check that the install location is
writable, stop the engine, install, and relaunch. The engine runs from inside
the bundle being replaced, so it is always stopped before the swap on every
platform. If the install fails after that, the host starts the engine again on
the old version, the item reads **Update failed — retry…**, and the message says
ShareCut Studio is still on the old version (only if the engine cannot restart
does it say to restart the app). Once files are replaced the item reads **Restart to Finish Update…**
instead of downloading again.

- **Recording.** No update is downloaded-and-installed, and no relaunch happens,
  while the `sc_close_guard` marker is present or unreadable. The guard is read
  at click time, after the download, and inside the exit request itself. There
  is no "update anyway" choice. A click while recording gets the message
  "Finish or stop recording first, then check for updates again." Failures that
  happen while the guard is active are logged, not shown, so no sheet covers the
  recording UI. The menu label carries the state and the 60 second guard poll
  re-offers a launch update later; a version the user declined is not offered
  again that session.
- **Recording during a download.** If a recording starts while a long download
  runs, the install is skipped, the download is discarded, and the item stays on
  **Update to vX Available…**.
- **Unwritable location.** The host probes the folder that holds the app (the
  `.app` parent on macOS, the AppImage parent on Linux). On macOS the host also
  needs to own the `.app` or its parent folder, because `/Applications` is sticky
  and another user's bundle cannot be swapped. If it is not writable or owned
  it does not self-install, because the plugin would raise an administrator
  prompt with no time limit. It shows a notice instead: "Move ShareCut Studio to
  Applications first" for a disk image or translocated app, otherwise
  a pointer to the download page.
- **Network timeouts.** The feed check has a 30 second limit. The download has
  only connect and read-stall limits, so a large bundle on a slow link is not cut off.

**Key roles and rotation.** The updater key pair is separate from Apple and
Authenticode credentials. The private key signs every update bundle. The
public key ships inside every installed app.

| Event | Consequence |
|-------|-------------|
| Private key leaked | Anyone holding it plus control of the feed host can push code to every install. Rotate at once. |
| Private key lost | No new update verifies in the installed base. Users must reinstall by hand from a new installer that carries a new public key. |
| Rotation | Ship a release signed with the **old** key that carries the **new** public key, then switch signing. Skip that step and installs stop updating. |

Generate the pair once, on the operator's machine, and store the private key and
password only in `desktop-signing` secrets and the operator's password manager:

```bash
npm --prefix gui/desktop run tauri -- signer generate -w ~/.tauri/sharecut-updater.key
```

**Signing flow.** Builds never see the updater private key. The build runs
with the ordinary overlay and produces the installers. Then one step,
[`scripts/desktop/sign_updater_artifacts.sh`](../scripts/desktop/sign_updater_artifacts.sh), signs
the final shipped bytes with `tauri signer sign --app-version <version>`. The
key and password are in the environment of that one step only. CI and a local
operator run this same script, so they produce identical artifacts:

- macOS: `stage_updater_bundle.sh` tars the signed and notarized `.app` into
  `<Product>_<version>_<arch>.app.tar.gz` with the `.app` directory at the
  archive root, the layout Tauri's own updater tarball has. It then extracts the
  tarball and, for a signed build, runs `codesign --verify --deep --strict` and
  `stapler validate` on the app inside. `sign_updater_bundle.sh` signs the
  tarball.
- Windows: the final NSIS `*-setup.exe`, after any Authenticode signing. Because
  signing happens last, no re-sign step exists.
- Linux: the AppImage.

In CI this runs only with an updater profile and `sign=true` on a source
reachable from `main`. A caller that cannot supply the Apple and Windows signing
secrets sets `sign_updater=true` instead (with `sign=false`). That signs only the
Windows NSIS installer and the Linux AppImage with the updater key, needs only
`TAURI_SIGNING_PRIVATE_KEY` on those legs, and produces no macOS updater bundle:
an unsigned `.app` must never reach the feed. The operator adds the two macOS
bundles from the Developer ID signed and notarized apps (see
[§ Local operator build](#in-app-updates)); `sign=true` still produces all four. The workflow fails closed before the build when the
`TAURI_SIGNING_PRIVATE_KEY` secret is empty. With `sign=true`, the Windows leg also fails closed when the Authenticode secrets are missing; a caller that ships Windows unsigned (the beta) passes `require_windows_signing: false` to sign macOS and updater bundles only. Each leg uploads its bundle and
`.sig` under a separate artifact name. The installer artifact names do not
change.

The Linux leg joins `desktop-signing` based on the caller's
`distribution_profile_json` input (read by `jq` before any checked-out code
runs), while the build reads the profile file. With an empty input the build uses
the checked-in development profile, which has no updater, so no updater
artifacts are produced and no key is needed.

| Leg | Updater artifact | Contents |
|-----|------------------|----------|
| macOS Intel | `sharecut-macos-x64-updater` | `<Product>_<version>_x64.app.tar.gz` + `.sig` |
| macOS Apple Silicon | `sharecut-macos-arm64-updater` | `<Product>_<version>_aarch64.app.tar.gz` + `.sig` |
| Windows | `sharecut-windows-nsis-updater` | NSIS `*-setup.exe` + `.sig` |
| Linux | `sharecut-linux-appimage-updater` | `*.AppImage` + `.sig` |

Notes on the table:

- The version and architecture in the macOS name let Intel and Apple Silicon
  bundles share one feed directory. The DMG step copies, never rebuilds, the
  notarized app, so the tarball holds the same app as the DMG.
- `--app-version` binds the version into the signature's trusted comment. The
  [locked Tauri CLI](../gui/desktop/package-lock.json) supports the flag.
- A build without the trusted `sign=true` path (forks, feature branches, unsigned
  dogfood) skips the signing step, uploads no updater artifacts, and says so in
  the job summary: it is not updatable from the feed.
- `build_update_feed.py` does not verify minisign signatures: that needs an
  Ed25519 library, which the project does not depend on. The guards are the
  signing step and a round trip, installing an older build and updating it from
  the real feed.
- Windows ships **unsigned** for the beta ([§ Beta signing status](#beta-signing-status)).
  The minisign signature still protects the update, but a SmartScreen warning
  appears on first install. On a real Windows machine, verify that the NSIS
  update replaces the running install, keeps the user's PATH choice, and
  restarts the app. CI does not exercise this.
- Linux `.deb` installs are managed by the system package manager, so the app
  shows only a notice there. AppImage updates replace the AppImage file.
- Every update is a **full download** of the bundle (no delta updates). The macOS
  sidecar runtime makes each bundle large, so budget CDN egress for the full size per
  update.

**Feed format.** `latest.json` follows the Tauri static format:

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

Tauri validates every platform entry before it compares versions, so one
malformed entry blocks all updates. [`scripts/build_update_feed.py`](../scripts/build_update_feed.py)
builds and extends the file from bundles and their `.sig` files. It refuses
`http` URLs, missing or empty signature files, bundles whose name does not match
the platform, and a merge into a feed of another version. It never prints
signatures, writes atomically, and gives the same output when rerun with the
same inputs. Each platform can be added in its own run:

```bash
BASE=https://cdn.sharecut.studio/desktop/0.2.0
scripts/build_update_feed.py --version 0.2.0 --base-url "$BASE" \
  --notes-file RELEASE_NOTES.md \
  --platform darwin-x86_64=dl/ShareCutStudio_0.2.0_x64.app.tar.gz \
  --output latest.json
scripts/build_update_feed.py --version 0.2.0 --base-url "$BASE" \
  --platform darwin-aarch64=dl/ShareCutStudio_0.2.0_aarch64.app.tar.gz \
  --merge latest.json --output latest.json
```

Upload the bundles first, then publish `latest.json` last, so the feed never
points at a missing file. Hosting (`cdn.sharecut.studio`) and cache invalidation
belong to the private operations repository.

**Local operator build.** `make desktop-build` follows the same flow. It holds the
key out of the build and hands it to `sign_updater_artifacts.sh` at the end, so
it needs `TAURI_SIGNING_PRIVATE_KEY` (content or path) when the profile has an
updater, and stops before building when it is missing.
`SHARECUT_SKIP_UPDATER_ARTIFACTS=1` builds without an update bundle. The signing script passes a key file path to the CLI as `TAURI_SIGNING_PRIVATE_KEY_PATH`, because the CLI only reads a file from that variable. CI builds
Apple Silicon natively, so the arm64 bundle is a first-class feed entry. To build
it on an arm64 Mac instead (for example to notarize on the operator's own
account), set the Apple variables from
[§ Local codesign and notarization](#local-codesign-and-notarization), then:

```bash
export TAURI_SIGNING_PRIVATE_KEY=~/.tauri/sharecut-updater.key   # path or content
export TAURI_SIGNING_PRIVATE_KEY_PASSWORD='…'
PODCAST_DISTRIBUTION_PROFILE=./distribution.json make desktop-build
UPD=gui/desktop/src-tauri/target/release/bundle/updater
scripts/build_update_feed.py --version 0.2.0 --base-url "$BASE" \
  --platform darwin-aarch64=$UPD/*_aarch64.app.tar.gz --merge latest.json --output latest.json
```

A Linux AppImage from `make desktop-linux-appimage-docker` is signed afterward
with `scripts/desktop/sign_updater_bundle.sh <file>`.

## Version bumps

Routine version-only release refreshes use a narrow CI plan. Before merging the release PR, complete the [full final-head validation procedure](testing-ci.md#release-refreshes-and-final-validation), including current base-branch integration and every existing Shipping gate. A lightweight green release PR is not release-ready by itself.

The version changes once per tester build, not per merge. The updater offers an update
only when the feed's version is higher than the installed one, so each published feed
needs a new number, and per-merge bumps would conflict across parallel PRs for nothing a
tester can see.

[release-please](../.github/workflows/release-please.yml) runs only when started by hand
(`workflow_dispatch`: the Actions tab, or `gh workflow run release-please.yml --ref develop`), not on pushes
to `main`, so the release PR does not re-run CI on every merge. A run opens or refreshes one
"release" PR on the base branch (`develop`, from `config/branches.json`); it reaches `main` with
the next nightly promotion. A run refuses to start while the last manifest-touching commit (the last commit that changed
`.release-please-manifest.json`) on the base branch is not yet on `main`. This guard applies only when
the dispatched ref carries it: the `develop` copy of `release-please.yml` has it, `main`'s copy has none
until the first promotion carrying this change lands. The guard checks the last manifest-touching commit, and the tag is cut at the merged release commit, which is normally that commit, so the tag is tied to `main` unless that commit touched no manifest. Dispatch it from
the base branch. The repository secret
`RELEASE_PLEASE_TOKEN` must exist, because with the fallback `GITHUB_TOKEN` the release PR gets
no required checks and cannot merge. The run reads the Conventional Commit subjects merged since the last release
(`feat`, `fix`, `perf`, `revert`, or a `!` breaking marker), proposes the next version and
the changelog, and bumps `pyproject.toml`, `src/podcast_mcp/__init__.py`,
`gui/desktop/package.json` and its lock, `tauri.conf.json`, `Cargo.toml` and `Cargo.lock`
and `uv.lock` together (CI installs with `uv export --locked`, which fails on a stale project
version in `uv.lock`). Merging that PR is the decision to cut a build, and a second manual run after the merge
creates the `vX.Y.Z` tag and GitHub release; it builds nothing. The operator then builds from that tag and publishes the feed ([In-app
updates](#in-app-updates)).

- **Plain `MAJOR.MINOR.PATCH` only.** No `-beta.1`. The Windows MSI target accepts only
  numeric pre-release parts, and the Mac bundle version is three integers. Beta is shown
  in the product, not the version.
- **Stays 0.x.** Below 1.0, a feature bumps the patch and a breaking change bumps the
  minor (`bump-minor-pre-major`, `bump-patch-for-minor-pre-major` in
  `release-please-config.json`). `scripts/version_policy.py`, run by
  `tests/test_version_policy.py` in the required pytest job, fails when any version
  location disagrees or the major is above `MAX_MAJOR` (0). A `Release-As: 1.0.0` commit
  footer cannot get past it. Going to 1.0 means changing `MAX_MAJOR` on purpose.
- **Commit subjects matter.** A subject release-please cannot parse is skipped without
  a warning, so `scripts/check_conventional_commits.py` fails a PR with one. Merges are
  rebase-only, so every PR commit reaches `main` as written.
- **Token.** The release PR must start CI, which a PR opened with the default
  `GITHUB_TOKEN` does not. Set the repository secret `RELEASE_PLEASE_TOKEN` (a PAT or app
  token with contents and pull-requests write) and allow Actions to create pull requests.

## Freeze the project format before tester delivery

Before sharing each beta tester build, including later builds with the same
persisted project version:

1. Build from the recorded producer commit with a committed, current
   `schemas/episode.project.shape.lock.json`.
2. Use that actual build to save a miniature project with populated editable
   sections and complete undo/redo history. Leave the cursor below the tip so
   the capture includes a redo state. Stop editing the workspace.
3. From the same unchanged producer checkout, run
   `scripts/freeze_project_fixture.py` with that workspace, build receipt,
   producer commit, and capture time. Follow the
   [capture command](project-format.md#capture-a-tester-build).
4. Review and commit the unchanged saved bytes, frozen shape lock, and appended
   `tests/fixtures/project_compat/releases.json` entry. Run the compatibility
   check against the delivery branch's trusted base.
5. Confirm the capture is committed before delivering the installer to testers.
   If delivery is uncertain, retain the capture until the delivery is resolved.

Private delivery activates the compatibility rule even without a GitHub Release.
CI cannot discover that delivery itself. Do not mark development-generated JSON
as released evidence. After the first delivery, a persisted-shape change ships
with a version bump, real CLI upgrade, and old-fixture tests in the same change.
The [format policy](project-format.md#compatibility-boundary) defines the check.

## Identity / testers

Bundle identifiers, deep-link schemes, and trust URLs come from the selected
distribution profile. Testers should remove superseded builds when an identifier
changes. Loopback ownership (exclusive bind, ephemeral port, boot-token health,
socket-to-process verification, and WebView allowlisting) is required before
sharing installers.

## Waveforms in the WebView

Clip waveforms rasterize in a module worker, using WebGL2 on an
`OffscreenCanvas` ([waveform.md § Renderer](waveform.md#renderer)). WebView2
(Windows) and WKWebView on supported macOS releases provide that.
If a WebView lacks WebGL2 support or loses its GPU context, the worker uses a
CPU rasterizer that draws the same pixels. The main
thread only blits bitmaps either way. `.timeline-area[data-waveform-backend]`
shows which backend ran (`webgl2`, `cpu-worker`, or `none` without
`Worker`).

## Menu panels in the WebView

Menu panels are Popover API elements ([gui-mobile.md § Menu popover support](gui-mobile.md#menu-popover-support)).
WKWebView on macOS 14 and later and WebView2 provide the API. The app
feature-detects it. WebViews without the API use a fixed-position panel,
which a clipping ancestor can crop.

## Record microphone and camera (WebView)

Recording in the packaged WebView is the same Worklet path as the browser
guest. The host's camera on the Record stage (live and recorded, behind
`PODCAST_VIDEO`) is opened by the same page. macOS TCC needs a usage string
for each; hardened runtime needs the audio-input and camera entitlements.
Merge files (Tauri 2 looks next to `tauri.conf.json` and also accepts
`bundle.macOS.infoPlist` /
[`bundle.macOS.entitlements`](https://v2.tauri.app/reference/config/#macosconfig)):

| File | Why |
|------|-----|
| [`gui/desktop/src-tauri/Info.plist`](../gui/desktop/src-tauri/Info.plist) | `NSMicrophoneUsageDescription` and `NSCameraUsageDescription`. |
| [`gui/desktop/src-tauri/Entitlements.plist`](../gui/desktop/src-tauri/Entitlements.plist) | `com.apple.security.device.audio-input` and `com.apple.security.device.camera` plus the usual WebView/sidecar CS exceptions (JIT, unsigned executable memory, disable library validation). Not App Sandbox. |

The WebView permission **handler** allows microphone and camera only for the discovered
engine origin `http://127.0.0.1:{port}` (`sharecut::decide_webview_media`,
unit-tested, no Tauri imports). The
[desktop lockfile](../gui/desktop/src-tauri/Cargo.lock) records the resolved
Tauri, wry, and WebView2 bindings. The Windows adapter uses `windows-core`
directly for WebView2 COM results and strings. Update it alongside
`webview2-com` so both use the same COM types. Tauri provides
[`Builder::on_permission_request`](https://github.com/tauri-apps/tauri/blob/tauri-v2.12.1/crates/tauri/src/app.rs#L1890)
and `WebviewBuilder::on_permission_request`. Both callbacks receive a
`Webview` and `PermissionKind`, but no request origin. The adapters retain
[`Webview::with_webview`](https://docs.rs/tauri/2.12.1/tauri/webview/struct.Webview.html#method.with_webview)
to check each request's origin against the engine origin:

- macOS WKWebView: `WKUIDelegate` `requestMediaCapturePermissionForOrigin`
  (forwards other selectors to wry’s delegate via `respondsToSelector:` /
  `methodSignatureForSelector:` / `forwardingTargetForSelector:`).
- Windows WebView2: `PermissionRequested` → allow `Microphone` and `Camera` iff the
  origin predicate passes; deny everything else. COM errors call `SetState(DENY)` so
  the request does not hang.
- **Linux / AppImage: unsupported for the loopback allowlist.** No
  `webkit_permission_request` adapter ships; WebKitGTK’s default prompt applies.
  Record-in-browser is the supported Linux guest path. Porting
  `decide_webview_media` onto WebKitGTK is follow-up.

Do **not** widen `capabilities/default.json` or add `remote.urls`. Full
deny-by-default for geolocation / notifications remains
[v1](../ROADMAP.md#packaging--trust). Handler install failures log to stderr
(`Sharecut Studio: failed to install WebView media handler`).

## Deep links

Review and record links remain HTTPS `/r/{token}` or `/rec/{token}` URLs at an exact origin
listed by the selected distribution profile (browser-first for guests without
the app). Do not mint custom-scheme-only URLs.

The host app registers only the custom schemes listed by the distribution profile.
Parse/allowlist lives in [`gui/desktop/src-tauri/src/share_url.rs`](../gui/desktop/src-tauri/src/share_url.rs)
(`parse_share_deep_link` → token + canonical HTTPS). That module has no Tauri
imports so a later iOS/Android shell can reuse it. Desktop **open** is a
thin adapter: `tauri-plugin-shell` opens the allowlisted URL in the system
browser. The packaged WebView stays splash + `127.0.0.1:{engine}` (loopback
squat). A share deep link is always **guest review**, never “open as a local
project.”

For a profile whose scheme is `example-studio` and share origin is
`https://share.example.test`, `example-studio://r/{token}` constructs
`https://share.example.test/r/{token}`. Tokens must use the current coolname
slug format. Loopback HTTP remains available for development.

**macOS:** schemes come from `tauri.conf.json` → bundled `Info.plist`
`CFBundleURLTypes`. Runtime `register_all()` is unsupported. Launch-by-URL
and clicks while running both use `on_open_url`. `get_current()` is Windows
and Linux argv (cold start of a second process that single-instance then
forwards). `tauri-plugin-single-instance` (registered first, `deep-link`
feature) focuses the existing window so a second Dock launch does not spawn
another sidecar. Test with an installed `.app` under `/Applications` and
`open 'example-studio://r/{token}'` — `tauri dev` does not fully exercise Mac scheme
registration.

**Windows / Linux:** the OS delivers the URL as argv to a new process;
single-instance forwards it into `on_open_url`. Linux AppImage (and Windows
debug) calls `register_all()` so a `.desktop` / protocol handler exists without
an extra launcher. Packaged Windows release uses installer protocol keys from
`tauri.conf.json` instead of `register_all()`, which can rewrite HKCU to a
stale exe path.

**iOS / Android (not built):** `plugins.deep-link.mobile` in
the generated Tauri overlay declares HTTPS + `/r/` + `/rec/` and the profile’s
custom-scheme fallback. `appLink` stays **false** until site-root AASA is
live; flip it to `true` then. A future adapter should navigate `gui/web` to
guest `/r/{token}`, not Safari and not a sidecar. Associated Domains /
site-root AASA remain ROADMAP — do not add the entitlement until that AASA
is live.

Universal Links, if used, are managed by the distributor's web deployment.

## Project files

A project is a folder whose entry file is `episode.sharecut` (JSON). Release builds
whose profile sets `project_file_association` claim the `.sharecut` extension (see
[the distribution profile](#distribution-profile) above, #2691); the dev identifier
`studio.sharecut.dev` never claims it. Launching with a project path and the macOS open event are not wired: the
single-instance callback drops argv, and Home opens projects through
`POST /api/project/open`.

## Related

- [`gui/desktop/README.md`](../gui/desktop/README.md)
- [`docs/setup.md`](setup.md) — contributor bootstrap
- [`docs/extension-seams.md`](extension-seams.md) — FOSS collaboration vs hosted provider
- [`docs/host-online-relay.md`](host-online-relay.md) — self-host relay
- [`ROADMAP.md`](../ROADMAP.md) — CDN / sidecar / notarization rows

### Bundled native audio tools

The sidecar contains `sharecut-runtime/ffmpeg/bin/ffmpeg` and `ffprobe`, with
`.exe` suffixes on Windows. Fresh freeze, `--ensure`, repair and CI use the
same `scripts/ffmpeg_payload.py` importer and target catalog. Complete archive
SHA256 admission happens before extraction or execution. The pinned producer
manifest defines a closed file inventory. Pair, source, notices and rebuild
materials must match it. Failure clears `.freeze-complete`. A replacement stages
one complete payload before publication. During replacement, the old directory
stays in a durable sibling `.<output>.previous` until publication succeeds.
Caught interruption restores it when the output is absent. The next importer
call recovers an interrupted rename or proves the published output before
discarding the previous directory. Disposable `.<output>.work` holds only the
archive and candidate. Unsafe publication roots and unrecognized work members
fail without cleanup. Explicit archive admission precedes recovery changes.
Builds isolate output directories and write them sequentially. Replacement has
a brief missing-path interval between two renames, without a portable atomic
exchange or a power-loss durability guarantee. Normal app startup does not fetch.

The production catalog in `contracts/ffmpeg-artifacts.json` pins the hosted
archive path and original producer manifest for each target; the host comes from
the [owner CDN base](#owner-cdn-base). CI and desktop packaging use this catalog. Offline verification uses the same importer with an explicit
catalog and archive. Sidecar tooling forwards `PODCAST_FFMPEG_CATALOG` and
`PODCAST_FFMPEG_ARCHIVE`; invalid explicit archives fail before installed reuse.

The dependency payload retains its original compiler and OS provenance, source
archives, upstream notices, rebuild tree, configure logs and SHA256 inventory.
`scripts/build_ffmpeg.py` remains the producer for new dependency releases.
Ordinary consumers do not compile it. Source pins establish correspondence to
reviewed inputs, without a signature-verification or byte-reproducibility claim.

Acquisition and macOS signing require the original producer bytes. An existing
signed-byte receipt cannot authorize acquisition reuse or a signing input;
acquisition replaces it with the pinned origin before executing the pair.
macOS signing admits the payload first and signs the pair through the importer.
The immutable origin manifest stays unchanged. A separate signed-byte receipt
records both executable hashes and retains the admitted archive and manifest
identity. Verification checks those hashes and each code signature. General
runtime signing excludes this pair. Existing checkout trust and certificate
separation still govern release jobs.

The launcher supplies `PODCAST_MCP_FFMPEG_BUNDLE` for GUI, packaged `podcast`,
and packaged `podcast-mcp`. It preserves explicit user executable overrides.
The resolver selects the complete exact 9.0.2 bundle ahead of ambient tools and
fails clearly if a declared bundle is damaged. See [setup](setup.md#ffmpeg-version-and-pair-policy).

## Release builds in the public repo

`.github/workflows/release-desktop.yml` is dispatched manually from `main` only and
builds the installers on free public-repo runners with
`config/distribution.production.json`. It publishes nothing; its installers are
short-lived run artifacts (see **Artifacts** below).

- **Environments:** `desktop-signing` holds the Apple, Windows and updater signing
  secrets. `desktop-extension` holds a read-only object-store key for the private
  provider wheel. Both need a required reviewer.
- **Provider wheel:** fetched from the private object store inside the preparation
  job, using the object key in the `desktop-extension` secret
  `EXTENSION_STORE_OBJECT_KEY`, and checked against the `extension_wheel_sha256`
  dispatch input (the hash is not secret). The wheel file is never uploaded as a run
  artifact, and the extension credentials stay in the one fetch step. The
  preparation job, which installs the wheel, never caches it: fork pull requests can
  restore caches saved on `main`. The frozen
  provider runtime does appear in the `prepared-extension-sidecar-*` run
  artifact and in the installers, which are published anyway; artifacts of public
  runs can be downloaded by any signed-in GitHub user, so treat the provider code as
  shipped. The environment is attached only for a source SHA reachable from `main`.
  Each prepare leg needs its own reviewer approval, in addition to `desktop-signing`
  approvals for signed legs.
- **Artifacts:** every artifact of the build lives one day. When the build ends,
  including by failure or cancellation, the `cleanup-artifacts` job (`actions: write`
  only) deletes the prepared sidecar and the smoke harness. It also deletes the
  installers and updater bundles unless the whole build succeeded with `sign` or
  `sign_updater` on. Publish a kept run with the private operations tooling within
  24 hours of the upload; after that, build again. A dry run (both inputs off) keeps
  no installers, so it only proves that the build and smoke jobs pass. `sign_updater`
  defaults to on. After a failed or cancelled run, choose **Re-run all
  jobs**: **Re-run failed jobs** cannot work, because the artifacts that the failed
  jobs need are gone. The one-day limit also applies while a leg waits for an
  environment approval, so approve all legs promptly. The exception to **Re-run all
  jobs**: if only `cleanup-artifacts` failed after a successful signed build, choose
  **Re-run failed jobs**, because the operations tooling rejects a failed run. A
  force-cancelled run skips
  the cleanup job and relies on the one-day expiry.
- **Public logs:** run logs are public. Keep `set +x` on any step that touches a
  secret, and never print a value derived from one or the wheel's key, URL or name. The fetch step masks the key, the wheel name, and the distribution name (every `-`/`_`/`.` spelling) and version parsed from the wheel filename first, so uv's install line is redacted in later steps, and reports download failures with a generic message.
