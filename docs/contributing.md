# Contributing

See also [AGENTS.md](../AGENTS.md) and [.agents/rules/engineering-standards.md](../.agents/rules/engineering-standards.md) for agent-facing summaries.

For ShareCut Studio beta UI work, follow the trust-first
[UI philosophy](ui-philosophy.md). Its principles describe required behavior;
check the relevant surface before claiming a feature is already present.
User-facing copy, terminology, control placement, and mobile ergonomics follow
the [communication philosophy](communication-philosophy.md); the UI philosophy
wins where they overlap.

## Layering

New behavior belongs in the right layer:

| Layer | Package | Responsibility |
|-------|---------|------------------|
| Domain | `edits/`, `clips/`, `pipeline/`, `engines/`, `ingest/` | Pure logic, Pydantic models, no adapter-specific I/O |
| Application | `services/` | Orchestration, history labels, `load_defaults()` |
| Adapters | `cli/`, `mcp/tools/`, `gui/` | Parse arguments / HTTP, call services, format output |

Guest / share-token remote MCP: `services/remote_mcp/` (context, allowlist, protocol) + thin `mcp/tools/guest/` re-exports and `gui/routes/remote_mcp.py`. Tools wrap `ShareService` / `DocumentSyncService` — do not fork domain logic or accept arbitrary `project_path` from clients. Local host MCP (full tool surface, pinned episode) is the official SDK Streamable HTTP app mounted at `/mcp` on loopback binds — do not copy the guest JSON-RPC bridge.

Do not duplicate project load/save or history snapshot logic in CLI, MCP, or GUI. Use [`ProjectWorkspace`](../src/podcast_mcp/services/app/workspace.py), whose `mutate` runs [`run_mutation`](../src/podcast_mcp/project/history/session.py) with the store's commit (the workspace is the only history committer). GUI audio/pipeline must call `PlayService` / `PipelineService` (same as CLI), not reimplement artifact paths. Agent ↔ DAW transport uses [`SessionSyncService`](../src/podcast_mcp/services/session_sync/service.py) (typed commands + log); see [session-sync.md](session-sync.md). Facades: [`SessionControlService`](../src/podcast_mcp/services/collaboration/session_control.py). Keep `ffmpeg` subprocesses inside [`FFmpegEngine`](../src/podcast_mcp/engines/ffmpeg/), including the class-level `resample_streams` and `astats` operations as well as `concat_with_gap`, so a later in-process mobile backend can swap in ([cross-platform-byok.md](cross-platform-byok.md) § Interim). `tests/test_ffmpeg_argv_engine_only.py` fails the test suite when a module outside `engines/ffmpeg/` and `util/binaries.py` builds an ffmpeg or ffprobe argv list; its per-file caps are ceilings, lowered by hand as callers move into the engine.

For play adapters, translate once into `PlayRequest` and keep playback decisions in `PlayService`. CLI flags and MCP tool names may change with the contract; update their callers, skills, and docs in the same change. Pass transcript-query playback booleans by keyword. `util.process.run` intentionally keeps `subprocess.run` meanings for `check`, `capture_output`, and `text`, while rejecting shell strings.

Use [`util.hashing.sha256_file`](../src/podcast_mcp/util/hashing.py) for streamed full-file SHA-256 digests and `short_digest(text, length)` for UTF-8 text prefixes. Callers still own the text serialization and the required prefix length. Pinned model snapshots declare a `util.model_manifest` `FileManifest` (every downloaded file with its sha256) and verify it with `manifest_mismatch`; do not add a one-file pin.
Use [`util.atomic_file.atomic_write`](../src/podcast_mcp/util/atomic_file.py) for replace-existing files written as bytes through a callback, or `publish_completed_file` when a renderer or downloader has already written a caller-owned temporary file. `atomic_write` defaults to private creation (`0o600`); pass `creation_mode=0o666` when the current file workflow should follow the process umask. An explicit `mode` sets the final mode, and copy metadata stays with its caller. Keep validation and ordering hooks in the caller; the shared publisher handles file sync, replacement, directory sync, and temporary-file cleanup.
Use [`util.workspace_paths.resolve_within`](../src/podcast_mcp/util/workspace_paths.py) for path containment. Keep caller-specific path syntax and error messages at the call site; the utility resolves symlinks and rejects escapes from the allowed root.

### Service context imports

