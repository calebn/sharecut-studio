# Testing and coverage

## Run tests (with coverage gate)

```bash
make test        # coverage gate + parallel; excludes e2e_slow / e2e_real
# or
.venv/bin/pytest -n auto -m "not e2e_slow and not e2e_real"
```

`pyproject.toml` collects line and branch coverage for `podcast_mcp` and `podcast_relay` with a **95% floor** (`--cov-fail-under=95`). Promotion and manual dispatch runs enforce that floor across six shards via `coverage combine`; ordinary PR checks run `--no-cov` over selected tests ([Which jobs a run needs](#which-jobs-a-run-needs)).

- **Worker cap:** `tests/conftest.py` caps `-n auto` at `min(4, max(1, cpu_count or 1))`; an explicit `-n N` stays unchanged.
- **Sharding:** `PYTEST_SHARD_INDEX` and `PYTEST_SHARD_COUNT` filter to one shard using `tests/pytest-shard-plan.json` (`scripts/pytest_shards.py`) for planned modules and a `zlib.crc32` node-id hash for other tests. Passing only one or an out-of-range index fails collection.
- **Timeouts:** `pyproject.toml` sets `--timeout=60` and deliberately omits `--timeout-method` so POSIX uses `signal` (in-place traceback; the rest of the worker keeps running) and Windows uses `thread` (`os._exit` kills the worker with no stack). Do not pin `--timeout-method=thread` in `addopts`; if a test blocks in a C call, mark that test `@pytest.mark.timeout(60, method="thread")` with a comment explaining why. `tests/e2e/conftest.py` assigns `E2E_SLOW_TIMEOUT_SEC` (`300`) to `e2e_slow` tests without an explicit `@pytest.mark.timeout`.
- **Slow and network tiers:** `e2e_slow` (`make e2e-slow`) and `e2e_real` (`make e2e-real`) are excluded from `make test`. `tests/test_hf_real_tiny.py` (`e2e_real`) also requires `PODCAST_TEST_NETWORK=1` (`PODCAST_TEST_NETWORK=1 .venv/bin/python -m pytest --no-cov -m e2e_real tests/test_hf_real_tiny.py`).
- **Vitest:** `gui/web/vitest.config.ts` uses `pool: "threads"` (`maxWorkers: 4`, avoiding macOS endpoint-scanning fork stalls) across three inline projects: `node` (explicit pure-logic files, no DOM), `inbox` (`src/record/inbox/**/*.test.ts`, 60 s timeout, no DOM), and `jsdom` (remaining `src/` and `e2e/` unit tests with `./src/test/setup.ts`). Check test discovery across projects before changing the `node` list.
- **Script tests:** Tests that execute a file under `scripts/` load it via `tests/script_loader.py` (`load_script(name)`); pass `register=True` only when import-time code requires `sys.modules`.
- **Test selection rule:** Check existing coverage first, keep one focused test per invariant, and use the cheapest layer that exercises the behavior.

## Project and history compatibility

`pytest-quality` runs `scripts/project_compat.py check` and `tests/test_project_compat.py` on every PR regardless of diff scope (docs-only and web-only diffs included).

```bash
uv run python scripts/project_compat.py check --base "origin/$(python3 scripts/branches.py base)"
uv run pytest -q --no-cov tests/test_project_compat.py tests/test_project_format.py tests/test_history.py
```

The compatibility lock updates via `scripts/project_compat.py lock --base <trusted-main-ref>`. The released corpus lives under `released/v0-1-2`; see [format policy and capture procedure](project-format.md#compatibility-boundary).

## Python quality tooling

Local mirrors of the CI `pytest` job's static checks (`pyproject.toml` and `Makefile`):

```bash
make lint-py          # ruff check + level literals + test waits + terminology + bandit -ll + vulture + deptry + coded errors
make format-py        # ruff format (write)
make format-py-check  # ruff format --check
make generated-check  # generated artifacts, contracts, and Biome-formatted TS exporters
make hooks            # lint-staged on staged Ruff/Biome files + check-only pre-commit hooks
make worktree-setup   # new git worktree: hooks + venv + gui/web node_modules
make typecheck        # mypy (strict across src/podcast_mcp, src/podcast_relay, and scripts)
```

Do not silence findings with `# noqa` or `# nosec` without explicit approval — fix the code or tighten the check.

### Strict typing and ratchets

- `[tool.mypy]` enforces global strict typing across `src/podcast_mcp`, `src/podcast_relay`, and `scripts` with zero first-party module overrides and `ignore_missing_imports` restricted to stubless third-party packages. `tests/test_strict_typing_ratchet.py` pins those flags, forbids `# type: ignore` across `src/` and `scripts/`, and verifies `gui/web/.oxlintrc.json` errors on `typescript/no-explicit-any` / `typescript/ban-ts-comment` plus `strict` / `noUncheckedIndexedAccess` in `gui/web/tsconfig.app.json` and `tsconfig.node.json`.
- `make lint-py` enforces the host-platform ban (`TID251`, `tests/test_host_platform_guard.py`). Tests select platforms with the `host` fixture or `using(row)` using `dataclasses.replace(current(), ...)` (or `using(row, real_syscalls=False)` when mocking syscalls); see [contributing.md § Host platform](contributing.md#host-platform).
- `scripts/check_level_literals.py` (`tests/test_level_literals.py`) bans negative dB literals in `edits/` and `engines/`. Add new detectors to the gain-invariance contract in `tests/test_tighten_gain_invariance.py` rather than writing per-detector gain tests ([audio-engineering.md § Detection levels](audio-engineering.md#detection-levels)).

### Tests never wait on time

Wait on an event or observable state, never on wall-clock sleeps: no `time.sleep`, `asyncio.sleep`, or Playwright `waitForTimeout` (D5, [#1446](https://github.com/calebn/sharecut-studio/issues/1446)). `scripts/check_test_waits.py` (run by `make lint-py` and `tests/test_test_waits.py`) enforces `contracts/test-wait-allowlist.json` as a shrink-only ratchet; lower counts with `python scripts/check_test_waits.py --write`.

In Playwright, use `finger.tap(point)` for timeline taps, `setZoom` for zoom steps, Playwright's clock for page-timer windows, and observable media-time / response / layout readiness instead of fixed sleeps.

### Route gate inventory

`contracts/route-inventory.json` lists every `(method, path)` mounted by `create_app()` with its gate class (`host`, `authz`, `guest`, `public`, or `other`; [#3123](https://github.com/calebn/sharecut-studio/issues/3123)). `tests/test_gui_route_inventory.py` enforces it, fails when `host_direct_baseline` grows, and requires updating via `python scripts/check_route_inventory.py --write` whenever routes or gates change.

- Gate new owner routes with `include_router(router, dependencies=[Depends(host_gate)])` rather than direct `require_host` calls (`host_direct_baseline` is shrink-only; deleting per-handler calls lowers it via `--write`).
- Remember that include-time `dependencies` reach `APIRoute` and `APIWebSocketRoute`, not plain Starlette `Route`, `Mount`, or `Host`.
- `public` and `other` routes require documented reasons in `scripts/check_route_inventory.py` (`OVERRIDES`, `PUBLIC_ROUTES`, or `OTHER_REASONS`).
- Read host credentials solely through `host_credential` in `gui/routes/deps.py` (`tests/test_host_credential_structure.py`).

### Copy never says what the Terminology table forbids

`scripts/check_terminology.py` (run by `make lint-py` and `tests/test_terminology.py`) checks quoted multi-word phrases from the "Never say" column of [communication-philosophy.md § Terminology](communication-philosophy.md#terminology) against string literals and JSX text in `gui/web/src/` (excluding comments, tests, stories, and `*.generated.*`). `tests/terminology_baseline.json` is a shrink-only ratchet updated via `python scripts/check_terminology.py --write`. See [contributing.md § Code size ratchet](contributing.md#code-size-ratchet) for `tests/test_code_size_ratchet.py`.

### Deploy config validation

`.github/workflows/deploy-config.yml` runs `./scripts/check_deploy_config.sh` on changes under `deploy/**`, validating every `deploy/**/Caddyfile*` (`caddy validate`) and `docker-compose*.yml` (`docker compose config -q`), plus verifying that `docker-compose.prod.yml` fails closed when `RELAY_DOMAIN`, `RELAY_IMAGE`, or `PODCAST_RELAY_HOST_TOKENS` is unset.

- Use non-secret placeholder strings in `scripts/check_deploy_config.sh` (never real tokens) and bump the pinned `CADDY_IMAGE` manifest digest by hand.
- `tests/test_relay_caddyfile.py` checks static rules Caddy/Compose cannot judge (such as no `file_server` and redaction rules), and `tests/test_deploy_config_workflow.py` guards the workflow triggers and pins.

### Credential history scanning

`.github/workflows/secret-scan.yml` (`gitleaks-history`) scans full Git history with Gitleaks on every PR, base-branch push, weekly schedule, and dispatch.

- `.gitleaksignore` holds only exact `commit:file:rule:line` false positives in immutable history; `.gitleaks.toml` scopes `generic-api-key` allowlists for pinned model/fixture digests. Never add inline `# gitleaks:allow` comments (`tests/test_secret_scan_workflow.py` rejects them).
- `tests/test_secret_scan_workflow.py` also scans staged/tracked text blobs for:
  - **Public IPv4 literals** (use RFC 5737 documentation ranges such as `203.0.113.0/24` for examples; extend `_IPV4_SKIP_SUFFIXES` for new generated asset extensions rather than growing `_PUBLIC_IPV4_ALLOWLIST`).
  - **Sibling-repo paths** (`../<name>` in docs, scripts, and configs where `<name>` is not a tracked top-level directory; write placeholders such as `../<your-overlay>/config/profile.json`).
  - **Owner-identity markers:** see [owner-identity-scan.md](owner-identity-scan.md).
- Before changing repository visibility, clone a `--mirror`, fetch `refs/pull/*/head`, scan the full mirror, and rotate/rewrite any real finding first.

### Dependency updates and audit

- `.github/dependabot.yml` opens weekly Monday PRs for every tracked lockfile directory (`gui/web`, `gui/desktop`, `gui/desktop/src-tauri`, and repo root for `uv` + `github-actions`). `tests/test_dependabot_config.py` fails if a lockfile directory lacks an entry.
- Held majors/minors stay in `.github/dependabot.yml` `ignore` blocks with their reason and removal condition beside each entry.
- `frontend-suite` runs `npm audit --omit=dev --audit-level=high` as advisory (`continue-on-error: true`); local mirror: `cd gui/web && npm audit --omit=dev --audit-level=high`.
- CI installs Python dependencies from `uv.lock`; advance pins via `uv lock --upgrade-package <name>` in a reviewed PR. `extras-import` tests unlocked `pip install "podcast-mcp[<extra>]"` (`PODCAST_CHECK_EXTRAS=1`, `tests/test_extras_import.py`).
- Every `.github/workflows/*.yml` declares explicit `permissions:`, and external `uses:` in `.github/{workflows,actions}/` pin 40-hex commit SHAs (`tests/test_workflow_security.py`).

### GitHub CI gate

Run focused tests locally during development (`uv run pytest -q --no-cov tests/<file>.py`). GitHub Actions runs the PR checks after push; run local `make test` or `make ci` for extensive changes or full-suite diagnosis.

#### Which jobs a run needs

`scripts/ci_plan.py` is the single authority that `.github/workflows/test.yml` reads:

| Run | `pytest` | Frontend (`frontend-suite` + `frontend-vitest`) | Browser suites (`frontend-e2e-suites`) |
|---|---|---|---|
| PR with no GUI-facing change | One shard, `--no-cov` (`SMOKE_TESTS`, changed tests, fast `src/` scans + `NAMED_SRC_SCANS` when `src/` changes, plus reached tests up to `REACHED_BUDGET_SECONDS`) | Skipped | Skipped |
| PR with a GUI-facing change | As above | Runs (PR into base branch filters Vitest to related files) | `main-smoke` (`SMOKE_SPECS`), plus Chromium `compat-ui` (`reachability-sweep.spec.ts`) when touching `UI_PATHS` |
| PR touching only `gui/web/` | Pytest files naming `gui/web` (or scripts that do), `--no-cov` | Runs | As above |
| PR touching only docs (`docs/`, `docs-site/`, `ux/`, `.agents/skills/`, `README.md`, `ROADMAP.md`, `AGENTS.md`) | Pytest files naming those paths (or scripts that do), `--no-cov`, plus `docs-sync` | Skipped unless touching a GUI-facing doc (e.g. `docs/daw-shortcuts.md`) | Skipped (same exception) |
| PR touching only `gui/web/` + docs paths | Union of `web` and `docs` subsets, `--no-cov` | Runs | As above |
| Proven version-only `release-please` PR | `RELEASE_TESTS` + compat/lint/types/docs gates, `--no-cov` | Skipped | Skipped |
| `release-please` PR (full) | Full suite, 95% floor | Runs | Main shards + `compat-webkit-1of3`..`3of3` |
| Push to base branch | `pytest-quality` only (lint, types, compat; no shards) | Runs (full Vitest + build) | Skipped |
| Promotion / `workflow_dispatch` | Full suite (6 shards), 95% floor | Runs | Main shards, `compat-chromium`, `compat-webkit`, `video-upload` |

- `PATH_RULES` in `scripts/ci_plan.py` classifies every tracked path as `Scope.GUI` or `Scope.OTHER` (first match wins; unmatched paths default to `Scope.GUI`). `tests/test_ci_plan.py` requires a rule for every tracked file and `src/podcast_mcp` package — classify any new directory there.
- Required status checks rendered from `REQUIRED_CHECKS` in `scripts/ci_plan.py` (`python3 scripts/ci_plan.py required-checks` updates the table; `tests/test_ci_plan.py` pins it against `make ci-body` and the workflows):

<!-- ci-plan:required-checks -->
| Required check | Workflow | What it covers | Local mirror |
|---|---|---|---|
| `pytest` | `test.yml` | Aggregates pytest-quality and the planned pytest-shard jobs (six on a full run); combines shard coverage for the 95% floor. Fails unless the plan and every planned job succeed. | `make lint-py` `make format-py-check` `make typecheck` `make generated-check` `make docs-sync` `make doc-links` `make test` |
| `frontend` | `test.yml` | Aggregate over the planner, `frontend-suite` (exporters, audit, lint, format, types, build) and four `frontend-vitest` shards (Vitest with axe). Succeeds when the plan orders the workload and every planned suite passes, or the plan orders none and both skipped. | `make test-web` |
| `frontend-e2e` | `test.yml` | Aggregate over the planner and the Playwright shards (`frontend-e2e-suites`), with the same fail-closed contract as `frontend`. | `make test-web-e2e` |
| `gitleaks-history` | `secret-scan.yml` | Secret scan over the full git history. Runs on every PR. | none (CI only) |
<!-- /ci-plan:required-checks -->

- `frontend` and `frontend-e2e` fail closed unless `changes` succeeds and either `gui=true` with passing suites or `gui=false` with skipped suites.
- `pytest-quality` runs `scripts/docs_sync.py check --range` on PRs (requires `fetch-depth: 0` for merge base and commit trailers); run `make docs-sync` locally before opening a PR.

### FFmpeg release acceptance

Verify the resolved FFmpeg/FFprobe pair and run the media acceptance suites (`ACCEPTANCE_TESTS` in `scripts/verify_ffmpeg_baseline.py`) with:

```bash
.venv/bin/python scripts/verify_ffmpeg_baseline.py \
  --out-dir .audit/ffmpeg-baseline \
  --expected-version 9.0.2
```

Any failed, skipped, or deselected test, missing/malformed JUnit evidence, or version mismatch fails the run. Omit `--expected-version` to record another installed pair without a version guard. Policy: [setup.md § FFmpeg version and pair policy](setup.md#ffmpeg-version-and-pair-policy).

## Fast inner loop

```bash
make test-fast   # pytest -n auto --no-cov -m "not e2e and not slow"
# Single test without xdist (so -s and pdb work):
.venv/bin/pytest tests/test_edits.py::test_name --no-cov -s
```

Real lab fixture provenances, manifests, and regeneration commands live in [tests/fixtures/lab_bleed/README.md](../tests/fixtures/lab_bleed/README.md) (`tests/test_lab_bleed_fixtures.py`) and [tests/fixtures/lab_tighten/README.md](../tests/fixtures/lab_tighten/README.md) (`tests/test_lab_tighten_fixtures.py`).

- Play-cache LRU-ordering tests in `tests/test_play.py` use `_pin_cache_last_used` instead of `os.utime` because relatime readers (Spotlight/backup) can reset `st_atime` between `utime` and eviction (#735).

## Host config isolation

`tests/conftest.py` autouse fixtures and `tests/sentinel_home.py` isolate tests from developer machine state:

- `HOME` / `USERPROFILE` redirect to a clean session directory at import time; toolchain caches keep real locations when present, and `PODCAST_TEST_REAL_MODEL_CACHE=1` preserves `~/.cache/podcast_mcp` when it exists. The session fails if stray files (outside third-party Microsoft/onnxruntime telemetry prefixes) or checkout `artifacts/` files are created.
- `PODCAST_MCP_PIPELINE_DEFAULTS` pins to `.agents/defaults/pipeline.yaml`; `PODCAST_SHARE_REGISTRY`, `PODCAST_RELAY_CONFIG`, `PODCAST_OBJECT_STORE_*`, and `PODCAST_LIVE_MEDIA_*` are isolated per test, and `share_pending.start_sweep_timer` is stubbed to a no-op unless replaced.
- **Process cache registry:** Register every `lru_cache` function or module-level `util.bounded_cache.BoundedCache` under `src/` in `tests/process_caches.py` as `ISOLATED` (cleared around every test) or `SHARED` (keyed by every input it reads). `tests/test_process_caches.py` fails on unlisted caches.
- **Review-publication platform markers:** `tests/test_review_versions.py`, `tests/test_project_commit_lock.py`, and `tests/test_share_registry.py` share `requires_safe_cleanup`, `requires_safe_failed_cleanup`, and `unmarked_tests_run_as_unsupported_platform` from `tests/review_platform.py`. Spawned child processes that reach review staging must carry `requires_safe_failed_cleanup` themselves.
- **Playwright isolation:** `npm run test:e2e` scrubs `PODCAST_RELAY_*` and `PODCAST_OBJECT_STORE_*`, pairs an invocation-owned cleanup manifest with disposable relocated copies of `aligned_dialogue`, and validates ownership before copying or mutating. `make ux-demo-screens` copies the fixture (or `UX_DEMO_PROJECT`) and writes screenshots to `UX_DEMO_SCREENS_DIR` (default `ux/assets/screens`).

## Adding features

1. Add or extend tests under `tests/` alongside your change.
2. Run focused tests locally; GitHub Actions runs the planned PR checks and enforces full coverage on promotion ([Which jobs a run needs](#which-jobs-a-run-needs)).
3. For a new module, include at least one happy-path test and one edge/error test.

## Browser test scope and runtime

Use the lowest test layer that catches the defect. Keep Playwright for real browser layout, native input, media, storage, network integration, and a small set of complete journeys ([frontend testing contract](../gui/web/README.md#testing)).

| Test layer | Owns | Examples |
| --- | --- | --- |
| Python domain/services and API tests | Edit math, authorization, validation, history, persistence, pipeline contracts | Rejected command leaves state intact; undo restores an edit |
| Vitest components, hooks, and adapters | Rendering, form validation, state transitions, error recovery, request payloads | Blocked alignment can be turned off; refine waiver retries without approving |
| Playwright browser regressions | Browser layout, native input, media, storage, or network integration | Clipped dialogs, native keyboard routing, waveform pixels, OPFS recovery, IndexedDB replay, WS reconnect |
| Playwright core journeys | Complete outcomes across real services | Capture/upload/landing, transcript correction + undo, review-share playback, non-silent export |

- Before adding a browser test with mocked APIs, prefer Vitest. Before deleting a case, ensure its assertions live in an owning test.
- Do not raise Playwright `workers` above 1 or enable `fullyParallel` while specs in a runner share a live GUI server and registry.

### Appearance grids

Keep only boundary cells in browser layout matrices:

- **Theme:** Theme files (`gui/web/src/styles/theme/`) define only `--color-*` and shadow tokens; geometry checks run once per layout cell via `withAppearance` in `gui/web/e2e/theme.ts`. Contrast/computed-color checks loop over themes inside one cell.
- **Root text size:** `16 px` and `32 px` only unless an intermediate size crosses a `rem` breakpoint.
- **Viewport:** Smallest and largest cell per media/container query band.
- **Reduced motion:** One cell per setting at most unless motion itself is under test.

New `for` loops over theme, motion, or text-size lists fail `gui/web/e2e/gridBoundary.test.ts` unless explicitly allowlisted there with a loop count and reason. Shared `ui/` axe checks belong in Vitest (`expectNoA11yViolations`).

### Reachability sweep

`gui/web/e2e-compat/reachability-sweep.spec.ts` (`gui/web/e2e/reachability.ts`) measures interactive controls across shell boundaries (`360`–`1195` wide, phone/iPad landscape, `16 px` and `32 px` root text):

- Minimum `44 CSS px` layout box (`offsetWidth` / `offsetHeight`, or checkbox label).
- Contained inside the visual viewport and parent region, not occluded by another element or scrim, with no horizontal overflow outside Timeline at phone widths.
- **Exemptions:** Canvas dense targets, track grip (Move track up/down in track sheet), inline transcript words (`#1602`), Stage bar badges (decision), and `ReachScan.sizeExempt` (e.g., comment pins, which retain viewport/containment/midpoint hit-test checks). Unswept findings belong on `#1445`'s Ledger.

### Browser result publication

CI prints failing Playwright tests and uploads `playwright-reports-<name>` (raw JSON) and `playwright-test-results-<name>` (traces, screenshots, `error-context.md` for failed attempts). Download artifacts with `gh run download <run-id> --pattern 'playwright-*'`. Run a local JSON report with `PLAYWRIGHT_JSON_OUTPUT_FILE=/tmp/main.json npm run test:e2e -- --reporter=json`, or reproduce one CI shard from `python3 scripts/ci_plan.py plan --event workflow_dispatch`.

## What to test where

| Area | Test file(s) |
|---|---|
| Models / project I/O | `test_models.py`, `test_stored_project.py`, `test_snapshot_objects.py` |
| Filler / tighten edits | `test_edits.py`, `test_tighten.py` |
| Golden-ear / retake census | `test_golden_ear_harness.py` (`scripts/golden_ear_harness.py`), `test_retake_census.py` |
| FFmpeg engine & patch targets | `test_ffmpeg_engine.py` (needs `ffmpeg` on PATH), `test_ffmpeg_patch_targets.py`, `scripts/ffmpeg_argv_golden.py` |
| Architecture & media facades | `test_service_boundaries.py`, `test_media_facade.py`, `test_import_order.py`, `test_bounce.py`, `test_services_ingest.py`, `test_media_store.py`, `test_proxy_media.py`, `test_review_media_object_store.py`, `test_services.py`, `test_waveform_service.py` |
| Audition context / eval | `test_audition_context.py`, `test_audition_context_eval.py` (`scripts/eval_audition_context.py`) |
| Transcript / pipeline / CLI / MCP | `test_transcribe.py`, `test_pipeline.py`, `test_pipeline_steps.py`, `test_runner.py`, `test_cli.py`, `test_mcp_tools.py`, `test_config.py`, `test_pipeline_config.py` |
| History / restore / source ownership | `test_history.py`, `test_ripple_restore.py`, `test_bounded_restore_contract.py`, `test_source_remove_geometry.py`, `test_pause_trim_geometry.py` |
| Source↔timeline / sample grid | `test_session_timeline.py`, `test_timebase_regression.py`, `test_native_sample_grid.py`, `test_timebase_guards.py`, `test_time_conformance.py` |
| Agent ↔ DAW sync & document commands | `test_session_sync.py`, `test_gui_api.py`, `test_document_command_payloads.py`, `test_document_command_boundary.py`, `test_document_delta.py`, `test_document_sync.py`, `test_document_submit_crash_recovery.py`, `test_project_commit_lock.py` |
| Share roles / parity / security | `test_share_http_mcp_parity.py`, `test_share_roles.py`, `test_guest_document_gate.py`, `test_review_share.py`, `test_remote_mcp.py`, `test_proxy_paths.py`, `test_structural_policy.py`, `test_security_hardening.py` |
| Ripple trim / zoom / waveforms | `test_ripple_scope_contract.py`, `test_trim_clip_edge.py`, `test_timeline_zoom.py`, `test_waveform_pyramid.py`, `test_waveform_levels.py`, `test_waveform_routes.py`, `test_waveform_snap.py`, `gui/web/e2e/waveform.spec.ts` |
| Render / gain / crossfade precision | `test_trim_follower_render.py`, `test_crossfade_components.py`, `test_render_precision.py`, `test_gain_curve_fixture.py`, `test_render_clock_fixture.py` |
| Brand / public CSS | `test_brand_color_roles.py`, `test_public_sites.py`, `test_css_policy.py`, `test_css_no_important.py` |
| Benchmarks / scorecards | `benchmark_tighten.py`, `test_benchmark_tighten_smoke.py`, `test_benchmark_transcription_scorecard.py`, `test_benchmark_cleanup_scorecard.py`, `test_large_project_fixture.py` |
| Recording keeper / WAV | `test_record_landing.py`, `test_benchmark_record_session.py`, `test_wav_util.py` |

### Frontend dialog tests and initial focus

`useDialogModal` moves focus into the panel one animation frame after opening. In Vitest, await `waitForDialogFocus()` (`gui/web/src/test/dialogFocus.ts`) right after opening a `Dialog` or Mix sheet before typing into any field.

### Document-command API contract

1. Update Pydantic payload models under `services/document_sync/payloads_*.py` or `proposal_payloads.py`.
2. Run `make schema-export` (regenerates `schemas/document-commands.schema.json`, `docs-site/`, share/MCP tables, guest OpenAPI, and `gui/web/src/types/*.generated.ts`; requires `gui/web` dependencies installed for Biome formatting).
3. Point human docs to the generated catalog ([session-sync.md](session-sync.md#document-plane), [docs.sharecut.studio/#/document-commands](https://docs.sharecut.studio/#/document-commands)) instead of duplicating fields in markdown.
4. Keep `make generated-check` passing.
5. `test_document_command_boundary.py` pins OpenAPI/MCP/WS schema parity and boundary rejection; handler logic stays in `test_document_sync.py`.

### Shared contracts

`tests/test_contracts.py` pins `util/contracts.py` and forbids JSON under `src/podcast_mcp`. `tests/test_edit_limit_constants.py` and `gui/web/src/edit/limitConstants.test.ts` pin Python/TypeScript geometry constants to `contracts/` (`scripts/export_limit_contracts.py --check`).

### Timebase guards and the tool clock registry

- `test_timebase_guards.py` scans `src/podcast_mcp` and fails if ad-hoc clip mapping math (`source_start + (t - timeline_start)`, etc.) appears outside `engines/session_timeline.py` or `Clip.timeline_end` ([architecture.md § Timebase](architecture.md#timebase-source-vs-timeline-clock)).
- `test_time_conformance.py` fails if any registered MCP tool with a seconds-like parameter is missing from `TOOL_TIMEBASE` in `util/tool_timebase.py`.
- `test_video_property.py` uses `PODCAST_VIDEO_PROPERTY_SEQUENCES` (default `300`), `PODCAST_VIDEO_PROPERTY_SEED=N` to reproduce a failing seed, and `PODCAST_VIDEO_PROPERTY_SLOW=1` (`pytest -n auto --no-cov -m slow tests/test_video_property.py`) for the 10,000-seed lane.

### Fixture hygiene

Never write into `tests/fixtures/aligned_dialogue/`:

- Mutating Python e2e tests use `e2e_workspace` / `*_workspace` (`copy_relocated_workspace` in `project/io.py`, which rewrites `meta.workspace_dir` to `tmp_path` while `load_project` remaps `"."` on load). Read-only tests use `e2e_project_file`. Guarded by `tests/e2e/test_fixture_hygiene.py` and `tests/test_no_machine_paths.py`.
- Playwright specs switch projects only through `switchE2eProject` / `withShareableProject` (`assertDisposableE2eProject` in `gui/web/e2e/env.ts` rejects the committed `aligned_dialogue/episode.sharecut` via `realpath`); never call `POST /api/project/open` directly.
- `createRelocatedE2eProject` (`gui/web/e2e/liveProject.ts`) mirrors the fixture `.gitignore` (`gui/web/e2e/liveProject.test.ts`). Clean stale gitignored files left in the committed fixture with `git clean -fX tests/fixtures/aligned_dialogue`.

## E2E fixture tests

See [testing-e2e.md](testing-e2e.md) for beta user stories, GUI surface regressions, committed fixtures, lab verification, and [Playwright project isolation](testing-e2e.md#playwright-project-isolation).

## iOS Simulator lane

Local macOS only (CI has no Simulator); toolchain in [setup.md](setup.md#ios-app-toolchain-simulator-build).

- `make ios-sim` builds and launches; `make ios-sim-proof` (with `IOS_SIM_DEVICE`, `IOS_SIM_UI_WINDOW=<seconds>`) runs cold launch assertions ([desktop-packaging.md](desktop-packaging.md#ios-app-3810)).
- `make test-desktop` runs `cargo check --lib` for iOS targets when installed.
- `make ios-release-rehearsal` runs an unsigned local release build; signed build/validate/upload steps run only in an owner-signed session ([desktop-packaging.md § iOS release](desktop-packaging.md#ios-release)).

## CI

See [testing-ci.md](testing-ci.md) for per-job details and the browser acceptance matrix.

## Render regression fingerprints

Optional sandbox-only hashes of rendered outputs (`aligned_dialogue`) to detect pipeline/render drift in CI (distinct from `audio_state_fingerprint()`). Still unimplemented.

## Body limit middleware

`MaxBodySizeMiddleware` ([`util/body_limits.py`](../src/podcast_mcp/util/body_limits.py)) is pure ASGI: it checks `Content-Length` or cap-buffers chunked bodies, skipping `/media/upload`, `/daw/media/upload`, and record `.../upload` routes (5 MiB default record part limit). Relay proxied record `.../upload` uses `max(PODCAST_RELAY_MAX_BODY_BYTES, PODCAST_RECORD_UPLOAD_MAX_PART_BYTES)`. Covered by `tests/test_security_hardening.py`.

### Local browser smoke

**Host GUI:** run `PODCAST_GUI_MAX_BODY_BYTES=1024 podcast gui --project <fixture>`, confirm a small mutating UI action succeeds, and confirm a `>1 KiB` POST to a non-media mutating API returns `413` `{detail, limit_bytes}`.

**Relay via Docker** ([host-online-relay.md § Quick start (local Compose)](host-online-relay.md#quick-start-local-compose)):

```bash
docker compose -f deploy/relay/docker-compose.yml up --build
# host GUI + podcast tunnel --relay-url ws://127.0.0.1:8080/tunnel --host-token dev-host-token
# mint share with --public-base-url http://127.0.0.1:8080
```

Open `http://127.0.0.1:8080/r/<token>` and verify normal comment submission (and `413` on oversized POSTs when `PODCAST_GUI_MAX_BODY_BYTES` is lowered on the host GUI).

## Remote MCP (share tokens)

Capability-to-tool matrix, JSON-RPC bridge, share routing, and rate limits: `tests/test_remote_mcp.py`, `tests/test_review_share.py`, `tests/test_rate_limit.py`, `tests/test_limiter_table.py`, and live host script `scripts/verify_remote_mcp_shares.py` ([host-online-relay.md](host-online-relay.md#remote-mcp)).

## Lowering the threshold

Only change `fail_under` in `pyproject.toml` with team agreement; prefer adding tests over lowering the bar.

## Measured results

Benchmarks and `#715` shipped pass results live in [test-results.md](test-results.md).

## Service context boundaries

`tests/test_service_boundaries.py` enforces facade-only imports across all twelve service contexts (`_CONTEXTS`), rejects service imports of `gui.routes`, and ensures `services/app/` and `services/document_sync/` stay decoupled from `gui`.

### Adapter governance

`tests/test_service_boundaries.py` also guards the adapter seam: `cli/`, `mcp/`, and `gui/` may not import domain packages (`clips/`, `edits/`, `effects/`, `engines/`, `feed/`, `ingest/`, `pipeline/`, `segments/`) except `if TYPE_CHECKING:` (`_ADAPTER_DOMAIN_ALLOWLIST` is empty), adapters may not cross-import outside allowlisted wiring/deletion entries, and `util/` may not import adapters. Inline imports count, and allowlist sizes are shrink-only.

## Frontend architecture governance

Four Vitest suites in `gui/web/src/` enforce layering and write-path rules with exact-size, shrink-only allowlists (deleting an entry requires lowering its asserted size in the test):

- `test/importDirection.test.ts` — layer order `types -> utils -> state -> document -> api -> services -> commands/edit -> hooks -> views`; every top-level `src/` entry must be placed in `LAYER_TABLE`, and higher-layer imports fail outside `BACK_EDGE_ALLOWLIST`.
- `state/setProjectGovernance.test.ts` — allows `setProject(` only in `document/` and `state/projectSlice.ts` (empty allowlist).
- `state/readmeRuleGovernance.test.ts` — enforces `api.ts` facade imports over `api/*`, `hooks/useProjectMutation` instead of local `[error, setError] = useState` beside API calls, and `state/dawStore.ts` as the single DAW Zustand store outside allowlisted entries.
- `state/storeGovernance.test.ts` — selector and hot-field read governance.

Run them with `cd gui/web && npx vitest run src/test/importDirection.test.ts src/state/setProjectGovernance.test.ts src/state/readmeRuleGovernance.test.ts src/state/storeGovernance.test.ts`.

## Interaction-system governance

Five Vitest suites pin [interaction-system.md § Enforcement tests](interaction-system.md#enforcement-tests) (#1795): `commands/manifestSurfaces.test.ts`, `keymap/sharedKeys.test.ts`, `timeline/gestureGovernance.test.ts`, `commands/controlSetters.test.ts`, and `ui/dialogSheet.test.ts`.

## Selected-range tests

Owner: [daw-editing.md § Exact selected ranges](daw-editing.md#exact-selected-ranges). See `tests/test_selected_range.py` and [testing-e2e.md § Exact selected-range checks](testing-e2e.md#exact-selected-range-checks).

---

Synthetic PCM, browser, and schema checks prove only their tested invariants; they do not replace owner listening, supported native interaction, independent Shipping, or exact-head CI. Registry-backed guest/recovery acceptance requires the application's real trusted-directory ownership checks to pass; tests must not bypass them to manufacture a pass.
