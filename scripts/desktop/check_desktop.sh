#!/usr/bin/env bash
# Mirror `.github/workflows/desktop.yml` → desktop-scaffold (local + CI).
# No Rust coverage % gate. Clippy/tests use --lib --no-default-features
# so Tauri/GTK/WebKit are not required on the runner.
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

cd "$ROOT"

echo "==> Verify Tauri tree"
test -f gui/desktop/src-tauri/Cargo.toml
test -f gui/desktop/src-tauri/tauri.conf.json
test -f gui/desktop/src-tauri/src/main.rs
test -f gui/desktop/src-tauri/src/lib.rs
test -f gui/desktop/src-tauri/src/share_url.rs
test -f gui/desktop/src-tauri/src/engine.rs
test -f gui/desktop/src-tauri/src/sidecar.rs
test -f gui/desktop/src-tauri/src/media_capture.rs
test -f gui/desktop/src-tauri/src/project_file.rs
test -f gui/desktop/src-tauri/Info.plist
test -f gui/desktop/src-tauri/Entitlements.plist
test -f gui/desktop/README.md
test -x gui/desktop/binaries/sharecut-sidecar
test -f scripts/build_sidecar.py
test -f scripts/sidecar_launcher.rs

python3 -c "import json; json.load(open('gui/desktop/src-tauri/tauri.conf.json'))"
python3 scripts/generate_distribution_config.py \
  --profile config/distribution.dev.json \
  --output "${TMPDIR:-/tmp}/sharecut-tauri-distribution-check.json"

for tool in cargo rustc rustfmt clippy-driver; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "error: $tool not found — install Rust (https://rustup.rs/) with rustfmt + clippy" >&2
    exit 1
  fi
done

# Standalone rustc launcher (not a cargo crate): fmt + clippy + unit tests.
echo "==> sidecar launcher: rustfmt --check / clippy / rustc --test"
rustfmt --edition 2021 --check scripts/sidecar_launcher.rs scripts/sidecar_shared.rs
launcher_tmp="$(mktemp -d "${TMPDIR:-/tmp}/sharecut-sidecar-launcher.XXXXXX")"
on_exit 'rm -rf "$launcher_tmp"'
clippy-driver --edition 2021 -D warnings scripts/sidecar_launcher.rs -o "$launcher_tmp/launcher"
clippy-driver --edition 2021 -D warnings --test scripts/sidecar_launcher.rs -o "$launcher_tmp/launcher-test"
"$launcher_tmp/launcher-test"
for variant in podcast podcast_mcp; do
  clippy-driver --edition 2021 -D warnings --cfg "${variant}_cli" \
    scripts/sidecar_launcher.rs -o "$launcher_tmp/$variant"
  clippy-driver --edition 2021 -D warnings --test --cfg "${variant}_cli" \
    scripts/sidecar_launcher.rs -o "$launcher_tmp/$variant-test"
  "$launcher_tmp/$variant-test"
done

cd gui/desktop/src-tauri

echo "==> cargo fmt --check"
cargo fmt --check

echo "==> cargo clippy --lib --no-default-features"
cargo clippy --lib --no-default-features -- -D warnings

echo "==> cargo test --lib --no-default-features"
cargo test --lib --no-default-features

# The lib must keep building for the iOS simulator and device targets (#3810).
# CI's Ubuntu runner has no iOS targets, so each check only runs where
# `rustup target add` was done.
for ios_target in aarch64-apple-ios-sim aarch64-apple-ios; do
  if command -v rustup >/dev/null 2>&1 \
    && rustup target list --installed | grep -qx "$ios_target"; then
    echo "==> cargo check --lib --no-default-features --target $ios_target"
    cargo check --lib --no-default-features --target "$ios_target"
    echo "==> cargo check --lib --target $ios_target (iOS app module)"
    cargo check --lib --target "$ios_target"
  else
    echo "==> skip iOS lib check (rustup target $ios_target not installed)"
  fi
done

# Ubuntu scaffold cannot compile WebView FFI (needs WebKitGTK / WebView2).
# On macOS, typecheck the app binary so media_capture.rs is not an uncompiled island.
if [[ "$(uname -s)" == "Darwin" ]]; then
  echo "==> cargo clippy --bin sharecut --features app (macOS WebView adapters)"
  python3 "$ROOT/scripts/tauri_sidecar_hook.py" --dev-stub
  cargo clippy --bin sharecut --features app -- -D warnings
fi

echo "desktop check OK"
