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
| Reusable installer build [`release-desktop-build.yml`](../.github/workflows/release-desktop-build.yml) | FOSS YAML; secret values stay in the calling repository's settings |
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
public key (both `null` to disable updates; see [§ In-app updates](#in-app-updates)).
`scripts/generate_distribution_config.py` produces the Tauri overlay, and `build.rs`
emits the Rust constants used for deep-link validation and bootstrap fallback. The
desktop host passes the support, privacy, repository and release-manifest links to its
sidecar as `PODCAST_DISTRIBUTION_*` values.

The optional boolean `project_file_association` (default `false`, left out of
`config/distribution.dev.json`) makes a release claim `.sharecut` project files, so
double-clicking one opens it in the app. On macOS the document gets an icon drawn from
the app icon. On Windows the NSIS installer registers the executable's icon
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
none. The compiled launchers, including packaged `podcast` and `podcast-mcp`, do the same with
the keys of the profile they were compiled with.

```bash
podcast config check --mode distributor --distribution-profile ./distribution.json
PODCAST_DISTRIBUTION_PROFILE=./distribution.json make desktop-build
```

## Local checks (CI mirror)

```bash
make test-desktop    # scaffold + sidecar launcher (rustfmt/clippy/rustc --test) + rustfmt + clippy --lib + cargo test --lib
make desktop-build   # freeze sidecar, then the platform's bundles (.app and DMG; MSI and NSIS; AppImage and .deb); signs+notarizes on macOS if APPLE_* is set
```

`make test-desktop` runs [`scripts/desktop/check_desktop.sh`](../scripts/desktop/check_desktop.sh),
the same script as the `desktop.yml` scaffold job. It needs
[rustup](https://rustup.rs/) with `rustfmt` and `clippy`. Its `cargo … --lib --no-default-features`
steps need no GTK or WebKit; on macOS it also type-checks the app binary. Rust has no
coverage % gate: host glue stays thin, and Python keeps the ≥95% gate.

[Native workload selection](testing-ci.md#native-workload-selection) says which of
these jobs a PR runs.

### Desktop shell scripts

The desktop build, check and signing shell scripts live in
[`scripts/desktop/`](../scripts/desktop/); shared helpers are in
[`lib.sh`](../scripts/desktop/lib.sh), whose header lists them.
`build_desktop.sh` runs the full pipeline for `make desktop-build`; its header lists
the skip flags CI uses. The bootstrap manifest has a single copy,
`contracts/bootstrap-assets.json`; the wheel packages it from there.

## First-run assets

Home shows a Setup card ("Get ShareCut ready") when FFmpeg or Whisper is missing. The
bootstrap routes are described in
[setup.md](setup.md#bootstrap-cache-downloads-podcast-bootstrap). To remove what Studio
downloaded, `DELETE /api/bootstrap/models/{id}` (`?whisper_model=` for one Whisper size)
returns `{ok, freed_bytes, model}`, and 409 while a download or job runs.

Default speech model is **large-v3-turbo**. Users can pick a smaller size in the Models sheet or via `./install.sh --whisper-model` / `podcast bootstrap --whisper-model`.

First run checks the bundled FFmpeg pair; nothing downloads until you ask. Get ready on Home, or
a bare `podcast bootstrap`, downloads Whisper with the recommended RNNoise, word aligner and
speaker model (and the face finder where video is on).

The desktop sidecar includes the locked AAF writer for editable session export in Deliver. The freeze verifies that the writer imports. Linux and macOS supply the required atomic directory publication.

**Open project:** Home's **Open other…** calls `POST /api/project/pick` on the Python sidecar (OS dialog), the same API as a system browser on `http://127.0.0.1:8765`, and Mod+O opens Home. A path field replaces the dialog when no dialog tool is available. A device with no folder picker (`host.folder_picker` false in `GET /api/bootstrap/status`, the iOS app) shows neither Open other nor Find, ignores Mod+O, and tells the person to remove a moved card. The desktop `tauri-plugin-dialog` is reserved for native dialogs from Rust; it is not used as a project picker.

**Open a project file from the system:** a `.sharecut` path reaches the app from the command line at launch, from a second launch while the app runs (which focuses the window first), and from macOS file-open events. [`project_file.rs`](../gui/desktop/src-tauri/src/project_file.rs) filters what arrives (local files only), and the engine re-validates every path. A path that arrives before the page is ready is held, latest wins, and opened when the page loads. The engine accepts a file named `episode.sharecut` (and adopts the retired entry file name as that); a renamed copy says `Open failed: ...` in the status line.

## Closing while recording

While a host or guest full-quality recording is active or finalizing (or this page holds
camera video or a removed guest's take that is nowhere else), closing or quitting the app
asks for confirmation. Cancel keeps the window and the recording open. The web client
marks its loopback URL with `sc_close_guard`
([`useDesktopCloseGuard.ts`](../gui/web/src/desktop/useDesktopCloseGuard.ts)) and the
native host reads it ([`close_guard.rs`](../gui/desktop/src-tauri/src/close_guard.rs)); a
marker it cannot read or understand still asks.

A failed full-quality recording finalization leaves confirmation armed. If the microphone
disappears as Stop arrives, the guard remains armed until the local WAV and metadata flush
completes. A successful retry clears the current recording's finalization warning; an older
session's failed disposal stays armed because a new session cannot repair its WAV. Guest
producers and guests who declined recording do not get a full-quality recording warning
from room state alone. New and Open project navigation is blocked while the marker is
armed (in a plain browser tab, which gets no marker, while that tab reports the same risk).

Dock Quit and OS shutdown can bypass the app menu; they remain best-effort paths.

The loopback page receives no Tauri plugin capability, performs no native IPC,
and never gets permission to destroy a window. Do not widen
`capabilities/default.json` or add `remote.urls` to support this guard.

Pinned bootstrap assets, when a distributor elects to mirror them, are described
by [`contracts/bootstrap-assets.json`](../contracts/bootstrap-assets.json). Its
Hugging Face rows are commit-pinned except the two iPhone whisper.cpp model files,
which track `main` and are held by their sha256 and size pins. Third-party model and
library licenses are summarized in
[`THIRD_PARTY_NOTICES`](../THIRD_PARTY_NOTICES). The
manifest lists the Whisper mirror plan, RNNoise, the speaker model, the video face
finder and the two iPhone whisper.cpp files. The speaker model carries an
`owner_path` on the owner CDN instead of a host:
official builds embed the CDN origin at build time (see
[Owner CDN base](#owner-cdn-base)), so they download it with no mirror (a mirror
copy is optional) and a source build has no default. The recommended word
aligner is intentionally absent and downloads from its upstream pin via
`podcast bootstrap --component word-aligner`; Studio's Get ready card and Pipeline tab
also download `word-aligner` through `/api/bootstrap/run`.

## Owner CDN base

The speaker model and the prebuilt FFmpeg archives are served from the owner CDN
(`cdn.sharecut.studio`), a documented first-party exception. Their contracts hold relative
paths and sha256 pins only. The origin is a build-time default from
`PODCAST_OWNER_CDN_BASE`, which `scripts/build_sidecar.py` records in the gitignored
`contracts/owner-cdn.json` for the frozen wheel. A source or fork build has no base unless
it sets one; see [setup.md § Speaker model](setup.md#speaker-model) and
[§ Acquire the pinned FFmpeg pair](setup.md#acquire-the-pinned-ffmpeg-pair).

An official release build sets `PODCAST_OWNER_CDN_BASE` (from the repository variable
`SHARECUT_OWNER_CDN_BASE`) and `PODCAST_REQUIRE_OWNER_CDN=1`; with the latter the build
fails, naming the missing base, instead of shipping a sidecar whose speaker download
cannot work. No Rust or distribution-profile field is involved.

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

The Python sidecar and bundled `ffmpeg` CLI are **desktop-only**. A later native
iOS/Android app is not an `externalBin` port — in-process libav, same React UI.
Deferred path and interim constraints: [cross-platform-byok.md](cross-platform-byok.md).

<a id="ios-app-3810"></a>
**iOS app.** `make ios-sim` builds the Simulator app and launches it. It
needs `make ios-ffmpeg-sim` and `make ios-whisper-sim` first (the second needs `cmake`, for
example from Homebrew). The app embeds Python, FFmpeg and whisper.cpp as frameworks; there
is no sidecar process. It builds for iOS 17.0 or later. Projects live in the app's Documents
folder and show in the Files app. No team ID, certificate or profile is in the repository:
the Simulator build takes a placeholder team from `APPLE_DEVELOPMENT_TEAM`.

- **Without the audio framework.** If the engine cannot use the in-process FFmpeg library, status
  reports the tools `missing` and every model `unsupported`, and Home refuses Import audio and
  Record.
- **Models on the phone.** The word aligner and speaker model are ONNX models and the phone
  has no onnxruntime, so they stay unsupported. Transcription runs in-process through
  whisper.cpp with the two model files in
  [transcribe-backends.md](transcribe-backends.md#iphone-models), and its words keep
  whisper.cpp's token times; no word aligner re-times them. RNNoise runs through FFmpeg, so
  it can be offered once the in-process FFmpeg backend is installed; without
  `Whisper.framework` the Whisper row is unsupported.
- **Not there yet.** Recording, Universal Links and CI signing. A signed build in TestFlight
  is the release tool below; a run on a device is the owner's.
- **Received files.** Files, Mail and AirDrop can offer ShareCut for `.sharecutseg` and
  `.sharecutkit` (`.zip` is not claimed). Mail and AirDrop copies can land in
  `Documents/Inbox` and are not swept yet (a known follow-up). The app keeps its own copy in a
  temporary inbox ([`open_bundle.rs`](../gui/desktop/src-tauri/src/open_bundle.rs); limits and
  sweeping are there), and the page imports from that copy ([gui-mobile.md](gui-mobile.md)).
  After a reload or an engine restart the app offers again the files it handed to a page in
  this run (the newest 16) while their copy is under an hour old.
- **Share links.** The share registry and identity store sit under
  `Library/Application Support/ShareCut/state`, never in the Files-visible Documents folder
  ([persistence.md](persistence.md#decision-share-tokens-stay-in-private-storage)).
- **Start and layout.** [`lifecycle.rs`](../gui/desktop/src-tauri/src/lifecycle.rs) holds the
  start and foreground-recheck deadlines and what a person sees when they pass.
- **Store metadata and privacy.** The template's Info.plist sets `ITSAppUsesNonExemptEncryption`
  to `false` (owner declaration, 2026-11-14: the app uses only the system and Python TLS stacks for
  HTTPS and ships no other cryptography). In a release-tool build the name under the icon is the profile's `short_name`,
  else its `product_name`.
  The required-reason codes in the privacy manifests were written from memory;
  `contracts/ios-privacy.json` records that they are not confirmed against Apple's page, so
  validate and Apple's processing mail are the check. The app manifest
  (`src-tauri/ios/PrivacyInfo.xcprivacy`) declares no tracking, no collected data and three
  required-reason categories, found with `nm -u` over every Mach-O of an unsigned device
  release `.app`: file timestamp (`C617.1`, the app reads timestamps only inside its own
  container), system boot time (`35F9.1`, `time.monotonic`) and disk space (`E174.1`,
  `os.statvfs`). Neither `Python.xcframework` nor any wheel ships its own `.xcprivacy`. The
  desktop `Info.plist`'s microphone and
  camera usage strings are merged into the iOS app and ship: an unused usage string is harmless,
  and recording arrives in a later stage.
- **Build pieces.** `scripts/ios/ios_sim.sh` drives the Simulator build;
  `scripts/ios/build_payload.py` assembles the Python payload from the pins in
  `contracts/ios-runtime.json`; `make ios-ffmpeg-device`/`-sim` and `make ios-whisper-device`/`-sim`
  build the native frameworks; `gui/desktop/src-tauri/ios/project.yml` is the Xcode template.
  `assemble` puts every slice already built into the xcframework, so a device-only build keeps an
  earlier Simulator slice; a checkout that never ran the `-sim` target has none. A release build
  sets the Rust remap flags in the Xcode template's Rust build phase, not only in
  `CARGO_TARGET_AARCH64_APPLE_IOS_RUSTFLAGS` as the iOS stage 2 spec line has it: Xcode hands a
  script phase only its own build settings, never the caller's `RUSTFLAGS`. The release tool does
  not set that variable.
- **Build-machine paths.** `python3 scripts/ios/private_paths.py scan <app-or-ipa>...` fails when
  an `.app` folder or `.ipa` names this machine's home, user, build cache, Cargo or rustup home,
  checkout or temporary directory. The `dSYM` Xcode
  writes beside the archive still names the machine and is not part of the app or the `.ipa`;
  never ship it.
- **Proof.** `make ios-sim-proof` launches the app and asserts what it can from the Mac
  ([`sim_proof.py`](../scripts/ios/sim_proof.py) lists the assertions); the Home screen and
  project checks are made in the Simulator UI
  ([testing.md § iOS Simulator lane](testing.md#ios-simulator-lane)). In `results.json` each
  assertion is `observed`, `partly_observed` (`gap` names what the script cannot see),
  `not_observed` (not driven from here) or `failed`; the run exits non-zero when an assertion
  is `failed` or the engine never served. The proof reads the debug build's request audit,
  `Library/Logs/ShareCut/request-audit.jsonl`
  ([`request_audit.py`](../src/podcast_mcp/gui/request_audit.py) says what it records).

<a id="ios-native-ffmpeg-abi"></a>
**iOS native FFmpeg ABI.** iOS cannot start programs, so
[`native_ffmpeg.py`](../src/podcast_mcp/util/native_ffmpeg.py) runs `ffmpeg` and `ffprobe` argv
through five `sc_ffmpeg_*` functions that `FFmpeg.framework` exports. The functions are declared
in [`sc_ffmpeg_core.h`](../gui/desktop/src-tauri/ios/ffmpeg/sc_ffmpeg_core.h); the session,
descriptor, cancel and argv rules are in the core sources and
[that folder's README](../gui/desktop/src-tauri/ios/ffmpeg/README.md), and
`tests/test_ios_ffmpeg_shim.py` and `tests/test_native_ffmpeg.py` pin them.

The [in-process FFmpeg tests](../tests/test_ffmpeg_engine_in_process.py) replay the
shared engine cases with a fake backend installed on the iOS host row. An unexpected
skip or subprocess call fails the suite. Annotate a source test with
`@desktop_ffmpeg("reason")` only when it needs real encoded output or desktop
executable resolution. Ordinary command and stream tests use local fake inputs.
Device smoke testing verifies the compiled framework.

<a id="ios-native-whisper-abi"></a>
**iOS native whisper ABI.** [`native_whisper.py`](../src/podcast_mcp/util/native_whisper.py)
runs `whisper-cli` argv through four `sc_whisper_*` functions that `Whisper.framework` exports,
declared in [`sc_whisper_core.h`](../gui/desktop/src-tauri/ios/whisper/sc_whisper_core.h). It
shares the FFmpeg backend's session core and contract; the
[whisper README](../gui/desktop/src-tauri/ios/whisper/README.md) has the argv policy and the
cancel rules.

<a id="ios-native-whisper-framework"></a>
**Building and embedding Whisper.framework.** `make ios-whisper-device` and
`make ios-whisper-sim` build one slice and assemble `ios-payload/Whisper.xcframework`;
`make ios-whisper` builds both, one after the other. The two slices share one extracted source
tree, so do not run the device and Simulator targets at the same time. Pins are in
`contracts/whisper-build.json`, the notice in `LICENSES/WHISPER-SOURCE.txt`.

**Not proved here.** The iOS compile, `xcrun nm` over the slices, loading both frameworks in the
Simulator, cancel latency inside the `_KILL_GRACE_SEC` grace, whether `-Wl,-export_dynamic`
on the app target is needed for `CDLL(None)` to find the framework symbols (the framework export
lists are checked by `bundle_checks.py`, the dynamic lookup is not), memory on a device
and App Store validation need a Mac and an owner key.

<a id="ios-release"></a>
**iOS release.** `scripts/ios/ios_release.py` builds a release `.ipa` for the
owner's bundle identifier, checks it, validates it with App Store Connect and uploads it to
TestFlight only with a confirmation bound to that file. `make ios-testflight` runs `build` then
`validate` and can never upload. `make ios-release-rehearsal` is `build --unsigned`: every local
check of the build except the signature check, and it never contacts Apple. It was run with outside network access denied (loopback
allowed, because the Tauri CLI binds a local WebSocket), and its steps, including the
`xcodebuild archive`, contacted no outside host. The one step that run did not cover is the Swift
package compile inside cargo's build, since SwiftPM applies its own sandbox and cannot run inside
another; it needs its dependencies already built or fetched. A cold checkout needs the documented
`uv sync` and dependency installs first, which do use the network. Each subcommand takes
`--dry-run`, which prints the exact steps (secrets as `<team>` and so on, private directories as
`<home>`, `<checkout>`) and runs none. FFmpeg is rebuilt from source on each run, so a build
is long.

- **Inputs.** `PODCAST_DISTRIBUTION_PROFILE` names a distribution profile; one with the
  development identifier is refused. Its `bundle_identifier` is the app's identifier and
  its optional `short_name` (1 to 15 characters) is the name under the icon; with no
  `short_name` the `product_name` must itself fit 15 characters. The team, App Store Connect key
  id, issuer and key path come from a private file, mode `0600`, owned by you and outside the
  repository: `SHARECUT_IOS_RELEASE_ENV`, else `~/.config/sharecut/ios-release.env`, lines
  `APPLE_DEVELOPMENT_TEAM=`, `APPLE_API_KEY=`, `APPLE_API_ISSUER=`, `APPLE_API_KEY_PATH=` (the
  key path defaults to `~/.appstoreconnect/private_keys/AuthKey_<id>.p8`). The environment
  overrides the file. The tool checks the key file's mode and location and never opens it.
  Every problem is reported together, before anything runs. `build --unsigned` needs none of
  the team or key values and never reads the key.
- **Manual export profile.** Two more optional names, accepted in the same private file and
  overridden by the environment:
  - `APPLE_PROVISIONING_PROFILE=` is the installed App Store profile's name.
    `APPLE_SIGNING_CERTIFICATE=` defaults to `Apple Distribution`.
  - A signed `build` (never the rehearsal) reads `~/Library/MobileDevice/Provisioning Profiles`
    and `~/Library/Developer/Xcode/UserData/Provisioning Profiles`, never Downloads. One valid
    App Store profile for the team and bundle identifier, or the one named, switches the export
    to manual signing with that profile and none of the API-key flags.
  - Automatic discovery ignores wildcard and development profiles. If no candidate or unreadable
    file remains, the export stays automatic.
  - The build refuses with counts and reasons if multiple valid profiles remain, if all candidates
    are unusable, or if unreadable files leave it without a candidate. A profile you name must be
    valid for the app and installed once.
  - The API key is still required and checked for a signed build, because the archive uses it.
    Without it Xcode needs a signed-in account and fails with "No Accounts".
- **Build number.** The build number is `year.(month*100+day).(hour*10000+minute*100+second)` in
  UTC (`2026.1114.153045`) and must be newer than every number recorded for this marketing
  version; a clock set into the future makes later numbers look older, and a new marketing
  version fixes that (or removing the record of a build never uploaded). The marketing version is the repository's own.
- **Output.** Each build lands in `gui/desktop/src-tauri/target/ios-release/<build>/` with
  redacted logs and `release.json` (public facts only) once every check has passed.
- **Upload guard.** `validate` prints `upload --confirm <build>:<first 12 hex of the IPA's
  sha256>`. `upload` refuses unless the token matches the file, no tracked file has
  uncommitted changes and `HEAD` is the build's commit, every local check and Apple's validation pass again, and no earlier attempt
  for that file delivered or was reported as a duplicate. An upload attempt counts as finished
  only on an answer Apple itself gave. An attempt with no recorded answer (an interrupted run,
  or no answer from Apple) blocks a later `upload` for that file, because the bytes may already
  have left: check TestFlight for that build number. `--retry-unknown-upload` goes past the block
  and is recorded; an unresolved attempt is never closed, so after a retry that Apple then
  rejects, the next plain `upload` still needs the flag. An "already uploaded" answer is recorded
  as a duplicate; check TestFlight, and run `build` again for a new number if the build is not
  there. How each answer is read is in
  [`release_classify.py`](../scripts/ios/release_classify.py).
- **Secrets.** Output and logs are redacted. The arguments to altool and automatic export show
  the key id, issuer and key path to the same user in `ps` for the length of one call.
- **Signing failures.** An export that fails with `No signing certificate "iOS Distribution"
  found` or `Cloud signing permission error` is an account problem: the API key's role cannot use
  cloud-managed distribution certificates and the login keychain has none. Create the Apple
  Distribution certificate once in Xcode (Settings > Accounts > Manage Certificates), or raise the
  key's role. When the certificate already exists and the export still fails with a
  `No profiles for '<bundle id>' were found` line together with either
  `Cloud signing permission error` or `FORBIDDEN_ERROR`, the key's role most likely cannot create
  the App Store profile (observed as `FORBIDDEN_ERROR` in the Xcode log): give the key the Admin
  role for automatic signing, or install an App Store profile from developer.apple.com and set
  `APPLE_PROVISIONING_PROFILE` to its name for manual export. The tool prints these hints.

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
and `TMPDIR`. dSYMs are outside the `.ipa` and are never uploaded. The scan unpacks zip archives
only (to a fixed nesting depth); it cannot read compressed content in `Assets.car` (lzfse) or other
archive formats. `Assets.car` files and zip members it cannot open (such as a few in bundled Python
test archives) are listed as `unseen` in the record and shown as a warning. The privacy check sees C symbols only, not Objective-C selectors
or `NSURL...Key` constants, so validate and Apple's processing mail are the second signal. The
reason codes and the symbol table in `contracts/ios-privacy.json` are from memory, not from Apple's
page. The altool JSON shapes and xcodebuild phrases the classifiers read are not yet seen against a
signed run. A signed build, Apple's validation and a run on a device are unproven until the owner's
session; the unsigned rehearsal does not touch them.

The public check workflow is deliberately limited:

| Workflow | When it runs | What it does |
|----------|----------------|--------------|
| [`.github/workflows/desktop.yml`](../.github/workflows/desktop.yml) | PR job selection; full nightly and manual | Desktop scaffold, Windows, de-bleed kernel and FFmpeg payload checks, which build no installer. An explicit manual option also runs the [unsigned packaged CLI smoke](#packaged-cli). |
| [`.github/workflows/release-desktop-build.yml`](../.github/workflows/release-desktop-build.yml) | Reusable `workflow_call` | Builds installer artifacts for a caller. A private operations repository owns production publishing and manifests. |
| [`.github/workflows/release-desktop.yml`](../.github/workflows/release-desktop.yml) | Manual dispatch from `main` only | Public release entry point. Calls the reusable build with the production profile and builds only; it publishes nothing. After a successful run with `sign` or `sign_updater` it keeps the installers and updater bundles for one day; it deletes the other run artifacts. See [§ Release builds in the public repo](#release-builds-in-the-public-repo). |

Do not put certs, `.p8` files, or `APPLE_*` / Authenticode **values** in this FOSS tree. Both macOS legs (Intel on `macos-15-intel`, Apple Silicon on `macos-15`) are unsigned unless dispatched with `sign=true`, which fails the leg when the Apple secrets are incomplete. An operator can still build and notarize an Apple Silicon DMG locally (see [§ Local codesign and notarization](#local-codesign-and-notarization)).

The Intel sidecar uses the locked Intel wheel of ONNX Runtime 1.23.2. The
ONNX Runtime library requires macOS 13.4 or later. The full desktop package
requires macOS 14 or later. Word alignment and speaker recognition require
the verified models. See
[Setup](setup.md#pip-extras) for the Intel model settings.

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

The packaged icons are derived from the approved ShareCut lockup masters;
[`deploy/brand/logo/PROVENANCE.md`](../deploy/brand/logo/PROVENANCE.md) has the files and the
regeneration steps.

## Linux AppImage in Docker (before GHA)

Iterate on the Linux AppImage locally, on the same WebKitGTK 4.1 stack, instead of
re-dispatching the expensive workflow:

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

That builds [`gui/desktop/Dockerfile.linux-appimage`](../gui/desktop/Dockerfile.linux-appimage)
(`ubuntu:22.04`) and runs
[`scripts/desktop/build_linux_appimage.sh`](../scripts/desktop/build_linux_appimage.sh), which
the Linux x64 CI release path also calls. AppImages copy to gitignored
`gui/desktop/dist-linux/`. Apple Silicon uses Docker emulation (`linux/amd64`), and the output
AppImage retains its original bytes. Set `REBUILD_SIDECAR=1` on that make target to redo the
volume freeze (Python runtime and `.python-home`); otherwise a complete freeze is reused.
`SKIP_APPIMAGE_SMOKE=1` skips the smoke only when `build_linux_appimage.sh` is run directly (the
Docker wrapper does not pass it into the container); use it for local iteration only.

CI and the sidecar freeze acquire the same catalog-pinned FFmpeg payload. Offline builds may
supply `PODCAST_FFMPEG_ARCHIVE` and `PODCAST_FFMPEG_CATALOG`; see
[Acquire the pinned FFmpeg pair](setup.md#acquire-the-pinned-ffmpeg-pair).

## Frozen sidecar

Testers do not have `podcast` on PATH. [`scripts/build_sidecar.py`](../scripts/build_sidecar.py)
freezes a standalone CPython, a venv (`--extra gui --extra aaf`, no torch), the web build, the pinned FFmpeg
pair and compiled launchers **on each OS** (native `faster-whisper` / CTranslate2 wheels); first
run never downloads FFmpeg. Each build machine needs `rustc` and a C compiler (gcc, Xcode clang
or MSVC) for the [compiled de-bleed kernels](setup.md#compiled-de-bleed-kernel). Run
`python scripts/build_sidecar.py --check-launcher --out <temporary-directory>` to compile and test
the native launcher without freezing a runtime.

`--ensure` reuses a complete freeze and does not notice stale kernels, so freeze again (delete
`.freeze-complete`, or `REBUILD_SIDECAR=1` for the Docker AppImage) after changing them. The
freeze rejects web assets containing recording E2E hooks; build ordinary web assets after running
`make test-web-e2e` before packaging.

Packaged Tauri starts the engine on an OS-assigned port; `podcast gui`, `tauri dev`, and AppImage
smoke (sidecar run without the parent env) stay on **8765**.

Layout inside the Mac app:

- `Contents/MacOS/sharecut` — Tauri
- `Contents/MacOS/sharecut-sidecar`, `podcast`, and `podcast-mcp` — launchers (`bundle.externalBin`)
- `Contents/Resources/sharecut-runtime/` — CPython, venv, web dist (`bundle.resources`)

### Download child

Pinned Hugging Face snapshots (the Whisper catalog sizes and the word aligner) download in a
child process with a plain-HTTP fallback; see
[setup.md](setup.md#bootstrap-cache-downloads-podcast-bootstrap). The iOS app has no subprocess
and does not use this path.

Mac frozen-sidecar check (not yet run on a Mac; the Mac release-candidate lane should run it): with a freeze from `scripts/build_sidecar.py`, run `.venv/bin/python scripts/check_hf_child.py --python <runtime>/venv/bin/python --python-home <pythonhome>`, where `<runtime>/venv/bin/python` is the interpreter the launcher runs (`<runtime>/python` is only the directory holding `cpython-*`) and `<pythonhome>` the `PYTHONHOME` the launcher sets (the CPython under `<runtime>/python/cpython-*` that `<runtime>/.python-home` names), which downloads `tiny.en` through the child, then cancels a second download (through the real fetch path, with a cold Xet chunk cache) the moment `model.bin`'s `<sha>.<random>.incomplete` blob exists in the repo's blobs folder (any size, polled every 10 ms; hf_xet on a Mac writes `model.bin` in a few big chunks, so a byte threshold can fire too late) and requires the child gone within 3 s, no completed `model.bin` blob and no `.incomplete` file of that fetch left on disk. It exits 0 on success, 1 on failure, 2 when the link was so fast that `model.bin` finished before the trigger could fire (inconclusive: run it again on a slower link) and 64 on a usage error (a bad flag). Then confirm the whole path through the launcher: `sharecut-sidecar --cli bootstrap --component whisper --whisper-model tiny.en`, and cancel a Studio download of a larger model to see the bar move and Cancel return.

### De-bleed workers

When there is more than one block, at least two usable cores, known free RAM for two children and
a host that can start programs, de-bleed runs its blocks in child processes,
`sys.executable -P -m podcast_mcp.engines.debleed_workers`
([audio-engineering.md § De-bleed child processes](audio-engineering.md#de-bleed-child-processes));
otherwise it runs them in process. A child that cannot start or dies is replaced by in-process work, so a broken frozen start shows as a slow run and a `de-bleed worker` warning, not a failure. **Not yet run on a packaged Mac or Windows build**: the release-candidate lane should run a de-bleed of more than 30 s of audio through the launcher, confirm the log has no such warning, and compare its WAVs with a run on the same machine that has one usable core.

### Packaged CLI

The reusable desktop build smoke-tests the finished DMG and NSIS installers on fresh runners
with [`smoke_packaged_cli.py`](../scripts/desktop/smoke_packaged_cli.py), with a read-only token
and no signing secrets, because the CLI can load extension code at startup.

To run the same check on an unsigned public build, select **Build unsigned macOS and Windows
packages and run the packaged CLI smoke** when dispatching the `desktop` workflow on the commit
under test (`gh workflow run desktop.yml --ref <branch> -f packaged-cli=true`).

The frozen build also bundles `podcast` and `podcast-mcp` console launchers. Linux `.deb` installs both under `/usr/bin`; the AppImage's outer executable dispatches `--cli <podcast arguments>` and `--mcp <podcast-mcp arguments>` before the app starts, preserving the caller's working directory, stdio, arguments, and exit status.

Windows NSIS asks whether to add the install directory (where both console launchers live) to the current user's PATH. The default is No, and silent installs leave PATH alone. Uninstall removes that exact entry only when this installer added it. A new terminal is needed to see the changed PATH.

On macOS, Linux `.deb`, and AppImage, the native app menu also offers **Settings…** (`Cmd+,` on macOS, `Ctrl+,` on Linux), which opens the same Settings sheet as the in-app menu; it opens only on a host project or Home, matching the in-app item. The same menu offers **Install or Update Command Line Tools…**, **Command Line Tools Status…** and **Remove Command Line Tools…**. After the bundled engine passes health on the first packaged launch, a one-time native prompt offers installation. The choice is recorded in Tauri's app config directory as `cli-tools-prompted-v1`; the menu remains available afterward.

Installation puts `podcast` and `podcast-mcp` in `~/.local/bin` as shell wrappers around the packaged launchers. A `.deb` already provides `/usr/bin` commands; these user wrappers take precedence only when the user's PATH puts `~/.local/bin` first. After moving the AppImage, run Install or Update again. A command an earlier ShareCut app installed is refreshed; a file or link something else owns is never touched silently. The dialog asks: **Replace** moves the original to `<name>.sharecut-backup` (numbered if that exists) before installing, and **Skip** installs only the other tools. Pressing Esc or closing the dialog counts as Skip. Removal deletes only commands ShareCut installed. [`cli_links.rs`](../gui/desktop/src-tauri/src/cli_links.rs) holds the ownership rules.

Because `~/.local/bin` is writable by the same user, a concurrent same-user process can still replace entries between ownership checks and removal; this directory is outside an inter-user security boundary.

For packaged diagnostics and maintenance commands, invoke the compiled launcher as `sharecut-sidecar --cli <podcast arguments>` (macOS / Linux), or use the outer AppImage as `SharecutStudio.AppImage --cli <podcast arguments>` (`--mcp` selects the dedicated MCP launcher). The invoking terminal's working directory is kept but is **not** added to the module search path, and stdin/stdout/stderr are inherited. CLI mode always uses the bundled `PYTHONHOME` and ignores the shell's Python environment. The launcher sets `PODCAST_GUI_DIST`, `PODCAST_MCP_FFMPEG_BUNDLE` and `PODCAST_PACKAGED_CLI` itself. It replaces `PODCAST_DISTRIBUTION_ENTITLEMENT_KEYS` with the [compiled-in lease keys](#distribution-profile), or removes it when there are none. Other variables pass through, as with the pip `podcast` CLI.

A packaged CLI call refuses `gui` (exit 2) and tells the person to launch or focus the installed app, so it cannot start a second host on `:8765`.

Differences from the app-spawned sidecar: packaged CLI calls do not receive Tauri's `PODCAST_DISTRIBUTION_*` links or `PODCAST_BOOTSTRAP_CDN_BASE`, so `podcast doctor` reports default distribution metadata and `podcast bootstrap` fetches from upstream URLs (content is still hash-pinned). The lease keys are [compiled into the launchers](#distribution-profile). The owner CDN base needs no such forwarding, so the packaged CLI downloads the speaker model like the app does. On **Windows** the GUI-subsystem sidecar rejects `--cli` with exit 2; use the dedicated console launchers instead.

The native window loads a **splash** (`gui/desktop/splash/`) until the packaged sidecar is verified as the process listening on its loopback port and healthy; only then does the WebView navigate to `http://127.0.0.1:<discovered-port>/`, never a baked `:8765`. Packaged **release** does not fall back to PATH `podcast`/`uv` on `:8765` if the bundled sidecar fails to spawn; the splash errors instead (`tauri dev` still may). Sidecar stdout/stderr append to `%LOCALAPPDATA%\SharecutStudio\sidecar.log` (Windows), `~/Library/Logs/ShareCut Studio/sidecar.log` (macOS), or `~/.local/state/SharecutStudio/sidecar.log` (Linux). At launch a log over 10 MB is renamed to `sidecar.old.log`, replacing the one before it; the diagnostics zip includes the tail of both. Edit the splash CSP in [`tauri.conf.json`](../gui/desktop/src-tauri/tauri.conf.json) together with the engine's `GUI_CSP` in [`middleware_security_headers.py`](../src/podcast_mcp/gui/middleware_security_headers.py).

`make desktop-build` and reusable CI builds freeze the sidecar before `tauri build`, and `beforeBuildCommand` runs `--ensure` again, so a raw `npm run tauri -- build` cannot ship an empty runtime. On macOS, `APPLE_SIGNING_IDENTITY` also signs the nested Mach-O in `sharecut-runtime` so Apple notarization accepts it; `--codesign-only` re-signs an existing freeze.

Local MCP connect copies the WebView origin: packaged builds use the discovered loopback port; `podcast gui` / `tauri dev` stay `http://127.0.0.1:8765/mcp`.

## DMG / `hdiutil` “Resource busy”

Tauri’s macOS DMG step (and `hdiutil create -srcfolder`) can fail with **Resource busy** when
DiskArbitration is contended (rapid successive creates, many attached images such as
CoreSimulator runtimes). `make desktop-build` therefore notarizes the **`.app` once** and
[`pack_macos_dmg.sh`](../scripts/desktop/pack_macos_dmg.sh) retries only `hdiutil`.

## Build and distribution boundary

`make desktop-build` produces local installer bundles. The reusable
[`release-desktop-build.yml`](../.github/workflows/release-desktop-build.yml) workflow
can produce signed or unsigned artifacts for an authorized caller. Release
publishing, download manifests, CDN configuration, and installer hosting are
operated privately and intentionally have no runbook in this repository.

## Local codesign and notarization

Direct-download DMGs need a **Developer ID Application** certificate (not Apple
Development, not App Store Distribution) and Apple notarization. The secrets are
never stored in the tree; signed CI runs read them from the `desktop-signing`
Environment.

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
APP=$(ls -d gui/desktop/src-tauri/target/release/bundle/macos/*.app | head -1)
DMG=$(ls -1 gui/desktop/src-tauri/target/release/bundle/dmg/*.dmg | head -1)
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

The beta ships with Apple Developer ID signing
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
| `sign` | boolean | When true, macOS/Windows legs **fail** unless the source SHA is reachable from protected `main` and that platform's secrets are complete (for the Windows leg, the secrets are required only while `require_windows_signing` is true, the default). `sign=false` permits unsigned dogfood builds from a feature branch. Linux has no OS code signing. With `sign=true` and an updater profile, the Linux leg also needs the `TAURI_SIGNING_PRIVATE_KEY` secret (updater signing, separate from OS code signing), joins `desktop-signing`, and fails closed without it. |
| `sign_updater` | boolean | Default `false`. Signs only the Windows NSIS and Linux AppImage updater bundles with the updater key, which needs an updater profile and a source SHA reachable from `main`; see [§ In-app updates](#in-app-updates). |
| `require_windows_signing` | boolean | Default `true`. With `sign=true`, the Windows leg fails when the Authenticode secrets are missing. |
| `platforms` | string | Legs to build. Default `all`; otherwise a comma list of `linux`, `windows`, `macos-intel`, `macos-arm64`. Empty or whitespace-only means `all`. An unknown name fails before any runner starts. |
| `source_repository` / `source_ref` | string | Checkout coordinates. The repository must be `calebn/sharecut-studio` and the ref a 40-character commit SHA; empty values mean the caller's repository and SHA, which must pass the same check. |
| `distribution_profile_json` | string | Public, validated distribution profile supplied by a private release caller. Empty uses the checked-in development profile. Secret-shaped fields are rejected. |
| `extension_artifact_name` / `extension_wheel_sha256` | string | Optional private extension wheel artifact and its exact SHA-256. A nonempty artifact name requires the SHA. The wheel is installed and frozen only in an unsigned, no-permissions Linux/Windows/macOS preparation matrix; signing jobs download its prepared runtime and do not install or import the wheel. |
| `extension_from_store` / `extension_environment` | boolean / string | Optional (default `false`). When true and the source SHA is reachable from `main`, the preparation job attaches the named environment (reviewer-gated, holds the `EXTENSION_STORE_*` secrets) and fetches the wheel from the private object store instead of downloading the artifact, so the wheel file is never a run artifact. The object key is the `EXTENSION_STORE_OBJECT_KEY` environment secret, not an input, so the key and wheel name never appear in the public run page; the fetch step masks them before anything else. The key must be a relative `.whl` path. `extension_artifact_name` must still be nonempty to enable the extension runtime. |

Secrets (names only; all optional). Store them on GitHub Environment
**`desktop-signing`**, not in git. On a trusted source, the reusable job uses that
environment when `sign` is true on a macOS or Windows leg, or on the Linux leg when the
profile carries an updater key (the AppImage updater artifact needs the updater signing
key). With `sign_updater` and an updater profile, the Windows and Linux legs use it too.
Jobs that bind no environment do not wait on protection rules.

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

**macOS:** signing material is unpacked into a temporary keychain that is deleted at the end of
the job. The matrix has a native Apple Silicon leg (`macos-15`, artifact
`sharecut-macos-arm64-dmg`) next to the Intel leg, so neither is Rosetta-built.

**Windows:** [`sign_windows_authenticode.sh`](../scripts/desktop/sign_windows_authenticode.sh)
signs the launcher `.exe` files before `tauri build` and the NSIS `*_x64-setup.exe` after. The
inner `sharecut.exe` payload stays **unsigned** (this repo does not set
`windows.certificateThumbprint` in `tauri.conf.json`, which would bake a
thumbprint into FOSS config). Installer SmartScreen can pass while the launched
binary is still unknown-publisher — a tester residual until a post-compile
sign+repack exists. Azure Trusted Signing is not wired. The DigiCert HTTP
timestamp URL is acceptable for this release job only. GitHub-hosted VMs discard
leftover PFX/keychain files at job end; that bound does not hold on self-hosted
runners.

Signing steps never print secret env. Each OS job writes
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

The checkout repository must be `calebn/sharecut-studio` and the ref a 40-character
commit SHA (empty inputs fall back as in the table above). Before any checked-out repository code, package install,
or secret-bearing step runs, the workflow checks that exact SHA is reachable from the protected
`main` branch. Checkout uses `persist-credentials: false`; a supplied read-only checkout key is
removed before the unsigned extension preparation installs a wheel. A source SHA outside `main` can build
only with `sign` and `sign_updater` both off; its artifact job has no signing Environment, while Apple, Windows, and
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
Tauri 2 updater plugin. The native menu offers **Check for Updates…** (the app menu on
macOS and Linux, **Help** on Windows), and the item reads **Update to vX Available…** (with
the real version for X) once the host finds a newer version. The host also checks quietly
once the engine is healthy.

**Profile fields.** `updater_endpoint` (public HTTPS URL of the feed, for
example `https://cdn.sharecut.studio/desktop/latest.json`) and
`updater_public_key` (the base64 text of the `.key.pub` file that
`tauri signer generate` writes; one line, at most 2048 characters). Both are
required keys in the profile, and both are `null` or both are set. The loader
refuses anything that decodes to a private or secret key, without echoing the value. The
checked-in development profile has both `null`, so contributor builds never
check for updates. `podcast config check --mode distributor` reports the state.

**Guard rule.** A build only takes an update whose signature verifies against
the public key baked into that build. The key is a trust root in the same way as
the Apple Developer ID. Keep `bundle_identifier` stable across releases: the
updater replaces the installed app in place, and a changed identifier makes
the update a different app to the OS.

**What the user sees.** The native host drives the updater; the loopback page gets no updater
command ([`update.rs`](../gui/desktop/src-tauri/src/update.rs) holds the order of the steps).

- **Recording.** No update is installed and the app does not relaunch while the recording
  guard is up, and there is no "update anyway" choice. A click while recording says to finish
  or stop recording first.
- **Unwritable location.** An app that cannot replace itself where it is (a disk image, a
  read-only or someone else's `/Applications` copy) shows a notice instead of raising an
  administrator prompt.
- **Failed install.** The host starts the engine again on the old version and the item reads
  **Update failed — retry…**. Once the files are replaced it reads **Restart to Finish
  Update…** instead.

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

**Signing flow.** Builds never see the updater private key. After the build,
[`sign_updater_artifacts.sh`](../scripts/desktop/sign_updater_artifacts.sh) signs the final
shipped bytes, in CI and for a local operator alike; its header names the bundle per platform.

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

| Leg | Updater artifact | Contents |
|-----|------------------|----------|
| macOS Intel | `sharecut-macos-x64-updater` | `<Product>_<version>_x64.app.tar.gz` + `.sig` |
| macOS Apple Silicon | `sharecut-macos-arm64-updater` | `<Product>_<version>_aarch64.app.tar.gz` + `.sig` |
| Windows | `sharecut-windows-nsis-updater` | NSIS `*-setup.exe` + `.sig` |
| Linux | `sharecut-linux-appimage-updater` | `*.AppImage` + `.sig` |

Notes on the table:

- A leg without an updater profile, or with neither `sign=true` nor (on Windows and Linux)
  `sign_updater=true`, skips the signing step, uploads no updater artifacts, and says so in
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
builds and extends the file from bundles and their `.sig` files. Each platform can be added in
its own run:

```bash
BASE=https://cdn.sharecut.studio/desktop/0.2.0
python3 scripts/build_update_feed.py --version 0.2.0 --base-url "$BASE" \
  --notes-file RELEASE_NOTES.md \
  --platform darwin-x86_64=dl/ShareCutStudio_0.2.0_x64.app.tar.gz \
  --output latest.json
python3 scripts/build_update_feed.py --version 0.2.0 --base-url "$BASE" \
  --platform darwin-aarch64=dl/ShareCutStudio_0.2.0_aarch64.app.tar.gz \
  --merge latest.json --output latest.json
```

Upload the bundles first, then publish `latest.json` last, so the feed never
points at a missing file. Hosting (`cdn.sharecut.studio`) and cache invalidation
belong to the private operations repository.

**Local operator build.** `make desktop-build` follows the same flow. It holds the
key out of the build and signs at the end, so
it needs `TAURI_SIGNING_PRIVATE_KEY` (content or path) when the profile has an
updater, and stops before building when it is missing.
`SHARECUT_SKIP_UPDATER_ARTIFACTS=1` builds without an update bundle. CI builds
Apple Silicon natively, so the arm64 bundle is a first-class feed entry. To build
it on an arm64 Mac instead (for example to notarize on the operator's own
account), set the Apple variables from
[§ Local codesign and notarization](#local-codesign-and-notarization), then:

```bash
export TAURI_SIGNING_PRIVATE_KEY=~/.tauri/sharecut-updater.key   # path or content
export TAURI_SIGNING_PRIVATE_KEY_PASSWORD='…'
PODCAST_DISTRIBUTION_PROFILE=./distribution.json make desktop-build
UPD=gui/desktop/src-tauri/target/release/bundle/updater
BUNDLE=$(ls "$UPD"/*_aarch64.app.tar.gz)
python3 scripts/build_update_feed.py --version 0.2.0 --base-url "$BASE" \
  --platform darwin-aarch64="$BUNDLE" --merge latest.json --output latest.json
```

A Linux AppImage from `make desktop-linux-appimage-docker` is signed afterward
with `scripts/desktop/sign_updater_bundle.sh <file>`.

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

Routine version-only release refreshes use a narrow CI plan. Before merging the release PR, complete the [full final-head validation procedure](testing-ci.md#release-refreshes-and-final-validation), including current base-branch integration and every existing Shipping gate. A lightweight green release PR is not release-ready by itself.

The version changes once per tester build, not per merge. The updater offers an update
only when the feed's version is higher than the installed one, so each published feed
needs a new number, and per-merge bumps would conflict across parallel PRs for nothing a
tester can see.

[release-please](../.github/workflows/release-please.yml) runs only when started by hand
(`workflow_dispatch`: the Actions tab, or `gh workflow run release-please.yml --ref develop`).
A run opens or refreshes one "release" PR on the base branch (`develop`, from
`config/branches.json`); it reaches `main` with the next nightly promotion. A run refuses to
start while the last commit that changed `.release-please-manifest.json` on the base branch is
not yet on `main`. This guard applies only when the dispatched ref carries it. Dispatch it from
the base branch. The run reads the Conventional Commit subjects merged since the last release
(`feat`, `fix`, `perf`, `revert`, or a `!` breaking marker), proposes the next version and
the changelog, and bumps every version location together. Merging that PR is the decision to
cut a build, and a second manual run after the merge creates the `vX.Y.Z` tag and GitHub
release; it builds nothing. The operator then builds from that tag and publishes the feed
([In-app updates](#in-app-updates)).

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

### Decision: Releases are cut only from tested main

<!-- decision
id: D-releases-from-tested-main
status: accepted
date: 2026-11-05
decided-by: calebn
evidence:
- #3268
- owner, 2026-11-05: agreed that releasing from main is what makes sense, with the release pull request on develop
enforced-by:
- tests/test_release_desktop_workflows.py::test_public_release_entry_builds_only_from_main_dispatch
- tests/test_workflow_triggers.py::test_release_please_targets_the_base_branch_and_waits_for_promotion
-->

The release pull request targets `develop`, and installers are built only from `main`, which moves by promoting tested commits.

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

WebView2 (Windows) and WKWebView on supported macOS releases provide the module worker,
`OffscreenCanvas` and WebGL2 that waveforms use, with a CPU fallback
([waveform.md § Renderer](waveform.md#renderer)).

## Menu panels in the WebView

Menu panels are Popover API elements, with a fixed-position fallback
([gui-mobile.md § Menu popover support](gui-mobile.md#menu-popover-support)).
WKWebView on macOS 14 and later and WebView2 provide the API.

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
engine origin `http://127.0.0.1:{port}`
([`media_capture.rs`](../gui/desktop/src-tauri/src/media_capture.rs)).
**Linux / AppImage: unsupported for the loopback allowlist.** No
`webkit_permission_request` adapter ships; WebKitGTK’s default prompt applies.
Record-in-browser is the supported Linux guest path. Porting
`decide_webview_media` onto WebKitGTK is follow-up.

Do **not** widen `capabilities/default.json` or add `remote.urls`. The Windows
handler denies every other permission kind; deny-by-default on the other WebViews
remains [v1](../ROADMAP.md#packaging--trust). Handler install failures log to stderr
(`Sharecut Studio: failed to install WebView media handler`).

## Deep links

Review and record links are HTTPS `/r/{token}` or `/rec/{token}` URLs (browser-first for
guests without the app). The app opens an HTTPS one only when its exact origin is listed by
the selected distribution profile. Do not mint custom-scheme-only URLs.

The host app registers only the custom schemes listed by the distribution profile.
[`share_url.rs`](../gui/desktop/src-tauri/src/share_url.rs) parses and allowlists the link;
it has no Tauri imports so a later iOS/Android shell can reuse it. Desktop **open** hands the
allowlisted URL to the system browser, rebuilt from the token and any allowed extra path,
so a query or a `#` fragment is dropped. The packaged WebView stays splash + `127.0.0.1:{engine}`
(loopback squat). A share deep link always opens a **guest** page, never “open as a local
project.”

For a profile whose scheme is `example-studio` and share origin is
`https://share.example.test`, `example-studio://r/{token}` constructs
`https://share.example.test/r/{token}`. Tokens must use the current coolname
slug format. Loopback HTTP remains available for development.

**macOS:** schemes come from `tauri.conf.json` → bundled `Info.plist`
`CFBundleURLTypes`. Test with an installed `.app` under `/Applications` and
`open 'example-studio://r/{token}'`; `tauri dev` does not fully exercise Mac scheme
registration. A second launch focuses the existing window instead of starting another sidecar.

**iOS / Android (no deep-link adapter yet):** the generated overlay declares HTTPS `/r/` and
`/rec/` links and the profile’s custom schemes, with `appLink` **false** until site-root AASA is
live; flip it to `true` then. A future adapter should navigate `gui/web` to guest
`/r/{token}`, not Safari and not a sidecar. Associated Domains /
site-root AASA remain ROADMAP — do not add the entitlement until that AASA
is live.

Universal Links, if used, are managed by the distributor's web deployment.

## Project files

A project is a folder whose entry file is `episode.sharecut` (JSON). Release builds
whose profile sets `project_file_association` claim the `.sharecut` extension (see
[the distribution profile](#distribution-profile) above); the dev identifier
`studio.sharecut.dev` never claims it. See **Open a project file from the system** under
[First-run assets](#first-run-assets).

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

The sidecar contains `sharecut-runtime/ffmpeg/bin/ffmpeg` and `ffprobe`, with
`.exe` suffixes on Windows. Fresh freeze, `--ensure`, repair and CI use the
same [`scripts/ffmpeg_payload.py`](../scripts/ffmpeg_payload.py) importer and the target catalog
`contracts/ffmpeg-artifacts.json`, whose host comes from the
[owner CDN base](#owner-cdn-base). The importer admits an archive by SHA256 before extracting or
running anything, and a failure clears `.freeze-complete`. Replacing a payload has a brief
missing-path interval between two renames, without a portable atomic exchange or a power-loss
durability guarantee. Normal app startup does not fetch.

The dependency payload retains its original compiler and OS provenance, source
archives, upstream notices, rebuild tree, configure logs and SHA256 inventory.
`scripts/build_ffmpeg.py` remains the producer for new dependency releases.
Ordinary consumers do not compile it. Source pins establish correspondence to
reviewed inputs, without a signature-verification or byte-reproducibility claim.

The launcher supplies `PODCAST_MCP_FFMPEG_BUNDLE` for GUI, packaged `podcast`,
and packaged `podcast-mcp`. It preserves explicit user executable overrides.
See [setup](setup.md#ffmpeg-version-and-pair-policy) for how the pair is resolved.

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

### Decision: Releases are started by hand

<!-- decision
id: D-releases-started-by-hand
status: accepted
date: 2026-11-05
decided-by: calebn
evidence:
- #3241
- PR #1935
- owner, 2026-11-05: "I only want releases triggered manually for now."
manual-review: calebn reviews any change to the triggers of the release workflows
-->

No schedule or push starts a release. release-please and the installer build run only when someone dispatches them.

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
