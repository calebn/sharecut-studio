# Desktop host rules

- Run focused checks locally. `make test-desktop` is the path-filtered CI job: sidecar launcher and Rust fmt, clippy and tests (optional Rust toolchain).
- Packaging, signing and versioning: [desktop packaging](../../docs/desktop-packaging.md). Dev commands: [README](README.md).
- Android and the in-app BYOK agent are deferred: do not implement them now. Native iOS is in beta; its scope is in the
  [beta plan](../../docs/beta-plan.md#not-in-beta).
