# Testing and coverage

## Run tests (with coverage gate)

```bash
make test        # coverage gate + parallel; excludes e2e_slow / e2e_real
# or
.venv/bin/pytest -n auto -m "not e2e_slow and not e2e_real"
```

The required `pytest` check aggregates `pytest-quality` and the planned `pytest-shard` jobs (six on a full run). Shards use Python 3.14 and coverage 7.16.2 with CTracer. `pyproject.toml` collects line and branch coverage for `podcast_mcp` and `podcast_relay` with a 95% floor. Each shard runs with `--cov-fail-under=0`, and the `pytest` job runs `coverage combine` and the independent `coverage report --fail-under=95` gate over the shard files. See [CI runtime](testing-ci.md#python-test-runtime).

Pause observation and finite-effect controls live in `tests/test_pause_observation_effects.py`. They use real native caches and source WAVs to distinguish a clean kept-word collar from attached breath, low-band activity and a placement-clipped sound. Saved-splice checks bind actual archive footprints and preserve whole kept sound PCM at `2/32768`. Disabled observation checks room-read state independently. These synthetic controls do not qualify real VAD or owner listening. Run them with `.venv/bin/python -m pytest -q --no-cov tests/test_pause_observation_effects.py` beside the frozen pause suites and prior source-placement controls.

The accepted-mute regression in `tests/test_source_remove_geometry.py` covers track and session removals at nonzero placement with unrelated speech. It checks exact archives, survivor placement, cache rates and recording profiles, temporary-render cleanup, and sample-for-sample equality between a source query and its BEFORE timeline window. Repeated plays and hard-linked recording aliases must not share mute evidence or hide removed source multiplicity.

Vitest uses four worker threads and three inline projects in
`gui/web/vitest.config.ts`. The `node` project runs an explicit list of pure
edit, timeline, time and audio test files without DOM setup, including
`src/audio/proxyMath.test.ts` and `src/audio/wavHeader.encode.test.ts`. The `inbox` project runs
`src/record/inbox/**/*.test.ts` without DOM setup and with a 60 s test timeout. The `jsdom` project runs the
remaining frontend tests with `src/test/setup.ts`. It excludes the other two projects' files and retains Vitest's default exclusions. The thread
pool keeps file isolation and bounded parallelism after fork workers stalled on a macOS host with endpoint scanning.
Keep a separate Playwright browser run for real-browser checks.

Before adding a test, check existing coverage and state the behavior that the new test covers and existing tests do
not. Prefer one focused test per invariant. Extend an existing test when it already covers that behavior. Use the
cheapest layer that faithfully exercises the behavior. Pure edit and timeline utility calculations can use Node only
when their imports and tested paths require no DOM or shared browser setup. Component behavior stays in jsdom, and
browser behavior stays in Playwright. Before changing the Node list, compare test discovery and results across both
projects and the full suite. Record evidence that every test runs once and retains its assertions. Check existing
coverage before adding a permanent case. Justify each expensive browser matrix dimension by the distinct failure it
can catch. Keep broad exploratory sweeps and deliberate faults in PR evidence unless a case protects a distinct
important regression.

`make test` runs under [`pytest-xdist`](https://pytest-xdist.readthedocs.io/) (`-n auto`), capped at four workers to keep local runs and CI reliable under contention. An explicit `-n N` remains unchanged. `pytest-cov` merges the per-worker coverage data, so the 95% gate is unchanged. CI (`.github/workflows/test.yml`) runs the same marker filter in six shards, in parallel with `frontend-suite` (static checks and build) and four `frontend-vitest` shards for ShareCut Studio (`gui/web`).

**Sharding.** `tests/conftest.py` keeps the tests of shard `PYTEST_SHARD_INDEX` of `PYTEST_SHARD_COUNT`. A module listed in `tests/pytest-shard-plan.json` goes whole to the shard that duration-balanced plan (`scripts/pytest_shards.py`) assigns it; any other test hashes by node id (`zlib.crc32`). With neither variable set every test runs. A partial or out-of-range pair is a usage error. To reproduce shard 2 locally, run `PYTEST_SHARD_INDEX=2 PYTEST_SHARD_COUNT=6 COVERAGE_FILE=cov/shard-2 .venv/bin/pytest -n auto -m "not e2e_slow and not e2e_real" --cov-fail-under=0`. After running every shard, `coverage combine cov/shard-*` and `coverage report --fail-under=95` give the whole-suite total.

Hang protection: `pytest-timeout` (`--timeout=60` in `pyproject.toml` addopts) and job `timeout-minutes` on the GitHub Actions workflow. Nested guest+tunnel WebSocket tests use a live uvicorn server because Starlette `TestClient` nested sockets can deadlock. Enter socket contexts before handshake and explicitly close test-owned SQLite resources; see [ownership and Python runtime checks](testing-ci.md#python-test-runtime). **The session home.** `tests/conftest.py` points `HOME` (and `USERPROFILE`) at an empty folder from the moment it is imported, so collection (modules that call `load_defaults()`) and the whole session are covered, and so no running test opens the developer's real `~/.podcast_mcp` (the share identity store, the share registry) or any other ShareCut folder. Toolchain caches (`CARGO_HOME`, `UV_CACHE_DIR`, `PIP_CACHE_DIR`, `npm_config_cache`, Playwright, Hugging Face) keep their real place through variables set from `tests/sentinel_home.py`, and the model cache keeps its real place only when `PODCAST_TEST_REAL_MODEL_CACHE=1` is set and `~/.cache/podcast_mcp` exists (otherwise it uses a session folder). Fixtures wider than one test get session defaults for the registry, identity store, relay config, config dir, workspace root and cache. When the session ends, the run fails if the home holds any file (empty folders do not count) that onnxruntime's telemetry (`.cache/Microsoft`, `Library/Application Support/Microsoft`) did not write. The same guard fails the run if a test creates `artifacts/` (or a file in one that was already there) in the checkout root or the working directory (a project whose workspace is `.`; load the saved file with `load_project`, which remaps it). A test that needs a real home path sets its own with `monkeypatch`. The guard is hygiene, not proof: it sees the session home only, so a write that bypasses `HOME` (a subprocess started without it) needs a before-and-after look at the real folder. A revoke with a restore window never arms its real sweep timer in a test (`share_pending.start_sweep_timer` is a no-op unless the test replaces it).

**How a timeout surfaces.** `pyproject.toml` deliberately sets no `--timeout-method`, so pytest-timeout uses `signal` wherever `SIGALRM` exists (Linux CI, macOS) and `thread` where it does not (the Windows jobs in `desktop.yml`). Under `signal` a slow test fails in place: the report names the test and shows `Failed: Timeout (>60.0s) from pytest-timeout.` with the source line it was stuck on (`>` marker in the traceback), followed by a `Timeout` block with the stack of every other thread, and the rest of the worker's tests still run (verified on CI with a deliberate `time.sleep(90)` test under `pytest -n auto`, run 37500548916). Under `thread` the timer calls `os._exit`, so a slow test ends the whole worker and xdist reports `[gwN] node down: Not properly terminated` and `worker 'gwN' crashed while running '<test>'` with no stack. That looks like a native crash or OOM but is just a slow test (#1041 hid for weeks this way). Do not pin `--timeout-method=thread` in addopts. If a test needs it (for example one blocked in a C call that never returns to the interpreter), mark that test `@pytest.mark.timeout(60, method="thread")` and say why in a comment. `signal` raises inside the test, so a hung teardown (a `TestClient` WebSocket context waiting on a handler that never ends) can still block after the failure is raised; the traceback printed at the timeout is the evidence to use. To reproduce a suspected timeout locally, run `pytest --timeout=<small> -n 2` on the test. The blanket 60 s is sized for that fast default suite; `tests/e2e/conftest.py`'s `pytest_collection_modifyitems` hook gives every `e2e_slow`-marked test its own `E2E_SLOW_TIMEOUT_SEC` (300 s) instead, since live ASR / heavier pipeline runs in that tier can take minutes (#795). A test that sets its own `@pytest.mark.timeout` keeps that value.

`e2e_slow` (live ASR / HF downloads) and `e2e_real` (AMI / benchmark regression) are **not** in the default gate — run `make e2e-slow` / `make e2e-real` locally or on a schedule. `tests/test_hf_real_tiny.py` (`e2e_real`) downloads the real `tiny.en` snapshot (in the Xet child process for the bar and Cancel checks, in process over plain HTTP with `PODCAST_HF_IN_PROCESS=1` for the others; `tests/conftest.py` sets that variable for every test and `tests/test_hf_fetch_child.py` clears it), needs `PODCAST_TEST_NETWORK=1` and is run by hand (no CI job runs it yet): `PODCAST_TEST_NETWORK=1 .venv/bin/python -m pytest --no-cov -m e2e_real tests/test_hf_real_tiny.py`. Fast `e2e` fixture tests stay in `make test` so coverage stays above 95%. `test_fixture_transcribe_slow.py::test_live_transcribe` runs against `aligned_dialogue`'s complete human LibriSpeech utterances and scores full reference text independently per track at the existing 12% WER ceiling. The browser ignore/restore test checks that the selected speech span starts above 0.03 RMS, falls below 1% of its original RMS when ignored, and returns to its original RMS within 0.00005 when restored.

Tests that execute a Python file from `scripts/` use `tests/script_loader.py`'s
`load_script(name)`. Each call executes a fresh module without changing
`sys.modules`, matching the usual script test behavior. Pass `register=True`
only when import-time code (such as dataclass processing) needs to find the
module in `sys.modules`; the loader restores any prior entry if execution fails.

Coverage reports:

- Terminal: missing lines after each run
- `coverage.xml` for CI / IDE

### Pytest CI reports

Each `pytest-shard` job uploads `pytest-reports-<shard>` for seven days. It contains
`pytest.log`, the native pytest terminal output; `pytest.xml`, JUnit XML with
per-testcase durations; and `context.txt`, which records the Actions run, commit,
Python and test-tool versions, FFmpeg version, worker invocation, marker filter, and
coverage gate provenance; the shard's coverage total is partial. The pytest command also prints up to 100 phases that
took at least 0.1 seconds with `--durations=100 --durations-min=0.1`.

These measurements answer different questions. Pytest phase durations report the slowest setup, call, and teardown
phases, while JUnit testcase durations report each test's elapsed setup, call, and teardown time by default. Summing
those testcase durations adds work that can overlap across workers. Neither is the parallel suite's wall time or the
Actions step or job duration. Compare the report with the recorded versions, run, worker policy, and coverage gate.
Pytest truncates the duration list at 100 entries, so phases below the 0.1-second cutoff and remaining phases beyond
the 100-entry limit are absent. A duration alone does not show a cause, attribute time to a subprocess, or prove that
a change saves time. Inspect the relevant test and dependencies, then isolate a candidate with bounded runs before
claiming a cause or savings. Test jobs also add a per-area summary to the GitHub job summary. Python uses JUnit
testcase records, Vitest uses its JSON reporter, and the main, compatibility, and Storybook browser jobs use
Playwright JSON reports. Browser matrix jobs show their own shard row. Counts represent logical tests, so a Playwright
retry does not add another test. Durations sum testcase or attempt times and can overlap when tests run in parallel.
They are not job wall time. A missing or unreadable report appears as unavailable, and the summary does not change the
test result.

## Project and history compatibility

The required `pytest` check always runs, through `pytest-quality`, `scripts/project_compat.py check` and
`tests/test_project_compat.py` before the full, web, or docs test selection.
Its trusted base is the PR base SHA, the previous push SHA, or the checked-out SHA for scheduled and manual runs. The
check cannot be skipped by a docs-only or web-only diff.

Run the focused checks with:

```bash
uv run python scripts/project_compat.py check --base "origin/$(python3 scripts/branches.py base)"
uv run pytest -q --no-cov tests/test_project_compat.py tests/test_project_format.py tests/test_history.py
```

`test_stored_project.py` and `test_snapshot_objects.py` pin the stored form: references and compact files, blobs published before the file that names them, old files and unstamped snapshots migrated in memory without a write, undo, redo and go-to across the 2.29 to 2.30 boundary, compressed snapshot files and a history that mixes them with plain ones, and a missing blob refusing with `project_unreadable`. The added tests protect persisted schema drift, snapshot replay and field loss,
release-ledger and frozen-inventory preservation, producer provenance, and CI
activation. Producer checks reject tracked changes and untracked runtime source,
while allowing ignored bytecode and untracked files outside the runtime paths.
Temporary Git repositories exercise the release policy with explicitly
synthetic inputs. Test doubles exercise the dormant CLI runner's failure paths;
they are not migration proof. These are JSON, file, and local Git checks. They do
not render audio, download models, or add browser tests.

The dedicated development fixture has complete history and a raw stub. Existing
fixtures outside that corpus provide project-only round trips, including the AMI
fixture whose referenced history files are absent. The released corpus holds the
v0.1.2 build's workspace (`released/v0-1-2`); later builds are added when they
are tagged. See the
[format policy and capture procedure](project-format.md#compatibility-boundary).

## Python quality tooling

Local mirrors of the CI `pytest` job’s static checks (config in `pyproject.toml`):

```bash
make lint-py          # ruff check + absolute-level lint + bandit -ll + vulture + deptry + scripts/check_coded_errors.py (no bare PermissionError/ValueError in services/)
make format-py        # ruff format (write)
make format-py-check  # ruff format --check
make generated-check  # every generated artifact and contract check (tests/test_generated_artifacts.py), plus the two Biome-formatted exporters
make hooks            # lint-staged formats staged Ruff/Biome; check-only pre-commit hooks (incl. service-boundaries)
make worktree-setup   # new git worktree: hooks + venv + gui/web node_modules (pre-commit stops until it has run)
make typecheck        # mypy (global strict across src/podcast_mcp, src/podcast_relay, and scripts)
```

Do not silence findings with `# noqa` / `# nosec` without explicit approval — fix code or tighten tool config.

### Strict typing and ratchets

`[tool.mypy]` enforces global strict typing across `src/podcast_mcp`, `src/podcast_relay`, and `scripts` (`disallow_untyped_defs`, `disallow_incomplete_defs`, `check_untyped_defs`, `disallow_any_generics`, `no_implicit_optional`, `warn_unused_ignores`, `strict_equality`) with zero legacy module waivers and narrow `ignore_missing_imports` overrides only for stubless third-party libraries. `tests/test_strict_typing_ratchet.py` pins that config, forbids `# type: ignore` comments across `src/` and `scripts/` (via `tokenize`), asserts `gui/web/.oxlintrc.json` keeps `typescript/no-explicit-any` and `typescript/ban-ts-comment` as errors, and pins `strict` and `noUncheckedIndexedAccess` in `gui/web/tsconfig.app.json` (extended by `tsconfig.stories.json`) and `gui/web/tsconfig.node.json`. For local IDE/CLI diagnostics only (zero new CI jobs), `[project.optional-dependencies].dev` adds `basedpyright` (`[tool.basedpyright]`, `typeCheckingMode = "standard"`, `.vscode/settings.json`).

`make lint-py` also enforces the platform ban (Ruff `TID251`; `tests/test_host_platform_guard.py` pins its scope). A test chooses a host with the `host` fixture or `using(row)`, never by patching `sys` or `os`. A row of another kernel than the machine's raises `ForeignKernelError` at the first syscall site (`host_platform.syscall_kernel()`), so build the row with `dataclasses.replace(current(), ...)`; a test that replaces the syscall layer opts in with `using(row, real_syscalls=False)`. See [contributing.md § Host platform](contributing.md#host-platform).

`scripts/check_level_literals.py` fails on a negative dB literal in `edits/` or `engines/`: every detection level is an offset from the track's `LevelProfile`. `tests/test_level_literals.py` runs it in the pytest job. Its partner is the one gain contract, `tests/test_tighten_gain_invariance.py`: each detector entry point decides the same at 0, -12 and -24 dB and with one track alone 24 dB down. Add a new detector there, not a per-detector gain test ([audio-engineering.md § Detection levels](audio-engineering.md#detection-levels)).

### Tests never wait on time

A test waits on an event or a state, never on a clock: no `time.sleep`, `asyncio.sleep` or
Playwright `waitForTimeout` (D5, [#1446](https://github.com/calebn/sharecut-studio/issues/1446)). Poll
a condition, await the signal, or use a locator assertion. `scripts/check_test_waits.py` (run by
`make lint-py`; CI runs it through `tests/test_test_waits.py` in the pytest job) counts these calls in `tests/` and `gui/web/e2e*`
and compares each file with `contracts/test-wait-allowlist.json`. The list is a ratchet: a file
may not gain a wait, an unlisted file may not have one, and a file that lost waits must lower its
count with `python scripts/check_test_waits.py --write`, so the list only shrinks. One more rule for
the soft test budget (#1410): one test per invariant.

Use `finger.tap(point)` for short timeline taps. It supplies the contact duration through CDP touch in Chromium and touch-typed pointer and click events in WebKit. `setZoom` waits for the ruler width implied by Fit and the requested zoom steps. Wait for selection, layout, or cancellation evidence. Before releasing a saving gesture, listen for its command response and check the persisted result. Keep native move pacing when velocity matters. Advance Playwright's clock for page-timer dwell, holds, and post-release no-command windows while keeping the request observer active. For real playback, observe media-time progress and watch the paused Player clock for changes throughout the real pause window.

### Route gate inventory

`contracts/route-inventory.json` lists every `(method, path)` the app mounts, with the gate class of its handler (`host`, `authz`, `guest`, `public` or `other` with a reason; [#3123](https://github.com/calebn/sharecut-studio/issues/3123)). `tests/test_gui_route_inventory.py` builds the real app (`create_app()` with the collaboration extension routers, the share UI routes, the websockets and the account router) and fails when a mounted route has no row, a row has no route, a gate class changed, or more handlers call `require_host` directly than `host_direct_baseline` allows. After adding, removing or re-gating a route, run `python scripts/check_route_inventory.py --write` (`--check` is the default; `make generated-check` runs it).

- The inventory is the union of three app variants: bundle present, bundle absent, and a LAN bind (only loopback mounts `/mcp`). The collaboration extension is always on, the script mounts the account router itself, and `PODCAST_GUI_OPENAPI` is pinned on. The class is read from the handler's AST, so a comment does not count. A `guest` row needs a handler in one of the guest modules (`review_editor`, `review_share`, `record_share`, `remote_mcp`) that names a reviewed share-token check or depends on a `guest_route` dependency. An `other` route takes its reason from `OVERRIDES` by route, or from `OTHER_REASONS` by module; the `/auth/*` rows carry a per-route reason. `--write` exits nonzero on an unreviewed row: add the route to `OVERRIDES` or `PUBLIC_ROUTES`.
- The walker follows `include_router` and prepends the include-time prefix to every child path. Include-time and router-level `dependencies` gate a child (a router-level `require_host` makes it `host` without the direct marker), but include-time `dependencies` reach only `APIRoute` and `APIWebSocketRoute`, never a plain Starlette `Route`, `Mount` or `Host`. The match is by name, so a name mention without a call, a dead or conditional call, or a same-named function counts as `require_host`; the reviewed diff line is the guard. Routes gated through `HOST_HELPERS` are not counted in the baseline.
- The growth check is the pytest test `test_the_baseline_has_not_grown_since_the_origin_base`, which derives `origin/<base>` itself and calls `growth()` (the script's `--base REF` does the same). It skips when `origin/<base>` does not resolve. An ordinary PR that changes `src/` always selects the inventory test, which is named explicitly ([PR pytest selection](testing-ci.md#pr-pytest-selection)). `make generated-check` runs `--check` without `--base`, so it has no growth check. A count below the baseline also fails `--check`: lower it with `--write`.
- Gate a new owner route with an include-time dependency, not a direct call: `include_router(router, dependencies=[Depends(host_gate)])`. `host_gate` (in `gui/routes/deps.py`) is `require_host`; it and every other gate read the credential through `host_credential`, never from a `token` or `X-Podcast-Token` parameter of their own (`tests/test_host_credential_structure.py` fails on one). `tests/test_host_credential_table.py` pins what each source admits on a trusted host. This is also how to migrate a module off per-handler `require_host` calls (`feed_routes`, `speaker`, `boundary`, `media`, `diagnostics`, `bootstrap`, `transcript`, `record_host`, `shares`, `tunnel`, `pipeline`, `project`, `document`, `export_routes` and `comments` are done): delete the handler calls and parameters, and lower `host_direct_baseline` in the same PR with `--write`.

### Copy never says what the Terminology table forbids

The web app's copy does not use a quoted multi-word phrase from the "Never say" column of the
Terminology table in [communication-philosophy.md](communication-philosophy.md) (#3123 item 7).
`scripts/check_terminology.py` (run by `make lint-py`; CI runs it through `tests/test_terminology.py`)
reads those phrases and looks for them in the string literals and JSX text of `gui/web/src`, outside
comments, `*.test.*`, `*.stories.*` and `*.generated.*` files and `test/` folders, and compares the hits per phrase and file with
`tests/terminology_baseline.json`. The list is a ratchet like the wait list above: a file may not
gain a hit, and a file that lost hits must lower its count with `python scripts/check_terminology.py
--write`. A phrase in parentheses in the table is an example of what to say and is not read. The baseline sits in `tests/` because a `contracts/*.json` file joins the native CI plan. Single words are not read, because the table bans them only in a stated sense ("clip" for a
recording pass). A hit that is right in its context stays in the baseline until the table is narrowed
or the copy changes. See [contributing.md § Code size ratchet](contributing.md#code-size-ratchet) for the file, function, and parameter size ratchet (`tests/test_code_size_ratchet.py`).

### Relay proxy path invariant

`tests/test_proxy_paths.py` runs a seeded, reproducible set of relay suffixes
through the tunnel mapper. It mixes guest prefixes with encoded traversal,
double encoding, query and semicolon characters, and repeated slashes. Every
mapped result must remain on the guest path allowlist and outside host-only
API routes after normalization; unsafe suffixes may raise `UnsafeProxyPath`.
Run the focused check with
`.venv/bin/python -m pytest -q --no-cov tests/test_proxy_paths.py`.

### Deploy config validation

The path-filtered `.github/workflows/deploy-config.yml` (`deploy/**`, the workflow and its script) runs
`scripts/check_deploy_config.sh` on Linux. It covers every `Caddyfile*` and `docker-compose*.yml` found under
`deploy/`, so a new file is checked without editing the script:

- `caddy validate --adapter caddyfile` runs inside the official `caddy` image, pinned by manifest-list digest in
  `CADDY_IMAGE` (bump it by hand; Dependabot does not read it). `RELAY_DOMAIN` is a placeholder so
  `Caddyfile.prod`'s `{$RELAY_DOMAIN}` resolves.
- `docker compose -f <file> config -q` runs for each Compose file, plus the production file with the build overlay
  (the documented `-f docker-compose.prod.yml -f docker-compose.build.yml` invocation). Placeholder values for
  `RELAY_DOMAIN`, `RELAY_IMAGE` and `PODCAST_RELAY_HOST_TOKENS` are non-secret strings; never put a real token in the script.
- Production fails closed: with each of those three variables unset in turn, `docker-compose.prod.yml` must be
  rejected with its `set <VAR>` message.

`tests/test_relay_caddyfile.py` still string-checks the Caddyfiles and Compose files for content the tools
cannot judge (no `file_server`, redaction pattern behavior, the shell secret guard). Its `${VAR:?...}` substring
assertions were removed because the fail-closed step now exercises them through real Compose.
`tests/test_deploy_config_workflow.py` pins the workflow trigger paths, the digest pin and the file discovery.
Run the same check locally (needs a Docker daemon) with `./scripts/check_deploy_config.sh`.

### Credential history scanning

`.github/workflows/secret-scan.yml` runs Gitleaks with complete checkout history on every pull request, push to the base branch, weekly schedule, and manual dispatch;
it has read-only permission, does not comment, and uploads no finding artifact. Dispatch and the schedule scan every ref, so the promotion's `gitleaks-history` job also
sees abandoned PR branches. The root `.gitleaksignore` is read from the checked-out ref, so it must be in the promoted SHA; it holds the 17 known false positives as exact
`commit:file:rule:line` fingerprints (no rule or path allowlist), since history cannot be rewritten. Build new key-shaped fixtures at runtime. Test credentials use
obvious placeholders; public state certificates retain their real digest format.
`.gitleaks.toml` extends the default rules with scoped allowlists on `generic-api-key`.
The first matches lines in
`src/podcast_mcp/engines/models/whisper.py` / `engines/models/word_aligner.py` that pin a model file by sha256
(`_…_SHA256 = "<64 hex>"` constants and `("<file>", "<64 hex>")` entries). It matches lines,
not commit fingerprints, so it still holds after a rebase-merge rewrites SHAs;
`tests/test_secret_scan_workflow.py` checks its scope and that every pin line fits it.
The second matches only the three exact public `base_token` SHA-256 predecessor
certificates in the document-delta golden fixtures, and the third matches
`"key": "<64 hex>"` piece keys in `tests/fixtures/video_plan/*.json`. The fourth matches only exact synthetic `link_secret_hex`, `cap_token_hex` and `tokenHash` values, derived from public seed strings, in `tests/fixtures/guest_inbox/{suite1_vector,suite2_vector,http_protocol,receipts}.json`. Other fields, files, and digest values remain scanned.
Do not add inline `# gitleaks:allow` comments to those modules; the same test rejects them.
The companion public-tree provider/marker test scans blobs in the Git index, not ignored
cache files or the mutable checkout, so staged public contents are the tested boundary.
It also fails on any **public** (globally routable) IPv4 literal in a text blob, including
sentence-final and zero-padded forms. Private, loopback and documentation ranges
(`203.0.113.0/24` etc.) pass. Binary blobs, `*.lock` / `package-lock.json` (version tuples) and
`.svg` / `.map` / `.min.js` assets (compact path data) are skipped.
Skipped blobs are still checked by exact substring for the known server addresses in
`_SERVER_IPV4_MARKERS`. The three fixture addresses in
`_PUBLIC_IPV4_ALLOWLIST` (two public resolvers and the `1.2.3.4` placeholder) are allowed. The
scan covers dotted-quad IPv4 only (including underscore-joined names such as `RELAY_<ip>`, but
not a quad glued to a letter such as `v1.2.3.4`), not IPv6 or decimal/hex-encoded addresses; it guards against
accidental leaks, not deliberate obfuscation. On a false positive, rewrite the value (use a
documentation range for examples) or, for a new generated asset type, add its suffix to
`_IPV4_SKIP_SUFFIXES`, rather than growing the allowlist. Keep real server addresses in the
private operations repo.

The same scan fails on a **sibling-repo path** in docs, scripts and config (`.md`, `.mdc`,
`.yml`, `.yaml`, `.toml`, `.json`, `.txt`, `.sh`, `Makefile`): a `../<name>` path whose first
segment matches no file or directory name anywhere in the tracked tree points at a directory
beside the checkout, which may be a private repository. In-tree links such as `../scripts/x.sh`
pass. Source code is not scanned because tests use dot-dot paths as path-traversal input. The failure
names the file and line, never the sibling, so a private repo name does not reach CI logs.
Write a placeholder in examples, for example `../<your-overlay>/config/profile.json`. A sibling
that shares its name with a tracked directory (`../docs`) is not caught, so the rule guards
against accidents, not deliberate obfuscation. Three more owner-identity checks (Apple Team ID, owner container image, owner host as a test fixture) run in the same scan: [owner-identity-scan.md](owner-identity-scan.md).

Before changing repository visibility, clone a fresh `--mirror`, fetch
`refs/pull/*/head`, and scan that mirror. The regular workflow prevents new committed
credentials; the publication audit also covers old pull-request commits and other remote refs.
Any real finding requires credential rotation first and history rewriting where exposure of the
old value would still matter.

### Dependency updates and audit

`.github/dependabot.yml` opens weekly (Monday) update PRs for every tracked lockfile
directory: `npm` in `gui/web` and `gui/desktop`, `cargo` in `gui/desktop/src-tauri`,
and `uv` and `github-actions` at the repo root. Each ecosystem groups `minor`/`patch`
bumps into a single PR so they land together (`applies-to: version-updates`); `major`
bumps arrive as their own PR for review, except the two held below. A second group per ecosystem
(`applies-to: security-updates`, all packages) batches security fixes into one PR
instead of one per package. It only takes effect while Dependabot security updates are
enabled in the repository settings (see below). PR commit messages use the `chore(deps)` / `chore(deps-dev)`
prefix (`commit-message: {prefix: chore, include: scope}`). `tests/test_dependabot_config.py`
fails the build if a tracked lockfile's directory has no matching entry, so a new
lockfile location needs a new `updates` entry in the same change. Workflow and
Dependabot YAML contract tests load files through `tests/github_yaml.py`
(`load_github_yaml`), which restores the `on:` key PyYAML 1.1 parses as `True`.

The `/gui/web` npm entry holds the `stylelint` and `stylelint-config-standard` majors back until `stylelint-declaration-strict-value` allows stylelint 18. The reason and the removal check are in the comment above the `ignore` block in `.github/dependabot.yml`. The same file also holds `@playwright/test` minors, `jsdom` 31.2 and later, `windows-core` above 0.62 and `opentelemetry-api` 1.46 and later, each with its reason and removal condition beside the entry.

The `frontend-suite` job in `.github/workflows/test.yml` runs `npm audit --omit=dev
--audit-level=high` right after `npm ci`. It is advisory only (`continue-on-error:
true`) — the required `frontend` check does not block on upstream advisory timing,
and Dependabot opens the fix PRs. When the audit fails, the next step writes a
heading to the run's job summary (`$GITHUB_STEP_SUMMARY`) so the finding is visible
without opening step logs. Run the same check locally with:

```bash
cd gui/web && npm audit --omit=dev --audit-level=high
```

Dependabot alerts and automatic security updates are a per-repository GitHub
setting (Settings → Code security). Every `.github/workflows/*.yml` declares
explicit least-privilege top-level `permissions:` and every external `uses:`
in `.github/{workflows,actions}/` pins a consistent 40-hex commit SHA with a
`# <version>` comment (`tests/test_workflow_security.py`; Dependabot updates
pins weekly while contract tests check `<owner>/<repo>@<40-hex-sha>`).

CI installs from `uv.lock`, so a new upstream release reaches the required checks only
when the lock changes: through the weekly `uv` Dependabot group, or
`uv lock --upgrade-package <name>` in a reviewed PR. Before this, an unpinned
`pip install -e` took Starlette 1.8.0 the day it shipped and turned `pytest` and
`pinned-media-windows` red on every PR (#1384). The `extras-import` workflow is the one
deliberately unlocked job: it exists to catch that kind of release before users do
(see [GitHub CI gate](#github-ci-gate)). `tests/test_ci_dependency_cache.py` fails
if a workflow goes back to an unlocked `pip install -e` ([pinned build tools](testing-ci.md#pinned-build-tools)).

### GitHub CI gate

GitHub Actions runs the required checks on every pull request and the full suite on promotion dispatch and on `workflow_dispatch`; a push to the base branch runs only `pytest-quality`, `frontend-suite`, and `frontend-vitest` (see [§ Which jobs a run needs](#which-jobs-a-run-needs) and [superseded runs](testing-ci.md#superseded-prs-and-develop-bursts)). Run focused tests locally while changing code, for example `uv run pytest -q --no-cov tests/test_effects_presets.py`; a single file cannot satisfy the repo-wide 95% coverage threshold. There is no pre-push full-CI hook or local CI stamp: contributors may push a branch and open a PR without running `make test` or `make ci` first, then use the GitHub results to make targeted fixes. Run local `make test` or `make ci` when changes are extensive or a failure needs full-suite diagnosis. Wait for the required GitHub checks on the latest PR head before merging.

#### Which jobs a run needs

`scripts/ci_plan.py` decides, and `test.yml` reads only its output:

| Run | `pytest` | Frontend workload (`frontend-suite` + `frontend-vitest`) | Browser suites (`frontend-e2e-suites`) |
|---|---|---|---|
| PR with no GUI-facing change | one shard, `--no-cov` (`python3 scripts/ci_plan.py changed-tests`): `SMOKE_TESTS`, every changed test file, when `src/` changes the [fast src tree scans](testing-ci.md#pr-pytest-selection), the route inventory, persistent store catalog and process cache classification tests, and the test files the diff reaches that fit `REACHED_BUDGET_SECONDS` of recorded time (see [PR pytest selection](testing-ci.md#pr-pytest-selection)) | skipped | skipped |
| PR with a GUI-facing change | as above | runs; on a PR into the base branch Vitest takes [related files only](testing-ci.md#pr-vitest-selection) | one `main-smoke` job: the `SMOKE_SPECS` in `scripts/ci_plan.py`; plus a chromium `compat-ui` job (the compat `reachability-sweep.spec.ts`) when the diff touches a path in `UI_PATHS` (`gui/web/src/system/`, `gui/web/src/stage*`, `gui/web/src/styles/`, `gui/web/e2e*`) |
| PR where every changed file is under `gui/web/` | only the test files that name `gui/web`, or run a `scripts/` file that does (`python3 scripts/ci_plan.py subset-tests web`), `--no-cov` | runs | as above |
| PR where every changed file is docs (`docs/`, `docs-site/`, `ux/`, `.agents/skills/`, `README.md`, `ROADMAP.md`, `AGENTS.md`) | only the test files that name those paths, or run a `scripts/` file that does (`python3 scripts/ci_plan.py subset-tests docs`), `--no-cov`, then the docs-sync gate | skipped, unless the diff also touches a GUI-facing doc such as `docs/daw-shortcuts.md` | skipped, same exception |
| PR whose changed files are all under `gui/web/` or the docs paths above (a UI change that updates its docs) | the union of the two subsets above (`python3 scripts/ci_plan.py subset-tests web-docs`), `--no-cov` | runs | as above |
| Proven version-only release-please PR | planner and version-policy tests, without coverage; existing compatibility, lint, types, locked install, docs and commit gates still run | skipped | skipped |
| Push to the base branch | lint, types, compat checks (`pytest-quality`) only; no shards, no coverage floor | runs (Vitest and build) | skipped |
| Promotion dispatch (nightly 07:23 UTC), `workflow_dispatch` | full suite, 95% floor | runs | the main shards, complete `compat-chromium` and `compat-webkit`, and `video-upload`; a red promotion opens or updates a `nightly-failure` issue, and a green one closes it |

A GUI-facing path is one the browser suites or the frontend job read or talk to. `PATH_RULES` in `scripts/ci_plan.py` lists them in order, and the first match wins. The table covers `gui/web/` and the Python behind the browser: `gui/`, `services/`, `models/`, `mcp/`, `extensions/`, `history/`, `cli/` and the top-level `src/podcast_mcp/*.py`. It also covers every `contracts/` file except `contracts/test-wait-allowlist.json`, plus `schemas/`, `deploy/brand/`, `.agents/defaults/` and `config/distribution.dev.json` (the runtime loads them), `config/branches.json` (`npm test` reads it), the e2e and document-delta fixture projects, the scripts that `gui/web` and the frontend job run or that generate GUI-facing contracts, schemas, or fixtures, the two cheatsheet docs, `pyproject.toml`, `uv.lock`, `.nvmrc`, `test.yml` and `.github/actions/`. A change to the wait allowlist runs the pytest files that name it, but it does not schedule frontend or browser jobs because only the test-wait checker reads it. The audio and edit algorithms (`engines`, `edits`, `pipeline`, `effects`, `ingest`, `clips`, `export`, `util`) run under pytest on PRs, and under the browser suites on promotion dispatch and `workflow_dispatch`. A path that no rule matches counts as GUI-facing, so a new directory runs every browser suite. `tests/test_ci_plan.py` pins the GUI pattern list, requires a rule for every tracked file and every `src/podcast_mcp` package, checks that no rule is shadowed, and requires every repo path that code under `gui/web` names (`tests/fixtures/`, `scripts/`, `contracts/`, `schemas/`, `.agents/`, `config/`) to be classified GUI-facing. When you add a directory, classify it there. Both test subsets are computed by scanning `tests/test_*.py` for the scope's paths (and for the `scripts/` files whose source names them), never listed by hand. Promotion (the nightly) and dispatch run the whole suite either way; a push to the base branch runs only `pytest-quality`, `frontend-suite`, and `frontend-vitest`.

Ordinary pull requests run `--no-cov` and do not enforce the 95% coverage floor: promotion dispatch and `workflow_dispatch` do, and a release-please PR whose proof fails still runs the full suite with it; a push to the base branch runs no shards. See [native selection](testing-ci.md#native-workload-selection) and [release validation](testing-ci.md#release-refreshes-and-final-validation).

The required checks, rendered from `REQUIRED_CHECKS` in `scripts/ci_plan.py` (`python3 scripts/ci_plan.py required-checks` rewrites the table; `tests/test_ci_plan.py` fails when it is stale, when `make ci-body` drifts from the Local mirror column, or when a workflow loses the job):

<!-- ci-plan:required-checks -->
| Required check | Workflow | What it covers | Local mirror |
|---|---|---|---|
| `pytest` | `test.yml` | Aggregates pytest-quality and the planned pytest-shard jobs (six on a full run); combines shard coverage for the 95% floor. Fails unless the plan and every planned job succeed. | `make lint-py` `make format-py-check` `make typecheck` `make generated-check` `make docs-sync` `make doc-links` `make test` |
| `frontend` | `test.yml` | Aggregate over the planner, `frontend-suite` (exporters, audit, lint, format, types, build) and four `frontend-vitest` shards (Vitest with axe). Succeeds when the plan orders the workload and every planned suite passes, or the plan orders none and both skipped. | `make test-web` |
| `frontend-e2e` | `test.yml` | Aggregate over the planner and the Playwright shards (`frontend-e2e-suites`), with the same fail-closed contract as `frontend`. | `make test-web-e2e` |
| `gitleaks-history` | `secret-scan.yml` | Secret scan over the full git history. Runs on every PR. | none (CI only) |
<!-- /ci-plan:required-checks -->

They report on every PR:

- `frontend-suite`, `frontend-vitest`, and the browser matrix skip at job level only when the `changes` job does not request GUI work.
- The required `frontend` and `frontend-e2e` aggregates always run. Both use the same fail-closed contract over the planner result, its exact `gui` output, and the corresponding workload result:

| Planner result | `gui` output | Workload result | Required aggregate result |
|---|---|---|---|
| `success` | `true` | `success` | `success` |
| `success` | `false` | `skipped` | `success` |
| Any other combination | | | `failure` |

Missing, failed, cancelled, or skipped planners, malformed GUI flags, failed or
cancelled workloads, and unexpected skips therefore block the required aggregate.
The repository merge helper still requires literal `SUCCESS` from `pytest`,
`frontend`, `frontend-e2e`, and `gitleaks-history` on the exact PR head. It rejects
missing contexts, arbitrary `SKIPPED` checks, API errors, and moved heads.
Skipped-area regressions surface in the promotion run (`nightly-failure` issue); check it before trusting `main`.

The `pytest-quality` job's docs-sync step, on pull requests only, runs `scripts/docs_sync.py check --range` over the PR's base/head SHAs — the docs-sync gate ([contributing § Docs in sync](contributing.md#docs-in-sync)). It needs the job's `actions/checkout` at `fetch-depth: 0` (the merge base and commit trailers, not just the head commit). Run the same check locally with `make docs-sync` before opening a PR; the `docs-sync` pre-commit hook runs it on staged files but only warns.

The `pytest-shard` jobs also run `actions/setup-node`, so Python tests that invoke Node have the runtime available in CI.

The AAF exporter suite runs on the FFmpeg-backed `pytest-shard` job with the
`aaf` extra; shard 1 builds pinned official LibAAF v1 and runs `tests/test_aaf_export.py` with its independent reader. `pytest-quality` omits it because that job has no pinned FFmpeg pair.

The experimental SESX exporter tests also run on the FFmpeg-backed `pytest-shard` job. Shard 1 builds the MIT converter pinned at `18119aba6fe3ea7c9b6528a160cb3d2cc7c8c300`, installs its `rpp==0.5` parser dependency, and runs `tests/test_sesx_export.py` with the independent reader. This validates XML-to-REAPER interpretation and relocated media paths, not native Audition compatibility. The same shard runs `tests/test_daw_export_semantics.py` with both independent readers. It compares one generated saved-project fixture across REAPER, AAF and SESX after relocating the packages and hiding the source project. The shared expected clip table is in `tests/daw_export_fixture.py`; format-specific lane names and sample clocks are asserted at each reader boundary.

The path-filtered `.github/workflows/release-wheel.yml` builds the web assets, then the sdist and wheel. It requires exactly one `.whl` in `dist/` before installing it into a clean venv and passing the same path to `scripts/check_wheel_web_build.py --podcast`. The pull-request and push filters include the packaged CLI, MCP, GUI, extensions and relay sources. Changes under `contracts/` and `.agents/defaults/` also trigger this workflow because those directories are force-included in the wheel as `podcast_mcp/contracts` and `podcast_mcp/defaults`. It fails unless the wheel ships `index.html` plus every file it references, the installed package loads its contracts and its default YAMLs (an install without them reads an empty pipeline config), and the installed `podcast gui` serves that `index.html` at `/`. It also asserts the FOSS boundary on the built wheel: no `podcast_online*` entries, exactly `collaboration` under `podcast_mcp.extensions` in `entry_points.txt`, and the three `podcast_relay/static` files; with `--podcast`, the installed package still starts the CLI, registers the MCP tools and builds the GUI app with `podcast_online` blocked in `sys.modules`. The source archive excludes installed frontend dependencies, including hardlinked files under `gui/web/node_modules`. CI inspects archive members and rejects generated dependency trees or hardlinks. `tests/test_wheel_web_build.py` covers the build hook in the ordinary `pytest` job without npm ([setup.md § Web build in wheels](setup.md#web-build-in-wheels)).

The `extras-import` workflow (on `pyproject.toml` changes, `workflow_dispatch`, and a weekly schedule) installs every optional extra into a fresh venv without `uv.lock` and imports its modules (`tests/test_extras_import.py`, marker `extras_install`, enabled by `PODCAST_CHECK_EXTRAS=1`). The locked suite cannot see an upstream release that breaks `pip install "podcast-mcp[extra]"`; the weekly run does. The main `pytest` job skips it because the env var is unset ([setup.md § Pip extras](setup.md#pip-extras)).

### CI dependency downloads

The `pytest-shard` and browser matrix jobs acquire the catalog-pinned prebuilt pair
through `.github/actions/setup-ffmpeg`. Sidecar builds use the same importer.
Ordinary consumer workflows have no source producer or compiler setup. The
production target catalog pins each hosted archive and original producer manifest.

Tests cover digest failure before archive opening or execution, unsafe members,
closed inventories, wrong targets, mixed pairs, source-pin and configure-input
mismatches, repair, caught Ctrl-C and publication failures, retained previous
bytes after failed restoration, restart recovery on either side of publication,
unsafe recovery roots, explicit archive admission before recovery mutation,
malformed signing receipts before execution, and signed-byte identity. Importer
tests inject failures and model completed rename states with fixture bytes.
The canonical native proof checks executable architecture, system-only linkage, exact 9.0.2,
codec encode/decode, resampling, loudness filters and PNG waveform rendering.
Windows import inspection reads PE headers with the standard library and media
children use only `SYSTEMROOT`'s `System32` directory on PATH.

Native desktop jobs execute the acquired pair on Ubuntu 22.04 x64, Intel macOS,
Apple Silicon macOS and Windows x64. A separate Ubuntu 24.04 job executes the
identical transferred Linux payload. Local native checks supplement those jobs. Load-command minimum-OS checks are separate evidence from execution on the
oldest supported OS. Source compilation is dependency production only.

Python jobs retain pip download caches where configured. Every locked installer
caller also caches uv package content by OS, architecture, Python minor, uv version, selection,
`pyproject.toml`, and `uv.lock`. Default callers of `.github/actions/install-locked-python`
export requested extras with `uv export --locked`, install those exact pins
into the captured interpreter with bytecode compilation, then install the editable project under the locked build constraints.
Only `frontend-suite` selects the locked `frontend-exporters` group, checks its closure, and skips editable installation. Cache hits skip no checks.
See [locked Python installation](testing-ci.md#locked-python-installation) and [private temporary storage](testing-ci.md#temporary-storage) for pytest, browser, and extras jobs.
Virtual environments and installed Node packages are not cached. Browser jobs run in
the Playwright container image that matches the locked Playwright version and install
no browser at run time; see [browser installation](testing-ci.md#browser-installation).

Run the archive boundary and workflow checks with
`.venv/bin/python -m pytest -q --no-cov tests/test_ffmpeg_payload.py tests/test_build_ffmpeg.py tests/test_build_sidecar.py tests/test_ci_dependency_cache.py tests/test_ci_browser_install.py tests/test_release_desktop_workflows.py tests/test_desktop_scripts_lib.py tests/test_desktop_pack_scripts.py tests/test_updater_signing_scripts.py tests/test_browser_acceptance_matrix.py tests/test_ci_plan.py`.

### FFmpeg release acceptance

Run the FFmpeg resolver and media acceptance suites against the pair selected by
the product resolver:

```bash
.venv/bin/python scripts/verify_ffmpeg_baseline.py \
  --out-dir .audit/ffmpeg-baseline \
  --expected-version 9.0.2
```

The runner records the commands, resolved paths, canonical targets, and release
strings for both executables. Tests run with the inspected pair through child
environment overrides. It writes `ffmpeg-baseline.json` and
`media-acceptance.junit.xml` and the child's `pytest.log` under the caller's
output directory. The child ignores ambient `PYTEST_ADDOPTS` selection filters.
Any failed
test, skipped or deselected test, empty/missing/malformed JUnit evidence, or
guarded release mismatch fails the run. Omit
`--expected-version` to record another installed pair without a release guard.
Pass `--ffmpeg` and `--ffprobe` only when you need explicit command overrides.
Required Python and browser jobs use the shared pinned prebuilt pair. Native
payload jobs acquire and execute it on Ubuntu 22.04 x64, Intel and Apple Silicon
macOS and Windows x64; Ubuntu 24.04 executes the Linux artifact. Cross-platform resolver tests
control executable version evidence while keeping native path semantics.
Resolver tests alone do not establish media capability or installer acceptance.
The release and security policy is in
[setup.md](setup.md#ffmpeg-version-and-pair-policy).

## Fast inner loop

### Real microphone bleed fixtures

`tests/fixtures/lab_bleed/` contains short lossless clips from real lab
microphones. Each clip includes 50 ms of source context around its reviewed
interval so tests can observe actual audio on both sides of the mute. The
fixture manifest pins source revision and original M4A hashes,
source and reviewed timeline intervals, literal owner listening labels,
ownership uncertainty, reviewed mute intent, native format, and file plus decoded
PCM seals. The repository owner authorized publishing these short clips as
ShareCut Studio fixtures. This statement does not invent a license for the
source recordings. Full recordings and episode project JSON are excluded.

The cases preserve the owner's wording and corrections. The sounds initially
noted as a possible Caleb inhale were later corrected as non-verbal sounds not
worth keeping, with explicit intent to remove them. That case is not a breath
positive. The noisy case is manual intent to mute unwanted receiving noise, not
proof of a foreign speaker. No case gives a numeric breath onset label.

The generator requires an explicit lab checkout and verifies its revision and
original file hashes. It fully decodes originals before slicing native sample
frames, then verifies each FLAC by decoding it to PCM. Use `--verify-dir` to
compare regenerated samples with committed fixtures. PCM comparison is the
stable regeneration check; FLAC bytes may differ by encoder version. An
optional historical audition directory can independently verify selected
intervals, but ordinary tests use only committed clips and never download the
lab recording. See the fixture [README](../tests/fixtures/lab_bleed/README.md)
for commands and provenance.

`tests/test_lab_bleed_fixtures.py` verifies each clip's file and decoded PCM
seals, stereo 48 kHz frame count, and nonzero content. It parameterizes the
manually reviewed mute cases through pending proposal and host approval. It
checks silence in the candidate interior, 5 ms edge fades, unchanged audio
outside the reviewed interval, unchanged peer tracks and raw fixture files, and
an unchanged direct-Caleb mixed-speech control. These cases establish reviewed
audio behavior. They do not claim automatic speaker attribution or resolve
conservative stereo detection, which remains open in issue #945.

### Real lab tighten fixtures

`tests/fixtures/lab_tighten/` holds two 25-second, three-track windows from the
same pinned lab recording. Each window is an openable v2 project with lossless
FLAC tracks and the lab's seeded ASR words shifted to clip time.
`lana_uh_cluster` (source 1108 to 1133 s) holds Lana's dense "Uh" cluster.
`caleb_um_pause` (source 608 to 633 s) holds Caleb's `Um.` and long solo pauses.
The owner authorized publishing these clips as fixtures. Filler, backchannel
and pause labels come from the faster-whisper `base` seed, labelled `asr_seed`.
An ASR `Uh` followed by a `-huh` token is a backchannel, not a filler. The
owner listened to some clips on 2026-10-05, and `OWNER_VERDICTS` in the
manifest holds those keep and cut verdicts apart from the regenerated labels.
Unheard labels stay ASR-only. The manifest pins revision, M4A and ASR hashes,
labels, and FLAC plus decoded PCM seals. The generator shares
`tests/fixtures/lab_clips.py` with `lab_bleed`. See the fixture
[README](../tests/fixtures/lab_tighten/README.md) for commands, the verdicts,
and the known ASR errors.

`tests/test_lab_tighten_fixtures.py` checks the seals, schema validity, window
transcripts, and each filler and backchannel label's level on its own track. It
then runs the Find hits pipeline step at medium intensity on a copy and checks
the hits against the owner verdicts. A `cut` pause verdict must get a pause hit,
and that test passes. No hit may overlap a kept uh-huh acknowledgment, which
also passes. A `cut` filler verdict must get a filler hit: the `Um.` passes
since padded filler cuts skip the splice checks (calebn/sharecut-studio#978).

The audio-audit cache regression tests use deterministic decoder-call counts
and numerical equality, not a wall-clock ratio. One test invokes the production
`compute_word_audibility_map` path and asserts that its processed stem is decoded
once with no per-word window decodes. Machine load and filesystem state make
sub-millisecond timing thresholds flaky even when cache behavior is correct;
call accounting verifies its reuse contract directly.

The multi-file LRU-ordering eviction tests in `tests/test_play.py` pin each
WAV's last-use age through the `services/document/play_cache.py` `_cache_last_used` seam
(`_pin_cache_last_used`) instead of back-dating files with `os.utime`. On
relatime-style filesystems any external reader (Spotlight, backup or sync
agents) can reset a freshly written file's atime between the test's `utime` and
the eviction scan, which made the LRU assertions flaky (#735). The lease-refresh
tests (`test_play_serves_cached_wav_and_refreshes_its_retention`,
`test_play_cache_eviction_waits_for_concurrent_serve`) still back-date with
`os.utime` on purpose: they assert that serving renews the real atime lease, and
an external reader can only make atime more recent, which does not flip them.

During development, skip coverage and the e2e/slow tiers for the quickest feedback:

```bash
make test-fast   # pytest -n auto --no-cov -m "not e2e and not slow"
```

This runs the unit suite (~900 tests) in ~25 s. It does **not** enforce the coverage gate. Run focused tests while developing, or use the optional `make test` / `make ci` mirrors when you want local coverage or end-to-end feedback; GitHub Actions is the required gate for a pull request. Excluding the e2e/slow tiers drops coverage below 95%, which is why they stay in the GitHub-gated run.

To debug a single test without xdist overhead (so `-s` and `pdb` behave), invoke pytest directly without `-n`:

```bash
.venv/bin/pytest tests/test_edits.py::test_name --no-cov -s
```

## Host config isolation

`tests/conftest.py` autouse fixtures keep the suite independent of the developer machine:

- `PODCAST_MCP_PIPELINE_DEFAULTS` → repo `.agents/defaults/pipeline.yaml`
- S3-compatible object storage (`PODCAST_OBJECT_STORE_*` and `~/.config/podcast_mcp/relay.yaml`) → fresh per-test YAML outside `tmp_path`, under a private worker/session parent, so review-share `/audio` serves local `mix.mp3` instead of redirecting to object storage. See [fixture allocation](testing-ci.md#object-store-fixture-allocation)
- `PODCAST_SHARE_REGISTRY` → per-test `tmp_path/share_registry.sqlite` (`_isolate_share_registry`, singleton reset before/after). Do not re-`setenv` it in tests unless the test needs a specific path (verbatim-override / two-registry cases)
- `PODCAST_RELAY_CONFIG` → `tmp_path/relay.yaml` and `PODCAST_RELAY_HOST_ID` unset (`_isolate_relay_config`), so the persisted relay `host_id` never lands in the developer's home
- Process-wide `lru_cache` answers that a patch can poison (Silero availability, the asset manifest path, mocked media probes) are cleared before and after every test (`_isolate_process_caches`). Without it, a test that patches `vad_silero.is_available` to `False` left `get_shared_vad()` returning `None` for the rest of its xdist worker (#1123). `tests/process_caches.py` lists every cache under `src/` (an `lru_cache` function or a module-level `util.bounded_cache.BoundedCache`) as `ISOLATED` (cleared) or `SHARED` (keyed by every input it reads, so a stale entry is harmless and clearing would only cost recompute); `tests/test_process_caches.py` fails when a new cache is in neither list. Classify a new cache in the same change

The `raising_stop_tasks` fixture makes `GuestWsConnection.stop_tasks` run its real teardown and then raise, for guest WebSocket cleanup tests. `removed_session_clients` spies on `SessionSyncService.remove_client` and returns the removed client ids in call order.

The `published_share` factory fixture builds a premix-backed review version and
share from `minimal_project`. It reloads the project after publishing before
minting the share. `test_review_versions.py` directly checks persisted version
metadata and active selection after publishing and switching versions, and that publishing refuses a stale premix or an out-of-date master. It also
checks both premix and mastered sources: frozen WAV bytes and SHA-256 match the
source, and the saved MP3 decodes fully with FFmpeg. Pass `capabilities=[]` to
test the default capability fallback, or leave it unset for all capabilities.
`test_review_versions.py` fault-injects MP3 export and persistence failures, no-replace
promotion collisions, staging identity failures, post-promotion media changes, and failed cleanup. Its direct cleanup
cases cover replacement before and during quarantine, descriptor failures, missing
directories, and a retained quarantine when removal fails. The stale quarantine sweep
requires a trusted ownership marker and identity; stale stages are also recovered.
The sweep streams O(N) entries with O(32) candidate memory, prioritizes the oldest
eligible media, and deletes at most 32 outside both project locks. An active stage lease
blocks recovery even when its directory mtime is old. Publication tests also verify
private stage mode, no-follow output creation, root permissions, and a slow WAV hash
while another process holds the commit lock.
The stage API test also requires the ownership callback before any media or lease is
created, so a direct caller cannot leave an unreachable active stage.
Subprocess tests race promotion and quarantine against an independent writer. Sweep tests
keep fresh and symlinked entries, enforce the 32-entry cap, and retarget an ancestor
symlink during root-relative quarantine creation. An identity-read failure retains only
a private stage.
Unsupported descriptor platforms fail closed before public promotion; `resolve_source_mix` runs
before that platform check, so a missing or stale mix reports its own portable error even when
`_SAFE_FAILED_CLEANUP_SUPPORTED` is `False` (`test_publish_reports_a_missing_mix_before_the_platform_refusal`).
`tests/review_platform.py` holds the shared `requires_safe_cleanup` / `requires_safe_failed_cleanup`
skip markers so `test_review_versions.py`, `test_project_commit_lock.py`, and the
publication-dependent cases in `test_share_registry.py` skip the same
staging/quarantine/publication tests together on a platform without safe, descriptor-relative
directory operations (Windows); an autouse fixture defined once there (`unmarked_tests_run_as_unsupported_platform`, imported by name into all three modules)
forces both flags off for any test without one of those markers, so a test that stages media without
`requires_safe_failed_cleanup` fails on POSIX too, not only on the Windows job (the fixture patches only the pytest process, so a spawned child that stages media still needs the marker);
`tests/test_share_registry.py` imports the same fixture and marks only its 11 tests
whose setup publishes review media (14 cases including parameters), so its direct
SQLite registry coverage remains active on Windows;
`test_review_publication_support_matches_the_ci_platform` guards
that those flags are `True` on POSIX and `False` on Windows, so CI cannot silently start skipping
them everywhere.

[SQLite retry diagnostics](testing-ci.md#sqlite-registry-failure-diagnostics) explain child tracebacks and parent queue timeouts.

Tests that need object storage mock `load_object_store_config` / `ObjectStoreClient` explicitly (see `tests/test_review_media_object_store.py`).

`test_review_versions.py` / `test_review_share.py` cover review-media path containment (`..`, absolute, and symlink escapes; guest routes and host `/api/audio?kind=review` return 400), and `tests/test_workspace_paths.py` covers `resolve_within`.

Playwright E2E launches also scrub relay and object-store deployment settings.
Registry and identity SQLite files live beside the existing invocation cleanup
manifest in its private directory. `runE2e` supplies both paths to Playwright;
the Playwright config validates that owned manifest before either fixture helper
can copy a project, change fixture environment variables, or write the live
workspace stamp. This also protects direct Playwright commands such as `--list`,
which do not pass through `runE2e`. The config and GUI launcher derive child
environment paths from the same manifest. Direct fixture-helper callers may still
use a missing manifest and clean up their returned copy locally; the wrapper owns
registered fixture cleanup after confirmed process shutdown, and retains state
when shutdown is unconfirmed.

`make ux-demo-screens` uses the same npm wrapper and copies the existing demo
fixture, including a supplied `UX_DEMO_PROJECT`, before changing review state.
The GUI launcher renders the copied preview and seeds guest shares in that
invocation's registry before startup.
Its token JSON stays in the manifest directory. `UX_DEMO_SCREENS_DIR` selects an
alternative screenshot output directory; the default remains `ux/assets/screens`.
The target does not rebuild or restore a caller's fixture. Run `make ux-demo`
separately when the showcase fixture needs rebuilding.

The E2E server receives an invocation-local, nonexistent `PODCAST_RELAY_CONFIG`; all
`PODCAST_RELAY_*` deployment settings and `PODCAST_OBJECT_STORE_*` values are
removed. Developer credentials and network storage therefore cannot affect browser
tests. A fixture that deliberately needs relay configuration must provide it within
the test harness; E2E does not inherit relay configuration. Share/record scenarios
each receive a disposable relocated fixture because their rooms and roster state
are stored beside the project. Before each callback, the harness opens that project
through loopback-only `POST /api/project/open`, then restores the suite project. It
never switches or restores to the committed `aligned_dialogue` fixture; the switch
helpers throw instead. The
`npm run test:e2e` atomically records each fixture, leases a loopback port across
processes, and deletes registered fixtures only after Playwright has terminated
its web server. It forwards `SIGINT`/`SIGTERM` to the process tree and uses a
five-second `SIGKILL` fallback. Detached descendant process groups are tracked
through forced shutdown, and the wrapper retains the fixtures and port lease if
it cannot confirm that the whole tree exited; direct helper use still removes
fixtures immediately. Project-switch requests use `http.request` with
`agent: false` to open a fresh loopback connection instead of reusing an idle
socket after a long serial suite; a socket-level regression checks this path.
This addresses the likely stale-keep-alive path for intermittent resets without
retrying a switch.
Transport failures include the nested underlying error instead of being reported
as timeouts.
Guest-share presence tests also await the lazy proxy-manifest response before
closing their browser contexts, so a server render cannot outlive the workspace
it reads; an HTTP 200 empty manifest counts as
a response. Those tests
also await host-page `networkidle` after shell hydration before creating a share,
which lets lazy host `/api/audio` stem requests settle; open WebSockets do not
block that Playwright quiescence gate.
Presence, overlay, and recording multi-page browser scenarios use the shared
`withBrowserPages` lifecycle helper (with `withTwoBrowserPages` retained as a
two-page convenience wrapper). It closes every context created during setup,
including partial context/page failures, and preserves the original setup or
scenario failure if cleanup also fails. Shared guest/host navigation helpers
observe proxy-manifest and navigation promises together, so a failed
navigation cannot leave an unhandled manifest wait behind; guest setup still
requires HTTP 200 and host setup still waits for `networkidle`.

## Adding features

1. Add or extend tests under `tests/` alongside your change.
2. Run focused tests while developing; GitHub Actions runs the required checks after you push or open a PR, and the full suite on promotion dispatch ([§ Which jobs a run needs](#which-jobs-a-run-needs)).
3. If you add a new module, include at least:
   - Happy-path test
   - One edge or error case where practical

## Browser test scope and runtime

Use the lowest test layer that can catch the defect. Keep a few complete user
journeys and focused browser regressions; do not repeat every component state
through a live GUI server. This follows the [test pyramid](https://martinfowler.com/bliki/TestPyramid.html)
and [Playwright guidance](https://playwright.dev/docs/best-practices) to test
observable behavior with isolated state and web-first assertions.

| Test layer | Owns | Examples |
| --- | --- | --- |
| Python domain/services and API tests | Edit math, authorization, validation, history, file persistence, pipeline contracts | A rejected command leaves state intact; undo restores an edit |
| Vitest components, hooks and adapters | Rendering, form validation, state transitions, error recovery and request payloads | A blocked alignment request can be turned off; a refine waiver offers retry without approving |
| Playwright browser regressions | Behavior requiring browser layout, native input, media, storage or network integration | Clipped dialogs, native keyboard routing, waveform pixels, microphone/OPFS recovery, IndexedDB replay and WebSocket reconnect |
| Playwright core journeys | A small set of complete outcomes across real services | Capture/upload/landing, transcript correction and undo, review-share playback, non-silent export |

CSS paint, hit testing, viewport geometry and full-page axe checks stay in
Playwright because jsdom cannot prove them. Keep Chromium/WebKit coverage for
engine-sensitive behavior in `e2e-compat/`; do not multiply every component case
across engines. Live ASR and model downloads remain in their separate slow tiers.

Vitest also scans production source for supported local render-time calls to
`useStableCallback`. In-memory mutations prove detection at every current
declaration. Runtime tests preserve committed callbacks through bailouts and
suspended transitions. This is bounded test-time enforcement; it adds no runtime
guard. Coverage and syntax limits live in the [frontend testing contract](../gui/web/README.md#testing).

Before adding a browser test, name the browser or integration seam it protects.
When its API responses are mocked and it only checks component state or a payload,
prefer Vitest. Before removing a case, identify the test that owns its meaningful
assertions and add any missing assertions there in the same change. A button
presence check cannot prove drag/reorder behavior. Avoid adding that check as an
independent browser scenario when component tests already cover the control.

Use one comprehensive browser matrix for a shared layout contract; add focused
cases for distinct banners, roles or breakpoints only where those change the
layout. Keep tests independent. Combine related assertions within one journey
when they share setup, but do not make one test depend on another test's state.
Use observable readiness rather than fixed sleeps, except when elapsed time is
the behavior under test, such as a disconnect grace period or long press.

### Appearance grids

A grid crosses layout cells (viewport, orientation, root text size) with an
appearance (theme, reduced motion). Each added axis multiplies the browser time
of every run, so a grid keeps only the boundary cells:

- **Theme.** The theme files in `gui/web/src/styles/theme/` define only
  `--color-*` and shadow tokens, and no partial selects on `data-theme`, so a
  theme cannot change a hit test, a rectangle, a focus paint area or an
  overflow. A geometry check runs once per layout cell and takes its theme from
  `withAppearance` in `gui/web/e2e/theme.ts`, which gives two cells both themes
  and both motion settings and four cells every pairing. A check that reads
  color (axe contrast, a computed color) loops over the themes inside one cell
  and keeps the loop on one screen.
- **Root text size.** 16 px and 32 px, the smallest and largest. A size between
  them earns a cell only when a `rem` query separates it from both.
- **Viewport.** The smallest and largest cell of each band that the media and
  container queries in `src/styles` draw. A cell inside a band whose smaller and
  larger neighbours are kept runs the same CSS branch and is dropped.
- **Reduced motion.** A layout check needs one cell per setting at most. A check
  of the motion itself (transition duration, animation count) owns its pair.

To add a cell, name the CSS branch or query band it reaches that no kept cell
does. A new `for` loop over a theme, motion or text-size list, written
inline or as a named constant, or bound to a variable named for one of those
axes, fails `gui/web/e2e/gridBoundary.test.ts` unless the loop is the subject
of the check and the file, its loop count and the reason are listed there. Theme and axe checks for the
shared `ui/` primitives belong in Vitest (`expectNoA11yViolations`), not in a
browser grid.

### Reachability sweep

`gui/web/e2e-compat/reachability-sweep.spec.ts` is the one place that measures
whether a finger can use the touch surfaces. At the shell boundaries (360, 390,
767, 768, 820, 1194, 1195 wide, a phone held sideways and an iPad held sideways)
and at 16 px and 32 px root text it asserts, for every interactive control in
the shell chrome, the track sheet or inspector, the clip sheet or inspector, the
Range fields and Listen, that the control

- is at least 44 CSS px, measured as its layout box (`offsetWidth` and
  `offsetHeight`, or the label of a checkbox) so a transition or transform
  cannot shrink it (#1418);
- sits inside the visual viewport once scrolled to the middle of its scroller;
- is not under another element, a scrim included, and does not spill out of the
  region that holds it.
At phone widths nothing but the Timeline scrolls sideways either.
It also holds the editing rail to one row (#1347) and sweeps the Transcript and
Prepare stage whole at every size and text scale, the Find and replace row
included (#1433, #1445), and, on the tablet and desktop shells, the Review queue composer with a comment typed so its action items and track picks show (phones comment from Listen, swept above). A fourth test seeds
a copy of the fixture whose first track has a volume envelope and an effect chain, so
the track surface shows the effect on/off switches and its first point opens in the Inspector with its
Time and Level fields. A control inside a closed `<details>` is not measured until it opens.
The sheet's hidden detent range is the keyboard route to the sheet height; a finger drags or taps the grip. Page zoom is not that 32 px root:
Safari Aa 200% shrinks the layout or visual viewport while rem stays 16 px, which
the sweep never opens. The compact transport and Listen timer case (`phone-transport-zoom.spec.ts`, 197×329 and 430×932 at a 32 px root) was deleted with the transport bar and Listen hero (#2292); the stage frame's phone chrome is measured through `gui/web/e2e/compactChromeFixture.ts`. A WebKit case checks browser layout at that width; it does not reproduce native
Safari's select painting or stand for a physical iPhone. `gui/web/e2e/reachability.ts` is the measuring helper. It
leaves out only the canvas dense targets (fade corners, trim handles, clip
bodies, the ruler, the deselect strip, the track row's open overlay), which meet
the floor through the dense-target pattern, the track grip, which has Move
track up and down in the track sheet, the inline transcript words
(#1602; the speaker and timestamp buttons keep their 44 px targets), and the Stage bar badges, whose floor the header's fixed height
waives by decision. Findings outside the swept surfaces are lines on
#1445's Ledger. A new control that fails the sweep is
fixed, or its class is named in that list with the equivalent control that
replaces it. The selection surfaces themselves are covered at the unit level by
`gui/web/src/stage/edit/selectionSurface.test.tsx`, which renders every selection
kind on the phone, tablet and desktop shells and asserts a non-empty body, its
actions in the one place the shell offers them, and no range control behind a
sheet's scrim.

Comment pins use the approved dense-target size exception through
`ReachScan.sizeExempt`. Its selectors match the interactive element itself,
so a pin's child controls still hold the 44 px floor. Pins remain subject to
viewport, containment, and midpoint hit-test checks. Existing `dense` selectors
retain their whole-target exclusion. `gui/web/e2e/reachability.test.ts` executes
the scanner callback with explicit jsdom geometry to check these rules. Browser
runs prove the layout and the clip midpoint tap's exact `Clip` selection.
A marker on the lane (`.sys-marker-hit`) is one marker row tall, so the
exemption covers its height only. Chapter text leaves room for point-pin targets.
Beside a stack chip, pin reach uses the chip's measured button and allocated
input bounds; other neighbours share half the gap. Where the neighbours leave room, the spec checks 14 px reach per side and an effective width of at least 44 px.
`gui/web/e2e/comment-pins-touch.spec.ts` proves the lane
keeps its height, that a tap beside a pin picks it, a tap on a clip under the
lane never does, and the `+N` chip's list picks each pin folded into it (#1742).

The compatibility matrix's offline comment replay and socket reconnect tests
each use a private project through `withShareableProject`. Queue accounting
and both reconnect pages use that project's path. Each producer compares the
suite project's persisted `review.comments` before and after restoration.
The replay identity, queue drain, rendered comments, and socket delivery
assertions run inside the private project. The sweep still uses the suite
project, so unexpected persisted comments remain observable.

Both browser suites currently run serially against shared live project state.
Do not raise `workers` or enable `fullyParallel` until each worker owns its GUI
server, project, share registry and output directory. Retries are failure
recovery, not a runtime optimization. Both suites retry a failed test once in
CI, so one flake does not force a job rerun.

On a pull request CI runs the `main-smoke` job (the critical-path specs named in
`SMOKE_SPECS`), plus the chromium `compat-ui` reachability sweep for a UI path (`UI_PATHS`). On promotion dispatch and `workflow_dispatch` it runs the main suite as `main-<i>of<n>` shards
(each `npm run test:e2e -- e2e/<spec> e2e/<spec> ...` with its
specs from `gui/web/e2e/shard-plan.json`) and the
compatibility suite as two complete engine jobs (`compat-chromium`,
`compat-webkit`, each `npm run test:e2e:compat -- --project=<engine>`), and a `video-upload` job (`npm run test:e2e:video-upload`). On a
release-please pull request it runs every WebKit compat spec in three shards
(`compat-webkit-1of3` through `compat-webkit-3of3`, each
`--project=webkit --shard=i/3`) and no Chromium compat. All of them run
concurrently in separate `frontend-e2e-suites` matrix jobs, and
`scripts/ci_plan.py` builds the list (see
[§ Which jobs a run needs](#which-jobs-a-run-needs)). Each runner owns its checkout,
server, project and artifacts, so the serial-within-one-server assumption above
holds inside every shard. The main shards are not `--shard=i/n` (which deals spec
files out by test count, not duration) but the spec lists in the checked-in
`gui/web/e2e/shard-plan.json`, balanced by recorded seconds; see
[E2E shard plan](testing-ci.md#e2e-shard-plan). Specs must not depend on state left by
another spec: which specs share a shard changes with the plan.

Each compatibility job runs its selected inventory with one worker and one retry in CI.
WebKit retains every spec and compat Studio axe assertion. Main and reading scans remain enabled.
Compat Chromium omits only comment-undo and transcript-wordbar with guarded exact main owners.
Retained scenarios keep all non-axe assertions. See [the ownership map](testing-ci.md#browser-acceptance-matrix). Its timeout is configured in
`.github/workflows/test.yml`.
`tests/test_browser_acceptance_matrix.py` rejects missing,
duplicate or filtered engine selections, checks their disjoint coverage, and
checks that the release PR shards cover the whole WebKit project.

The required `frontend-e2e` check waits for every matrix job. It fails for any
failed or cancelled one, for a skipped one the plan did not skip, and whenever
the `changes` job did not succeed. `fail-fast: true` cancels the other suites
once one fails, because a rerun repeats the whole set anyway. Local wrappers
still run sequentially within one checkout.

### Browser result publication

CI prints failing test names and errors to the job log and uploads
`playwright-reports-<name>` (raw JSON, every run) and
`playwright-test-results-<name>` (traces, screenshots, `error-context.md` of failed
attempts, every run). Download them all with `gh run download <run-id> --pattern 'playwright-*'`,
or from a cloud session see
[Fetching diagnostics from a cloud session](testing-ci.md#fetching-diagnostics-from-a-cloud-session).
Sum durations per spec file across shard reports to find slow specs. Compare
successful runs at the same test scope, and separate browser execution from
dependency install and server/build setup. A local timing run can use
`PLAYWRIGHT_JSON_OUTPUT_FILE=/tmp/main.json npm run test:e2e -- --reporter=json`,
and the `command` of an `e2e-matrix` entry from
`python3 scripts/ci_plan.py plan --event workflow_dispatch` reproduces one CI shard.

## What to test where

| Area | Test file |
|------|-----------|
| Models / project I/O | `test_models.py` |
| Filler / tighten edits | `test_edits.py`, `test_tighten.py` |
| Golden-ear A/B harness | `test_golden_ear_harness.py` (`scripts/golden_ear_harness.py`, `make golden-ear ARGS=…`; rollups require valid preference and leftover-consonant responses) covers real history-bearing scratch relocation and source refine evidence validation. `test_retake_census.py` covers the [opt-in owner retake census](filler-cut-quality.md#retake-semantic-census-opt-in-4457), strict ratings, unrendered candidates and the full denominator. |
| FFmpeg engine | `test_ffmpeg_engine.py` (requires `ffmpeg` on PATH); the engine is the `engines/ffmpeg/` package, which `test_ffmpeg_argv_engine_only.py` exempts as a whole, `test_ffmpeg_patch_targets.py` ratchets the patch targets tests use (the process seam `run`, `popen`, `resolve_ffmpeg`, `resolve_ffmpeg_pair` and `_run_cancellable` lives in `engines/ffmpeg/runtime.py`, so tests patch `podcast_mcp.engines.ffmpeg.runtime.<name>`, and the package reads each through `runtime.<name>`; `encode_flac_f32`, `export_audio`, `export_mp3` and `extract_segment` live in `engines/ffmpeg/encode.py` as `EncodeMixin`, and `join_audio_parts`, `concat_with_gap`, `pad_end_silence`, `apply_gain`, `silence`, `mix_tracks`, `mix_peak_db` and `peak_trim_db` live in `engines/ffmpeg/mix.py` as `MixMixin`, both typed against the `TYPE_CHECKING`-only `FFmpegSelf` protocol in `engines/ffmpeg/host.py`, so a test patches them on `FFmpegEngine`; `render_spectrogram`, `render_showwavespic`, `render_stacked_showwavespic`, `annotate_time_marks` and `supports_encode` live in `engines/ffmpeg/diagnostics.py` as `DiagnosticsMixin`, and `_drawtext_font` is patched as `podcast_mcp.engines.ffmpeg.diagnostics._drawtext_font`; `loudnorm_input_stats`, `measure_loudness_full`, `measure_loudness_screen`, `master_loudness`, `measure_loudness_blocks`, `measure_loudness`, `_limit_to_target` and `_render_af` live in `engines/ffmpeg/loudness.py` as `LoudnessMixin`, with `_loudnorm_json`, `_EBUR128_BLOCK_RE` and `ebur128_summary_text`, and `filter_log_text` and `decoded_no_frames` live in `engines/ffmpeg/filter_log.py`; `audio_start_sec`, `probe`, `_first_decoded_pts` and `_scan_audio_extent` live in `engines/ffmpeg/probe.py` as `ProbeMixin`, with `AudioProbe`, `LateMpegAudioError` and the packet-scan extent helpers, and tests patch `_PACKET_SCAN_TIMEOUT_SEC`, `_read_audio_extent` and `file_revision` as `podcast_mcp.engines.ffmpeg.probe.<name>`; `decode_full_f32`, `stream_pcm_f32`, `stream_mono_f32`, `decode_window_f32`, `_pcm_f32_argv` and `_read_pcm_f32` live in `engines/ffmpeg/decode.py` as `DecodeMixin`, with the `PCM_*` constants, and `_UNTRUSTED_PROTOCOLS` lives in `engines/ffmpeg/runtime.py`; `build_track_filter`, `_volume_expression`, `_fade_chain`, `_mute_chain`, `render_timeline`, `_mix_fills`, `filter_audio` and `generate_tone` live in `engines/ffmpeg/render.py` as `RenderMixin`, with `render_timeline`'s filtergraph construction in `engines/ffmpeg/render_graph.py` and the pure expression helpers (`mute_gain_expression`, `automatic_gain_expression`, `_delay_filter`, `_effect_filter`, `MIX_SEMANTICS_REV` and `MASTER_SEMANTICS_REV`) in the leaf `engines/ffmpeg/render_filters.py`, which the package re-exports for its importers, and tests patch `negotiated_rates` and `spawn_or_too_long` as `podcast_mcp.engines.ffmpeg.render.<name>`; `PCM_STDERR_TAIL_BYTES` stays in `engines/ffmpeg/runtime.py`, and `render_dialogue_track`, `_run_with_progress`, `astats`, `resample_streams` and the `check_*` methods stay in the package facade), and `scripts/ffmpeg_argv_golden.py` records and `--compare`s argv for a pure move |
| Architecture, media facade and context boundaries | `test_media_facade.py`, `test_service_boundaries.py` (all five architecture assertions use one uncached real-tree scan; an independent patched-root scan checks isolation); focused behavior in `test_bounce.py`, `test_services_ingest.py`, `test_media_store.py`, `test_proxy_media.py`, `test_review_media_object_store.py`, `test_services.py`, and `test_waveform_service.py` |
| Audition context / audio reasoning eval | `test_audition_context.py`, `test_audition_context_eval.py` (defect injection; `scripts/eval_audition_context.py`) |
| Transcript merge | `test_transcribe.py` |
| Pipeline steps / runner | `test_pipeline.py`, `test_pipeline_steps.py`, `test_runner.py` |
| CLI | `test_cli.py` |
| MCP tool handlers | `test_mcp_tools.py` |
| Config / defaults | `test_config.py`; `test_pipeline_config.py` asserts every `ParamField.default` equals `.agents/defaults/pipeline.yaml`, and that the align module constants match it |
| History / undo-redo | `test_history.py` |
| Source↔timeline mapping | `test_session_timeline.py`, `test_timebase_regression.py`, `test_pause_trim_geometry.py` |
| Native sample grid (raw projection, placed playback and the peer guard keep the same samples) | `test_native_sample_grid.py` |
| Timebase architecture guards / conformance | `test_timebase_guards.py`, `test_time_conformance.py` |
| Agent ↔ DAW session sync | `test_session_sync.py`, `test_gui_api.py` (session endpoints) |
| Document-command contract (schema + boundary rejects) | `test_document_command_payloads.py`, `test_document_command_boundary.py` (HTTP/WS/MCP 422/-32602 + OpenAPI↔schema) |
| Share HTTP / MCP / WS parity | `test_share_http_mcp_parity.py` (`scripts/export_docs_site_contract.py`; WS discovery + curated notes for `/api/rec/` and `/api/review/`) |
| Document handlers / caps | `test_document_delta.py`, `test_document_sync.py`, `test_review_share.py`, `test_remote_mcp.py`, `test_structural_policy.py` |
| Review roles (Viewer / Commenter / Editor) | `test_share_roles.py` (role → capabilities, CLI and MCP mint by role only, guest MCP allowlist per role), `test_guest_document_gate.py::test_each_role_runs_exactly_its_document_commands` (role × document command matrix) |
| Document submit crash consistency (every store handoff, lock contention) | `test_document_submit_crash_recovery.py`, `test_project_commit_lock.py` (spawned children are reaped with `tests/process_helpers.py` `reap`, which kills a child that hangs) |
| GUI / timeline inspector APIs | `test_gui_api.py`, `test_waveform_zoom.py` |
| Ripple trim preview, saved geometry, and atomic timeline-zero refusal | `test_ripple_scope_contract.py`, `test_trim_clip_edge.py`, `gui/web/src/utils/ripplePreview.test.ts` (`contracts/ripple-scope.json`), `gui/web/src/timeline/ClipBlock.test.tsx`, `gui/web/e2e/ripple-overlap-proof.spec.ts` |
| Zoom-matched waveforms | `test_timeline_zoom.py`, `test_waveform_pyramid.py`, `test_waveform_levels.py` (golden bytes, flat build memory, spool failures), `test_waveform_service.py`, `test_waveform_routes.py`, `test_waveform_snap.py` (incl. guest snap ACL), `gui/web/src/waveform/*.test.ts` (tile geometry, envelope reduction vs brute force, shared CPU/GL shading, stores, worker), `gui/web/src/timeline/WaveformLayer.test.tsx`, Playwright `e2e/waveform.spec.ts` (host tiles, WebGL2 + raster parity on Chromium, guest tiles through the share route with no PCM) and the compat matrix (`webgl2` or `cpu-worker`; `deep-zoom.spec.ts` geometry at the 15 M px ceiling on Chromium and WebKit) |
| Brand / public CSS | `test_brand_color_roles.py`, `test_public_sites.py`, `test_css_policy.py`, `test_css_no_important.py` |
| Body / host security hardening | `test_security_hardening.py` (pure ASGI `MaxBodySizeMiddleware`, authz, served_project) |
| Tighten propose/apply benchmark | `benchmark_tighten.py` (`pytest -m slow tests/benchmark_tighten.py`) sets per-test timeouts above the global 60 s limit. Its synthetic run checks 2 s per merged range for apply, 0.5 s per proposal, and at most two combined merges for the reviewed pause batch and automatic filler batch. The counter covers the central semantic refresh after each batch, not removed eager call sites. `test_benchmark_tighten_smoke.py` uses two 40-word speaker turns with an initialized combined, quiet source media, reviewed pauses, and default-programmatic fillers; it checks apply/archive counts and two actual merges for the mixed batch or one for either alone, with no per-window FFmpeg calls. The smoke suite has no wall-clock assertion. |
| Quality scorecards | `test_benchmark_transcription_scorecard.py` covers alignment modes, reference validation, scratch isolation and full/windowed WER without loading models; the optional [transcription runner](transcribe-backends.md#shipped-default-accuracy-scorecard) uses production ASR and alignment. `test_benchmark_cleanup_scorecard.py` covers scalar-compensated null arithmetic, manifest/PCM validation, production cleanup render on public speech, blinded-pair isolation and strict scoring; the optional [cleanup runner](audio-engineering.md#cleanup-quality-scorecard-opt-in) prepares owner listening packs. Neither adopts acceptance thresholds or changes DSP; see the [quality scorecard](quality-scorecard.md). |
| Large-project benchmark fixture | `test_large_project_fixture.py` (`scripts/build_large_project_fixture.py`; two-hour shape under `e2e_real`), Playwright `e2e/large-project.spec.ts` (opt-in) |
| Recording keeper landing | `test_record_landing.py` probes a real reader snapshot while each keeper hash is paused and checks that both project locks are free. `test_benchmark_record_session.py` exercises a short synthetic production-service recovery through the public record/collaboration facades, exact WAV and marker checks and clock/part math; the [opt-in two-hour local proof](recording-session.md#opt-in-two-hour-recording-proof-4458) is not a mandatory CI run. |
| PCM WAV header | `test_wav_util.py` (`util/wav.py`, shared by record landing and the benchmark fixture) |

Low-rate MP3 padding coverage lives in `test_waveform_pyramid.py`. The supported
9 pair reports 1.0 s after gapless trimming. The test also checks a declared
1.152 s duration against a separate full decode. The release acceptance verifier
rejects skipped or deselected tests, and the required Python coverage gate stays
at least 95 percent.

### Decision: Failing tests are not committed

<!-- decision
id: D-no-failing-tests-committed
status: accepted
date: 2026-10-27
decided-by: calebn
evidence:
- Owner: "I don't want to commit more failing tests"; such tests move to the follow-up issue
manual-review: the reviewer checks that skipped or expected-failure tests are not added in place of the issue
-->

Do not commit a test that would turn CI red. Move it into a follow-up issue.

### Frontend dialog tests and initial focus

`useDialogModal` (behind `Dialog` and the Mix sheet) moves
focus into the panel one animation frame after it opens. A Vitest test that
focuses a field and types before that frame lands races it: the late focus
takes the caret away and the keystrokes are lost (#1117, #1112). Right after
opening, `await waitForDialogFocus()` from `gui/web/src/test/dialogFocus.ts`
(or `waitFor(() => expect(close).toHaveFocus())`) before touching a field. Do
not sleep or retry. To check a dialog test for this race, run it with
`requestAnimationFrame` delayed 5 to 60 ms; a test that waits on the observable
focus passes at every delay.

### Document-command API contract

Best practice: **one Pydantic source of truth**, publish + assert at every adapter.

1. Change fields in the model's module, `services/document_sync/payloads_*.py` or `proposal_payloads.py`.
2. Run `make schema-export` (updates `schemas/document-commands.schema.json`, `docs-site/schemas/…`, `docs-site/pages/document-commands.md`, share/MCP generated tables, guest OpenAPI, and `gui/web/src/types/*.generated.ts`).
3. Keep human docs pointing at that file / the live catalog ([session-sync.md](session-sync.md) § Document plane, [docs.sharecut.studio/#/document-commands](https://docs.sharecut.studio/#/document-commands)) — do not re-list every field in engineer markdown.
4. CI/pre-commit (`make generated-check`) fails if the checked-in schema or docs-site outputs drift.
5. `test_document_command_boundary.py` fails if the OpenAPI command set drifts, if the guest MCP `inputSchema` stops matching the schema's command names, payload definitions or envelope fields, or if any submit path stops rejecting bad payloads at the boundary.

TypeScript codegen uses the web project's Biome configuration; a formatter failure
must fail export/check rather than writing an unformatted artifact. Install the
`gui/web` dependencies before running the local schema gate.
Unsupported project schemas name the model and exact JSON-escaped source path. Failed generation leaves both outputs untouched.

`test_document_delta.py` checks actual command deltas, fresh-state retry heads, same-inode/restored-mtime reloads, artifact and history certificates, cache bounds, saved-command repair, concurrent writers, guest privacy, and 10,000-clip/long-transcript byte budgets. Compact actual service projections in `tests/fixtures/document_delta/` also run through the TypeScript parser/applier. Frontend `document/authority.test.ts`, `projectionDelta.test.ts`, and `pendingDrafts.test.ts` cover predecessor recovery, HTTP-before-WS races, scope generations, copy-on-write behavior, hostile expansion, and bounded optimistic display.

`test_gain_curve_fixture.py` renders the nine cases in `tests/fixtures/gain_curve/cases.json` through FFmpeg (edge fades, then the track volume envelope) the nine in `mute_cases.json` (mute regions) and the eight in `automatic_cases.json` (off-speaker regions) and checks the fixtures; `gui/web/src/audio/gainCurve.test.ts` checks the browser preview's evaluator against the same samples, so the two cannot drift (#1649). `test_render_clock_fixture.py` likewise places the lane cases in `tests/fixtures/render_clock/cases.json` with `track_placement.placed_track_audio` and checks the fixture (`REGEN_RENDER_CLOCK=1` rewrites it); `gui/web/src/audio/renderClock.test.ts` checks the browser's render clock against the same placed starts, so the timeline's clock and the export's cannot drift (#1888).

Handler behavior stays in `test_document_sync.py` (constructs internal `DocumentCommand` dicts after validation).

### Shared contracts

`tests/test_contracts.py` pins `util/contracts.py` for a checkout and an installed layout and fails on any JSON under `src/podcast_mcp`. `tests/test_edit_limit_constants.py` and `gui/web/src/edit/limitConstants.test.ts` pin the Python and TypeScript geometry constants to the `constants` blocks in `contracts/`; `scripts/export_limit_contracts.py --check` (frontend job, `make generated-check`) pins the generated TypeScript.

### Timebase guards and the tool clock registry

Two meta-tests keep the source/timeline split (see [architecture.md § Timebase](architecture.md#timebase-source-vs-timeline-clock)) from regressing:

- **`test_timebase_guards.py`** scans `src/podcast_mcp` and fails if the clip mapping formula (`source_start + (t - timeline_start)`, etc.) appears outside `engines/session_timeline.py` or the `Clip.timeline_end` property. New code doing ad-hoc clip math fails CI with a pointer to `SessionTimeline`.
- **`test_raw_echo_cache.py`** exercises CLI and MCP audibility/reconcile paths without rendered stems. Its fixture shifts clips on the timeline and removes source spans, proving raw samples are placed through the mapper before the measured echo path can classify bleed. Literal PCM tests cover overlapping extra recordings, moved clips, repeated-file decode reuse, a missing primary with available extras, and abstention for missing, invalid, dangling, escaped, or short selected media.
- **`test_time_conformance.py`** introspects every registered MCP tool; any tool with a seconds-like parameter that is missing from `TOOL_TIMEBASE` in `util/tool_timebase.py` fails. It also runs a conformance suite on a shared compressed-timeline fixture (30s removed mid-track) asserting the mapper, exports, and QC touch the correct audio region. **Adding a new time-bearing tool = one registry entry.**

`test_pause_trim_geometry.py` and `test_source_remove_geometry.py` drive actual `EditService` approval, workspace mutation, saved reload and Suggested snapshot approval. They verify replay and source-hole holds, final optimizer closure, stored track-pause refusal, finite implicit primary media, unknown extent and intentional empty lanes, actual pad-adjusted loss, and late selected-batch rollback. Automatic tests verify a fresh scope hold restarts survivors without duplicate archives and excludes speech chosen only by a freshly held cut. Generated coalescing preserves independent retained manual rows. Continuous splits, origin media parked elsewhere, exact occurrences and source MUTE remain distinct positive controls. These literal geometry fixtures establish playback and transcript preservation; they do not establish pad audibility or owner listening. **`test_video_property.py`** applies 1 to 12 random edits (ripple cut, gap punch, room-tone or own-audio pad cut, `insert_gap`, trim, `move_segment`, split, mute region, track mute, snapshot undo/redo) to a generated project from `Rig(seed)` in `tests/video_fixtures.py` (lead audio with a unique beep every 0.5 s, cameras with their own drift, offset, CFR or VFR frame PTS and chapters, sync rows off by up to 5 ms plus a 15 to 40 ms lip offset of either sign, a third of the clips on a drift `time_scale`, one silent unsynced camera; nothing binary, no ffmpeg), through the entry points the CLI uses, and checks a brute-force oracle: every heard or muted beep shows the flash frame within one frame and 5 ms of its PTS (the render plan's output frame that holds it, from a one-shot plan per camera, samples between 1.5 frames before and half a frame after it), equal-offset holes keep rolling, unequal holes hold up to a literal 0.5 s (0.4 s holds, 0.6 s is a `long_gap`), the seam flag is set exactly at a seam and the plan shows the new clip on the first frame whose middle is at or after it, an unsynced camera never answers or shows in a plan, and the Program stays valid after every op, with overlays moved as an independent oracle says for cut, pad and insert (a second test does replace). Shot-range and overlay checks skip `move_segment` and trim, which leave the Program as comments are left. Each class of check has a floor so the run cannot pass empty. `PODCAST_VIDEO_PROPERTY_SEQUENCES` (default 300, in 50-seed chunks) sets the CI size; a failure prints the seed, the shortest op list and the command that reruns it; `PODCAST_VIDEO_PROPERTY_SEED=N` runs seed N alone. The 10,000-seed lane is `@pytest.mark.slow` and also skips unless `PODCAST_VIDEO_PROPERTY_SLOW=1`: `PODCAST_VIDEO_PROPERTY_SLOW=1 pytest -n auto --no-cov -m slow tests/test_video_property.py`. `scripts/measure_video_history.py` measures the history cost of video (`--hours 2 --cameras 3 --edits 1000`); it prints the per-step bar (41,611 bytes under 50,000: met) and the measured directory growth (102.9 MB against 100 MB: not met) as separate lines.

`test_source_review_corrections.py`, `test_source_operation_coverage.py`, and `test_source_recovery_trials.py` cover original request rejection before optimization, complete survivor identity and review barriers, excluded-row ownership, Focus hold summaries, actual operation lanes, cascading held trials and full saved recovery. Source-positive fixtures create a real finite WAV and declare its measured duration locally; `minimal_project` stays media-less for refusal controls. Golden-ear tests call `_equalize_clip_lengths` directly with unequal matching-format WAVs in both argument orders and assert exact output frames, preserved PCM prefixes and zero tails. Real legal-pause rendering and invalid-pause refusal remain separate integration controls.

### Fixture hygiene

Tests must never write into the committed fixture tree. Mutating pytest e2e tests use the `e2e_workspace` / `*_workspace` fixtures, which copy the fixture into `tmp_path` **and rewrite the copy's `meta.workspace_dir` to point at that tmp directory** (`copy_relocated_workspace` / `rewrite_workspace_dir` in `project/io.py`, used by `tests/e2e/conftest.py`). Playwright copies `aligned_dialogue` to `tmpdir`, exports that path as `DAW_E2E_PROJECT`; the `npm run test:e2e` wrapper deletes registered copies after Playwright terminates its web server. Each manifest records its wrapper's pid, so the next `npm run test:e2e` also removes the registered copies of a wrapper that was killed before it could clean up (`reapOrphanedE2eManifests`); only a recorded wrapper PID known to be gone is reaped, before the next invocation creates its own manifest. A manifest whose process is alive, whose liveness cannot be confirmed (including EPERM), or whose legacy record has no PID is left untouched. Wrapper unit tests inject the orphan reaper rather than searching the ambient temporary directory; the reaper tests use a private test-owned temporary root with modeled process results. Share and record callbacks switch to their disposable project through the existing loopback-only project-open endpoint and restore the suite project before cleanup; UX screenshot runs remain pinned to their selected project. `switchE2eProject` / `withShareableProject` (via `assertDisposableE2eProject` in `gui/web/e2e/env.ts`) refuse to target the committed `aligned_dialogue/episode.sharecut` (compared after `realpath`, so symlinked aliases and case variants on case-insensitive volumes are rejected too; a path that does not exist yet is compared after `path.resolve`, and any other `realpath` error is rethrown so the guard fails closed), and throw when `DAW_E2E_PROJECT` is unset and `e2eProjectPath` falls back to it. The guard covers only that file: other committed fixtures, such as `sharecut_ux_demo` (which UX screenshot runs pin the GUI to), are not checked. Specs must switch the GUI's project only through these helpers; a direct `POST /api/project/open` bypasses the guard. Each ordinary Playwright run allocates a loopback port and exports it as `DAW_E2E_PORT` before starting the GUI, workers, and teardown; set `DAW_E2E_PORT` explicitly for a fixed origin such as UX screenshots. The host cold-load cases in `studio-load-failure.spec.ts` test the shell HTTP failure before a live document snapshot can load the episode and pick a stage. Their successful retries use the real HTTP handler. The guest case that covers early snapshots controls their delivery in the browser.

The Playwright copy (`createRelocatedE2eProject` in `gui/web/e2e/liveProject.ts`) mirrors the fixture's `.gitignore`: it keeps nothing under `artifacts/`, and it skips top-level `history/`, `export/`, and `_build/`, any `.git`, and session-sync sqlite files (`sync.db`, `-wal`, `-shm`). Nested directories such as `transcripts/review/` are kept. This differs from Python's `copy_relocated_workspace` (`WORKSPACE_COPY_IGNORE` in `project/io.py`), which skips `artifacts/` but for the accepted show notes. `gui/web/e2e/liveProject.test.ts` checks the rule against a seeded source tree and against the fixture `.gitignore`. `scripts/verify_remote_mcp_shares.py` without `--project` also publishes into a relocated temp copy, never into the fixture. To remove gitignored cruft an older run left in the committed fixture (for example `artifacts/review/` mixes), run `git clean -fX tests/fixtures/aligned_dialogue`.

Vitest tests that copy the committed large fixture use the shared `E2E_FIXTURE_COPY_TEST_TIMEOUT_MS` (20 seconds) timeout; tests that only exercise registration failure keep the default timeout. Unit tests for shareable-project lifecycle behavior inject a minimal fixture source so they verify isolation and cleanup without copying the committed audio payload; the default factory used by Playwright still copies the complete fixture.

Committed fixtures store `workspace_dir` as `"."` (no machine-specific absolute paths). `load_project` always remaps `workspace_dir` to the directory containing `episode.sharecut`. The e2e copy rewrite still matters for any code that reads the JSON without going through `load_project`, and so subsequent saves do not revive a stale path. `tests/e2e/test_fixture_hygiene.py` and `tests/test_no_machine_paths.py` guard this.

Read-only tests can still use `e2e_project_file` directly, since they only load and inspect the fixture.

## E2E fixture tests

See [testing-e2e.md](testing-e2e.md) for beta user stories, GUI surface regressions, committed fixtures, local lab verification, browser profiles, and [Playwright project isolation](testing-e2e.md#playwright-project-isolation).

## iOS Simulator lane

Local only (CI has no Simulator). The toolchain is in [setup.md](setup.md#ios-app-toolchain-simulator-build).
`make ios-sim` builds and launches; `make ios-sim-proof` (set `IOS_SIM_DEVICE`;
`IOS_SIM_UI_WINDOW=<seconds>` leaves time to open a project) launches cold and asserts what the
Mac can see. The assertions, `results.json` and the request audit are described in
[desktop-packaging.md](desktop-packaging.md#ios-app-3810). The UI checks are made by hand or with
the Simulator tool. `cargo check --lib` for both iOS targets runs inside `make test-desktop` when
the targets are installed. Python tests for the lane:
`tests/test_ios_payload.py`, `test_ios_boot_imports.py`, `test_ios_template.py`,
`test_ios_sim_proof.py` and `test_gui_request_audit.py`. The release tool adds `test_ios_release*.py`, `test_ios_bundle_checks.py` and `test_ios_private_paths.py`; they prove the plans, parsers, classifiers and the upload guard with the Mac tools faked. The native framework Mach-O build check (thin arm64, iOS platform, minos) is pure Python, so CI proves it over synthetic headers. The Mac-only wrappers (`decode_profile`, `check_signature`, `collect_ipa`, `unpack`, the signature, privacy and path scan steps, and a non-dry-run `build` or `validate`/`upload`) are proven only in the owner's signed session, not by CI; `make ios-release-rehearsal` is the local real-build check
([desktop-packaging.md § iOS release](desktop-packaging.md#ios-release)).

### Decision: Phone layout and touch are checked in a cloud browser

<!-- decision
id: D-phone-checks-cloud-browser
status: accepted
date: 2026-12-14
decided-by: calebn
evidence:
- owner, 2026-11-02: "Can we just use a cloud browser at the proper screen size?"
- owner, 2026-12-14: "Do it", for closing the device checks cloud proof can replace
- #5893: issues whose device checks cloud proof can replace were closed
manual-review: whoever leaves a device check open shows that a cloud browser cannot do it
-->

Check phone layout and touch in a cloud browser at phone size with touch. Only checks that truly need a device stay open, in one release-candidate checklist.

## CI

Moved to [testing-ci.md](testing-ci.md): the jobs each run needs and the browser acceptance matrix.

## Ripple follower render regression

`tests/test_trim_follower_render.py` checks a same-recording follower that moves
before a muted anchor after a ripple trim. The cheap public-renderer test checks
the independently placed actors and later gap. The FFmpeg test trims through
`EditService`, reloads the saved project, then checks exact WAV frame count and
distinct PCM markers for the follower, muted anchor interval, gap and later clip.
Duration and samples are asserted together, so truncating misplaced output
cannot satisfy the test. The saved crossfade case checks 1,056,000 frames,
17,500 PCM at 10.95 seconds and 15,000 at 11.5 and 12.5 seconds.

`tests/test_crossfade_components.py` checks literal native TRI and qsin samples,
independent actor contribution, the connected short-middle chain, and the first
retained source-piece overlap cap. It also saves and reloads authored windows
with source cuts and the stem's fades. `tests/test_bleed_review.py` retains the
half-sample window count and mute-origin checks. Envelope tests reject stems
from render revisions 10, 13, and 14 under revision 15.
`tests/test_render_precision.py` checks saved ordinary CUT boundaries and
fractional requested-window extents against literal frames and PCM.

## Render regression fingerprints

Optional sandbox-only hashes of **rendered** outputs (stems, premix, bounces) — not raw fixture WAVs and not the runtime audio-cache fingerprint (`audio_state_fingerprint()`). Compare against `aligned_dialogue` (or another gold fixture) so a pipeline/render change that alters audible output fails CI. Still unimplemented.

## Body limit middleware

GUI `MaxBodySizeMiddleware` ([`util/body_limits.py`](../src/podcast_mcp/util/body_limits.py)) is **pure ASGI**: it checks `Content-Length` when present, otherwise cap-buffers chunked bodies and replays them via a wrapped `receive`. Media upload paths (`/media/upload`, `/daw/media/upload`) and record keeper `…/upload` routes are skipped (route-owned caps; record parts 5 MB). Relay proxied record `…/upload` uses `max(PODCAST_RELAY_MAX_BODY_BYTES, PODCAST_RECORD_UPLOAD_MAX_PART_BYTES)` so a 5 MB part is not 413'd by the 4 MiB default.

Unit coverage: `tests/test_security_hardening.py` (413 oversized CL / no-CL, under-limit replay, CL pass-through, media-upload skip, record-upload skip).

### Local browser smoke

**Host GUI**

1. `PODCAST_GUI_MAX_BODY_BYTES=1024 podcast gui --project <fixture>`
2. In ShareCut Studio, perform a small mutating action (e.g. timeline comment) — must succeed.
3. `curl`/DevTools POST a >1 KiB body to a non-media mutating API — expect **413** `{detail, limit_bytes}`.

**Relay via Docker** (see [host-online-relay.md](host-online-relay.md) § Quick start)

```bash
docker compose -f deploy/relay/docker-compose.yml up --build
# host GUI + podcast tunnel --relay-url ws://127.0.0.1:8080/tunnel --host-token dev-host-token
# mint share with --public-base-url http://127.0.0.1:8080
```

Open `http://127.0.0.1:8080/r/<token>` and post a normal comment. Optionally lower `PODCAST_GUI_MAX_BODY_BYTES` on the **host** GUI and confirm an oversized POST still returns **413** through the tunnel.

## Remote MCP (share tokens)

Capability → tool matrix and JSON-RPC bridge: `tests/test_remote_mcp.py` (plus share routing in `tests/test_review_share.py`). See [host-online-relay.md](host-online-relay.md) § Remote MCP.

Live host matrix (requires a GUI already running): `scripts/verify_remote_mcp_shares.py` — see [host-online-relay.md](host-online-relay.md) § Manual verification.

Rate limits (host + relay): `tests/test_rate_limit.py`; `tests/test_limiter_table.py` pins every limiter env name, default and bucket and that both composites are built from their `TABLE`.

## Lowering the threshold

Only change `fail_under` in `pyproject.toml` with team agreement. Prefer adding tests over lowering the bar.
## Measured results

The word-boundary benchmark and the #715 shipped pass results are in [test-results.md](test-results.md).

## Service context boundaries

`tests/test_service_boundaries.py` scans production imports for the
`services/app/`, `services/pipeline/`, and `services/support/` contexts. Callers
use their declared facades. The check rejects external imports of context
internals and service imports from `gui.routes`; app GUI launch may use the
neutral `gui.bind` and `gui.static_assets` modules. Synthetic nested and
relative imports verify the guard. Focused pipeline tests live in
`test_pipeline_config.py`, `test_pipeline_run_result.py`, and
`test_bootstrap_gui.py`; support tests live in `test_diagnostics.py`,
`test_distribution_config.py`, and `test_setup_cli.py`.
`test_import_order.py` checks app and session-sync cold imports, lazy export
identity, and CLI commands in fresh processes with the optional HTTP client
unavailable.

### Adapter governance

The same file guards the adapter seam. `cli/`, `mcp/` and `gui/` may not import
`clips/`, `edits/`, `effects/`, `engines/`, `feed/`, `ingest/`, `pipeline/` or
`segments/` directly (`_ADAPTER_DOMAIN_ALLOWLIST` is empty, 0 entries;
`if TYPE_CHECKING:` imports are typed-only and exempt), adapters may not import each other beyond the two
deletion entries and the launcher wiring, and `util/` may not import an
adapter. Inline imports count. A new edge fails the test; the fix is a service
or a typed contract. A phase that deletes an edge must remove its entry and
lower `_ADAPTER_DOMAIN_ALLOWLIST_SIZE`, because the test asserts the allowlist
matches the tree exactly. Synthetic sources (inline, relative, `TYPE_CHECKING`)
verify the guard fails on a new edge.

## Frontend architecture governance

Four Vitest suites under `gui/web/src/` pin the frontend's layering and
write-path rules. Each holds an allowlist sized at today's violations,
asserts the allowlist's exact size, fails on a stale entry, and carries
sabotage tests that feed a synthetic new violation through the same checker.
A phase that removes a violation deletes the entry and edits the asserted
size; nothing is added.

- `test/importDirection.test.ts` declares the layer order `types -> utils ->
  state -> document -> api -> services -> commands/edit -> hooks -> views`
  and a table placing every top-level `src/` entry in a layer. A
  lower layer importing a higher one (static, `import type` or dynamic
  `import(...)`) fails unless it is one of the 74 allowlisted back edges,
  listed per layer pair. A new directory fails until the table places it.
  Tests, stories and the `test/` and `storybook/` fixtures may import
  across layers, but layers below views may not import them. The import reader is
  `test/importGraph.ts`.
- `state/setProjectGovernance.test.ts` allows `setProject(` calls only in
  `document/` and `state/projectSlice.ts`; its allowlist is empty, so no other
  file may call it.
- `state/readmeRuleGovernance.test.ts` checks the three rules in
  `gui/web/README.md`. Files outside `api/` import the `api.ts` facade, not
  an `api/*` adapter (26 allowlisted file and adapter pairs in 24 files).
  A file that keeps its own `[error, setError] = useState` beside an API call
  should use `useProjectMutation` instead (13 allowlisted files). `state/dawStore.ts`
  is the only DAW store (two other `create` sites allowlisted).
- `state/storeGovernance.test.ts` keeps its selector and hot-field checks.

Run them with
`cd gui/web && npx vitest run src/test/importDirection.test.ts src/state/setProjectGovernance.test.ts src/state/readmeRuleGovernance.test.ts`.

## Interaction-system governance

Five Vitest suites pin the rules in [interaction-system.md](interaction-system.md#enforcement-tests) (#1795): `commands/manifestSurfaces.test.ts`, `keymap/sharedKeys.test.ts`, the src scan in `timeline/gestureGovernance.test.ts`, `commands/controlSetters.test.ts` and `ui/dialogSheet.test.ts`. That section states each one's protection and recurring cost.

## Selected-range tests

Owner: [daw-editing.md § Exact selected ranges](daw-editing.md#exact-selected-ranges). This section keeps only the selected-range tests facet.

`tests/test_selected_range.py` proves repeated-source occurrence scope, moved clips, overlap, disjoint islands, unchanged peers, stale geometry and media, guest and agent proposal authority, atomic Undo, and intentionally empty lane rendering. Run it with retained Python and supported disposable share identity and registry overrides.

Exact selected-range checks moved to [testing-e2e.md](testing-e2e.md#exact-selected-range-checks).

## Bounded Restore and source ownership

`test_pause_hardlink_identity_contract.py` checks unchanged saved and in-memory
state for explicit, primary-media, and unclipped hardlink replays. It keeps a
sole-placement positive and excludes actual pad receipts from original quiet.
`test_media_physical_identity.py` checks missing-media geometry, filesystem errors,
transcript provenance, and acoustic exclusion across aliases.
`test_pause_primary_transcript_contract.py` retains each primary alias lane's own
words, including explicit-source transcripts stored before primary words. It
compares literal kept-word PCM before and after a later pause approval.
`test_pause_parked_transcript_contract.py` covers explicit and unique-primary parked
transcripts, unrelated transcript ordering, and atomic refusal of ambiguous owners.
`test_pause_primary_authority_contract.py` checks selected-primary transcript order,
the literal original-air floor between real words, and implicit peer clock safety.
`test_pause_peer_floor_clock_contract.py` checks shifted peer solo floors and actual
current-turn positive controls across saved approval, automatic application and Suggested.
`test_pause_ignored_peer_floor_contract.py` and `test_pause_muted_peer_floor_contract.py`
check literal solo and turn floors after editorial changes, including parked and
implicit sources, physical transcript fallback, partial fades, abutting clips and replay.
`test_editorial_word_sample_contract.py` compares real rendered 48 kHz samples with
current word placement despite stale 16 kHz metadata. It covers inclusive mute
endpoints, short fades, shared rounded boundaries, ignored-token fade overlap and
unchanged raw room calibration frames.
`test_pause_unreadable_mask_contract.py` requires a typed, atomic hold for unreadable
masked media through saved approval, automatic application and Suggested.
`test_pause_prior_join_contract.py` keeps existing incoming join modes and compares
literal PCM around an earlier crossfade before and after a later approved pause.
These signals prove rendered behavior, not owner listening acceptance.

`test_bounded_restore_contract.py` drives saved service, document HTTP, and real owner MCP conflict results with the literal `local_restore_requires_history` code and four-sentence guidance. It checks unchanged editable state, project bytes, pending rows, archives, history index, and snapshot IDs. Guarded History Undo recovers parked recording identity, transcript archives, and all peer clip occurrences. Source MUTE Restore remains a positive control through every delivery boundary. `test_ripple_restore.py` is the ripple-cut Restore contract: apply a cut, restore it, and compare clips, archived words, comments, chapters and fades with the pre-cut project, for room-tone, silence and no pad, with the pad at, left of and right of the seam; adjacent and overlapping cuts restore later-first and the earlier one reports `blocked_by` the later; a batch with one blocked record, a repeated restore and a dry run of several records write nothing.

`test_manual_pending_ownership_contract.py` proves transitive manual joining ownership, atomic stale-member refusal, identity and review barriers, and excluded metadata/order preservation. `test_pause_original_placement_contract.py` uses the actual planner to distinguish original lane membership from final pause effect. `test_source_review_final_findings.py` retains disjoint-stale, original MUSIC, RESTORED confirmation, and UNKNOWN primary-error regressions. `test_bounded_restore_owner_details.py` also prevents transient before-history writes for Restore and all-held automatic application, blocks joining across an intervening review barrier, and checks real positive automatic REMOVE/MUTE actions with held rows, render bookkeeping, and guarded whole-action Undo. Applied edit inspector Vitest tests cover MUTE-only Restore, whole-action guidance, access bounds, and navigation without hidden Undo.

### Compact feedback lifetime and discovery

`compact-history-persistence.spec.ts` covers the App-header Undo and Redo
against the phone Inspector sheet (four tests). The earlier compact reach
check, the short-form `history_stale` refusal check and the clipped saved
feedback check were deleted with the drawer header and the nudge buttons
(#2294 W3c2b).

Unit tests cover portal continuity, focus, remaining time and guarded
Undo through host movement. Run `npm run test:e2e:compat --
compact-history-persistence.spec.ts compact-feedback-detents.spec.ts compact-painted-focus.spec.ts` from `gui/web` after
building the production app. These browser receipts do not establish physical
device behavior or Linux CI results.

Component tests cover the smaller focus-request and current valid return-target contracts, including modal priority, refused or disabled actions, and host teardown.
A second page in the same browser context stands in for the peer; its selection
and mute are what a real second host tab sends, which the REST command route
does not reproduce because it publishes no selection.

The feedback detent matrix compares half and full height before and during a
real history refusal for Envelope and Pending selections. It covers phone and
short-tablet viewports and both text sizes, one theme per cell. Ruler ownership must remain
when the baseline detent permits it. Short-slot minimum chrome can make ruler
room impossible at enlarged text. The painted-focus matrix visits every native
compact Tab target, measures outline width and offset against canonical clip
bounds, and captures each indicator. It measures the visible grabber for the
hidden detent range. The floating lifetime case removes a genuinely long named
track through the production Undo toast, then closes a compact selection while
that same guarded card remains clipped. Browser RED receipts precede repairs.

Compact discovery retains its primary header proof at the selected detent. If canonical geometry shows that the target cannot fit that body's clip, the existing reveal helper raises the sheet with its grip before requiring full card and action containment. Receipts distinguish the selected detent from the recovered presentation. Ruler proof uses canonical positive visible area and a real unforced `x300,y12` click because the ruler intentionally spans horizontal scroll content; its whole border box need not fit the viewport. Native horizontal wheel readiness waits for the intended local `x300,y12` coordinate to enter the canonical visible bounds before evaluating ruler permission. The original Pending ruler click assertions remain unchanged.

The phone navigation focus matrix traverses every Primary navigation button
with native Tab at 16px and 32px root sizes, one theme per size. It runs
in Chromium and WebKit and saves geometry receipts and screenshots for each
focused button. The phone shell clips content at its viewport edge, so every
navigation focus indicator must fit inside its button.

## Complete cut effects

`tests/test_source_remove_geometry.py` exercises the four cut-domain authorities
through actual application. It changes real PCM or current placement after an
offer, checks atomic refusal, then disables only the owning predicate and requires
the bad effect to publish. Cases include late batch fades, GAP extension without
a removal, live MCP plan application, moved pad tiles, and duplicate source
consumption. The AST boundary test rejects direct, aliased, module-qualified, and
private writer imports outside the operation owner. Renderer tests prove pending
or applied decision labels cannot bypass publication by removing audio at render
time. These checks supplement the public pause and original mixed-mode PCM
contracts; they do not replace Lab parity or listening acceptance.

## Occurrence automatic-reduction coverage

`clipBleed.test.ts` validates host inspection DTOs and exact opaque targets. `clipBleedSession.test.ts` exercises opening generations,
materialization, recording replacement, stale reads, peer-head round trips and exact Undo receipts. Command and host-inspector tests cover queue
admission, access and current-target checks. Timeline and selection-surface tests cover mounting, placement cancellation, current-region geometry and
phone selection. Central input-contract, hit-candidate and real-router grammar tests guard direct activation, touch scroll, long press and
second-finger rollback without governance allowlists. `gui/web/e2e/bleed-band-touch.spec.ts` drives CDP touch on the built timeline at 390x844 and 844x390: a held press at a
band's selector beside a join lists the Roll and the band, a held press at a band edge beside a click-through trim handle selects the band alone, and
the selector sits farther from a comment pin than `TOUCH_HIT_RADIUS_PX`. The handle and write checks have controls; the pin gap does not.

`test_proxy_variants.py` covers whole-generation retention, actual encoded chunk
identity, partial or damaged destinations, derived saves, concurrent render
publication and namespace synchronization failures. `test_atomic_directory.py`
checks real no-replace promotion and occupied destination preservation.
`test_review_versions.py` retains its publication and quarantine race coverage
through that extracted helper. The episode shape lock is regenerated and replayed
with `scripts/project_compat.py lock --base <trusted-main-ref>`.

Synthetic PCM, browser and schema checks establish their measured behavior only. They do not replace owner listening, supported native interaction, independent Shipping, exact-head CI or the full
action-transcript audit. Registry-backed guest/recovery acceptance requires the application's real trusted directory ownership checks to pass; tests must not bypass those checks to manufacture a pass.
