# Contributing

See also [AGENTS.md](../AGENTS.md) and [.agents/rules/engineering-standards.md](../.agents/rules/engineering-standards.md) for agent-facing summaries.

For ShareCut Studio beta UI work, follow the trust-first [UI philosophy](ui-philosophy.md). Check the relevant surface before claiming a feature is already present. User-facing copy, terminology, control placement, and mobile ergonomics follow the [communication philosophy](communication-philosophy.md); the UI philosophy wins where they overlap.

## Layering

New behavior belongs in the right layer:

| Layer | Package | Responsibility |
|-------|---------|------------------|
| Domain | `edits/`, `clips/`, `pipeline/`, `engines/`, `ingest/` | Pure logic, Pydantic models, no adapter-specific I/O |
| Application | `services/` | Orchestration, history labels, `load_defaults()` |
| Adapters | `cli/`, `mcp/tools/`, `gui/` | Parse arguments / HTTP, call services, format output |

- **MCP hosting:** Guest remote MCP lives in `services/remote_mcp/` with thin `mcp/tools/guest/` re-exports and `gui/routes/remote_mcp.py`, wrapping `ShareService` / `DocumentSyncService` without accepting arbitrary `project_path` values. Local host MCP mounts the official SDK Streamable HTTP app at `/mcp` on loopback binds.
- **No duplicated I/O or state wiring:** Use [`ProjectWorkspace`](../src/podcast_mcp/services/app/workspace.py) (`mutate` calls [`run_mutation`](../src/podcast_mcp/project/history/session.py)) for project load/save and history. GUI audio and pipeline routes call `PlayService` and `PipelineService`. Agent-to-DAW transport uses [`SessionSyncService`](../src/podcast_mcp/services/session_sync/service.py) ([session-sync.md](session-sync.md)); collaboration facades go through [`SessionControlService`](../src/podcast_mcp/services/collaboration/session_control.py).
- **Subprocesses and FFmpeg:** Keep `ffmpeg` / `ffprobe` argv assembly inside [`FFmpegEngine`](../src/podcast_mcp/engines/ffmpeg/) (`tests/test_ffmpeg_argv_engine_only.py` fails on callers outside `engines/ffmpeg/` and `util/binaries.py`). Translate play requests once into `PlayRequest` for `PlayService`, pass transcript-query playback booleans by keyword, and call `util.process.run` rather than raw `subprocess` or shell strings.
- **Shared utilities:** Use [`util.hashing`](../src/podcast_mcp/util/hashing.py) (`sha256_file`, `short_digest`), [`util.model_manifest`](../src/podcast_mcp/util/model_manifest.py) (`FileManifest`, `manifest_mismatch`), [`util.atomic_file`](../src/podcast_mcp/util/atomic_file.py) (`atomic_write`, `publish_completed_file`), and [`util.workspace_paths.resolve_within`](../src/podcast_mcp/util/workspace_paths.py) for path containment.

### Service context imports

