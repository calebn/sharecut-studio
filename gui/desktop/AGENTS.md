# Desktop host rules

- Run focused checks locally. `make test-desktop` is the path-filtered CI job: sidecar launcher and Rust fmt, clippy and tests (optional Rust toolchain).
- Packaging, signing and versioning: [desktop packaging](../../docs/desktop-packaging.md). Dev commands: [README](README.md).
- Native iOS/Android engine and in-app BYOK agent are deferred: do not implement them now. The one exception is stage 1 of the native iOS studio,
  on the Simulator ([cross-platform BYOK](../../docs/cross-platform-byok.md)).
