#!/usr/bin/env bash
# Local Tauri installer build (not required CI). Needs Rust + platform WebView deps.
# macOS: signs and notarizes the .app when APPLE_SIGNING_IDENTITY + notarization env
# are set, then packs a DMG with hdiutil retries (never re-submit the .app to Apple).
# Optional CI skip/override env flags (all default to unset for local builds):
#   SHARECUT_SKIP_DISTRIBUTION_CONFIG=1  reuse existing PODCAST_DISTRIBUTION_TAURI_CONFIG
#   SHARECUT_SKIP_WEB_BUILD=1            skip gui/web npm ci/build
#   SHARECUT_SKIP_SIDECAR=1              skip scripts/build_sidecar.py
#   SHARECUT_SKIP_DESKTOP_INSTALL=1      skip gui/desktop npm ci/install
#   SHARECUT_TAURI_BUNDLES=<bundles>     pass --bundles <bundles> to tauri build
#   SHARECUT_SKIP_DMG=1                  skip pack_macos_dmg.sh on macOS
#   SHARECUT_SKIP_UPDATER_ARTIFACTS=1    skip updater signing even when profile has updater
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

cd "$ROOT"

PYTHON_BIN="python3"
if ! command -v "$PYTHON_BIN" >/dev/null 2>&1 && command -v python >/dev/null 2>&1; then
  PYTHON_BIN="python"
fi

if [[ "${SHARECUT_SKIP_DISTRIBUTION_CONFIG:-}" == "1" ]]; then
  if [[ -z "${PODCAST_DISTRIBUTION_TAURI_CONFIG:-}" ]]; then
    echo "error: SHARECUT_SKIP_DISTRIBUTION_CONFIG=1 requires PODCAST_DISTRIBUTION_TAURI_CONFIG" >&2
    exit 1
  fi
  DIST_OVERLAY="$PODCAST_DISTRIBUTION_TAURI_CONFIG"
  case "$DIST_OVERLAY" in
    /* | [A-Za-z]:/* | [A-Za-z]:\\*) ;;
    *) DIST_OVERLAY="$CALLER_DIR/$DIST_OVERLAY" ;;
  esac
  if [[ ! -f "$DIST_OVERLAY" ]]; then
    echo "error: PODCAST_DISTRIBUTION_TAURI_CONFIG not found: $DIST_OVERLAY" >&2
    exit 1
  fi
  DIST_PROFILE=""
else
  DIST_PROFILE="$(resolve_distribution_profile)"
  DIST_OVERLAY="$ROOT/gui/desktop/src-tauri/target/distribution/tauri.conf.json"
  "$PYTHON_BIN" "$ROOT/scripts/generate_distribution_config.py" \
    --profile "$DIST_PROFILE" --output "$DIST_OVERLAY"
  export PODCAST_DISTRIBUTION_PROFILE="$DIST_PROFILE"
fi

# The updater private key is held back from every build step and handed only to
# scripts/desktop/sign_updater_artifacts.sh at the end. SHARECUT_SKIP_UPDATER_ARTIFACTS=1
# builds without an update bundle even when the profile has an updater.
signing_env=()
for name in TAURI_SIGNING_PRIVATE_KEY TAURI_SIGNING_PRIVATE_KEY_PATH TAURI_SIGNING_PRIVATE_KEY_PASSWORD; do
  if [[ -n "${!name:-}" ]]; then
    signing_env+=("$name=${!name}")
  fi
  unset "$name"
done
sign_updater=0
profile_has_updater() {
  "$PYTHON_BIN" -c 'import json, sys; sys.exit(0 if json.load(open(sys.argv[1])).get("updater_public_key") else 1)' "$DIST_PROFILE"
}
if [[ "${SHARECUT_SKIP_UPDATER_ARTIFACTS:-}" != "1" ]]; then
  if [[ "${SHARECUT_SKIP_DISTRIBUTION_CONFIG:-}" == "1" ]]; then
    if [[ -z "${PODCAST_DISTRIBUTION_PROFILE:-}" ]]; then
      echo "error: PODCAST_DISTRIBUTION_PROFILE is required unless SHARECUT_SKIP_UPDATER_ARTIFACTS=1" >&2
      exit 1
    fi
    DIST_PROFILE="$(resolve_distribution_profile --must-exist)"
  fi
  if profile_has_updater; then
    sign_updater=1
    if [[ ${#signing_env[@]} -eq 0 ]]; then
      echo "error: this profile has an updater; the signing step needs TAURI_SIGNING_PRIVATE_KEY" >&2
      echo "       (key content or path). Set SHARECUT_SKIP_UPDATER_ARTIFACTS=1 to skip it." >&2
      exit 1
    fi
  fi
fi
export PODCAST_DISTRIBUTION_TAURI_CONFIG="$DIST_OVERLAY"

if ! command -v cargo >/dev/null 2>&1 && [[ -d "${CARGO_HOME:-$HOME/.cargo}/bin" ]]; then
  export PATH="${PATH}:${CARGO_HOME:-$HOME/.cargo}/bin"
fi
if ! command -v cargo >/dev/null 2>&1; then
  echo "error: cargo not found — install Rust (https://rustup.rs/)" >&2
  exit 1
fi

if [[ "${SHARECUT_SKIP_WEB_BUILD:-}" != "1" ]]; then
  echo "==> Build Sharecut Studio web dist"
  (
    cd gui/web
    if [[ ! -d node_modules ]]; then
      npm ci
    fi
    npm run build
  )
fi

if [[ "${SHARECUT_SKIP_SIDECAR:-}" != "1" ]]; then
  echo "==> Freeze sidecar"
  "$PYTHON_BIN" "$ROOT/scripts/build_sidecar.py"
fi

if [[ -n "${APPLE_SIGNING_IDENTITY:-}" ]]; then
  echo "==> Tauri build (signed/notarized if APPLE_API_* present)"
else
  echo "==> Tauri build (unsigned; set APPLE_SIGNING_IDENTITY to codesign)"
fi
(
  cd gui/desktop
  if [[ "${SHARECUT_SKIP_DESKTOP_INSTALL:-}" != "1" ]]; then
    if [[ -f package-lock.json ]]; then
      npm ci
    else
      npm install
    fi
  fi

  if [[ -n "${SHARECUT_TAURI_BUNDLES:-}" ]]; then
    npm run tauri -- build --bundles "$SHARECUT_TAURI_BUNDLES" --config "$DIST_OVERLAY"
    if [[ "$(uname -s)" == "Darwin" && "${SHARECUT_SKIP_DMG:-}" != "1" && "$SHARECUT_TAURI_BUNDLES" == "app" ]]; then
      "$ROOT/scripts/desktop/pack_macos_dmg.sh"
    fi
  elif [[ "$(uname -s)" == "Darwin" ]]; then
    # --bundles app only: Tauri notarizes+staples the .app once. Retrying
    # `build --bundles dmg` re-signs and re-submits to Apple (minutes each).
    npm run tauri -- build --bundles app --config "$DIST_OVERLAY"
    if [[ "${SHARECUT_SKIP_DMG:-}" != "1" ]]; then
      "$ROOT/scripts/desktop/pack_macos_dmg.sh"
    fi
  else
    npm run tauri -- build --config "$DIST_OVERLAY"
  fi
)

if [[ "$sign_updater" == "1" ]]; then
  echo "==> Sign updater bundle"
  env "${signing_env[@]}" "$ROOT/scripts/desktop/sign_updater_artifacts.sh"
fi

echo "desktop build OK — see gui/desktop/src-tauri/target/release/bundle/"