Import `ProjectWorkspace`, `FanoutHub`, and GUI launch symbols from `podcast_mcp.services.app`. Import session host-binding auth from `podcast_mcp.services.session_sync`. The root `podcast_mcp.services` package has no aggregate exports. Import declared names from the owning context facade for all eleven service contexts. Implementation modules are private to their context and focused tests. Service code must not import `gui.routes`; the narrow remaining GUI helper dependencies are listed in [architecture.md](architecture.md#service-contexts).

Runtime diagnostics, configuration checks, diagnostic bundles, and report
submission belong in `services/support/`. Pipeline execution, configuration,
Analyze, and component bootstrap belong in `services/pipeline/`. Import declared
symbols from `podcast_mcp.services.support` or `podcast_mcp.services.pipeline`
in adapters and sibling services. Import implementation modules only within
their owning context or in focused tests. Support reads pipeline component
status through the pipeline facade; pipeline may use the existing workspace
service. These contexts reject adapter dependencies. Media services may use the app
workspace and pipeline ASR options through public facades. Import media operations
from `podcast_mcp.services.media`; implementation modules under `services/media/`
are private to that context and focused tests. Source copying belongs to
`media_store.ensure_audio_in_workspace`, called through the facade by
`EpisodeService`, rather than the domain `edits.track_media` module.

Episode editing, playback, history, comments, and boundary orchestration belong
in `services/document/`. Import declared symbols from
`podcast_mcp.services.document`; implementation modules are private to that
context and focused tests. Document services use the app, media, and pipeline
facades.
Document and session sync own separate command and transport logs. The
collaboration context owns share, review, guest progress, record-share,
session-control, share-page, and tunnel orchestration. Record, share-auth, and
remote-MCP contexts expose their current workflows through lazy facades.

When a service context changes, migrate callers and test patch targets together,
delete old paths, and update the explicit facade exports. Extend
`tests/test_service_boundaries.py` when adding a context. Its registry rejects
unregistered packages and flat service modules. The `service-boundaries`
pre-commit hook runs that test whenever a commit stages files under
`src/podcast_mcp/services/`, so a direct submodule import fails at commit time
rather than in CI.

Adapters do not reach into the domain packages either. `cli/`, `mcp/` and `gui/`
importing `clips/`, `edits/`, `effects/`, `engines/`, `feed/`, `ingest/`,
`pipeline/` or `segments/`, adapter importing adapter, and
`util/` importing an adapter all fail `tests/test_service_boundaries.py` unless
the edge is on its allowlist. New code goes through a service; a change that
removes an edge also deletes its allowlist entry.

Patch test dependencies where the consumer imports them. When an adapter imports
a facade export inside a handler, patch that export on the facade.

## Beta interfaces

ShareCut Studio is in beta and has no users. Breaking changes are allowed. Prefer one clear contract over backward compatibility: update every current caller, test, and affected document, then delete the obsolete API or implementation. Do not add compatibility-only overloads, aliases, or runtime fallbacks for old clients or project formats. Until the first beta tester build ships, format breaks need no migration. After that build ships, a change to the project file shape, or any other break of data a user already has, ships with a one-shot upgrade command and tests over a fixture of the old shape ([beta-plan § Compatibility](beta-plan.md#compatibility)). Keep separate paths when they serve distinct current workflows, such as immediate editing and draft audition.


### Decision: A change deletes what it replaces

<!-- decision
id: D-delete-replaced-code
status: accepted
date: 2026-11-03
decided-by: calebn
evidence:
- Owner: "Duplicate work can be deleted outright"
manual-review: the reviewer checks that replaced code is gone and no planned feature went with it
-->

A change deletes the code and screens it replaces. Duplicates go outright; unused UI is deleted only after checking that it is not a planned or needed feature, which is kept and reworked instead.

## Adding a feature

1. Implement domain logic (or extend an existing module).
2. Expose via a method on the appropriate service (`EditService`, `TimelineService`, `TranscriptService`, `AnalysisService`, `ClipService`, `CommentService`, `PlayService`, etc.).
3. Add a thin CLI command in `cli/<area>.py` and an MCP handler in `mcp/tools/<area>.py`. If the DAW viewer needs it, add a thin route under `gui/routes/` (`project.py` / `session.py` / `pipeline.py`) that calls the same service method; keep `gui/server.py` as `create_app` wiring only. Gate owner routes with `require_host` from `gui/routes/deps.py` (host role); never copy a per-module `_auth` helper.
4. Register the MCP tool in `mcp/tools/__init__.py` via `register_all`. A new `MCPServer.call_tool` wrapper (progress, busy errors, project injection, …) uses `util.mcp_call_tool.wrap_call_tool` instead of re-declaring the forwarding signature.
5. Re-export the handler from `mcp/server.py` if tests call it directly.
6. Add tests under `tests/`; run the affected tests locally with `--no-cov`, plus `make lint-py` / `make format-py-check` / `make typecheck` for Python changes. GitHub Actions runs a [selection of pytest files](testing-ci.md#pr-pytest-selection) on the PR, never the full suite; the nightly promotion run and release PRs (except proven version-only refreshes) run the full `make test` suite and enforce **≥95%** coverage. For `gui/web/` changes, run focused Vitest tests and relevant static checks locally; CI runs the equivalent frontend checks (oxlint + Stylelint + Biome `format:check` + strict `typecheck` + Vitest + build); on a PR, Vitest runs [related files only](testing-ci.md#pr-vitest-selection). Use local `make test` / `make ci` for extensive changes or full-suite diagnosis.
7. Update a doc a reader would now be misled by — see [Docs in sync](#docs-in-sync).

### Decision: Every timeline edit has a route, through central tooling

<!-- decision
id: D-edits-through-central-tooling
status: accepted
date: 2026-11-03
decided-by: calebn
evidence:
- Owner: "any action that edits the timeline needs a way to do it either via the GUI or MCP or CLI"
- #3116 central edit path and project writer guard
enforced-by:
- tests/test_project_writers_check.py::test_unlisted_writer_fails
- tests/test_project_writers_check.py::test_count_growth_fails
manual-review: the reviewer of a new edit action checks that it has a route
-->

Every action that edits the timeline can be done from the GUI, MCP or CLI, and the project file is written only through the central tooling. Writers that still skip the dispatcher are listed and the list can only shrink.

### Host platform

Ask the table, never the platform. A site that needs a platform fact reads a field of `host_platform.current()` (the table below); `sys.platform`, `os.name`, `platform.system()`, the rest of the `platform` module's host queries (`machine`, `release`, `uname`, `platform`, `processor`, `node`, `win32_ver`, `libc_ver`, `mac_ver`), `os.uname`, `sys.getwindowsversion` and `sysconfig.get_platform` are banned in `src/podcast_mcp` outside `util/host_platform.py` by Ruff TID251 (no `# noqa`); `tests/test_host_platform_guard.py` proves every banned name fires in each engine package, stays quiet under `tests/` and `scripts/`, and fails a `getattr(sys, "platform")` style read, which Ruff cannot see. When a site needs a fact no field names, add the field to `HostPlatform` and give every row a value in the same change; add a row for a new host. Default data paths come from `host_platform.data_roots()`, not `Path.home() / ...`. A test selects a row with the `host` fixture (`host(WINDOWS)`) or `using(row)`, and asserts the literal behavior of that row. A row whose `kernel` differs from the machine's must not reach a syscall (`ctypes`, `libc`, `fcntl`, `os.listxattr`, `/proc`, a kernel's own tool): to test a capability or layout on its own, select `dataclasses.replace(host_platform.current(), ...)`, which keeps the real kernel. A site that branches on the kernel to reach one reads `host_platform.syscall_kernel()`, never `current().kernel`; under `using(row)` it raises `ForeignKernelError` when the row's kernel is not the machine's (the `other` kernel has no syscall branch), so the mistake fails on every OS, not only in the CI that runs the other one. A test that replaces the syscall layer and so needs a foreign row says `using(row, real_syscalls=False)`.

The model, in full. The engine asks one table what the host can do: [`util/host_platform.py`](../src/podcast_mcp/util/host_platform.py). `HostPlatform.current()` returns a frozen row (`MACOS`, `LINUX`, `WINDOWS`, `IOS`, and `GENERIC_POSIX` / `GENERIC_NT` for the desktop kernel families in `DESKTOP_KERNEL_FAMILIES` (FreeBSD, OpenBSD, NetBSD, DragonFly, SunOS, AIX, Cygwin, MSYS), and the fail-closed `UNKNOWN` row for any other `sys.platform`, so import never fails). A row has two axes, and a site reads the one that matches its question:

- **Kernel** (`kernel`: `darwin`, `linux`, `nt`, `other`; `is_nt` and `is_posix`) decides syscalls. macOS and iOS share the Darwin kernel, so `renameatx_np`, `fclonefileat` and the ACL calls take one branch for both.
- **Capabilities** decide features: `can_spawn_processes`, `loopback_is_trusted`, `media_tools`, `transcription`, `file_dialog`, `reveal_tool`, `audition_player`, `stay_awake`, `homebrew_ffmpeg`, `executable_suffix` and `can_host_tunnel` (whether the host may hold an outbound relay tunnel; `TunnelSupervisor.running` starts nothing where it is false). `system_label` is exactly what `platform.system()` returned before the table, kept for diagnostics and hardware reports.

`HostPlatform.data_roots(home)` is the one definition of where data lives when no `PODCAST_*` override names a place ([persistence.md § Data roots](persistence.md#data-roots)). On a host whose home is the app container, a stored path under it goes through `host_platform.to_stored` and back through `from_stored`, so a store never keeps an absolute path the container can leave behind; the recent list and the share registry both use that pair. Ruff TID251 bans `sys.platform`, `os.name` and the `platform` module's host queries under `src/podcast_mcp` outside that file, so the next host is one more row, never one more conditional.

A host that cannot start programs installs its own spawn with `process.using_runner`, never an edit at a call site (see [cross-platform-byok.md](cross-platform-byok.md)). `subprocess` stays inside `util/process.py`, which also exports `CalledProcessError`, `SubprocessError`, `CompletedProcess` and `TimeoutExpired` for `except` clauses and annotations; `tests/test_process_guard.py` fails any other module under `src` that imports it, starts a program through `os` / `posix` (`system`, `popen`, `exec*`, `spawn*`, `posix_spawn*`, `fork*`, `vfork*`, or `*`), `pty` (`spawn`, `fork`), `multiprocessing` (`Process`, `Pool`, `get_context`, `Manager`), or `concurrent.futures.ProcessPoolExecutor`, loads it with a literal-name `importlib.import_module` / `__import__`, or calls `asyncio.create_subprocess_exec` / `create_subprocess_shell`.

`UNKNOWN` (android, wasi, emscripten, a name not yet known) may be a sandbox, so it has no capability and no loopback trust; give a new platform its own row, or add its prefix to `DESKTOP_KERNEL_FAMILIES` only when it is a desktop kernel. A row fails closed where it lacks a capability. `util/process._spawn` raises `SpawnUnavailableError` (`ENOSYS`) when `can_spawn_processes` is false, `resolve_ffmpeg_pair` raises one plain sentence when `media_tools` is `unavailable`, bootstrap status reports those components as `unsupported` with a `host` object, and `authorize_host` admits only the owner session cookie on every owner route (and `/mcp` is not mounted) when `loopback_is_trusted` is false. One credential per host kind: a trusted host reads its token from the sources each route names, an untrusted one reads the cookie, and only `host_credential` in `gui/routes/deps.py` reads either; a new route calls `require_host` or `host_gate` and never reads the header or query itself. The `in_process` value of `media_tools` resolves a sentinel pair (resolution does no spawn or stat; running does go through the installed backend), and `is_available` stays False until `FFmpeg.framework` is linked and `native_ffmpeg.install_native_backend` has installed its backend (status says `missing` with a not-linked or a linked-but-not-installed sentence until then), and until it is linked and installed bootstrap status reports every model `unsupported` with the audio sentence; once installed, a row whose `transcription` is `unavailable` offers RNNoise alone and keeps Whisper `unsupported` with the transcription sentence and the word aligner and the speaker model `unsupported` with the analysis sentence ("can't time words or tell speakers apart"), and a row whose `transcription` is `whisper_cpp` (the iPhone) keeps the word aligner and the speaker model `unsupported` with that analysis sentence (no onnxruntime) and Whisper `unsupported` until the native whisper backend is installed (`embedded._install_whisper_backend`); an argv starting with that sentinel runs only on the backend that `process.using_in_process_backend` installed. See [cross-platform-byok.md](cross-platform-byok.md) for the iOS plan these rows serve.

### Python quality

- **Ruff** lint (`E`, `F`, `I`, `UP`, `B`, `SIM`, `RUF`, `TID251` for the platform ban) + format (`make format-py` / `make format-py-check`). Commits format staged `*.py` via lint-staged in `.githooks` (`make hooks`; in a new worktree `make worktree-setup`; the hook stops and asks for it when `.venv` / `gui/web/node_modules` are missing).
- **Bandit** (medium+ severity on `src/`), **Vulture** (dead code), **Deptry** (dependency hygiene).
- **mypy** (`make typecheck`; global strict across `src/podcast_mcp`, `src/podcast_relay`, and `scripts` with zero legacy module waivers and zero `# type: ignore` comments — see `[tool.mypy]` and `tests/test_strict_typing_ratchet.py`). Local `basedpyright` (`typeCheckingMode = "standard"`, `[tool.basedpyright]`) provides optional IDE/CLI feedback without extra CI jobs.
- Do **not** add `# noqa` / `# nosec` / mass suppressions without **explicit user approval**. Prefer real fixes. For Bandit, fix findings or use a **line-level** `# nosec Bxxx` on audited call sites (put any rationale in a **separate** preceding comment — Bandit treats words after `# nosec` as test ids and warns). Do not globally skip security rules to greenwash CI.

### ShareCut Studio frontend quality

Studio components use semantic `--color-*` roles directly. `tokens.css` owns
Studio scales, layout values, motion values, and composite paint recipes; it
does not define short color aliases.

Request and view shapes from `src/podcast_mcp/gui/schemas.py` (plus `ProjectView` and `TrackView` in `src/podcast_mcp/services/document_sync/projection_types.py`) and the `DocumentCommandType` union reach the web app as `gui/web/src/types/project.generated.ts` and `documentCommands.generated.ts`. Change the Pydantic model, run `make schema-export`, and commit the regenerated files; `make generated-check` (and the `frontend` CI job) fails when they are stale. Never hand-copy a server shape into `types/project.ts`, which keeps only client-only shapes and narrows `dict[str, Any]` fields. Call sites name a command as `DocumentCommand.MoveClips`, never `"MoveClips"`.

Positive z-index values in timeline and mixer partials use the named roles in
[`docs/design-tokens.md`](design-tokens.md#elevation); the focused Stylelint
and pytest rules cover those partials.

Codex contributors also have [Impeccable design hooks](setup.md#impeccable-design-hooks)
for feedback on web edits. Trust the project definitions in Settings → Hooks.
Keep their upstream launcher and reference files together when updating the
vendored skill. Repo styling and approval rules take precedence over upstream
suggestions, including advice to add detector ignores.

- **Strict TypeScript** (`gui/web` `tsconfig` `"strict": true`).
- **oxlint** for JS/TS (incl. `jsx-a11y`, `react/exhaustive-deps`, `react/only-export-components`, plus hygiene: `typescript/no-explicit-any`, `typescript/ban-ts-comment`, type-aware `typescript/no-floating-promises` / `typescript/no-misused-promises` / `typescript/no-redundant-type-constituents` / `typescript/restrict-template-expressions` / `typescript/no-base-to-string` / `typescript/no-meaningless-void-operator` via `options.typeAware` + `oxlint-tsgolint`, `eqeqeq` with `null: ignore`, `prefer-const`, `no-var`, `no-console` — CLI under `scripts/` may log).
- **Stylelint** for CSS: outside `src/styles/theme/`, colors, padding, margin, gap, font-size, and radius must be theme `var(--…)` (`declaration-strict-value`); chrome is rem (`meowtec/no-px`, ignore `1px`/`-1px`); viewport-size `@media` (`width`/`height`) is off — use named `@container` (`app` / `timeline`). `declaration-no-important` and `at-rule-disallowed-list: layer` are on; `font-size: 62.5%` is banned. Transitions and animations time with `--motion-*` tokens (`declaration-property-unit-disallowed-list` rejects any literal `ms`/`s`; stop motion with `none`), and `tests/test_css_policy.py` also requires those in `partials/` to sit inside `@media (prefers-reduced-motion: no-preference)`, loops included. Exceptions need `/* stylelint-disable-next-line RULE -- user-approved: reason */`. Stylelint ignores `src/styles/theme/`; `tests/test_css_policy.py` (and `tests/test_css_no_important.py`) cover that tree plus `deploy/`, `ux/assets`, `docs-site/assets`, relay `static/`, and the desktop splash **without stripping comments**. Python must not author CSS colors (`color:#…` in `.py`); load `.css` files instead. Agent judgment: [.agents/rules/gui-styling.md](../.agents/rules/gui-styling.md).
- **Biome** formats TS/CSS/JSON (linter off). Commits format staged `gui/web/` files via lint-staged (`.githooks` / `make hooks`) and restage them. Do **not** put `biome check --write` / `ruff format` in `.pre-commit-config.yaml` — pre-commit fails the commit whenever a hook rewrites files. That YAML stays check-only (`docs-sync`, schema, capabilities, cheatsheet).
- **Frontend layering and write paths** are tested. A `gui/web/src` module imports its own layer or a lower one in the order `types -> utils -> state -> document -> api -> services -> commands/edit -> hooks -> views`; `src/test/importDirection.test.ts` fails a new back edge (static, `import type` or dynamic) and a new top-level directory that its layer table does not place. Call `setProject(` only from `document/` and `state/projectSlice.ts`. Import the `api.ts` facade rather than an `api/*` adapter, use `useProjectMutation` instead of your own `[error, setError] = useState` beside an API call, and create no Zustand store besides `state/dawStore.ts`; `src/state/setProjectGovernance.test.ts` and `src/state/readmeRuleGovernance.test.ts` fail a new violation. Existing violations sit in allowlists whose exact sizes the tests assert, so removing one means deleting its entry and lowering the asserted size. Detail: [docs/testing.md](testing.md#frontend-architecture-governance).
- **DAW store reads** go through selectors only: `useDaw(selector)` (applies `useShallow`) or `useDawStore(selector)`. Use `pickDaw("projectPath", "isPlaying")` at module scope for plain field selectors. Its literal keys let `gui/web/src/state/storeGovernance.test.ts` check hot-field reads. Use a custom `useDaw` selector for conditional projections of store values. Select exactly the values you read, return primitives or store references, and build derived arrays and objects with `useMemo` outside the selector. The governance test fails CI on whole-store reads (no selector, or an inline arrow identity selector such as `(s) => s`). Hot fields (`playheadSec`, `scrollLeft`, `sessionClients`, `pointerTrackId`, `splitHoverSec`) may be selected only by a file in that test's `HOT_FIELD_ALLOWLIST`, each entry naming why (a leaf isolating its own re-renders, or non-component code reading live state outside render). The source scan checks inline and hoisted selectors, destructured reads, and literal `pickDaw` keys. The `pickDaw` scan skips calls in comments and strings, rejects nonliteral arguments, and fails on stale allowlist entries. Detail: [gui/web/README.md](../gui/web/README.md).
- Do **not** add `eslint-disable` / `oxlint-disable` / `biome-ignore` / `stylelint-disable` without **explicit user approval**. Stylelint exceptions: `/* stylelint-disable-next-line RULE -- user-approved: reason */`. Fix the code or add a token instead.
- **Seek and trim responsiveness.** Before and after a change to the ruler, playhead, clip trim handles or the document-command round trip, run `make profile-seek-trim OUT=/tmp/seek-trim` and cite the numbers with their limits, as described in [the seek and trim profile](testing-e2e.md#seek-and-trim-profile-opt-in). It is opt-in and not a CI gate or a budget.
- **PR checklist.** User-facing copy and control placement follow [`docs/communication-philosophy.md`](communication-philosophy.md) (terminology table, placement rules, mobile checklist). Deviations from its "never" rules need maintainer sign-off recorded in the PR. A new or changed interaction answers every line of the [interaction system checklist](interaction-system.md#checklist) in the PR.

#### Decision: Run an Impeccable design pass on every UI change

<!-- decision
id: D-impeccable-design-pass
status: accepted
date: 2026-10-06
decided-by: calebn
evidence:
- #1026 to #1034, "Design pass (owner directive 2026-10-06)": "critique and refine every UI, UX or GUI change"
- same comment: "before implementing and again before the PR"; "Detector suppressions need explicit owner approval."
- #876 vendored the skill and Codex hooks; #1039 made it load in Claude Code
enforced-by:
- tests/test_impeccable_hooks.py::test_design_hooks_enabled_with_portable_launcher_and_private_state
- tests/test_impeccable_hooks.py::test_claude_code_discovers_the_repo_skills
manual-review: no check can prove a design pass happened; the PR author runs `/impeccable` and the reviewer asks for its result
-->

Run the repo's Impeccable skill on every UI, UX or GUI change, before
implementing and again before the PR, and put the same step in every agent
brief for `gui/web/` work. The tests above check only that the skill and hooks
are wired. Repo rules win over upstream advice, and a detector suppression,
including a lint override in config, needs explicit owner approval.

#### Decision: Lint warnings are fixed, not hidden

<!-- decision
id: D-lint-fix-not-hide
status: accepted
date: 2026-11-10
decided-by: calebn
evidence:
- Owner: "I asked it not to simply hide the warnings"
- #3169 grew too large and was split by area
manual-review: the reviewer rejects new disable comments and oversized cleanup PRs
-->

Fix lint warnings with best-practice changes, never by suppressing them, in small pull requests per area.

### Code size ratchet

`tests/test_code_size_ratchet.py` enforces a shrink-only allowlist in
`tests/code_size_baseline.json` across four thresholds (#3123 item 8):

- `python_files`: `src/podcast_mcp/**/*.py` line count (threshold `800`).
- `web_files`: `gui/web/src/**/*.{ts,tsx,css}` line count, excluding `*.test.*`,
  `*.spec.*`, `*.stories.*`, `*.generated.*`, `generated/**`, and `test/**`
  (threshold `800`).
- `python_functions`: AST span `end_lineno - lineno + 1` per
  `FunctionDef`/`AsyncFunctionDef` under `src/podcast_mcp/**/*.py`, keyed as
  `<rel>::<qualname>` taking `max(...)` across duplicate qualnames (threshold `120`).
- `python_params`: parameter count `len(posonlyargs) + len(args) + len(kwonlyargs)`
  excluding a leading `self`/`cls` on methods directly inside a `ClassDef` and
  excluding `*args`/`**kwargs` (threshold `10`).

Unlisted entries must stay at or below threshold, and allowlisted entries may
shrink without failing CI but must never grow above their cap. An entry that
drops to or below threshold, has a cap at or below threshold, or leaves the source
tree fails the stale-entry check. Run
`uv run python tests/test_code_size_ratchet.py --tighten` after shrinking or
deleting an allowlisted item to lower its cap and drop stale entries (`--tighten`
refuses any growth or new violation). The baseline sits in `tests/` and the test
names `src/podcast_mcp`, `gui/web`, and `tests/code_size_baseline.json` so
`scripts/ci_plan.py` selects it on changes to any of those three paths.

### Dependency updates (Dependabot)

Dependabot PRs (`.github/dependabot.yml`) are ordinary PRs against the base branch (`target-branch` in every `updates` entry; `tests/test_workflow_triggers.py` pins it to `config/branches.json`). For the `uv` ecosystem, Dependabot updates `pyproject.toml` and
`uv.lock` together in the same PR. A new lockfile directory (a new `gui/*`
package or a new Rust/uv root) needs a new `updates` entry in the same change
that adds the lockfile — `tests/test_dependabot_config.py` enforces this.

When a Python lockfile update changes a relay runtime dependency, update its
exact pin in `deploy/relay/Dockerfile` in the same PR. Run
`uv run pytest -q --no-cov tests/test_relay_dockerfile.py` to check that the
image pins match `uv.lock`.

The `/gui/web` npm entry ignores the `stylelint` and `stylelint-config-standard` majors until `stylelint-declaration-strict-value` allows stylelint 18. The reason and the removal check are in the comment above that `ignore` block in `.github/dependabot.yml`. It also holds `@playwright/test` minor updates and `jsdom` 31.2 and later. The `/gui/desktop/src-tauri` cargo entry holds `windows-core` at 0.62 until `webview2-com` supports a newer one, and the `/` uv entry holds `opentelemetry-api` below 1.46 (#5314). Each hold has its reason and its removal condition beside the entry.

The `frontend` CI job also runs `npm audit --omit=dev --audit-level=high` as an
advisory, non-blocking step; ignoring a real finding it surfaces still needs
**explicit user approval**, same as any other suppressed check. See
[docs/testing.md § Dependency updates and audit](testing.md#dependency-updates-and-audit).

## Git workflow

Choose work from the [beta plan](beta-plan.md). Any open issue without a `v1` or `deferred-v1` label is eligible. Skip `v1` and `deferred-v1` issues, `needs-user-input` issues with an unanswered **Owner question:** comment, and `owner-check` issues. Beta labels never exclude an issue. Among eligible issues, take `beta:blocker` first, then `beta:quality` ordered by milestone and then by the journey whose bar is furthest away, then the rest. File follow-ups under the plan's filing rules.

Follow the [Git policy](../.agents/skills/sharecut-poteto/references/git-workflow.md)
for fresh worktrees, branch names, focused commits, draft PRs, issue links,
required checks, and rebase merges. Read the
[issue claims](../.agents/skills/sharecut-poteto/references/issue-claims.md)
before work on a GitHub issue.

Create commits and PRs when the user asks to ship or clearly authorizes that work.
Commit subjects are Conventional Commits (`feat(scope): …`, `fix: …`, `!` for breaking). CI checks them because release-please builds the next version and changelog from them ([Version bumps](desktop-packaging.md#version-bumps)).
Merge requires the user's current grant. Opening a PR does not grant merge authority.

### Decision: The author of a superseding pull request closes what it replaces

<!-- decision
id: D-close-superseded-work
status: accepted
date: 2026-10-31
decided-by: calebn
evidence:
- Owner: "I think the thread that opens the superseding PR should just handle it."
manual-review: the opener of the superseding PR, checked at review
-->

Whoever opens a superseding or rebuilt pull request closes the one it replaces, and closes or updates the issues it makes stale.

### Decision: CI does not run on draft pull requests

<!-- decision
id: D-no-ci-on-drafts
status: accepted
date: 2026-11-02
decided-by: calebn
evidence:
- Owner: "Can we update the repo rules so CI doesn't run till drafts are open?"
- #3087
manual-review: a reviewer of workflow changes checks that pull request jobs still skip drafts
-->

Draft pull requests skip the test, Storybook, extras and secret-scan workflows, so fixes are batched in the draft and it is marked ready when it should be checked. A few path-filtered workflows (relay, wheel, deploy config, FFmpeg build) still run on drafts.

### Branches and promotion

`config/branches.json` names the base branch (`develop`) and the release branch (`main`). Read the names with `python3 scripts/branches.py base|release`, or set `SHARECUT_BASE_BRANCH` to override the base locally. Open lane PRs against `develop`. Its fast, path-filtered checks (`pytest`, `frontend`, `frontend-e2e`, `gitleaks-history`) gate the merge. A PR whose base is neither `main` nor `develop` gets no CI from the workflows that filter `pull_request` to those branches (`test.yml`, `registry-backup-windows.yml`). Dependabot also targets `develop`, so its PRs are promoted like everything else. The release-please workflow also targets `develop`, runs by hand, and refuses to run while the last commit touching the release manifest has not reached `main` (only once that workflow is on the dispatched ref; `main`'s copy has no guard until the first promotion carrying this change); that manifest-touching commit travels with the nightly promotion, so release PRs never put `main` ahead of `develop`. Dependabot security PRs open against `main`, but `retarget-dependabot.yml` moves each one to `develop` as it opens once that workflow has reached `main` (see Hotfix below).

Each night `promote.yml` runs the full suite on one `develop` commit and fast-forwards `main` to exactly that commit. It never forces the push. Releases stay manual and come from `main`. [CI § Promotion](testing-ci.md#promotion) has the steps. A `GITHUB_TOKEN` push cannot update `.github/workflows/*`, so `promote.yml` mints a short-lived GitHub App installation token from `PROMOTE_APP_ID` + `PROMOTE_APP_PRIVATE_KEY` (`contents: write` + `workflows: write`, auto-revoked post-job; a second one is minted after CI is green, just before the push to `main`) with `PROMOTE_TOKEN` / `RELEASE_PLEASE_TOKEN` PAT fallback, and when the range contains a workflow-file change `promote.py` uses it for both the temporary-branch push and the final push; `GITHUB_TOKEN` alone would be refused. Until the first promotion carrying this change lands, `main`'s copy of `promote.yml` and `promote.py` runs without it. A rejected push reports the branch name with scrubbed stderr diagnostics and fails the run before storybook is dispatched. The canary was skipped (see the cutover record); the fallback when neither App credentials nor PAT secrets are configured (or they lack `workflows: write`) is a manual push of the verified commit to `main` (see the cutover record).

- **Red develop.** When a promotion fails, rerun once, bisect, and revert the culprit PR on `develop`; the owning lane re-lands it. Nothing merges on top of a known-red `develop` before the revert.
- **Dry run.** Dispatch `promote` with `dry-run` checked, or run `python scripts/promote.py validate` and then `push --no-push` ([CI § Promotion](testing-ci.md#promotion)). With the push credential set and a workflow-touching range, a dry run still pushes the temporary branch with it.
- **Hotfix.** Open the PR against `develop`, merge it, then dispatch `promote.yml` by hand (`workflow_dispatch`) to promote it. Dependabot security updates ignore `target-branch` and open PRs against `main`. `.github/workflows/retarget-dependabot.yml` (a `pull_request_target` workflow that never checks out code) runs `gh pr edit --base develop` on every PR authored by `dependabot[bot]` that is opened or reopened against `main` (the check is on the PR author, so a person reopening one still retargets it), so they land on `develop` like any other PR. Caleb chose this policy on 2026-11-26. `pull_request_target` runs the copy of the workflow on the PR's base branch, so it protects nothing until it has reached `main` with a promotion (that range touches `.github/workflows`, so it needs the PAT or Caleb's hand push described below). Until then, and for any other PR that reaches `main`, a `main`-ahead state stops promotion at "merge main into develop"; neither ruleset has a bypass actor and `develop` takes only rebase-merged PRs, so close or retarget such PRs before they merge.

#### Cutover record

The cutover PR flipped `base` to `develop` in `config/branches.json`, `target-branch` to `develop` in every `.github/dependabot.yml` entry, and later pointed release-please at `develop` (Caleb, 01:56Z): a release commit that landed on `main` first would need a merge commit on `develop`, which `develop`'s linear history, rebase-only rule and the missing bypass actor all forbid, and `main` rejects merge commits too. The release PR therefore merges to `develop` like any PR and reaches `main` with the nightly promotion. Releases are still built and published only from a commit already on `main`: `release-please.yml` refuses to run while the last manifest-touching commit is not an ancestor of `main` (only once that workflow is on the dispatched ref; `main`'s copy has no guard until the first promotion carrying this change), and `release-desktop-build.yml` verifies the source is reachable from `main`. Caleb decided on 00:13Z to skip the canary and fix what breaks instead. Until the first promotion carrying the PAT change lands, `main`'s copy of `promote.yml` and `promote.py` has no PAT support, so the first range that touches `.github/workflows/*` is refused at the temporary-branch push. The fallback then, or when no PAT is set or it lacks the workflows scope: Caleb pushes the verified commit by hand with his own credentials (`git push origin <S>:main`; the four required checks already passed on that SHA). A `develop` to `main` PR would rebase-merge new SHAs and leave `main` ahead of `develop`. Done and evidenced (2026-11-06): `develop` created at the tip of `main` before the 07:23 UTC promote run; the rulesets for `main` and `develop` applied by Caleb at 01:53Z (`main: promotion only` id 26664427 has deletion, non-fast-forward, linear-history and the four required checks, with no bypass and no update rule; `develop: PRs through the merge lane` id 26664428 adds rebase-only pull requests; the classic protection on `main` is removed; GitHub rejects an Actions bypass actor on a personal repository, so promotion pushes `main` as a plain fast-forward to a commit whose four required checks already passed). Still open: the first real promotion should follow a `dry-run` dispatch. Not yet verified: retargeting every open PR to `develop` (`poteto_issue_gate.py` rejects PRs that still target `main`); closing or retargeting open Dependabot PRs on `main`; updating agent briefs and project instructions to name `develop`; the legacy `Nightly test run failed` and `Nightly desktop run failed` issues, which should close on the first green `promote.yml` run.

#### Decision: Changes reach main only through a full-suite promotion

<!-- decision
id: D-develop-then-promote
status: accepted
date: 2026-11-05
decided-by: calebn
evidence:
- Owner: "I think it will speed up throughout once we move the slow checks so let’s get it going."
- #3241
enforced-by:
- tests/test_promote.py::test_a_run_that_is_not_green_blocks_the_push
- tests/test_promote.py::test_green_run_fast_forwards_main_and_dispatches_storybook
manual-review: whoever handles a red promotion reverts before fixing forward
-->

Changes merge into develop and reach main only when promotion's full checks pass. A red promotion is fixed by reverting the culprit first, and its owner re-lands it.

### Closing issues from develop

`Fixes #N` closes an issue only when the PR merges into the default branch, and lane PRs merge into `develop`. `.github/workflows/close-issues-on-develop.yml` runs `scripts/close_issues_on_develop.py` when a same-repository PR is merged into `develop`. The script re-fetches the PR through the API, checks it is merged into `develop`, and reads the PR body only (GitHub ignores titles; commit messages are not read). It closes, as completed, each issue the body references with `close(s/d)`, `fix(es/ed)` or `resolve(s/d)` (colon optional), as `#N` or `calebn/sharecut-studio#N`, and comments with the PR and merge commit (marker `<!-- close-on-develop pr=N -->`; a re-run never comments twice and only finishes a missed close).

A keyword counts only when the line is the keyword and one issue, so write one closing line per issue. A markdown heading line (`## Summary`) separates blocks like a blank line does, so `## Summary` directly above `Fixes #123` is fine. Because a missed close only leaves the issue open, the parser errs on not closing; the dry-run (workflow_dispatch with `dry-run`, see Backfill) shows what it would close.

**Write it like this (closes):**

- `Fixes #123` on its own line.
- `- Fixes #123.` (a list bullet and trailing punctuation are fine).
- `**Fixes #123**` (the bold marker must wrap the whole line).
- `Fixes calebn/sharecut-studio#123`.
- Two issues, two lines: `Fixes #12` then `Fixes #13`, or two bullets.
- `Fixes #123 (beta:blocker).` One short label (one pair of parentheses, at most 40 characters) may follow the number. After a `.`, `;`, `:` or `!` the line may go on with prose: `Fixes #123 (beta:blocker). The spec failed because ...`.
- An explanation goes after a blank line: `Fixes #123`, blank line, `Beta blocker.` still closes #123.

**Not like this (closes nothing):**

- Limiting words in the label or in prose after it: `partial(ly)`, `partly`, `part`, `item(s)`, `not`, `only`, `except`, `but`, `until`, `after`, `once`, `if`, `when`, `still`, `some`, `half`, `other`, `rest`, `remaining`, `follow-up`, `deferred`, `later`, `too`, `also`, `then`, `next`, `first`, `second`. `Fixes #123 (only the first half)`, `Fixes #123 (J4). Only the first half` and `Fixes #123 (J4); the other half is deferred` close nothing.
- An issue reference after the label: `Fixes #123 (J4). Remaining work tracked in #9.`
- A second parenthesis or a label over 40 characters: `Fixes #123 (a)(b)`.
- Anything after the number but punctuation and a label: `Fixes #123 items 1-4`, `Fixes #123. Not the second half.`, `Fixes #12 and #13`, `Fixes #12, closes #13`. Two keywords on one line close nothing.
- A keyword mid-sentence: `This does not fix #5`.
- `Fixes #5` directly followed or preceded by a prose line with no blank line between (it is treated as partial).
- `Part of #5` or `Refs #5` anywhere in the body for the same issue. This also covers `Relates to`, `Related to`, `Toward(s)`, `Partial(ly)`, `Partly`, `Step N of` and `References`, as `#N`, `GH-N`, `calebn/sharecut-studio#N` or an issue URL; they cancel only issues of this repository.
- `Fixes` inside fenced or inline code, a quote, an HTML comment, a checkbox line (`- [x] Fixes #5`), or indented 4+ spaces (or a tab).
- Malformed markers and numbers: `**Fixes** #5`, `**Fixes #5`, `Fixes #5**`, `__Fixes #5__` and an issue number over 9 digits.

Other repositories, pull request numbers and closed issues are also skipped.

- **Opt-out labels:** an issue labelled `needs-user-input` or `owner-check` stays open. Reserve `needs-user-input` strictly for an unanswered owner product or design decision (`**Owner question:**` comment). Put `owner-check` on an issue when no product decision or repo code work remains and only the owner's own device, browser, listening, signed TestFlight or installer run, or private-ops check is owed before it closes. Never overload `needs-user-input` for those checks.
- **Failures:** one failing issue does not stop the others; the run then fails with an `::error::` line per issue.
- **Not triggered:** a body edited after the merge, and merges made with the Actions `GITHUB_TOKEN`, which start no workflows.
- **Backfill:** dispatch the workflow with the merged PR's number (`pr`) and `dry-run` (on by default; untick it to write). It reads the body as it is now, and re-closes an issue someone reopened.

The job has only `issues: write`, `contents: read` and `pull-requests: read`, and PR text reaches it as API data, never through `${{ }}` into a shell command.

**Epic checklists.** `.github/workflows/tick-epic-checklists.yml` runs `scripts/tick_epic_checklists.py`, which ticks `- [ ]` lines in open `epic` issues from the live state of what they reference, never from the event that woke it. A line ticks when it is unchecked, starts with a ref (`- [ ] #1914 ...`, `- [ ] #1267, #1360 ...`) or a short `label: #N` and has no limiting word (`partial`, `leftovers`, `follow-up`, `still open`, `remaining`, `superseded`, `blocked`, `except`, `but not`, `not yet`, `deferred`, `only`, `later`, `until`, `unless` and similar; the list leans toward not ticking), and every ref on it is done: an issue closed as completed or a merged PR. A closed `not_planned` or duplicate ref, a ref in code, a fence or an HTML comment, and a ref in another repository never tick, and a `[x]` line is never unticked. It runs when an issue closes as completed, when a same-repository PR merges into `develop`, weekly (Monday 05:53 UTC) and on dispatch. Each run sweeps every open epic, so a missed event is caught by the next run. A merge run first waits up to two minutes for the issues the PR closes, because the closer closes with `GITHUB_TOKEN`, which starts no `issues` run. The write re-reads the body and recomputes if a person edited it meanwhile. Dispatch with `dry-run` (on by default) to print what it would tick. The `issues`, `schedule` and dispatch triggers run only from the default branch, so they start after the first promote to `main`; until then only the PR-merge trigger fires. One concurrency group serialises runs and keeps one pending run, so a skipped run (an unmerged PR close, a `not_planned` close) can replace a pending merge run and its wait for the closer. The next sweep ticks anything that missed, at most a week later.

#### Decision: Issues close when their fix merges to develop

<!-- decision
id: D-close-issues-on-develop
status: accepted
date: 2026-11-10
decided-by: calebn
evidence:
- Owner: "Change our tooling like you suggest."
- #3560
enforced-by:
- tests/test_close_issues_on_develop.py::test_line_start_and_bullet_forms_close
-->

An issue closes when its fix merges into develop, including automatically from a closing line such as `Fixes #N` in the pull request body.

### Bound the outcome before coding

At launch, state the observable outcome, acceptance criteria and proof, expected
areas of change, and explicit non-goals in the run report. For issue-backed
work, also post them on the issue. Resolve material ambiguity or larger
prerequisites before implementation.

At the first code-ready head, keep that outcome fixed. Use native batched
fix-forward for demonstrated defects in the PR, introduced regressions, agreed
acceptance failures, and required verification or integration blockers.
Triage independent, nonblocking discoveries under
[File follow-ups](../.agents/skills/sharecut-poteto/references/issue-claims.md#file-follow-ups).
File an issue, with evidence and its own acceptance criteria, only for
reachable harm. Keep optional polish, adjacent redesigns, and speculative hardening out of
the current run.

If safe completion needs a materially larger outcome, explain the evidence and
the smallest safe options before expanding. Do not relabel a valid blocker as
a follow-up or weaken a check to finish. Finish work that is close. Use native
premise reassessment for repeated failed approaches, without an arbitrary time
limit or universal review-round cap.

#### Decision: Build the best option regardless of build cost

<!-- decision
id: D-build-cost-not-a-factor
status: accepted
date: 2026-12-06
decided-by: calebn
evidence:
- Owner: "I don't care about build cost, just UX and best in class, best performance, best practice"
manual-review: the reviewer of a design or proposal checks that build effort did not pick a weaker option
-->

Choose the option with the best user experience, performance and practice. A
cheaper staged version is not a reason to pick less.

### Choose recurring tests deliberately

In the existing PR verification notes, explain the choice for each proposed
new check. Name the protection and its recurring cost.

Before adding a test, check existing coverage and state the behavior that the
new test covers and existing tests do not. Prefer one focused test per
invariant. Extend an existing test when it already covers that behavior.

- A permanent CI regression test protects a unique, important future failure
  or demonstrated defect at the cheapest reliable test level.
- PR-only proof retains exploratory checks, broad layout sweeps, base/head
  comparisons, listening, and deliberate broken-code probes with results and
  reproducible steps. Promote a specific case only when it adds justified
  durable regression protection.
- An on-demand or scheduled suite repeats expensive compatibility, performance,
  or real-media checks under an explicit policy.

For a new expensive browser case, explain why browser-level proof and each
matrix dimension are necessary. Extend or consolidate equivalent coverage
instead of multiplying every case across themes, sizes, browsers, and states.
Review recurring runtime and runner cost alongside code size.

Owner listening approval establishes that the example sounds acceptable.
It does not require future runs to reproduce identical cut timestamps or
waveforms. Explicit timing requirements and narrow invariants, such as
untouched audio and preview/approval fidelity, remain separate contracts.

Existing required checks and test inventories remain in force. Moving or
removing them requires an explicit policy decision and an equivalent-assurance
rationale. A useful one-off proof does not itself justify recurring CI.

### Persisted project and history changes

Follow the [project-format compatibility policy](project-format.md#compatibility-boundary)
when changing persisted models or history. Before the first tester delivery,
refresh the generated shape lock. After that delivery, a structural change also
requires a version bump and a migration on load, tested by opening every older
released fixture through the real loader. A version-only bump has the same
requirement. A format a shipped build wrote is never rejected at runtime. The compatibility guard runs on every
PR, including docs-only and web-only changes.

### CI on a pull request

A PR runs only what its diff can reach. `scripts/ci_plan.py` reads the diff
and decides:

- Except for release-please PRs, a PR never runs the full pytest suite or
  enforces the 95% coverage floor; the promotion run does. Any other PR's pytest runs on one
  shard. Unless every changed file is docs or `gui/web/`, it runs a smoke set,
  its changed test files, the fast src tree scans and the route inventory, store
  catalog and process cache tests when `src/` changes, and the reached files that fit a time budget
  ([testing § PR pytest selection](testing-ci.md#pr-pytest-selection)).
- A PR that touches nothing GUI-facing skips Vitest and the browser suites.
- A PR that touches only `gui/web/` runs just the Python tests that read
  `gui/web`, or run a script that does.
- A PR that touches only docs (`docs/`, `docs-site/`, `ux/`, `.agents/skills/`,
  `README.md`, `ROADMAP.md`, `AGENTS.md`) runs just the Python tests that read
  those paths, plus the docs-sync gate.
- Ordinary PRs run the `main-smoke` browser job, plus the chromium `compat-ui` reachability sweep when they touch `gui/web/src/system/`, `gui/web/src/stage*`, `gui/web/src/styles/` or `gui/web/e2e*`; the WebKit compat shards run on release-please PRs, and promotion runs both engines.

`workflow_dispatch` runs everything, with the
95% coverage floor and both compat engines, and the nightly promotion dispatches it. A push to `develop` runs only
`pytest-quality`, `frontend-suite`, and `frontend-vitest`. The required checks still report
on every PR. The required `frontend` and `frontend-e2e` aggregates succeed only
when the planner succeeded and each workload either succeeded for `gui=true` or
was skipped for `gui=false`. The merge helper requires all four literal required
checks to report `SUCCESS` on the exact head:

<!-- ci-plan:required-checks -->
| Required check | Workflow | What it covers | Local mirror |
|---|---|---|---|
| `pytest` | `test.yml` | Aggregates pytest-quality and the planned pytest-shard jobs (six on a full run); combines shard coverage for the 95% floor. Fails unless the plan and every planned job succeed. | `make lint-py` `make format-py-check` `make typecheck` `make generated-check` `make docs-sync` `make doc-links` `make test` |
| `frontend` | `test.yml` | Aggregate over the planner, `frontend-suite` (exporters, audit, lint, format, types, build) and four `frontend-vitest` shards (Vitest with axe). Succeeds when the plan orders the workload and every planned suite passes, or the plan orders none and both skipped. | `make test-web` |
| `frontend-e2e` | `test.yml` | Aggregate over the planner and the Playwright shards (`frontend-e2e-suites`), with the same fail-closed contract as `frontend`. | `make test-web-e2e` |
| `gitleaks-history` | `secret-scan.yml` | Secret scan over the full git history. Runs on every PR. | none (CI only) |
<!-- /ci-plan:required-checks -->

See [testing.md § Which jobs a run needs](testing.md#which-jobs-a-run-needs).

- **New directory.** A new top-level directory, or a new `src/podcast_mcp`
  package, fails `tests/test_ci_plan.py` until you classify it in `PATH_RULES`
  in `scripts/ci_plan.py`. A new directory under a top-level directory that
  already has a `**` rule (`tests/`, `scripts/`, `docs/`) inherits that rule's
  scope. The test also fails when `gui/web` names a repo path that is not
  classified GUI-facing, so give such a path a GUI rule. An unclassified path
  counts as GUI-facing in a real run. `scripts/path_vocab.py` holds the glob
  syntax that `ci_plan.py` and `docs_sync.py` share.
- **A non-GUI change that you expect to affect the browser.** For example, an
  `edits/` change that alters what a timeline spec sees. Run the affected spec
  locally.
- **A red nightly run** (it opens a `nightly-failure` issue) is a regression
  that a PR skipped. Fix it before landing more work in that area.

### Review evidence

Screenshots, receipts and before/after records for one issue belong in the PR description or a PR comment. Do not commit `docs/issue-<n>/` folders: rebase-merge keeps every commit, so evidence added and later removed still stays in `main`'s history. Durable findings go into the doc that owns the behavior. `tests/test_docs_layout.py` fails when a tracked `docs/issue-<n>/` path exists.

### Native Poteto companion

Use [sharecut-poteto](../.agents/skills/sharecut-poteto/SKILL.md) for contributor
work. It discovers the installed native `poteto-mode` skill and reads it in full.
Native Poteto owns request routing, playbooks, delegation, review, and Shipping.
The companion supplies repository policy and keeps the episode and product skills active.
In Autopilot Full, the coordinator keeps the queue. Each worker follows the
[one-PR lane lifecycle](../.agents/skills/sharecut-poteto/references/git-workflow.md#one-implementation-pr-per-lane)
and returns control after merge or safe handoff.
Install native Poteto separately if it is absent. `podcast setup --global-skills`
exports the repository companion, not its upstream dependency.

The [Git policy](../.agents/skills/sharecut-poteto/references/git-workflow.md)
requires exact-head CI, unresolved-review checks, an independent native Shipping
verdict, and applicable owner listening or product approval before an authorized merge.
For an issue-backed PR, `scripts/poteto_issue_gate.py` adds a manual, read-only,
fail-closed repository predicate over current eligible workflow attempts and GitHub REST
with GraphQL `reviewThreads` when
available, else `GET pulls/{n}/ccr/review_threads` (REST comment grouping only after
GraphQL 403). Its success does not
replace native Shipping or grant permission to merge. Do not invent an issue for a
contributor PR to call it.

Run that immediate predicate as a separate tool action and capture its exit
status and JSON. Before the separate merge action, require exit `0`,
`mergeable=true`, the expected non-null `head_sha`, and an empty `blockers` list.
An API failure stops the merge invocation. Delegated owners wait for the root
to inspect the receipt and give the final merge instruction. Follow the
[Git policy failure-path qualification](../.agents/skills/sharecut-poteto/references/git-workflow.md#verify-an-authorized-merge)
with a harmless stand-in and retain the proof on the PR.

### Decision: Agents work through playbook steps and keep receipts

<!-- decision
id: D-agent-playbook-receipts
status: accepted
date: 2026-10-21
decided-by: calebn
evidence:
- Owner: "If they’re taking any action not in a pstack skill, they’re doing it wrong."
- Owner: "They need receipts as proof that things ran"
- Owner: "just the local checks"
manual-review: the local merge guard and the owner check receipts; reviewers reject a receipt check added to CI
-->

Agents act only through playbook steps and keep receipts proving each step ran. The receipt gate is local: it is not a CI check and never applies to the owner's own pull requests.

### Decision: Agents take only issues the owner created

<!-- decision
id: D-agents-take-owner-issues
status: accepted
date: 2026-12-22
decided-by: calebn
evidence:
- Owner: "We should only be taken issues I created without approval"
manual-review: whoever claims an issue checks its author; another author needs the owner's approval first
-->

An agent claims an issue on its own only when the owner's account created it.
Any other issue needs the owner's approval first.

## Docs in sync

Update a doc only if a reader would now be misled, and rewrite the sentence instead of appending to it. Doc bodies carry no history, issue numbers or past fixes (decision blocks keep their evidence).

[`contracts/docs-sync.json`](../contracts/docs-sync.json) maps changed code to the docs that may need it. `make docs-sync` prints those docs for the branch's commits and is the same PR-diff check CI runs: a fired **gate** rule with no matching doc change fails the PR, and an **advisory** rule only reports. When a rule really does not apply, waive it on any commit in the branch with `git commit --trailer "Docs-Sync-Waive: <rule-id> <reason>"`. The `docs-sync` pre-commit hook runs the same check on the branch so far and only warns.

Docs-sync proves a doc was touched, not that it is right. Before opening a PR, reread every doc you changed next to the code it describes and cut or correct any claim the code does not support (for example "always", "never", defaults, limits, or a path or symbol that does not exist). Reviewers check changed docs against the code as part of native review.

**Keeping gates honest.** A rule is promoted from `advisory` to `gate` only when it fired at least 6 times in a 100-PR `make docs-sync-replay` and its docs were updated every time. Rerun the replay every 50 or so merged PRs, or when a gate starts to feel noisy. Its summary lists each rule's `kind`, firings, `satisfied` and `trivial` firings (satisfying doc edits of at most 2 changed lines in total), `waived` firings and `waive_rate`, with flagged gates first. A gate appears in `flags` when it is waived on more than 1 in 10 of its firings, or when more than half of the edits that satisfy it are trivial. Demote it by renaming its `gate` key to `advisory` in `contracts/docs-sync.json`. Don't add gates below that bar. The `decision-*` rules start as advisory: a change to code under a recorded decision gets a reminder to revisit it, without blocking unrelated edits such as performance work. Promote one to a gate only when it clears the replay bar above. Where a doc can be generated from code, as `make schema-export` and `make cheatsheet` already do, generate it instead of gating it.

The bullets below add how-to detail for rules that need more than a doc path.

- **ShareCut Studio UI / mobile shells / episode schema / guest-facing and relay notice, offline, paused and tunnel-status copy / UX-facing docs gated by the rule** → [ux/](../ux/README.md) Pages pack (`ux/pages/` including [brand.md](../ux/pages/brand.md) for visual guidelines, and `tests/fixtures/sharecut_ux_demo/` / screenshots when the UI changed). Follow [UI philosophy](ui-philosophy.md) for beta trust requirements and the [communication philosophy](communication-philosophy.md) for copy, terminology, and placement. Install hooks with `make hooks` (`core.hooksPath=.githooks`). Format-on-commit is lint-staged (the hook stops and asks you to run `make worktree-setup` when `gui/web` node_modules are missing). Check-only hooks (`docs-sync`, schema, capabilities, cheatsheet) run via the `pre-commit` CLI, or `uvx pre-commit` when it is not installed. The `ux-pack` gate rule checks the subset of those paths listed in the contract (the guest-facing copy modules and the relay notice, offline, paused and tunnel-status copy files, the `stage/` shell, responsive and bottom-sheet paths, keymap, command catalog, the UX-facing docs and episode schema gated there; not every file in `record/` or `system/`); a fired rule with no UX pack update fails CI unless waived.
- **ShareCut Studio keymap / command catalog** → run `make cheatsheet` (updates `docs/daw-shortcuts.md` + `ux/pages/shortcuts.md`). `make cheatsheet-check` / pre-commit `keymap-cheatsheet` / `make test-web` fail if stale. Pages **Copy Markdown** is the Google Docs path.
- **New host capability (GUI / keys / MCP / CLI / skill)** → update [`contracts/capabilities.manifest.json`](../contracts/capabilities.manifest.json) in the same change. Recipe: [entry-points.md](entry-points.md). Every row declares `effect: project | session | view`; a `project` row needs an MCP tool or CLI command over the same service or document command (or an owner-approved `omit.agent_reason`), and `make generated-check` enforces it. Run `make schema-export` so [docs.sharecut.studio/#/capabilities](https://docs.sharecut.studio/#/capabilities) stays current. `make generated-check` / pre-commit `capabilities-manifest` / `make ci` fail if COMMANDS, keymap, registered MCP tools, skills, or the published capabilities page drift from the manifest. That JSON is the **host** adapter catalog — not the share ACL (`play` / `view` / `comment` / … in [`share_capabilities.py`](../src/podcast_mcp/services/collaboration/share_capabilities.py)). `omit.guest` is docs-only. Do not put `guest_*` in `surfaces.mcp`.
- **Adding or re-gating a GUI route** → gate a new owner route with `include_router(..., dependencies=[Depends(host_gate)])` (or, where that does not fit, gate the handler with `require_host`, `require_authz` or a guest router) and regenerate [`contracts/route-inventory.json`](../contracts/route-inventory.json) with `python scripts/check_route_inventory.py --write`. `tests/test_gui_route_inventory.py` fails on a route without a row, a changed gate class, or a rise in the count of handlers that call `require_host` directly (`host_direct_baseline`, shrink-only, so a direct `require_host` call in a new owner route is not an option). A `public` or `other` route needs a reason in the script's `OVERRIDES` or `PUBLIC_ROUTES` tables (an `other` route can also take it from `OTHER_REASONS` by module) ([docs/testing.md § Route gate inventory](testing.md#route-gate-inventory)).
- **Writing to the project file** → go through the document dispatcher (`DocumentSyncService.submit` with a registry command, or `DocumentSyncService.submit_system` / `submit_system_mutation` for internal system jobs such as `ReviewGateService` and `ReviewService`). [`contracts/project-writers.json`](../contracts/project-writers.json) lists the writers that still skip it, as rows of module, primitive, count and reason, and `scripts/check_project_writers.py` (`make generated-check` / pre-commit `project-writers`) fails on a new unlisted writer, a count that grew, and a row that is stale or over-counted. The list can only shrink: migrating a module deletes its row or lowers its count in the same change, and `--base <ref>` (used by `make generated-check`) fails a row that is new or higher than in that ref's copy of the file. CI runs both checks through `tests/test_project_writers_check.py` (the growth check against `origin/<base>` when that ref exists), and pre-commit runs the plain check. A `--base` ref that is not a commit fails; a ref that has no contract file yet skips the growth check. The check is a name heuristic over the AST (`ws.mutate`, `ws.save`, `ws.save_merged`, `_store.commit`, legacy post-write MCP notifier wrappers, direct `CommentService` writes). It cannot see a service method that writes behind a class that also reads. `scripts/check_project_writers.py --census` prints the current rows. At runtime, `ProjectStore.commit` (the only caller of `save_project`) requires an active `WriteGrant` from `podcast_mcp.project.store`: `WriteGrantKind.DISPATCHER` (`dispatcher`) is the sole grant kind, issued by the dispatcher's `_apply_saving_command` and `submit_system` (including `save_merged(..., last_command=...)` for checkpointed system merges), covering Studio commands, host REST comment routes, guest share comment endpoints, all mutating MCP tools (including history, comment, track, session-suggestion, and social-clip tools), CLI commands (including history, comment, edit, episode, and session-suggestion commands), and migrated system jobs (review, refine, media, record landing/discard/recovery/track remapping, episode external-audio track adds/media replacements, `ClipService.export`, and `PipelineService` runs, retries, renders, exports, and envelopes). A save with no grant is logged once per caller and counted in `write_counts()` (`warn`, the production mode) and raises `UnscopedProjectWriteError` under `strict`, which the test suite sets for every test. A direct-service unit test that must save outside a grant carries `@pytest.mark.unscoped_ok`, and `tests/unscoped_ok_modules.txt` marks the modules that did so before the guard existed (delete a line when its writers migrate; never add one). A grant is a `ContextVar`: hand work to a thread with `contextvars.copy_context().run`, since a bare `Thread` or `ThreadPoolExecutor.submit` does not carry it. Before writing `episode.sharecut` or `history/index.json`, `ProjectStore.commit` also runs `validate_project_invariants(project)` (`project/invariants.py`) under `project_commit_lock`, raising `ProjectInvariantError` (`project_invariant_violation`) fail-closed before touching disk.
- **New share GUI action** → ship the **share HTTP** route in the same PR (`has_capability` / document-command allowlists). Add a named `guest_*` MCP wrapper only when agents need a tool-shaped job. Do not add powers only on MCP or only in the GUI. See [host-online-relay.md](host-online-relay.md) § Remote MCP.
- **Document-plane command payloads** → Pydantic models in `services/document_sync/payloads_*.py` and `proposal_payloads.py`, joined into the command union in `payloads.py`; run `make schema-export` after changing them. `make generated-check` / pre-commit / `make ci` fail if `schemas/document-commands.schema.json`, `docs-site/pages/document-commands.md`, capabilities catalog, share/MCP generated tables, or `docs-site/schemas/` are stale. Live catalog: [docs.sharecut.studio/#/document-commands](https://docs.sharecut.studio/#/document-commands). Boundary rejects + OpenAPI/MCP schema equality: `tests/test_document_command_boundary.py`. Narrative docs: [session-sync.md](session-sync.md) § Document plane (point at the schema / docs site; do not duplicate field lists).
- **Shared contracts (`contracts/*.json`)** → Python reads them only through `podcast_mcp.util.contracts.load_contract`: the checkout's `contracts/` in dev, `podcast_mcp/contracts` in a wheel (pyproject `force-include`). Never copy a contract beside the code. The default YAMLs (`.agents/defaults/`) resolve the same way through `podcast_mcp.config.defaults.defaults_dir()`: the checkout in dev, `podcast_mcp/defaults` in a wheel. A number the GUI mirrors goes in the contract and reaches TypeScript through a generated file (`scripts/export_timeline_zoom.py`, `scripts/export_limit_contracts.py`); run `make schema-export`, and `make generated-check` fails when it is stale.
- **Developer docs pack (`docs-site/`)** → public site contents are versioned here; deployment is private operations work. Quickstart / errors / threat model are hand pages; command catalog, share routes, MCP tool matrix, and guest OpenAPI are generated. Public API is **alpha** (banner on home) — no dated changelog until first external release.

If you would need to explain the change in a PR comment because the docs are wrong, fix the docs instead.

### Decisions

A product or design decision lives in the doc it governs as a decision block:
a `Decision: ` heading followed by a comment that holds its id, status, date,
evidence and enforcement. Write one when the owner settles a question the next
contributor could reopen. An accepted block names a test, docs-sync rule or
make target that fails when the behaviour changes, or says why only a person
can review it. A new decision enters the PR as a proposed block, and the
owner's approval makes it accepted. A later decision supersedes it in place,
next to the old block. Run `make decisions-index` after adding or editing a
block. The format, lifecycle and generated index are in
[decisions/README.md](decisions/README.md).

#### Decision: Decisions made in chat go in the decision record

<!-- decision
id: D-chat-decisions-recorded
status: accepted
date: 2027-01-01
decided-by: calebn
evidence:
- Owner asked for chat decisions to be recorded, not permission checks
manual-review: a reviewer of a change that follows an owner decision checks for its block
-->

A product, design or lasting process decision the owner makes in chat gets a
decision block. One-off permission to
merge, push or deploy is not a decision.

#### Decision: Only calls with no clear winner go to the owner

<!-- decision
id: D-clear-winner-otherwise-ask
status: accepted
date: 2026-12-21
decided-by: calebn
evidence:
- Owner: "If there is a clear winner, go with that otherwise present me with the options."
manual-review: whoever raises an owner question checks that no option is clearly best
-->

An open question takes the answer that is clearly best for user experience, practice and performance. Only a question with no clear winner goes to the owner, with options.

### Decision: Only the owner approves a stage spec edit

<!-- decision
id: D-stage-spec-owner-approved
status: accepted
date: 2026-11-05
decided-by: calebn
evidence:
- Owner rejected a stage spec edit made without approval: "I didn't approve that"
enforced-by:
- tests/test_stage_spec_frozen.py::test_stage_spec_edit_fails
-->

Stage specs are never edited to match the code. An edit records an explicit
owner decision; otherwise build the spec or report the gap.

### Decision: Keep docs to what code cannot show

<!-- decision
id: D-docs-not-second-copy
status: accepted
date: 2026-12-28
decided-by: calebn
evidence:
- Owner: "Keep the "why": your decisions and specs. Stop describing in prose what the code already shows."
- Owner: "we'll still be using docs as a second copy of the code, just slightly less"
- #6999
enforcement: pending #6999
-->

`AGENTS.md` is a short map with area rules beside the code. Docs keep only what code cannot show, with reasons in decision blocks and behaviour in tests. Removing prose that retells code is not finished; it goes one area at a time.

## MCP tool names

Do not rename existing MCP tools without updating `.agents/skills/` and `docs/nl-editing.md`. Skills and external agents depend on stable tool identifiers.

### Structured MCP arguments

A tool that takes a list or an object declares it as a typed parameter: `list[str]` for ids and names, `JsonObject` / `JsonObjectList` from [`mcp/args.py`](../src/podcast_mcp/mcp/args.py) for free-form objects. Never take JSON text in a `str` parameter (`*_json: str`) and `json.loads` it in the handler. The SDK validates the typed value at the boundary, advertises its shape in the tool schema, and decodes a stringified structure from clients that send one. It decodes any string sent to a parameter not annotated exactly `str`, which broke JSON text in `*_json: str | None` parameters (#1173) and free text (#1175): `body="null"` arrived as `None` and was skipped as omitted, `expected_text="null"` skipped its guard, and `body="[1]"` arrived as a list and was rejected. `install_free_text_args` in `mcp/args.py`, installed on the server before `register_all`, fixes free text once for every tool (a workaround for the open SDK bug modelcontextprotocol/python-sdk#3055; delete it once an mcp release fixes that): a string sent to a `str` or `str | None` parameter reaches the tool verbatim, and only JSON `null` (or omitting the argument) means "not given". Declare free text as plain `str` / `str | None`; no per-tool wiring. `tests/test_mcp_structured_args.py` drives tools through a real `mcp.client.Client` and checks every structured parameter on every registered tool; it fails on any `*_json` parameter. `tests/test_mcp_free_text_args.py` does the same for free text, in memory and over stdio, and checks that every plain-text parameter on every registered tool keeps `"null"`, `"[1]"`, `'{"a": 1}'`, `"123"` and `"true"` as text. The CLI still takes JSON text (`--words-json`, `--corrections-json`), since a shell argument is a string.

### MCP tool errors

The mcp SDK shows the agent an exception's text only for its own `ToolError`; any other exception reaches the agent as a bare `Error executing tool <name>` (its text stays in the server log, by design, so a crash does not leak internals). `install_tool_errors` in [`mcp/tool_errors.py`](../src/podcast_mcp/mcp/tool_errors.py), installed once in `mcp/server.py`, is the one boundary that decides what crosses: a busy lock becomes `error_code: "project_busy"`, and a `CodedError` ([`util/coded_error.py`](../src/podcast_mcp/util/coded_error.py)) becomes a structured `is_error` result with its message and `code`. Everything else stays generic (#1178). The rule itself is [`util/tool_refusal.py`](../src/podcast_mcp/util/tool_refusal.py); guest remote MCP (`services/remote_mcp/protocol.py`) uses it too. Its guest message comes only from `guest_message_for_code(code)`, so arbitrary host diagnostics never become guest copy (#1182, #1327). Unknown codes use `GENERIC_GUEST_MESSAGE`. Do not add another mapping: a new adapter calls `tool_refusal`.

So raise an anticipated refusal (an unknown id, an out-of-range index, a missing file or project, a stale guard, a step that must run first) as a `CodedError` in the domain or service layer, not a plain `ValueError` / `KeyError` / `FileNotFoundError`, and never catch it in a tool handler or raise `ToolError` there:

- at a call site, use the class matching the builtin it raised before, so existing `except` clauses keep working: `CodedValueError` / `CodedKeyError` / `CodedFileNotFoundError(message, code="comment_not_found")`;
- for a named guard, give the class both bases and a class-level code: `class TranscriptTextChangedError(CodedError, ValueError): code = "transcript_changed"`;
- reuse a factory where one exists: `util/tracks.py::unknown_track` (`track_not_found`), `models/episode.py::project_not_found`.

Codes are stable `snake_case` names an agent may branch on; reuse an existing one (`*_not_found`, `invalid_range`, `missing_argument`, `empty_text`, ...) before adding one. Write the host message for the agent: what was refused and what to do next. Never put another exception's text in it (`f"... ({exc})"`): that text is a crash's, and may name host paths; log it and chain it with `from exc` instead. Name a file by its track or file name, never by an absolute path. The host retains its diagnostic, while guests receive only the fixed copy selected by the effective code in `coded_error.py`. Keep that table sparse and use `GENERIC_GUEST_MESSAGE` for unknown or overloaded codes. The path detector checks approved table entries as defense in depth. The detector (`mentions_host_path`) also treats lookalike separators (fullwidth, division, fraction and big solidus), their percent-encodings (up to four layers) and a drive-relative file such as `C:raw.wav` (stem with a letter, known extension) as a path; a one-letter label with a known file extension (`Take A:mix.wav`) is withheld too. Residual: drive-relative names with an unknown extension, a digit-only stem, no extension or a space (`D:Podcasts`, `C:1.wav`, `D:01 raw.wav`), unmarked two-segment `folder/leaf` relative paths with no extension, no underscore, and an unlisted root (allowed so prose pairs like `and/or`, `24/7`, and `host/guest` are not withheld), a path spelled through more than four encoding layers, and a separator-less folder name are not detected. A refusal that says its target no longer exists uses a `*_not_found` code (or `track_has_no_media`): the document plane turns exactly those into a 409 conflict (`document_sync/errors.py::names_missing_target`), whatever the message says. A refusal about a value or position the caller chose (`no_clip_at_time`, `word_index_out_of_range`, `invalid_range`) must not end in `_not_found`: it is a bad request, not a stale target. The CLI prints the same message with `(code <code>)`. `tests/test_mcp_tool_errors.py` drives the refusals through a real `mcp.client.Client` (in memory and over stdio), checks that a crash stays generic, and checks that every registered tool goes through the boundary. `scripts/check_coded_errors.py` (run by `make lint-py`) bans `raise PermissionError` and `raise ValueError(...)` in `clips/`, `edits/`, `engines/`, `feed/`, `ingest/`, `pipeline/`, `segments/`, `services/`, and `util/registry*`: raise `CodedPermissionError` / `CodedValueError` with a code instead. The one exception is a `ValueError` inside a pydantic validator, which pydantic turns into a `ValidationError`. A guest route wraps its service call in `guest_boundary` (`gui/routes/guest_errors.py`) instead of repeating `try/except`, and never formats exception text itself.

**HTTP projection** (#1810). The GUI turns a refusal into HTTP in one place each, and every 4xx names its refusal in `X-Sharecut-Error-Code` (the frontend reads that header, not the body):

- `coded_http_error(status, detail, *, code, headers=None)` in [`gui/routes/deps.py`](../src/podcast_mcp/gui/routes/deps.py) is the only code that sets the header. A route that maps a `CodedError` itself calls it (`coded_http_error(409, str(exc), code=exc.code)`); never build `HTTPException(headers={"X-Sharecut-Error-Code": ...})` by hand. A guest route's `guest_boundary` / `guest_http_error` / `_http_refusals` call it with the guest copy.
- A busy lock has one mapping: `project_busy_exception_handler`, installed on the app for `filelock.Timeout` and `WorkspaceQuiescingError`, answers 503 `project_busy` with `Cache-Control: no-store` and path-free text. A route lets the timeout or quiescence error propagate; it never catches `Timeout` to build a 503. A route whose own catch-all would swallow it (`waveform_call`, the media upload) re-raises `Timeout` first.
- An action that needs a model that is not installed calls `require_model(id, variant)` ([`engines/models/registry.py`](../src/podcast_mcp/engines/models/registry.py)) at its entry, which raises `ModelMissing` ([`util/model_missing.py`](../src/podcast_mcp/util/model_missing.py), code `model_needed`, a `RuntimeError`, not a `ValueError`). Its message is built only from the label, size and `podcast bootstrap --component <id>` command, so it names no path. `model_missing_exception_handler` answers 409 `model_needed` with `Cache-Control: no-store`: the host body is `{"detail": {"detail": <message>, "model": {id, model, label, purpose, size, size_bytes, command, state}}}`, a relayed share guest gets the guest copy as a string with no model, command or size. A route whose `try` covers a gate re-raises `ModelMissing` first, so a `RuntimeError` or `ValueError` mapping cannot swallow it. A client should poll `GET /api/bootstrap/status` or the bootstrap job before offering a second download. Over MCP the owner's `structuredContent` carries the same `model` object beside `error_code`; guests get only the copy. A `ModelMissing` raised inside a Studio job lands on the job snapshot as `error_code` / `error_model`; the job text is the plain `ModelMissing.plain()` line (the command stays in `error_model`, and an MCP `pipeline_run` re-raises the `ModelMissing`); the web reads it through `jobFailure` (`api/pipeline.ts`).
- An auth guard raises a `GuardRefusal` ([`util/coded_error.py`](../src/podcast_mcp/util/coded_error.py)) and never builds an `HTTPException`: `AccessDeniedError` (403), `SignInRequiredError` (401) or `UnknownShareError` (404). Its message is written for any caller and goes out as written, unlike a domain refusal, which a guest reads as fixed copy by code; a guard message that names a host path is replaced by the code's approved guest copy. `guard_exception_handler` maps it to HTTP through `guard_http_error` (the 401 detail stays the `{"error", "message", "login_path"}` dict the sign-in page reads; the others stay a string). A route that decorates guard errors (no-store on waveform routes) catches `GuardRefusal` and calls `guard_http_error`.
- `tests/test_gui_http_errors.py` pins the busy and guard responses per route class and drives every guest route in the app (enumerated from `app.routes`, so a new route is covered) with an unknown, a view-only and a record-room token: each 4xx must carry the header. A guest route's own `HTTPException`, `JSONResponse(status_code=4xx)` or `Response` must go through `coded_http_error` or carry the header, or that test fails. Host routes follow the same rule by construction (#1855): `scripts/check_coded_errors.py` also bans a bare `HTTPException(...)` anywhere under `gui/` (the lint's allow-list names `coded_http_error` and the 429 builder in `util/rate_limit_http.py`), so a host refusal is built with `coded_http_error(status, detail, code=...)`, or `coded_exception_error(status, exc, code=...)` when it wraps an exception (a `CodedError` sends its own code, anything else the route's fallback; a `GuardRefusal` delegates to `guard_http_error`). `tests/test_gui_host_error_codes_*.py` drive each refusal and pin its status and code.
- **Frontend.** `gui/web/src/api/http.ts` is the only place the web app calls `fetch` (`src/api/fetchGovernance.test.ts` fails on any other). `apiFetch(projectKey, route, init)` resolves the base URL and auth from the project key once (a host path, `share:{token}` or `record:{token}`), and always throws `ApiError` with the host message, the `X-Sharecut-Error-Code` value and the status; an unreachable server is `network_error` with no status. A caller names the route for each audience (`{ host, guest }`) and never branches on `isShareProjectKey` to build a URL or attach a token. Never `throw new Error(await res.text())`: that drops the code. A caller that must read the status itself (a 404 that means "none yet") uses `apiSend` and throws `readApiFailure(res)` for the rest. `e2e/server-refusal-toast.spec.ts` pins that a refusal reaches the toast as the host message.

### Skill and MCP descriptions

Portable selection hints (any MCP client). Detail: [`.agents/rules/engineering-standards.md`](../.agents/rules/engineering-standards.md) § Skill and MCP descriptions.

- Every `.agents/skills/*/SKILL.md` needs YAML `name` (matching the directory) and a non-empty `description` (WHAT + WHEN, trigger phrases, nearest-sibling contrast). Enforced by `scripts/check_capabilities_manifest.py`.
- New/changed MCP tools: add a short docstring when the tool is confusable with a sibling or when user language ≠ the tool name. Do not blanket-fill unique CRUD tools.

## Time handling (source vs timeline clock)

Use `util.media_identity.same_recording` for physical recording comparisons.
Inside a `batch_scope`, each recording's identity stat is the first call's.
A loop over many placements compares each distinct path pair once (render leaves: per source id and fill group; lane clips: per stored path string) and reuses the answer for every placement that plays it.
Keep source IDs for transcript provenance. Exact removal checks include primary
media placements on other lanes and hold for matching unclipped playback.
Ordinary point mappings retain their existing lane semantics. Assign pause
join mode only on the right edge. The left edge owns the outgoing fade.

Transcript words and ordinary remove/mute decisions use **source-media seconds**; rendered audio uses **timeline seconds**. `EditDecision.exact_range` is the explicit timeline-clock variant: its islands, destination lanes, observed clips and media seals must stay together. See [architecture.md § Timebase](architecture.md#timebase-source-vs-timeline-clock).

Never round a clip's samples in a new place: a reader that turns clips into samples lays them out with `engines/sample_grid.lay_out` (the raw projection, `lane_window.lane_window` and the peer guard do), and tests the result against the lane after the removal (`tests/test_native_sample_grid.py`).

Build reviewed bleed targets with `build_range_target` in `edits/range_target.py`. `propose_range_mute_tool` accepts timeline intervals in that sealed target. Rendering maps approved mutes to each selected occurrence's source clock and preserves the original envelope endpoints when intersecting a playback window.

Every ordinary SOURCE REMOVE checks placement with `edits/cut_placement.py:inspect_source_remove_placement` and approval applies through `edits/cut_application.py` and `edits/cut_source_remove.py`; `edits/cut_inspect.py` owns `inspect_source_remove`, `require_source_remove`, `resize_source_remove` and `record_suggested_cut_speech` (tighten proposals append their decisions in `edits/tighten/apply.py` after the `_resolve_analyzed_cuts` gate): check original complete geometry and canonical lane membership before optimization, then prove the actual planned timeline window with `SessionTimeline.exact_timeline_source_span` before consuming it without another optimizer. Append, update and coalescing assess the final row before publication. Pause shortening and perceptibility belong to that final effect check, after actual planning.

Keep pause effect policy in the existing preparation owner. Bind finite fades for every affected source survivor before finishing the operation. Preserve genuine authored fades and replace temporary kernel fades by exact assignment after mutation. A descriptive scalar recommendation must not overwrite these effects. Archive consumed source and timeline footprint facts in the existing applied record params. Recording observations use the actual origin cache and transcript, including parked source media; destination caches cannot substitute. Display hulls cannot authorize removal. Keep ownership by originating recording across lanes; intentional punches must belong to the named lane, and pause reasons never punch. Implicit current primary lanes need finite declared media extent and materialize through `track_media.full_span_clip`; `timeline_empty` means deliberately no audio. Saved batch guarantees belong after workspace rollback, automatic holds leave individual survivors eligible, and Suggested uses its private snapshot.

Keep onset and release evidence independent in recording observations. Acoustic
collars use every original sample between the adjacent measured release and onset,
with native whole-corridor filtering and smoothing. Compare complete outer collars
to copied original reach on the same source frames in both bands. Validate full
guard samples separately so clipping outside a corridor still preserves the guard.
Check guard overlaps across all actual same-media lane placements. A public query
may cover only part of a guard, but its placement must cover the whole guard once.
Deleted interior remains measurable and contributes no played duration. Final
source geometry and retained-pause budgets remain the preparation owner's checks.

After strict geometry, check `origin_placement_lanes` against the actual operation's canonical lanes. A session removal uses `ripple_track_ids(project, removal.edited_track_ids)`; do not add a parked destination to its scope. Out-of-operation placement holds as `operation_scope`. Passing geometry still requires fresh speech evidence. Generated REMOVE/MUTE factories set `applied=False`; coalescers bypass every excluded `merge_ids` row unchanged and inspect owned pending singletons too. Manual additions select only the canonical joining component containing the new row through the coalescer's shared private grouping rule. Validate each owned existing source row before widening, then validate the survivor. Preserve excluded metadata and relative order, including generated callers with explicit IDs. Generated `skip_counts` still records final holds once per group. Return the uniquely compatible ordinary survivor selected before publication. Auto-apply owns one held set, discards held trials, and adopts the first complete hold-free copy from the stable post-MUTE state.

When writing new code that deals with time:

1. **Never inline clip arithmetic** (`source_start + (t - timeline_start)` and friends). Use [`SessionTimeline`](../src/podcast_mcp/engines/session_timeline.py) for project-level mapping, `clip_timeline_overlap_to_source` / `clip_timeline_point_to_source` / `clip_source_to_timeline_shift` for clip-list edit/render code, or the `Clip.timeline_end` property for geometry. `tests/test_timebase_guards.py` fails CI otherwise.
2. **Touching rendered audio** (stems, premix, mastered, export, captions, chapters, social clips)? Map source→timeline through the mapper first.
   Cross-track audibility and bleed-path checks use rendered stems when available; if stems are absent, project decoded raw samples through `SessionTimeline.lane_clip_spans` before measuring so both tracks share one clock. Resolve each clip through `resolve_clip_audio_path`, including extra source recordings. An unavailable selected source invalidates the whole lane cache.
   For a selected recording's transcript, reuse `transcript_for_source` (exact source
   first; track-level words only for primary media and equivalent source aliases),
   or the shared `selected_source_transcripts` lane query, and
   `SessionTimeline.map_selected_source_span(s)` so another recording's same-numbered
   seconds are not mistaken for this source. Local retained-bleed delay evidence uses
   bounded raw windows including lag/null context and passes their origin as `t0`.
   Project-aware clip replacement must use `set_track_clips` to retain manual recorder
   choices on surviving same-source subclips.
   Whole-phrase approval must retain unsupported measured interior evidence.
   Batch corrections must preserve all stationary retained-copy reference regions,
   including secondary peers, as well as nonconflicting direct-phrase footprints.
   Pause retention policy belongs to `fillers._prepare_candidate`. Count qualified
   original source pieces on both sides of the finalized removal through exact current
   forward and reverse mappings. Use complete placed flanking words and actual sound
   activity, not a right-only suffix or word timing as a quiet certificate. Current
   playback can connect several clips across deleted source interior. Exclude muted
   and ignored source, replay, foreign media, registered beds, and known pad samples
   before taking the disjoint source union. Do not infer historical pad provenance.
   Bounded contractions rerun preparation and finish with both bounds pinned and the
   original decision ID. Insufficient or unavailable original support holds the pause.
   Do not automatically replace its floor with a pad, including configured silence.
3. **New MCP tool with a seconds parameter?** Add an entry to `TOOL_TIMEBASE` in [`util/tool_timebase.py`](../src/podcast_mcp/util/tool_timebase.py) declaring `"source"` or `"timeline"`; `tests/test_time_conformance.py` fails until you do.
4. **Search results** carry both clocks via `TranscriptMatch.timeline_start/end` — never re-derive them in a caller.
5. **Reading a media window with ffmpeg?** Build its arguments with `MediaSeek` in [`engines/media_seek.py`](../src/podcast_mcp/engines/media_seek.py): `input_args()` before `-i`, then `output_args()` after it or `offset()` in an `atrim`. A bare input `-ss` starts an AAC (`.m4a`) read up to about one 1024-sample frame late (a whole frame for `-ss 0`), because ffmpeg's decoder trims the file's encoder priming from the first packet it decodes, which after a seek is real audio. `tests/test_timebase_guards.py` fails CI on `-ss` anywhere else.

Cut writers belong to the cut application modules (`edits/cut_application.py`, `cut_source_remove.py`,
`cut_pads.py`, `cut_mutes.py`, `cut_prefix.py`, `cut_ranges.py`, `cut_trim.py`) and their private
mechanical helpers.
Finish a candidate there and assess its complete effects before one adoption; do
not add a service-side admission guard or write another edge after publication.
The existing `ProjectWorkspace.mutate()` remains responsible for persistence and
history. Proposal measurements and saved review labels cannot authorize later cuts.

## History (non-destructive, undoable state)

Podcast MCP treats **all editable project state** as undoable unless explicitly documented otherwise (e.g. pipeline run logs).

### Contract

1. **Never modify `raw/`** — source recordings stay untouched; FFmpeg applies cuts/effects at render.
2. **Undoable mutations** use `ProjectWorkspace.mutate(label_before, label_after, fn)`, which runs [`run_mutation`](../src/podcast_mcp/project/history/session.py) with the workspace's `commit` callback, and:
   - acquires workspace admission before opening workspace files or taking history locks, then verifies the loaded workspace incarnation,
   - records a snapshot **before** the change,
   - runs the domain mutation on `EpisodeProject`,
   - records a snapshot **after** the change (each `record` and the final record + commit take `project_commit_lock`; the mutation itself runs inside `ProjectWorkspace.transaction()`, which holds the lock from the reload through the commit (#213); `ReviewService.publish` sweeps old media before its state lock, then copies, encodes, and hashes private media before taking the commit lock, and verifies file identity and attaches the promoted version under that lock),
   - commits via `ProjectStore` (publishes any new `objects/` blobs, then replaces `episode.sharecut`).
   - on failure (any `BaseException`, including one in `record(before)`), removes the history entries and snapshots it recorded, unless the commit landed or another writer recorded on top (then memory adopts the index on disk); unless the commit landed it attempts to restore the in-memory editable state and `project.render` to their pre-`mutate` values (after a `kept` or `unknown` rollback a caller that keeps the project must reload it before committing; `ProjectWorkspace.mutate` does); see `project/history/rollback.py`. A new record-then-commit path takes `history.rollback.take_history_checkpoint` and wraps its steps in `rolled_back_on_failure` instead of its own try/except, passing `on_not_landed` to restore other in-memory state unless the commit landed. Raw `roll_back_history` reports history only. Use `on_failure` after registered editable/render recovery: certify `restored` only when that hook returns, downgrade failed restoration to `unknown`, and never upgrade `kept`, `unknown`, or `landed`. Preserve the active primary error even if recovery, notification or logging raises a secondary `BaseException`; delete external artifacts only on certified `restored`. Before `record(before)` succeeds, the mutator has changed neither editable nor render state. Merged saves use `HistoryRollbackPolicy.LOCKED_CALL` under the uninterrupted commit lock, with saved history as the index fallback and job history as the memory baseline.
3. **New features** add a service method that delegates to `mutate`; CLI/MCP handlers stay thin.
4. **Batch work** (e.g. transcript cleanup, multi-cut approve) should use **one** `mutate` per user-confirmed step so a single undo reverts the whole batch.
   A bulk transcript correction leaves the combined transcript to the mutation hook, which
   re-merges it once per mutation when the combined transcript exists and its inputs moved;
   keep per-step canonical commits for pipeline crash resume. The project store trims old undo history toward 400 snapshots without
   removing redo entries.
5. **Skills** that orchestrate mutations must mention `history_undo` as host only (an agent cannot run it by default) and prefer batch tools where they exist. Individual Restore supports records with a typed `inverse`: ordinary source MUTE archives, exact-range and off-speaker mutes that restore exactly, and auto-applied ripple cuts (`ReinsertClips`, conflicts as data with `blocked_by`). Trims, moves, `ripple_delete_clips`, a timeline range Cut that leaves a gap and range mutes that overlapped an existing mute return the `local_restore_requires_history` conflict before history starts. Whole-action History Undo also undoes other edits in the action and may require undoing later actions first. Restore plans every id (including overlap and presence checks) before history or subtraction. Do not recreate recordings from archive clocks or perform a hidden Undo.

GUI clip moves return the entry from their own command reply as
`HistoryEntryId | null`. Pass that value to `announceStatus` for nearby Undo.
Capture the document scope before enqueueing, then check it before mutation and
after settlement before feedback or rollback. See [Toast Undo](history.md#in-studio).

Applying a pending decision consumes its stored bounds, whether or not
`boundary_mode` is set. Prepare and assess the interval before offering it.
Application reassesses its completed effects without snapping again, then uses
the existing applied-edit archive and workspace history mutation.
Coalescing only merges decisions with the same `boundary_mode`, so combining
rows preserves their preparation metadata.

### Transcript sync after audio changes

Operations that change audible output (gain, mute, FX, cuts, clips, envelopes, balance, etc.) must keep per-track transcripts aligned via **reconciliation** — see [architecture.md § Automatic transcript sync](architecture.md#automatic-transcript-sync).

1. **Mutations** — use `ProjectWorkspace.mutate`. Staleness is tracked automatically. Most audio edits invalidate rendered stems; run `render_preview` next so reconciliation sees processed audio.
2. **Renders** — use `rerender_preview` / `PipelineService.render_preview`. With default `reconcile_on_render: true`, transcript audibility metadata updates after each preview render (primary automatic sync path); the Studio render job defers it to a background thread right after the mix is ready.
3. **Suppression** — default `transcript_mode: reconcile` applies bleed/inaudible suppressions and rebuilds combined after render (undo via history). Use `reconcile-transcript --dry-run` or `suppress-bleed --dry-run` to preview without mutating. Prefer `suppress-bleed` for bleed-only scoped cleanup (`--start` / `--end`, `--exclude-words-json` for keep-words). Set `transcript_mode: flag` in pipeline defaults only when tagging without auto-suppress.
4. **New pipeline or edit steps** — if the step changes what is heard, add it to `AUDIO_AFFECTING_STEPS` in `pipeline/runner.py` when run via the pipeline, and ensure the service path uses `mutate` + render as appropriate.
5. **Long jobs** that keep a workspace across slow work call `ws.checkpoint()` first and `ws.save_merged()` instead of `ws.save()`, so edits other requests commit meanwhile are merged, not overwritten; record a job's undo entry with `ws.save_merged(history_label=...)`, not `HistoryManager.record` followed by `save_merged()`. Covered: `PipelineService.run` / `render_final` / `export_audio`, the play premix re-render (`PlayService._ensure_premix`) and `HistoryService.undo` / `redo` / `goto` with `rerender=True` (the move and its marks are saved first in one locked step, then checkpoint → render → `save_merged(advice=ConflictAdvice(...))`; a conflict or a failed render keeps the move and says to re-render the preview; a failed render also calls `ws.discard_changes()`); Refresh (`PipelineService.render_preview`) renders inside `mutate()`, which re-reads the saved project under the cross-process lock. Read-modify-save outside `mutate` goes in `with ws.transaction():`.
6. **Long-running work** — adapters wrap automatically (MCP/CLI/pipeline/guest/GUI). Domain uses `progress_task` / `resolve_progress`; do not hardcode `NullProgress()` at edges or add parallel timers. Exemptions need explicit user approval in `contracts/progress-exemptions.json`. A new reporter derives from `ElapsedProgressMixin` (`tests/test_progress_compliance.py` enforces it) and overrides only the events it acts on. Spec: [progress.md](progress.md); CLI flags: [cli-progress.md](cli-progress.md). `make generated-check` (warn by default).

### Do not

- Call domain functions in `edits/` directly from adapters or agent scripts on a loaded project.
- Use `ws.save()` / `save_project()` alone when transcript, edit, mix, or timeline fields changed.
- Hand-edit `episode.sharecut` or the caches under `transcripts/`; always go through the project store.
- Bypass reconciliation by mutating `EpisodeProject` outside `run_mutation` when audio-affecting fields change.

### Tests

Undo behavior: `tests/test_history.py`, `tests/test_history_session.py`, and feature-specific tests (e.g. `tests/test_transcript_cleanup_history.py`).

Operator docs: [history.md](history.md). Agent bundle: [.agents/INSTRUCTIONS.md](../.agents/INSTRUCTIONS.md), [engineering-standards.md](../.agents/rules/engineering-standards.md).

#### Decision: Episode audio is never committed

<!-- decision
id: D-no-episode-audio-in-repo
status: accepted
date: 2026-10-21
decided-by: calebn
evidence:
- Owner: "I just don't want a bunch of audio files committed to my repo"
manual-review: the reviewer checks that a PR adds no episode audio; committed fixtures are the only exception
-->

Never commit episode audio to the repository. Working copies may move to cloud sessions and are removed when no longer needed.

#### Decision: The public repository uses fake show details

<!-- decision
id: D-public-repo-fake-show-details
status: accepted
date: 2026-10-31
decided-by: calebn
evidence:
- Owner: "Couldn’t it just use filler text? Any real projects I’d enter that myself"
- #2684
manual-review: the reviewer checks new fixtures and examples for real show details
-->

Show details in the repository are clearly fake filler. Real details are entered by users in their own projects.

### Word timing controls

Wordbar timing uses the stored `(track_id, source_id, word_index)`, never a displayed clip placement as the mutation identity. Source seconds and current raw media duration are validated server-side; unrelated timeline geometry is not a save dependency. Keep drag drafts local and save once on release (or explicit keyboard/numeric Apply) through the document command and `ProjectWorkspace.mutate()`. Reuse the existing transport's owned source preview and the shared waveform's explicit viewport; do not add another player or renderer.

### Decision: Before and after checks stay; the Mac is not required for them

<!-- decision
id: D-audio-before-after-check
status: accepted
date: 2026-12-13
decided-by: calebn
evidence:
- Owner: "The goal was to have it as an option when useful, not a strict requirement."
- 2026-10-26 the owner kept before and after checks for edit changes
manual-review: the reviewer asks for the before and after result on such changes
-->

A change to cuts, audio or the edit pipeline keeps a before and after check on real audio, which may run in the cloud. The owner's Mac is needed only for what can only be checked there.

## Selected-range commands

Owner: [daw-editing.md § Exact selected ranges](daw-editing.md#exact-selected-ranges). This section keeps only the selected-range commands facet.

Selected range commands carry exact timeline occurrences and destination lanes. Do not convert their intervals through earliest-source mapping. Keep the trusted host application policy at the adapter boundary. Use one workspace mutation for the complete action.

Registry backups use `SqliteShareRegistry.backup_to_new` and the narrow private
publisher in `util/registry_backup.py`; do not add adapter-level SQLite copying or
overwrite backups. The destination directory must already meet the platform trust
policy. Native Windows backup tests run in `registry-backup-windows`; POSIX tests
cannot validate NTFS security descriptors or native rename behavior.

## Agent model guard

Claude Code sessions in this repo run `.claude/hooks/agent-model-guard.sh` as a
`PreToolUse` hook on the `Agent` tool (it ignores any other tool name or payload shape, so other harnesses are unaffected; wired in `.claude/settings.json`). It
denies a subagent launch that names no `model`, denies `opus` unless the
description says verify, review, audit, judgment or design, and denies `fable`
unless the description says hardest or escalation. `Explore`, `Plan`,
`claude-code-guide` and `statusline-setup` are exempt. Without `jq` it allows
the launch and prints a warning. The hook cannot tell a Sonnet lane from an
Opus lane that happens to say "review", so pick the tier per role.

## Merge guard

Claude Code cloud project threads run `.claude/hooks/merge-guard.sh` as a `PreToolUse`
hook on Bash, PowerShell, Monitor, device_bash and the GitHub MCP merge, auto-merge and
file-write tools (wired in `.claude/settings.json`). It denies a merge unless the
pre-merge gate wrote a permit for that PR and head, denies a direct push to a default
branch outright, and allows silently where the guard script is not mounted. A repo edit
can remove the hook, so it is a tripwire for hurried agents, not a sandbox. GitHub's
`expectedHeadSha` only pins the head; nothing server-side enforces the gate.
