# ShareCut Studio Extensions API

Public extension SPI for Podcast MCP / ShareCut Studio. Optional features (share, accounts, community tools) load through the same mechanism — **absent = no mount / no MCP tool / no CLI mint / no UI render**.

## Security / trust

Extensions run **in-process** with the GUI and MCP server (full access to the episode project). Only install extensions you trust. Disable all extensions:

```bash
export PODCAST_EXTENSIONS=
podcast gui --project …/episode.sharecut
```

Allowlist by entry-point name:

```bash
# FOSS self-hosted sharing
export PODCAST_EXTENSIONS=collaboration

# Independently installed provider plus the same FOSS collaboration surface
export PODCAST_EXTENSIONS=collaboration,online
```

Unset `PODCAST_EXTENSIONS` loads all discovered entry points plus the built-in
`collaboration` fallback for editable installs. The shipped `example` extension
is never loaded by default; name it to load it
(`PODCAST_EXTENSIONS=collaboration,example`). The FOSS wheel
does not contain or register `podcast_online`; a provider build installs its
distribution and `online` entry point independently.
If multiple sources register the same backend name, the loader keeps the first
registration and logs a warning instead of mounting its surfaces twice.

`online` and `collaboration` are independent. A hosted build that needs both
surfaces must name both extensions explicitly.
[compatibility-paths.md](compatibility-paths.md) lists the removed and kept
compatibility paths, including the old `online` implication.

### Decision: A shared feature ID triggers a warning and keeps both contributions

<!-- decision
id: D-extension-feature-id-warning
status: accepted
date: 2026-12-03
decided-by: calebn
evidence:
- #4410 owner decision confirmed in the issue closeout (comment 7376495127).
enforced-by:
- tests/test_extension_matrix.py::test_second_owner_of_a_share_slot_is_kept_and_warned
- tests/test_extensions.py::test_loader_skips_duplicate_canonical_backend_names
-->

When two extensions contribute the same stable feature ID, the registry keeps
both contributions and logs the ID and both sources. The warning stays out of
the episode editor. An ID alone does not establish a conflict in behavior.
The separate rule above still applies to duplicate backend names.

## Authoring an extension

1. Implement `ExtensionBackend` (`api_version`, `name`, `compatible()`, `contribute(registry)`).
2. Register an entry point under group `podcast_mcp.extensions`.
3. Contribute only known feature IDs (unknown IDs are ignored). Each ID should have one
   owner.
   `add_mcp_registrar` and `add_cli_registrar` contribute `share.mcp_tools` and
   `share.cli` unless you pass `feature_id`. An extension that is not the share
   surface passes its own ID, or `feature_id=None` when another call already contributes it.