Import `ProjectWorkspace`, `FanoutHub`, and GUI launch symbols from `podcast_mcp.services.app`, and host-binding auth from `podcast_mcp.services.session_sync`. The root `podcast_mcp.services` package has no aggregate exports; import declared names from the owning context facade across all twelve service contexts (`tests/test_service_boundaries.py`). Implementation modules are private to their context and focused tests, and services must not import `gui.routes` ([architecture.md](architecture.md#service-contexts)).

- Adapters (`cli/`, `mcp/`, `gui/`) do not import domain packages (`clips/`, `edits/`, `effects/`, `engines/`, `feed/`, `ingest/`, `pipeline/`, `segments/`) or sibling adapters, and `util/` does not import adapters (`tests/test_service_boundaries.py` enforces this; remove allowlist entries when dropping an edge).
- When migrating a context or facade, update callers, patch targets, facade exports, and `tests/test_service_boundaries.py` in the same change. Patch dependencies where the consumer imports them (on the facade when imported inside a handler).

## Beta interfaces

ShareCut Studio is in beta and has no users. Breaking changes are allowed: update every caller, test, and affected doc, then delete the obsolete API or implementation without adding compatibility aliases or runtime fallbacks. Until the first beta tester build ships, format breaks need no migration; afterward, structural project changes ship with a load-time upgrade and fixture tests ([beta-plan.md § Compatibility](beta-plan.md#compatibility)). Keep separate paths only when they serve distinct current workflows, such as immediate editing and draft audition.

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
2. Expose it on the owning service (`EditService`, `TimelineService`, `TranscriptService`, `AnalysisService`, `ClipService`, `CommentService`, `PlayService`, etc.).
3. Add a thin CLI command in `cli/<area>.py`, an MCP handler in `mcp/tools/<area>.py`, and a thin `gui/routes/` endpoint if Studio needs it (keep `gui/server.py` as `create_app` wiring only; gate owner routes with `host_gate` / `require_host` from `gui/routes/deps.py`, never a per-module auth helper).
4. Register MCP tools in `mcp/tools/__init__.py` via `register_all`. Any new `MCPServer.call_tool` wrapper uses `util.mcp_call_tool.wrap_call_tool`.
5. Re-export the handler from `mcp/server.py` if tests call it directly.
6. Add tests under `tests/` and run focused checks locally (`--no-cov`, `make lint-py`, `make format-py-check`, `make typecheck` for Python; focused Vitest and frontend checks for `gui/web/`).
7. Update any doc that would mislead a reader ([Docs in sync](#docs-in-sync)).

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

Read platform facts from [`host_platform.current()`](../src/podcast_mcp/util/host_platform.py) rather than probing the OS directly. Ruff `TID251` bans `sys.platform`, `os.name`, `platform` host queries, `os.uname`, `sys.getwindowsversion`, and `sysconfig.get_platform` in `src/podcast_mcp` outside `util/host_platform.py` with no `# noqa` (`tests/test_host_platform_guard.py`).

- **Two axes:** Read `host_platform.syscall_kernel()` for syscall branches (`darwin`, `linux`, `nt`, `other`) and `host_platform.current()` capability fields (`can_spawn_processes`, `loopback_is_trusted`, `media_tools`, `transcription`, `can_host_tunnel`, etc.) for features. Add a new field to every `HostPlatform` row, or add a new row (or desktop kernel prefix in `DESKTOP_KERNEL_FAMILIES`), when expanding platform support.
- **Data roots and stored paths:** Resolve default directories through `host_platform.data_roots()` ([persistence.md § Data roots](persistence.md#data-roots)), and pass container-home paths through `host_platform.to_stored` / `from_stored`.
- **Fail closed on unsupported hosts:** `UNKNOWN` carries no capabilities and no loopback trust. Hosts that cannot spawn processes install a runner via `process.using_runner`; `tests/test_process_guard.py` restricts `subprocess` and process-spawning APIs to `util/process.py` ([cross-platform-byok.md](cross-platform-byok.md)). Host route credentials are read only by `host_credential` in `gui/routes/deps.py`; new owner routes call `require_host` or `host_gate`.
- **Testing:** Select rows with the `host` fixture or `using(row)`. When testing capabilities on a machine whose kernel differs, use `dataclasses.replace(host_platform.current(), ...)` so `syscall_kernel()` stays valid (`using(row)` raises `ForeignKernelError` on a mismatched kernel unless `real_syscalls=False` is passed with mocked syscalls).

### Python quality

- **Ruff** lint (`E`, `F`, `I`, `UP`, `B`, `SIM`, `RUF`, `TID251`) and format (`make format-py` / `make format-py-check`). Commits format staged `*.py` via `lint-staged` in `.githooks` (`make hooks` or `make worktree-setup`).
- **Bandit** (medium+ severity on `src/`), **Vulture** (dead code), and **Deptry** (dependency hygiene).
- **mypy** (`make typecheck`; global strict across `src/podcast_mcp`, `src/podcast_relay`, and `scripts` with zero legacy waivers and zero `# type: ignore` comments, enforced by `tests/test_strict_typing_ratchet.py`). Local `basedpyright` (`[tool.basedpyright]`) gives optional IDE feedback.
- Do **not** add `# noqa`, `# nosec`, or mass suppressions without **explicit user approval**. Where an audited call site needs a line-level `# nosec Bxxx`, put the rationale in a preceding comment so Bandit does not treat rationale words as test IDs.

### ShareCut Studio frontend quality

- **Tokens and generated types:** Components use semantic `--color-*` roles directly; `tokens.css` owns Studio scales, layout, and motion values. Request/view shapes in `gui/schemas.py` and `services/document_sync/projection_types.py` plus `DocumentCommandType` export to `gui/web/src/types/project.generated.ts` and `documentCommands.generated.ts` via `make schema-export`. Never hand-copy server shapes into `types/project.ts`, and name commands as `DocumentCommand.MoveClips`, not string literals. Use named z-index roles from [design-tokens.md § Elevation](design-tokens.md#elevation).
- **Design hooks:** Follow [Impeccable design hooks](setup.md#impeccable-design-hooks) for web edits. Repo styling and approval rules take precedence over upstream suggestions, including advice to add detector ignores.
- **Static checks and formatting:** Strict TypeScript, **oxlint** (including `jsx-a11y` and type-aware lint), **Stylelint** (enforcing theme `var(--…)` tokens, `rem` chrome units, `@container` over viewport `@media`, no `!important` or `@layer`, and `--motion-*` timings; `tests/test_css_policy.py` and `tests/test_css_no_important.py` cover unlinted CSS trees including `src/styles/theme/`, `deploy/`, `ux/assets`, and `docs-site/assets`; Python must not emit hex CSS colors), and **Biome** formatting via `lint-staged`. Keep `.pre-commit-config.yaml` check-only; hooks must not rewrite files during pre-commit.
- **Architecture and store governance:** Respect the strict import order (`types -> utils -> state -> document -> api -> services -> commands/edit -> hooks -> views`; `src/test/importDirection.test.ts`), call `setProject(` only from `document/` and `state/projectSlice.ts`, import the `api.ts` facade instead of `api/*`, use `useProjectMutation`, keep one Zustand store (`state/dawStore.ts`; `setProjectGovernance.test.ts`, `readmeRuleGovernance.test.ts`), and read store state only via `useDaw(selector)`, `useDawStore(selector)`, or `pickDaw(...)` with hot-field reads gated in `src/state/storeGovernance.test.ts`. Remove shrink-only allowlist entries and lower their counts when fixing legacy violations. See [gui/web/README.md](../gui/web/README.md) and [testing.md § Frontend architecture governance](testing.md#frontend-architecture-governance).
- **No silent lint overrides:** Do **not** add `eslint-disable`, `oxlint-disable`, `biome-ignore`, or `stylelint-disable` without **explicit user approval** (Stylelint format: `/* stylelint-disable-next-line RULE -- user-approved: reason */`).
- **Seek/trim profiling and checklists:** Cite before/after `make profile-seek-trim OUT=/tmp/seek-trim` numbers when changing the ruler, playhead, clip trim handles, or document-command round trip ([testing-e2e.md § Seek and trim profile](testing-e2e.md#seek-and-trim-profile-opt-in); opt-in, not a CI gate). Follow [communication-philosophy.md](communication-philosophy.md) for copy/placement (deviations from "never" rules need maintainer sign-off in the PR) and answer the [interaction system checklist](interaction-system.md#checklist) for new or changed interactions.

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

`tests/test_code_size_ratchet.py` enforces shrink-only caps in `tests/code_size_baseline.json` across four thresholds: `python_files` (`800` lines), `web_files` (`800` lines), `python_functions` (`120` lines), and `python_params` (`10` parameters). Unlisted items must stay at or below threshold; listed items may shrink without failing CI, and stale entries fail once dropped below threshold or removed. Run `uv run python tests/test_code_size_ratchet.py --tighten` after shrinking or deleting a listed item.

### Dependency updates (Dependabot)

Dependabot PRs (`.github/dependabot.yml`) target the base branch in `config/branches.json` (`tests/test_workflow_triggers.py`). Every lockfile directory needs a matching `updates` entry (`tests/test_dependabot_config.py`).

- Update `pyproject.toml` and `uv.lock` together, and sync any changed relay runtime pin in `deploy/relay/Dockerfile` (`uv run pytest -q --no-cov tests/test_relay_dockerfile.py`).
- Each `ignore` hold in `.github/dependabot.yml` carries its reason and removal condition beside the entry.
- The `frontend` CI job runs `npm audit --omit=dev --audit-level=high` as an advisory step; ignoring a real finding still requires **explicit user approval** ([testing.md § Dependency updates and audit](testing.md#dependency-updates-and-audit)).

## Git workflow

Choose work from the [beta plan](beta-plan.md). Any open issue without `v1` or `deferred-v1` is eligible; skip `needs-user-input` (without an answered **Owner question:**) and `owner-check`. Take `beta:blocker` first, then `beta:quality` ordered by milestone and then by the journey whose bar is furthest away, then the rest. File follow-ups under the plan's filing rules.

Follow the [Git policy](../.agents/skills/sharecut-poteto/references/git-workflow.md) for worktrees, branches, commits, draft PRs, issue links, required checks, and rebase merges, and read [issue claims](../.agents/skills/sharecut-poteto/references/issue-claims.md) before claiming an issue. Use Conventional Commits (`feat(scope): …`, `fix: …`, `!` for breaking) because release-please builds versions and changelogs from them ([Version bumps](desktop-packaging.md#version-bumps)). Merge requires the user's current grant; opening a PR never grants merge authority.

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

`config/branches.json` names the base (`develop`) and release (`main`) branches (`python3 scripts/branches.py base|release`, or `SHARECUT_BASE_BRANCH` locally). Open lane PRs and Dependabot updates against `develop` (PRs targeting other branches get no `test.yml` CI; `.github/workflows/retarget-dependabot.yml` moves Dependabot security PRs opened against `main` back to `develop`).

Each night `.github/workflows/promote.yml` runs the full suite on one `develop` commit and fast-forwards `main` to it (never force-pushes; workflow-touching ranges require `PROMOTE_APP_ID` + `PROMOTE_APP_PRIVATE_KEY` or `PROMOTE_TOKEN` / `RELEASE_PLEASE_TOKEN`). Releases stay manual from `main` and require the last release-manifest commit to have reached `main` ([testing-ci.md § Promotion](testing-ci.md#promotion)).

- **Red develop:** Revert the culprit PR on `develop` before merging more work on top; the owning lane re-lands it.
- **Dry run:** Dispatch `promote.yml` with `dry-run` checked, or run `python scripts/promote.py validate` and `push --no-push`.
- **Hotfix:** Merge the PR to `develop`, then dispatch `promote.yml` by hand.

#### Cutover record

On 2026-11-06, `config/branches.json`, `.github/dependabot.yml`, and release-please moved base operations to `develop` (`main` ruleset `main: promotion only` id `26664427` permits only fast-forward promotion of commits whose four required checks passed; `develop` ruleset `develop: PRs through the merge lane` id `26664428` enforces rebase-only PRs and linear history). Releases build and publish only from commits already on `main`.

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

Because `develop` is not the default branch, `.github/workflows/close-issues-on-develop.yml` (`scripts/close_issues_on_develop.py`) closes issues when a same-repo PR merges into `develop`.

- **Format:** Put one standalone line per issue in the **PR body** (titles and commit messages are ignored) using `Fixes #N` / `Closes #N` / `Resolves #N` (or `calebn/sharecut-studio#N`, optional bullet/bold around the whole line, optional short parenthetical label `<= 40` chars with no limiting words such as `partial`, `only`, `remaining`, `follow-up`). `Part of #N` or `Refs #N` cancels closing for that issue; inline/fenced code and mid-sentence keywords close nothing.
- **Opt-out labels:** Issues carrying `needs-user-input` (strictly for unanswered `**Owner question:**` product/design calls) or `owner-check` (waiting only on the owner's device, listening, installer, or private-ops check) stay open.
- **Backfill and checklists:** Dispatch `close-issues-on-develop.yml` with `pr` (untick `dry-run`) to re-run against an edited PR body. `.github/workflows/tick-epic-checklists.yml` (`scripts/tick_epic_checklists.py`) ticks `- [ ]` lines in open `epic` issues from live GitHub state on PR merge, issue close, dispatch, and weekly schedule.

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

At launch, state the observable outcome, acceptance criteria and proof, expected areas of change, and explicit non-goals in the run report (and on the issue for issue-backed work). Resolve material ambiguity or larger prerequisites before implementation.

At the first code-ready head, keep that outcome fixed. Fix demonstrated defects, regressions, acceptance failures, and verification blockers in the PR; triage unrelated nonblocking discoveries under [File follow-ups](../.agents/skills/sharecut-poteto/references/issue-claims.md#file-follow-ups), filing an issue only for reachable harm. Keep optional polish, adjacent redesigns, and speculative hardening out of the run. Do not relabel a valid blocker as a follow-up or weaken a check to finish; use native premise reassessment when repeated approaches fail.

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

In PR verification notes, explain the protection and recurring cost for each proposed new check. Before adding a test, check existing coverage and state what new behavior it covers; prefer one focused test per invariant or extend an existing test.

- Put durable regression checks in CI at the cheapest reliable test level; keep exploratory sweeps, base/head comparisons, listening checks, and deliberate broken-code probes as PR-only proof unless they earn permanent coverage.
- For expensive browser cases, justify why browser-level proof and each matrix dimension are needed instead of multiplying states.
- Owner listening approval establishes that an example sounds acceptable, not frozen cut timestamps or waveforms. Keep existing required checks and test inventories unless replaced with an explicit policy decision and equivalent assurance.

### Persisted project and history changes

Follow [project-format.md § Compatibility boundary](project-format.md#compatibility-boundary) when changing persisted models or history: refresh the generated shape lock before the first tester delivery, and afterward ship a version bump plus load-time migration tested over released fixtures. A format a shipped build wrote is never rejected at runtime. The compatibility guard runs on every PR.

### CI on a pull request

`scripts/ci_plan.py` scopes each PR to the tests its diff can reach (promotion and `workflow_dispatch` run the full suite with the 95% coverage floor; pushes to `develop` run `pytest-quality`, `frontend-suite`, and `frontend-vitest`). See [testing-ci.md § PR pytest selection](testing-ci.md#pr-pytest-selection) and [testing.md § Which jobs a run needs](testing.md#which-jobs-a-run-needs).

The merge helper requires all four literal required checks to report `SUCCESS` on the exact PR head:

<!-- ci-plan:required-checks -->
| Required check | Workflow | What it covers | Local mirror |
|---|---|---|---|
| `pytest` | `test.yml` | Aggregates pytest-quality and the planned pytest-shard jobs (six on a full run); combines shard coverage for the 95% floor. Fails unless the plan and every planned job succeed. | `make lint-py` `make format-py-check` `make typecheck` `make generated-check` `make docs-sync` `make doc-links` `make test` |
| `frontend` | `test.yml` | Aggregate over the planner, `frontend-suite` (exporters, audit, lint, format, types, build) and four `frontend-vitest` shards (Vitest with axe). Succeeds when the plan orders the workload and every planned suite passes, or the plan orders none and both skipped. | `make test-web` |
| `frontend-e2e` | `test.yml` | Aggregate over the planner and the Playwright shards (`frontend-e2e-suites`), with the same fail-closed contract as `frontend`. | `make test-web-e2e` |
| `gitleaks-history` | `secret-scan.yml` | Secret scan over the full git history. Runs on every PR. | none (CI only) |
<!-- /ci-plan:required-checks -->

- **New directory or package:** Classify any new top-level directory or `src/podcast_mcp` package in `PATH_RULES` (`scripts/ci_plan.py`, using `scripts/path_vocab.py` globs), or `tests/test_ci_plan.py` fails. Unclassified paths count as GUI-facing.
- **Cross-boundary effects:** Run affected browser specs locally when non-GUI changes (such as `edits/`) affect timeline specs. Fix red nightly runs (`nightly-failure`) before landing more work in that area.

### Review evidence

Put screenshots, receipts, and before/after records in the PR description or a PR comment, never in `docs/issue-<n>/` (`tests/test_docs_layout.py` fails if tracked). Durable findings belong in the doc that owns the behavior.

### Native Poteto companion

Use [sharecut-poteto](../.agents/skills/sharecut-poteto/SKILL.md) for contributor work; it loads the installed native `poteto-mode` skill, which owns request routing, playbooks, delegation, review, and Shipping. `podcast setup --global-skills` exports the repo companion, not native Poteto. In Autopilot Full, each lane follows the [one-PR lane lifecycle](../.agents/skills/sharecut-poteto/references/git-workflow.md#one-implementation-pr-per-lane).

Before an authorized merge, [Git policy](../.agents/skills/sharecut-poteto/references/git-workflow.md#verify-an-authorized-merge) requires exact-head CI, unresolved-review checks, an independent native Shipping verdict, and applicable owner approvals. For issue-backed PRs, run `scripts/poteto_issue_gate.py` as its own command and require exit `0`, `mergeable=true`, the expected `head_sha`, and empty `blockers` before a separate rebase merge (do not invent an issue for a contributor PR to run it).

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

Update a doc only if a reader would now be misled; rewrite the sentence instead of appending. Doc bodies carry no history, issue numbers, or past fixes (decision blocks keep their evidence). Verify every changed doc line-by-line against the code before opening a PR.

[`contracts/docs-sync.json`](../contracts/docs-sync.json) maps changed paths to docs. `make docs-sync` runs the same PR-diff check CI runs: a fired `gate` rule without a matching doc edit fails CI unless waived on a branch commit (`git commit --trailer "Docs-Sync-Waive: <rule-id> <reason>"`), while `advisory` rules warn.

**Gate hygiene:** Promote an `advisory` rule to `gate` only after it fires at least 6 times in a 100-PR `make docs-sync-replay` with 100% doc updates, and demote gates whose waive rate exceeds 10% (`WAIVE_RATE_LIMIT`) or whose trivial-edit share exceeds 50% (`TRIVIAL_SHARE_LIMIT`). Prefer code-generated docs (`make schema-export`, `make cheatsheet`) over manual sync gates.

- **UX pack (`ux-pack` gate):** Changes to gated Studio UI, mobile shells, episode schema, guest/relay copy, or gated UX docs require updating [ux/](../ux/README.md) (`ux/pages/`, [brand.md](../ux/pages/brand.md), or `tests/fixtures/sharecut_ux_demo/`) or an explicit waiver.
- **Keymap / commands:** Run `make cheatsheet` (`docs/daw-shortcuts.md`, `ux/pages/shortcuts.md`); `make cheatsheet-check` and `make test-web` enforce freshness.
- **Capabilities:** Register new host capabilities in [`contracts/capabilities.manifest.json`](../contracts/capabilities.manifest.json) ([entry-points.md](entry-points.md); `project` rows require an MCP/CLI twin or `omit.agent_reason`; keep `guest_*` out of `surfaces.mcp`) and run `make schema-export`. Enforced by `make generated-check` and pre-commit `capabilities-manifest`.
- **GUI route inventory:** Gate new owner routes with `host_gate` (or `require_host` / `require_authz` / guest router) and run `python scripts/check_route_inventory.py --write` ([`contracts/route-inventory.json`](../contracts/route-inventory.json)); `tests/test_gui_route_inventory.py` blocks unreviewed routes and any growth in `host_direct_baseline`. Public/`other` routes need a reason in `OVERRIDES`, `PUBLIC_ROUTES`, or `OTHER_REASONS` ([testing.md § Route gate inventory](testing.md#route-gate-inventory)).
- **Project writers:** Route project writes through `DocumentSyncService.submit` or `submit_system` / `submit_system_mutation` rather than adding direct writers to the shrink-only [`contracts/project-writers.json`](../contracts/project-writers.json) allowlist (`scripts/check_project_writers.py`, `tests/test_project_writers_check.py`). At runtime `ProjectStore.commit` requires an active `WriteGrant` (`WriteGrantKind.DISPATCHER`, enforced strictly in tests unless marked `@pytest.mark.unscoped_ok` or grandfathered in `tests/unscoped_ok_modules.txt`; propagate across threads with `contextvars.copy_context().run`) and runs `validate_project_invariants` under `project_commit_lock`.
- **Share GUI parity:** Ship the share HTTP route (`has_capability` / allowlists) in the same PR as a share GUI action ([host-online-relay.md](host-online-relay.md) § Remote MCP).
- **Document commands & contracts:** Update `services/document_sync/payloads_*.py` / `proposal_payloads.py` / `payloads.py` and run `make schema-export` (`tests/test_document_command_boundary.py`, `make generated-check`). Load `contracts/*.json` through `podcast_mcp.util.contracts.load_contract` and `.agents/defaults/` through `podcast_mcp.config.defaults.defaults_dir()`, never by copying beside code.
- **Developer docs (`docs-site/`):** Public API is **alpha** with no dated changelog until external release; `make schema-export` regenerates command, route, MCP matrix, and guest OpenAPI pages.

### Decisions

A product or design decision lives in the doc it governs as a `Decision:` heading followed by a `<!-- decision ... -->` comment with `id`, `status`, `date`, `evidence`, and enforcement (`enforced-by` or `manual-review`). New decisions enter as `proposed` and become `accepted` on owner approval; later decisions supersede in place. Run `make decisions-index` after adding or editing a block ([decisions/README.md](decisions/README.md)).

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

Do not rename existing MCP tools without updating `.agents/skills/` and `docs/nl-editing.md`.

### Structured MCP arguments

Declare list/object parameters with `list[str]` or `JsonObject` / `JsonObjectList` from [`mcp/args.py`](../src/podcast_mcp/mcp/args.py), never JSON text in a `*_json: str` parameter (`tests/test_mcp_structured_args.py` fails otherwise; the CLI still uses `--words-json` / `--corrections-json`). Declare free text as plain `str` / `str | None` so `install_free_text_args` preserves string literals (`"null"`, `"[1]"`, etc.) verbatim (`tests/test_mcp_free_text_args.py`).

### MCP tool errors

Tool refusals cross one boundary: `install_tool_errors` in [`mcp/tool_errors.py`](../src/podcast_mcp/mcp/tool_errors.py) delegates to [`util/tool_refusal.py`](../src/podcast_mcp/util/tool_refusal.py), which guest remote MCP (`services/remote_mcp/protocol.py`) shares (`tests/test_mcp_tool_errors.py`). Busy locks return `project_busy`, [`CodedError`](../src/podcast_mcp/util/coded_error.py) refusals return structured `is_error` results with `error_code`, and unexpected exceptions stay generic so tracebacks never leak.

- **Raise `CodedError` in domain/service layers:** Use `CodedValueError`, `CodedKeyError`, `CodedFileNotFoundError`, `CodedPermissionError`, a dual-base guard class (`class TranscriptTextChangedError(CodedError, ValueError): code = "..."`), or an existing factory (`util/tracks.py::unknown_track`, `models/episode.py::project_not_found`). `scripts/check_coded_errors.py` (run by `make lint-py`) bans bare `ValueError` / `PermissionError` in core packages outside Pydantic validators.
- **Codes and messages:** Reuse stable `snake_case` codes. Use `*_not_found` (or `track_has_no_media`) only when the target does not exist (`document_sync/errors.py::names_missing_target` maps those to HTTP 409); use bad-request codes such as `invalid_range` or `no_clip_at_time` for invalid coordinates. Never interpolate another exception (`f"... ({exc})"`) or an absolute host path into a refusal message; chain with `from exc` and log details. Guests receive only the sparse fixed copy in `coded_error.py` (`guest_message_for_code` / `GENERIC_GUEST_MESSAGE`), backed by `mentions_host_path` defense in depth.
- **HTTP projection:** Every 4xx GUI error sets `X-Sharecut-Error-Code` via `coded_http_error` or `coded_exception_error` in [`gui/routes/deps.py`](../src/podcast_mcp/gui/routes/deps.py) (`scripts/check_coded_errors.py` bans bare `HTTPException` in `gui/` outside `deps.py` and `util/rate_limit_http.py`; guest routes wrap calls in `guest_boundary` in `gui/routes/guest_errors.py`; `tests/test_gui_http_errors.py` and `tests/test_gui_host_error_codes_*.py` pin coverage). Let `filelock.Timeout` and `WorkspaceQuiescingError` propagate to `project_busy_exception_handler` (503 `project_busy`). Missing models call `require_model`, which raises `ModelMissing` ([`util/model_missing.py`](../src/podcast_mcp/util/model_missing.py)) for `model_missing_exception_handler` (409 `model_needed`), and auth checks raise `GuardRefusal` (`AccessDeniedError`, `SignInRequiredError`, `UnknownShareError`) for `guard_exception_handler`.
- **Frontend HTTP:** Call `fetch` only in `gui/web/src/api/http.ts` (`apiFetch` / `apiSend` + `readApiFailure`, throwing `ApiError`; `src/api/fetchGovernance.test.ts` fails any direct `fetch`; `e2e/server-refusal-toast.spec.ts` checks toast display).

### Skill and MCP descriptions

Portable selection hints live in YAML frontmatter and tool docstrings ([`.agents/rules/engineering-standards.md`](../.agents/rules/engineering-standards.md) § Skill and MCP descriptions):

- Every `.agents/skills/*/SKILL.md` requires matching `name` and non-empty `description` (`WHAT + WHEN`, triggers, nearest-sibling contrast; enforced by `scripts/check_capabilities_manifest.py`).
- Add concise MCP tool docstrings when a tool is confusable with a sibling or user phrasing differs from the tool name.

## Time handling (source vs timeline clock)

Transcript words and ordinary remove/mute decisions use **source-media seconds**; rendered audio and `EditDecision.exact_range` use **timeline seconds** ([architecture.md § Timebase](architecture.md#timebase-source-vs-timeline-clock)).

1. **Never inline clip arithmetic:** Use [`SessionTimeline`](../src/podcast_mcp/engines/session_timeline.py), `clip_timeline_overlap_to_source`, `clip_timeline_point_to_source`, `clip_source_to_timeline_shift`, or `Clip.timeline_end` (`tests/test_timebase_guards.py`).
2. **Physical media identity and samples:** Compare recordings via `util.media_identity.same_recording` (under `batch_scope` for repeated placements), lay out clip samples via `engines/sample_grid.lay_out` (`tests/test_native_sample_grid.py`), build bleed range targets with `build_range_target` (`edits/range_target.py`), and construct FFmpeg seek arguments exclusively with `MediaSeek` in [`engines/media_seek.py`](../src/podcast_mcp/engines/media_seek.py) (`tests/test_timebase_guards.py` bans bare `-ss`).
3. **Rendered audio and source transcripts:** Map source to timeline or project decoded raw clips with `SessionTimeline.lane_clip_spans` and `resolve_clip_audio_path`. Query source-keyed transcripts via `transcript_for_source` or `selected_source_transcripts` with `SessionTimeline.map_selected_source_span`, and use `set_track_clips` for clip replacement. Keep cut application inside `edits/cut_application.py`, the sibling `cut_*.py` modules, and `ProjectWorkspace.mutate()`.
4. **MCP timebases and search:** Register every seconds parameter on an MCP tool in `TOOL_TIMEBASE` in [`util/tool_timebase.py`](../src/podcast_mcp/util/tool_timebase.py) (`tests/test_time_conformance.py`). Read both clocks from `TranscriptMatch.timeline_start/end`.

## History (non-destructive, undoable state)

ShareCut Studio treats **all editable project state** as undoable unless explicitly documented otherwise (such as pipeline run logs).

### Contract

1. **Never modify `raw/`:** Source recordings stay untouched; FFmpeg applies cuts and effects at render.
2. **Route mutations through `ProjectWorkspace.mutate`:** `mutate(label_before, label_after, fn)` acquires workspace admission, verifies incarnation, and delegates to [`run_mutation`](../src/podcast_mcp/project/history/session.py) inside `ProjectWorkspace.transaction()`. Any new record-then-commit path uses `take_history_checkpoint` and `rolled_back_on_failure` from `project/history/rollback.py` instead of custom rollback `try/except` blocks.
3. **Thin adapters, single-step batches:** Services delegate to `mutate` while CLI/MCP handlers stay thin. Batch user-confirmed edits into one `mutate` call so one Undo reverts the batch (while keeping per-step commits for pipeline crash resume). `ProjectStore` trims old undo history toward `HISTORY_ENTRY_LIMIT` (`400`) without dropping redo entries.
4. **Skills and Studio UI:** Skills must mark `history_undo` as host-only and prefer batch tools. Individual restore supports typed `inverse` records and returns `local_restore_requires_history` before touching history when a full undo is required. GUI clip moves capture document scope before enqueueing and pass `HistoryEntryId | null` to `announceStatus` ([Toast Undo](history.md#in-studio)).

### Transcript sync after audio changes

Audio-affecting changes must keep per-track transcripts reconciled ([architecture.md § Automatic transcript sync](architecture.md#automatic-transcript-sync)):

1. **Mutations and renders:** `ProjectWorkspace.mutate` tracks staleness automatically; run `PipelineService.render_preview` (`reconcile_on_render: true`) so reconciliation sees processed stems. Use `podcast edit reconcile-transcript --dry-run` or `podcast edit suppress-bleed --dry-run` to preview suppression.
2. **New pipeline steps:** Add any step that alters audible output to `AUDIO_AFFECTING_STEPS` in `pipeline/runner.py`.
3. **Long jobs:** Call `ws.checkpoint()` before slow work and `ws.save_merged()` afterward so concurrent edits merge instead of overwriting (`with ws.transaction():` for locked read-modify-save outside `mutate`).
4. **Progress reporting:** Domain work uses `progress_task` / `resolve_progress`; new reporters subclass `ElapsedProgressMixin` (`tests/test_progress_compliance.py`). Exemptions require approval in `contracts/progress-exemptions.json` ([progress.md](progress.md), [cli-progress.md](cli-progress.md)).

### Do not

- Call domain functions in `edits/` directly from adapters or agent scripts on a loaded project.
- Use `ws.save()` / `save_project()` alone when transcript, edit, mix, or timeline fields changed.
- Hand-edit `episode.sharecut` or caches under `transcripts/`; always go through the project store.
- Bypass reconciliation by mutating `EpisodeProject` outside `run_mutation` when audio-affecting fields change.

### Tests

Undo behavior: `tests/test_history.py`, `tests/test_history_session.py`, and feature-specific tests (such as `tests/test_transcript_cleanup_history.py`).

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

Wordbar timing uses `(track_id, source_id, word_index)` as the mutation identity, validated server-side against source seconds and raw media duration. Keep drag drafts local, save once on release or explicit Apply via document command and `ProjectWorkspace.mutate()`, and reuse the existing transport source preview and waveform viewport.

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

Selected-range commands carry exact timeline occurrences and destination lanes (`EditDecision.exact_range`); do not convert their intervals through earliest-source mapping. Keep trusted host application policy at the adapter boundary and execute the complete action in one workspace mutation.

Registry backups use `SqliteShareRegistry.backup_to_new` and `util/registry_backup.py`; do not add adapter-level SQLite copies or overwrite backups. Native Windows backup behavior is verified in `registry-backup-windows`.

## Agent model guard

Claude Code sessions run `.claude/hooks/agent-model-guard.sh` (`PreToolUse` on `Agent`, wired in `.claude/settings.json`; other harnesses are unaffected). Every `Agent` launch outside exempt read-only helpers (`Explore`, `Plan`, `claude-code-guide`, `statusline-setup`) requires an explicit `model`; `opus` requires a judgment keyword (`verify`, `review`, `audit`, `judgment`, `design`, `hardest`, or `escalat*`) in the description, and `fable` requires `hardest` or `escalat*`.

## Merge guard

Claude Code cloud threads run `.claude/hooks/merge-guard.sh` (`PreToolUse` on shell/GitHub merge and file-write tools, wired in `.claude/settings.json`), blocking merges without a pre-merge permit and blocking direct pushes to default branches. It is a tripwire where mounted, not a sandbox; GitHub's `expectedHeadSha` pins only the head.