4. MCP/CLI registrars **must** use the host `mcp` / Typer `app` instance passed into the registrar. The host wraps those objects for the shared progress framework ([progress.md](progress.md)); registering on a private `MCPServer()` bypasses progress and `make generated-check`.
5. The host does not hold or refuse an extension's own command or MCP tool when an assistant runs it. A document command it submits meets the usual gate. For any other write to an episode, check `podcast_mcp.models.actor.agent_is_held(project)` first ([setup.md § Commands in a coding agent's terminal](setup.md#commands-in-a-coding-agents-terminal)).

Example (shipped, documentation only, no entry point): [`podcast_mcp.extensions.example`](../src/podcast_mcp/extensions/example.py). It contributes `extension.status.0` and loads only when `PODCAST_EXTENSIONS` names `example`.

Shipped FOSS collaboration backend:
[`podcast_mcp.extensions.collaboration`](../src/podcast_mcp/extensions/collaboration.py).
It composes existing services and adapters; business logic remains in
`services/` and `edits/`.

The optional provider account/auth backend uses the same SPI and does not own
share minting, guest routes, or remote MCP.

## Entitlement lease

An account provider supplies the account's signed lease through a `LeaseSource`
(`token() -> str | None`, local state only) and registers it with
`registry.add_lease_source(source, source=name)`. The first one registered is used. The host
verifies the token itself (`util/entitlement_lease.py`) against the keys the build pins
([desktop packaging § Distribution profile](desktop-packaging.md#distribution-profile)).

The lease only names why a hosted project works as Local (`reason` in `podcast storage status`):

| Lease | `reason` |
|-------|----------|
| no source installed | `storage_hosted_unavailable` |
| none stored, or the source fails | `storage_sign_in_required` |
| past its grace time | `storage_lease_expired` |
| signed by a key this build does not pin | `storage_lease_unknown_key` |
| not a valid lease | `storage_lease_invalid` |
| this host cannot verify ES256, or the build pins no key | `storage_lease_no_verifier` |
| current, workspace not listed | `storage_workspace_not_member` |
| current, workspace `none` | `storage_no_access` |
| current, workspace plan this version does not know (update ShareCut) | `storage_access_unsupported` |
| current, workspace `read_only` | `storage_read_only` |
| current, workspace `read_write` | `storage_hosted_unavailable` |

### Proposed decision: A lease is a label, never a credential

<!-- decision
id: D-entitlement-lease-label
status: proposed
date: 2026-12-29
decided-by: issue #6126 implementation
evidence:
- #6126 design: a lease is readable and replaceable on the user's own machine, so hosted services must ask the account service on every request
enforced-by:
- tests/test_storage_lease_reasons.py::test_a_lease_names_the_reason_and_the_project_stays_local
- tests/test_distribution_config.py::test_the_production_profile_refuses_a_dev_key
-->

A lease tells an offline host what to show. It never unlocks a hosted write: hosted storage
stays Local in this build whatever the lease says, and Local and bring-your-own projects never
read it. The open question for the owner is whether to accept this as the rule.

### Decision: The app is free and hosting is what costs money

<!-- decision
id: D-app-free-hosting-paid
status: accepted
date: 2026-12-30
decided-by: calebn
evidence:
- Owner: "nothing the actual app does should cost money, just the ability to host files and such"
manual-review: any new paid gate is checked in review; only hosting services such as storage may need payment
-->

Nothing the app does on the user's own machine is paid. Only services that
host something for the user, such as storing files, are paid.

### Decision: Paid features sit behind an account

<!-- decision
id: D-paid-features-account-gated
status: accepted
date: 2026-12-30
decided-by: calebn
evidence:
- #6119
- Owner: "the paid features should all be account gated"
enforcement: pending #6119
-->

This is not built yet. Every paid feature needs an account, and there must be
a way to test the product as each kind of user: no account, free and paid.

## Feature / slot IDs (stable)

| ID | Purpose |
|----|---------|
| `share.routes` | FastAPI routers (review, record, remote MCP, host `/api/shares`) |
| `share.mcp_tools` | Share mint MCP tools |
| `share.cli` | Share mint CLI (`podcast review share*`, `backup-registry`) |
| `share.ui.menu` | Host Menu → Share… and the header Invite (the Invite sheet) |
| `share.ui.banner` | Share banner capability id (mirrors Python). The host app no longer renders a banner for it: a guest's role shows in the header Role chip |
| `share.ui.routes` | Guest `/r/{token}` SPA |
| `share.remote_mcp` | Remote MCP bridge (`/mcp/{token}/mcp`). `collaboration` contributes it; each link opts in with `--with-mcp` and revoking the link ends it. |
| `tunnel.status` | Online sharing indicator: `GET /api/tunnel/status` and the Invite sheet's status line ("Guests can open your links", "Reconnecting…", "Not reachable online", "Online sharing is off") ([host-online-relay.md § Tunnel status](host-online-relay.md#tunnel-status)) |
| `online.account` | Provider account/auth surface |

Experimental: `extension.more.0`, `extension.status.0` (may change in minors).

`contracts/caps.json` pins the stable and experimental IDs, the capability enum and the relay `protocol_version`. `scripts/check_extension_contracts.py` compares it with `extensions/features.py`, `extensions/caps.py` and `podcast_mcp.util.relay_protocol.protocol`; `tests/test_generated_artifacts.py` runs it, so `make generated-check` fails on drift.

Removing/renaming a stable slot = FOSS major version. Host API version: `podcast_mcp.extensions.api_version.HOST_API_VERSION`.

The SPI is `podcast_mcp.extensions`, the stable slot IDs above and `HOST_API_VERSION`. Host helpers under `podcast_mcp.util` are internal: they may change signature without a `HOST_API_VERSION` bump, so an out-of-tree extension that imports one must move with the host. For example, #494 removed `timeout` from `util.file_locks.shared_file_lock`: a caller that needs to wait now uses `hold_shared_file_lock(path, timeout=...)`, and a bare `with shared_file_lock(path):` fails fast with `filelock.Timeout` on contention.

## Runtime surfaces

| Plane | Present | Absent |
|-------|---------|--------|
| GUI | Routers/middleware mounted; `GET /api/features` lists ids | Routes never registered |
| MCP | Extension registrars run after core tools | Tools never appear |
| CLI | Share mint commands on `podcast review` | Only FOSS review version cmds |
| UI | `<Slot id="…">` renders children | Slot returns `null` |

## Supported compositions

| `PODCAST_EXTENSIONS` | Result |
|----------------------|--------|
| empty string | Local editor only; no optional collaboration or provider surfaces |
| unset or `collaboration` | FOSS review/record shares, guest SPA, remote MCP, and tunnel status |
| `collaboration,online` | FOSS collaboration plus provider account/auth surfaces |
| `online` | Provider account/auth surfaces only; available only when the provider entry point is installed |
| `collaboration,example` | FOSS collaboration plus the example extension's `extension.status.0` slot |

## Marketplace

Out of v1. No store, signing, or sandbox — see freemium split plan.

See also [extension-seams.md](extension-seams.md) for cross-package interaction tests.
