# CI jobs and browser acceptance

CI operational rules, promotion procedure, browser acceptance matrix, and failure runbooks. [testing.md](testing.md) owns local test commands, quality tooling, and coverage policy.

## Superseded PRs and develop bursts

GitHub concurrency groups keep at most one running and one pending run per group, replacing older pending runs without guaranteed dispatch order. A burst on `develop` can therefore drop intermediate commits and never guarantees validation of the current `develop` tip:

- First-attempt PR runs cancel superseded work in the same workflow (`cancel-in-progress: true` on `pull_request` attempt 1); manual reruns use `github.run_id` so rerunning an older head cannot cancel the latest head.
- Pushes to `develop` or `main` never cancel an in-flight run (`storybook.yml` coalesces `main` deploys); verify the exact PR head and its integration with current `develop` before merging.
- Pushes to `develop` run only `pytest-quality`, `frontend-suite`, and `frontend-vitest` (`quick` scope); inspect or bisect commits on a failed coalesced `develop` run.
- GitHub disables scheduled workflows after 60 days without repository activity, which would silence nightly promotion and its failure alert.

## Promotion

`.github/workflows/promote.yml` runs nightly (`23 7 * * *`) to run the full suite on the `develop` tip and fast-forward `main` via `scripts/promote.py` (`validate`, `push`, `cleanup`). Workflows that filter `pull_request` to `develop` and `main` (`test.yml`, `registry-backup-windows.yml`) run no CI for PRs targeting any other branch.

- **Dry run.** Dispatch `promote` with `dry-run` set, or run `python scripts/promote.py validate` and pass its printed SHAs to `python scripts/promote.py push --no-push --sha <sha> --target-sha <target-sha>`. `--target` accepts only the release branch or `promote-canary*`; `promote-canary` proves the mechanics, not the `main` ruleset.
- **Cutover.** `config/branches.json` `base` is `develop` ([Contributing § Cutover record](contributing.md#cutover-record)). Setting `base` to `release` turns `promote.py validate` into a push-free nightly on `main`.
- **Known limits.**
  - Promotion runs the `develop` tip's own workflow files, so workflow edits merged to `develop` govern the gate (same trust boundary as `develop`, not an access control). `promote.yml`'s `promote` job runs only from `main`.
  - `deploy-config.yml`, `release-wheel.yml`, `extras-import.yml`, and `relay-ci.yml` neither gate promotion nor run on promoted `main`.
  - `GITHUB_TOKEN` cannot push `.github/workflows/*` changes and triggers no `push: main` workflows. `promote.py` uses `PROMOTE_TOKEN` (short-lived GitHub App installation token from `PROMOTE_APP_ID` + `PROMOTE_APP_PRIVATE_KEY`, re-minted before `push` since CI can exceed its 1-hour lifetime, with `PROMOTE_TOKEN` / `RELEASE_PLEASE_TOKEN` PAT fallback) only for workflow-touching pushes, and explicitly dispatches `storybook.yml` on `main`. If no credential with `workflows: write` is set, Caleb pushes the verified commit to `main` manually (never open a `develop`→`main` PR, which rewrites SHAs).
  - `release-please.yml` refuses to run while the last manifest-touching commit on `develop` is not an ancestor of `main`.
  - Dependabot security updates ignore `target-branch` and open against `main`; `retarget-dependabot.yml` (`pull_request_target` on `main`) repoints them to `develop`. Any other `main`-ahead drift stops promotion until `main` is merged into `develop` (neither ruleset has a bypass actor, and `develop` requires rebase merges).
- **Red `develop`.** Never skip a red night: rerun once, bisect, and revert the culprit PR on `develop` before the owning lane re-lands it.
- **Hotfix.** Land the hotfix PR on `develop` first, then dispatch `promote` manually.

## CI

`.github/workflows/test.yml` owns job definitions, and `scripts/ci_plan.py` plans per-event scope (see [§ Which jobs a run needs](testing.md#which-jobs-a-run-needs)). Operational rules not visible in YAML alone:

- `pytest-python-floor` (Python 3.11) and `npm audit --omit=dev --audit-level=high` are advisory (not required merge checks).
- Playwright CI and `make test-web-e2e` build with `VITE_SHARECUT_E2E=1` for recording test hooks; ordinary `npm run build` omits them and fails its bundle guard if E2E flags remain in emitted assets.
- `expectPageAxeClean(page, selector)` in `gui/web/e2e/axe.ts` scopes the open transport-menu axe scan while unrelated track-header and loading-timeline ARIA names remain tracked in #114; do not disable additional axe rules to hide failures.
- Manual reruns use `github.run_id` as their concurrency group so an old-head rerun never cancels latest-head work; always verify required checks on the exact final head SHA.

### Decision: Agents are not told to start extra CI runs

<!-- decision
id: D-no-extra-ci-runs-rule
status: accepted
date: 2026-12-29
decided-by: calebn
evidence:
- Owner: "Do not write a rule that has agents trigger extra GitHub actions runs for tests."
manual-review: the reviewer of agent rules and skills rejects such a rule
-->

No rule has agents start extra GitHub Actions runs for tests. Extra testing is done locally.

### Browser installation

Browser jobs run inside `mcr.microsoft.com/playwright:v<version>-noble` resolved from `gui/web/package-lock.json` via `.github/actions/playwright-image`, so a Dependabot `@playwright/test` bump before Microsoft publishes the matching container tag fails at image pull. Workflows avoid `ubuntu-latest` (`ubuntu-24.04` everywhere, `ubuntu-22.04` for AppImage).

### Storybook smoke

Storybook (`.github/workflows/storybook.yml`) is the component catalog, not a testing framework. `npm run test:e2e:storybook` runs `e2e-storybook/smoke.spec.ts` and `e2e-storybook/docs-theme.spec.ts`; do not add behavior or layout assertions there or in story files (`src/test/storyGovernance.test.ts`). Place frontend checks in the cheapest layer that catches the break:

1. Pure logic → unit test.
2. Component behavior, keys, focus, and ARIA → jsdom test (`*.test.tsx`).
3. Real layout, overlap, touch hit areas, gestures, forced colors → component browser test (`*.layout.browser.test.tsx`, `npm run test:layout`, `.measureTouch.*` for coarse pointer).
4. Full app flow → Playwright spec in `gui/web/e2e/`.

Storybook specs must open frames via `storyUrl()` (`gui/web/e2e-storybook/storyUrl.ts`, guarded by `e2e/storybookStoryUrl.test.ts`) so the Storybook a11y addon does not race `expectPageAxeClean` ("Axe is already running", #1120).

#### Decision: Each check lives in the cheapest layer that covers it

<!-- decision
id: D-cheapest-test-layer
status: accepted
date: 2026-12-29
decided-by: calebn
evidence:
- Owner: "Move them into the cheapest place to test that can still cover what’s needed."
- 2026-11-05 the owner asked to move or drop browser tests that guard no critical path or known regression
- Owner: "It’s a component library, not a testing framework."
- #3241
manual-review: the reviewer of a new browser spec asks why a cheaper layer cannot cover it; the reviewer rejects new behaviour or layout tests in Storybook
-->

Put each check in the cheapest test layer that still covers it. Browser end-to-end tests are kept only for critical paths and known regressions. Storybook is a component library with a few short smoke tests; component behaviour is tested elsewhere.

### Shared live project and record-room Playwright rules

- Main Playwright specs share one disposable `aligned_dialogue` copy (`workers: 1`). Specs that create rows (e.g. `guest:suggest`) must select by the returned id (`e2e/pendingEdit.ts`) instead of `.last()`, and undo API setup commands in `finally` (`e2e/documentCommand.ts`). Keep the 320×568 touch inline-edit check in `e2e/transcript-inline-edit.spec.ts` because component tests cannot catch a control rendered below the sheet.
- The room-tone Accept scenario uses an opt-in deterministic PCM harness because headless Chromium's fake mic `AudioContext` clock advances too slowly to feed the worklet, and asserts `file_ack: true` rather than transient `Saving room tone…` copy; never enable that harness in general E2E setup or alter production capture timeouts.
- `e2e/record-host-reconnect.spec.ts` (`installNetworkOutage`) closes both proxy sides cleanly with a fresh heartbeat, so `HOST_HEARTBEAT_STALE_MS` and sidecar-restart-without-Leave recovery are covered in `tests/test_record_host_reconnect.py`.

### Python test runtime

- CI shards run Python 3.14 with `COVERAGE_CORE=ctrace` (verified by preflight), while `requires-python` is `>=3.11` (Ruff `py311`, mypy `3.12`); `pytest-python-floor` runs `tests/test_wav_util.py` and `tests/test_bleed_gate_channels.py` on 3.11 because 3.11 stdlib `wave` rejects `WAVE_FORMAT_EXTENSIBLE` (#1183).
- `pyproject.toml` sets `faulthandler_timeout = 120` alongside `--timeout=60` because a blocked main thread misses the signal-based 60 s alarm and previously hid which test hung (`#5917`).
- CLI/MCP handoff tests keep `auto` loop selection, relay WebSocket helpers enter the connection context before handshake and close on failure, SQLite tests close resources explicitly, and guest route tests using `create_guest_job_app` restore the prior job manager on teardown.

### Object-store fixture allocation

`tests/conftest.py` allocates one private per-worker parent outside `tmp_path` (POSIX private modes; restricted inheritable DACL on Windows) and an atomic child with fresh `relay.yaml` per test. This avoids re-scanning pytest's growing base directory and isolates tests from the developer's `~/.config/podcast_mcp/relay.yaml`.

### Temporary storage

`test.yml` and `extras-import.yml` create a mode-0700 `/var/tmp/sharecut-ci.XXXXXX` directory, export `TMPDIR`, and preflight `registry_privacy(..., create=False)` before running workloads to avoid `/tmp` tmpfs quota limits and extended ACLs on hosted `/home`.

### Pinned build tools

Tool versions and hashes come from `uv.lock` (`scripts/locked_requirements.py` and `setup-uv` `require-checksums: true`). Because `setup-uv` only accepts uv releases known to its pinned action, Dependabot opens uv bumps as separate PRs; bump the action in the same PR if `setup-uv` rejects the checksum. `[build-system] requires` stays unpinned for local sdist builds.

### Locked Python installation

`.github/actions/install-locked-python` installs locked dependencies from `uv.lock` (shared `uv` cache keyed by OS, arch, Python minor, `uv` version, lock/pyproject hashes, and extras/mode). `frontend-suite` uses `environment: frontend-exporters` without installing the editable package so generated-artifact `--check` scripts import the checkout `src/` directly. `.github/workflows/extras-import.yml` keeps unlocked installs intentionally to catch upstream dependency drift.

### Browser acceptance matrix

Per-engine results for `gui/web/e2e-compat/` (`playwright.compat.config.ts`). Each `Pass` cell is backed by the required `frontend-e2e` job on dispatch (nightly promotion); PRs run no compat column (except Chromium `compat-ui` reachability when `UI_PATHS` change, and WebKit shards on release PRs).

- **Engine stand-ins:** Playwright Chromium stands in for Chrome (`E2E_BRANDED_CHROME=1` runs installed Chrome locally); Playwright WebKit stands in for Safari (not Apple Safari). No compat project runs Firefox. For newly added checks, `Pass` declares required coverage before the head runs in CI.
- **Axe ownership:** `StudioAxeOwnership` in `gui/web/e2e/studioAxeOwnership.ts` assigns compat axe scans for the seven direct compat owners and shared touch-affordance/Mix helpers to WebKit while Chromium keeps all non-axe assertions (`e2e/mainAxeProfiles.test.ts` guards main Chromium profile parity).
- **`record-safari-storage.spec.ts`:** deletes `createWritable` / `FileSystemWritableFileStream` on the guest context to exercise the sync-access-handle path for pre-26 Safari/iOS.

| Check | Spec | Area | Chromium (Chrome) | WebKit (Safari) | Firefox |
| --- | --- | --- | --- | --- | --- |
| Fix text fallback fits wide text and stays within its row | `gui/web/e2e-compat/fix-text-width.spec.ts` | CSS / layout | Pass | Pass | Not run |
| a Fix text draft survives tablet-phone-tablet layout changes | `gui/web/e2e-compat/fix-text-draft-layout.spec.ts` | CSS / layout | Pass | Pass | Not run |
| Fix text Cancel discards the draft even where blur precedes the click | `gui/web/e2e-compat/script-fix-cancel.spec.ts` | Core flow | Pass | Pass | Not run |
| a tap on the project header opens on Close, then a tap on Search types | `gui/web/e2e-compat/palette-touch-focus.spec.ts` | Core flow | Pass | Pass | Not run |
| a tap on Home's Commands and shortcuts row opens on Close, then a tap on Search types | `gui/web/e2e-compat/palette-touch-focus.spec.ts` | Core flow | Pass | Pass | Not run |
| Space on a focused word and clip plays and does not select | `gui/web/e2e-compat/space-plays-focus.spec.ts` | Core flow | Pass | Pass | Not run |
| a click on Home's Commands and shortcuts row focuses Search | `gui/web/e2e-compat/palette-touch-focus.spec.ts` | Core flow | Pass | Pass | Not run |
| a click on the project header Commands and shortcuts button focuses Search | `gui/web/e2e-compat/palette-touch-focus.spec.ts` | Core flow | Pass | Pass | Not run |
| a mouse click then ? on Home focuses Search | `gui/web/e2e-compat/palette-touch-focus.spec.ts` | Core flow | Pass | Pass | Not run |
| Project menu keeps focus after a blurred Fix text save and Undo restores the word | `gui/web/e2e-compat/project-menu-after-fix.spec.ts` | Core flow | Pass | Pass | Not run |
| record: keeper capture, upload and landing | `gui/web/e2e-compat/core-flow.spec.ts` | getUserMedia | Pass | Pass | Not run |
| records, pauses, resumes and stops through the sync writer | `gui/web/e2e-compat/record-safari-storage.spec.ts` | getUserMedia | Pass | Pass | Not run |
| a tab killed mid-take recovers through Finish saving | `gui/web/e2e-compat/record-safari-storage.spec.ts` | getUserMedia | Pass | Pass | Not run |
| a browser with neither writer API shows the unsupported-storage copy, blocks Join, and stays calm after Not now | `gui/web/e2e-compat/record-safari-storage.spec.ts` | Core flow | Pass | Pass | Not run |
| control: an unmodified browser joins with no storage failure | `gui/web/e2e-compat/record-safari-storage.spec.ts` | Core flow | Pass | Pass | Not run |
| transcribe: the episode transcript hydrates | `gui/web/e2e-compat/core-flow.spec.ts` | Core flow | Pass | Pass | Not run |
| review: the queue opens with no suggestions to decide | `gui/web/e2e-compat/core-flow.spec.ts` | Core flow | Pass | Pass | Not run |
| edit: correct a transcript word, then undo it | `gui/web/e2e-compat/core-flow.spec.ts` | Core flow | Pass | Pass | Not run |
| share: a viewer plays the per-track MP3 proxies | `gui/web/e2e-compat/core-flow.spec.ts` | Audio playback | Pass | Pass | Not run |
| export: bounce the mix to a non-silent WAV | `gui/web/e2e-compat/core-flow.spec.ts` | Core flow | Pass | Pass | Not run |
| advances playback across browser engines | `gui/web/e2e-compat/browser-matrix.spec.ts` | Audio playback | Pass | Pass | Not run |
| persists an offline comment across reload and replays its command | `gui/web/e2e-compat/browser-matrix.spec.ts` | IndexedDB | Pass | Pass | Not run |
| a clip trim that queues offline stays where it was put in every engine | `gui/web/e2e-compat/trim-clip-queued.spec.ts` | IndexedDB | Pass | Pass | Not run |
| a second trim of a clip whose first trim is queued waits for it in every engine | `gui/web/e2e-compat/trim-clip-queued.spec.ts` | IndexedDB | Pass | Pass | Not run |
| applies document updates after the socket reconnects | `gui/web/e2e-compat/browser-matrix.spec.ts` | WebSocket | Pass | Pass | Not run |
| rasterizes waveform tiles on every engine | `gui/web/e2e-compat/browser-matrix.spec.ts` | Waveform | Pass | Pass | Not run |
| keeps the listening shell usable on a touch phone | `gui/web/e2e-compat/browser-matrix.spec.ts` | CSS / layout | Pass | Pass | Not run |
| takes a recording guest from microphone consent to a live level | `gui/web/e2e-compat/browser-matrix.spec.ts` | getUserMedia | Pass | Pass | Not run |
| keeps ruler, tiles, envelope and scroll range exact at 15 M px | `gui/web/e2e-compat/deep-zoom.spec.ts` | CSS / layout | Pass | Pass | Not run |
| snap ticks, mute regions and a live trim ghost share the ruler geometry | `gui/web/e2e-compat/timeline-geometry.spec.ts` | CSS / layout | Pass | Pass | Not run |
| short desktop lanes reach the horizontal end with classic scrollbars | `gui/web/e2e-compat/timeline-scroll-end.spec.ts` | CSS / layout | Pass | Pass | Not run |
| Wordbar handle release and exact Undo work across browsers | `gui/web/e2e-compat/transcript-wordbar.spec.ts` | Core flow | Not run | Pass | Not run |
| keeps Next, its selection and the following Script line reachable | `gui/web/e2e-compat/words-actionbar-header.spec.ts` | CSS / layout | Pass | Pass | Not run |
| phone Mix native edits and touch geometry across engines | `gui/web/e2e-compat/phone-mix.spec.ts` | Core flow | Pass | Pass | Not run |
| comment recovery keeps native disabled-button focus and sticky controls | `gui/web/e2e-compat/comment-undo.spec.ts` | Core flow | Not run | Pass | Not run |
| returns invalidated Undo focus to the visible current Inspector Close | `gui/web/e2e-compat/feedback-inspector-focus.spec.ts` | Core flow | Pass | Pass | Not run |
| outside focus stays on header Undo when a peer invalidates toast Undo | `gui/web/e2e-compat/feedback-inspector-focus.spec.ts` | Core flow | Pass | Pass | Not run |
| I reveals and focuses the Inspector for a clip panned off the Timeline | `gui/web/e2e-compat/inspector-anchor.spec.ts` | Core flow | Pass | Pass | Not run |
| native envelope owner cancels locally and ignores synthetic foreign events | `gui/web/e2e-compat/envelope-recovery.spec.ts` | Core flow | Pass | Pass | Not run |
| 568x320 phone envelope controls scroll into reach and preserve saved points | `gui/web/e2e-compat/envelope-short-phone.spec.ts` | CSS / layout | Pass | Pass | Not run |
| 667x375 phone envelope controls stay in reach and preserve saved points | `gui/web/e2e-compat/envelope-short-phone.spec.ts` | CSS / layout | Pass | Pass | Not run |
| 740x360 phone envelope controls stay in reach and preserve saved points | `gui/web/e2e-compat/envelope-short-phone.spec.ts` | CSS / layout | Pass | Pass | Not run |
| 767x375 phone envelope controls stay in reach and preserve saved points | `gui/web/e2e-compat/envelope-short-phone.spec.ts` | CSS / layout | Pass | Pass | Not run |
| Invite touch affordances work in the compatibility browser | `gui/web/e2e-compat/touch-affordances.spec.ts` | CSS / layout | Pass | Pass | Not run |
| clip Inspector touch affordances work in the compatibility browser | `gui/web/e2e-compat/touch-affordances.spec.ts` | CSS / layout | Pass | Pass | Not run |
| a phone held sideways keeps at least two whole compact lanes and Undo in reach | `gui/web/e2e-compat/phone-chrome.spec.ts` | CSS / layout | Pass | Pass | Not run |
| a phone in portrait keeps Undo and Redo in the header, the corner controls on one row and four whole lanes | `gui/web/e2e-compat/phone-chrome.spec.ts` | CSS / layout | Pass | Pass | Not run |
| a 360px phone keeps the range toggle, Zoom, Undo and Redo whole and in reach, and Zoom runs | `gui/web/e2e-compat/phone-chrome.spec.ts` | CSS / layout | Pass | Pass | Not run |
| Keep decides one queue item at a thumb-sized target, then one Undo brings it back | `gui/web/e2e-compat/phone-chrome.spec.ts` | CSS / layout | Pass | Pass | Not run |
| the phone timeline shows Undo and Redo | `gui/web/e2e-compat/phone-chrome.spec.ts` | CSS / layout | Pass | Pass | Not run |
| iPad header keeps two rows and clamps a long name to two lines | `gui/web/e2e-compat/track-header-names.spec.ts` | CSS / layout | Pass | Pass | Not run |
| a short touch lane puts Mute and Solo beside the name | `gui/web/e2e-compat/track-header-names.spec.ts` | CSS / layout | Pass | Pass | Not run |
| the Inspector Name field wraps and grows to fit a long name, and centres a short one | `gui/web/e2e-compat/track-header-names.spec.ts` | CSS / layout | Pass | Pass | Not run |
| a cut name's tip opens at 500 ms beside the header, clear of its Mute and Solo, stays open along a one-pixel walk, and Escape closes it | `gui/web/e2e-compat/track-header-names.spec.ts` | Core flow | Pass | Pass | Not run |
| hover at 500 ms draws the bubble keyboard focus draws, in light | `gui/web/e2e-compat/tooltip.spec.ts` | Core flow | Pass | Pass | Not run |
| hover at 500 ms draws the bubble keyboard focus draws, in dark | `gui/web/e2e-compat/tooltip.spec.ts` | Core flow | Pass | Pass | Not run |
| a neighbour opens at once, the bubble can be reached and takes no click | `gui/web/e2e-compat/tooltip.spec.ts` | Core flow | Pass | Pass | Not run |
| a clip's tip leaves when the pointer works away from its spot | `gui/web/e2e-compat/tooltip.spec.ts` | Core flow | Pass | Pass | Not run |
| a focus bubble holds only for a pointer that came from its control | `gui/web/e2e-compat/tooltip.spec.ts` | Core flow | Pass | Pass | Not run |
| a marker the arrows leave and come back to shows its tip | `gui/web/e2e-compat/tooltip.spec.ts` | Core flow | Pass | Pass | Not run |
| content moving under a still pointer opens nothing and takes an open tip with it | `gui/web/e2e-compat/tooltip.spec.ts` | Core flow | Pass | Pass | Not run |
| a drag across a marker opens nothing | `gui/web/e2e-compat/tooltip.spec.ts` | Core flow | Pass | Pass | Not run |
| a hover tip stays when Tab then lands on its control | `gui/web/e2e-compat/tooltip.spec.ts` | Core flow | Pass | Pass | Not run |
| one Escape closes the focus tip and still reaches the dialog | `gui/web/e2e-compat/tooltip.spec.ts` | Core flow | Pass | Pass | Not run |
| the tip of a 450-word cut stays inside the window | `gui/web/e2e-compat/tooltip.spec.ts` | CSS / layout | Pass | Pass | Not run |
| a tap and a 600 ms hold open nothing | `gui/web/e2e-compat/tooltip.spec.ts` | CSS / layout | Pass | Pass | Not run |
| Tab out of the View popover shows the eye's tip after a tap | `gui/web/e2e-compat/tooltip.spec.ts` | Core flow | Pass | Pass | Not run |
| a held Enter on Undo sends one undo | `gui/web/e2e-compat/gated-controls.spec.ts` | Core flow | Pass | Pass | Not run |
| Space after a clicked Undo does not undo again | `gui/web/e2e-compat/gated-controls.spec.ts` | Core flow | Pass | Pass | Not run |
| Space plays after Zoom out is clicked into its limit | `gui/web/e2e-compat/gated-controls.spec.ts` | Core flow | Pass | Pass | Not run |
| a press on a gate leaves a focused field focused | `gui/web/e2e-compat/gated-controls.spec.ts` | Core flow | Pass | Pass | Not run |
| keyboard focus stays on Undo after it gates | `gui/web/e2e-compat/gated-controls.spec.ts` | Core flow | Pass | Pass | Not run |
| a History button and the snapshot submit | `gui/web/e2e-compat/gated-controls.spec.ts` | Core flow | Pass | Pass | Not run |
| an export format toggle | `gui/web/e2e-compat/gated-controls.spec.ts` | Core flow | Pass | Pass | Not run |
| a command button | `gui/web/e2e-compat/gated-controls.spec.ts` | Core flow | Pass | Pass | Not run |
| an Action bar verb | `gui/web/e2e-compat/gated-controls.spec.ts` | Core flow | Pass | Pass | Not run |
| holding and dragging a seam edge, with nothing focused, opens nothing | `gui/web/e2e-compat/tooltip.spec.ts` | Core flow | Pass | Pass | Not run |
| 932x430: the edited lane stays beside the card and Time and Remove are in reach | `gui/web/e2e-compat/landscape-envelope-sheet.spec.ts` | CSS / layout | Pass | Pass | Not run |
| 932x430: Time, Level and Remove are visible with the lane, and with the keyboard up | `gui/web/e2e-compat/landscape-envelope-sheet.spec.ts` | CSS / layout | Pass | Pass | Not run |
| 932x430: Level and Remove run from inside the sheet | `gui/web/e2e-compat/landscape-envelope-sheet.spec.ts` | CSS / layout | Pass | Pass | Not run |
| 914x331: the edited lane stays beside the card and Time and Remove are in reach | `gui/web/e2e-compat/landscape-envelope-sheet.spec.ts` | CSS / layout | Pass | Pass | Not run |
| 914x331: Time, Level and Remove are visible with the lane, and with the keyboard up | `gui/web/e2e-compat/landscape-envelope-sheet.spec.ts` | CSS / layout | Pass | Pass | Not run |
| 914x331: Level and Remove run from inside the sheet | `gui/web/e2e-compat/landscape-envelope-sheet.spec.ts` | CSS / layout | Pass | Pass | Not run |
| an open envelope point survives rotating from portrait to landscape | `gui/web/e2e-compat/landscape-envelope-sheet.spec.ts` | CSS / layout | Pass | Pass | Not run |
| the Edit corner covers no lane at 844x390, and every guest M and S is hit-testable | `gui/web/e2e-compat/edit-corner-lanes.spec.ts` | CSS / layout | Pass | Pass | Not run |
| 1194x834 iPad landscape keeps Time and Level stacked with Remove below them | `gui/web/e2e-compat/landscape-envelope-sheet.spec.ts` | CSS / layout | Pass | Pass | Not run |
| 932x430 phone landscape keeps Time and Level stacked with Remove below them, in the Inspector card | `gui/web/e2e-compat/landscape-envelope-sheet.spec.ts` | CSS / layout | Pass | Pass | Not run |
| 914x331 idle: a touch tap on the guest track header opens its details and reaches Show volume envelope | `gui/web/e2e-compat/landscape-envelope-sheet.spec.ts` | CSS / layout | Pass | Pass | Not run |
| 667x375 phone shell idle: the marker rows stay pinned under the ruler | `gui/web/e2e-compat/landscape-envelope-sheet.spec.ts` | CSS / layout | Pass | Pass | Not run |
| 667x500 phone shell idle: the marker rows stay pinned under the ruler | `gui/web/e2e-compat/landscape-envelope-sheet.spec.ts` | CSS / layout | Pass | Pass | Not run |
| 914x331 idle: the marker rows stay pinned under the ruler | `gui/web/e2e-compat/landscape-envelope-sheet.spec.ts` | CSS / layout | Pass | Pass | Not run |
| 932x430 idle: the marker rows stay pinned under the ruler | `gui/web/e2e-compat/landscape-envelope-sheet.spec.ts` | CSS / layout | Pass | Pass | Not run |
| 1194x834 idle: the marker rows stay pinned under the ruler | `gui/web/e2e-compat/landscape-envelope-sheet.spec.ts` | CSS / layout | Pass | Pass | Not run |
| 1024x768 idle: the marker rows stay pinned under the ruler | `gui/web/e2e-compat/landscape-envelope-sheet.spec.ts` | CSS / layout | Pass | Pass | Not run |
| a soloed track keeps Clear solo tappable at the top of the timeline at 914x331 while the envelope sheet is open | `gui/web/e2e-compat/landscape-envelope-sheet.spec.ts` | CSS / layout | Pass | Pass | Not run |
| 360x640 phone Edit overview paints one focus ring on the strip, not on its touch box | `gui/web/e2e-compat/overview-focus-ring.spec.ts` | CSS / layout | Pass | Pass | Not run |
| fresh short landscape exposes both tracks and keeps their Mute and Solo reachable | `gui/web/e2e-compat/adaptive-panels.spec.ts` | CSS / layout | Pass | Pass | Not run |
| the corner controls leave their targets clear | `gui/web/e2e-compat/adaptive-panels.spec.ts` | CSS / layout | Pass | Pass | Not run |
| a native guest Mute center tap stays at scrollTop zero while acknowledgment is pending | `gui/web/e2e-compat/adaptive-panels.spec.ts` | CSS / layout | Pass | Pass | Not run |
| phone shells keep every control a finger can use at 360, 390 and 767 wide | `gui/web/e2e-compat/reachability-sweep.spec.ts` | CSS / layout | Pass | Pass | Not run |
| phone shells keep the Audio error pill and Retry a finger can use at 360, 390 and 767 wide at 100% text, at 360 and 390 at 150% text and at 767 at 200% text | `gui/web/e2e-compat/reachability-sweep.spec.ts` | CSS / layout | Pass | Pass | Not run |
| loaded tablet Player stays reachable at 200% text | `gui/web/e2e-compat/reachability-sweep.spec.ts` | CSS / layout | Pass | Pass | Not run |
| the first mouse press closes the tablet Inspector when switching from touch mode | `gui/web/e2e-compat/reachability-sweep.spec.ts` | CSS / layout | Pass | Pass | Not run |
| tablet and desktop shells keep every control a finger can use across 768 to 1195 wide | `gui/web/e2e-compat/reachability-sweep.spec.ts` | CSS / layout | Pass | Pass | Not run |
| a phone held sideways and an iPad keep every control a finger can use | `gui/web/e2e-compat/reachability-sweep.spec.ts` | CSS / layout | Pass | Pass | Not run |
| a track with an envelope and an effect chain keeps every control a finger can use | `gui/web/e2e-compat/reachability-sweep.spec.ts` | CSS / layout | Pass | Pass | Not run |
| pending-edit and transcript-word Inspector bodies keep every control reachable | `gui/web/e2e-compat/reachability-sweep.spec.ts` | CSS / layout | Pass | Pass | Not run |
| the tablet clip sheet shows its rows and leaves its commands to the Action bar | `gui/web/e2e-compat/selection-sheet-zones.spec.ts` | CSS / layout | Pass | Pass | Not run |
| the phone sheet shows its rows and leaves its commands to the dock | `gui/web/e2e-compat/selection-sheet-zones.spec.ts` | CSS / layout | Pass | Pass | Not run |
| agent range controls stay reachable from a tablet clip sheet | `gui/web/e2e-compat/selection-agent-range-reachability.spec.ts` | CSS / layout | Pass | Pass | Not run |
| a zero-start agent range arriving at the short-tablet column stays reachable | `gui/web/e2e-compat/selection-agent-range-reachability.spec.ts` | CSS / layout | Pass | Pass | Not run |
| a tablet track sheet owns the agent range controls | `gui/web/e2e-compat/selection-agent-range-reachability.spec.ts` | CSS / layout | Pass | Pass | Not run |
| agent range arrival and removal keep the short-tablet column reachable | `gui/web/e2e-compat/selection-agent-range-reachability.spec.ts` | CSS / layout | Pass | Pass | Not run |
| an iPad Air 1180 wide in landscape keeps Select range in the corner and the add-track button | `gui/web/e2e-compat/phone-chrome.spec.ts` | CSS / layout | Pass | Pass | Not run |
| a long press then a drag selects a word range, and the sheet clears it with no step buttons | `gui/web/e2e-compat/transcript-touch-range.spec.ts` | CSS / layout | Pass | Pass | Not run |
| a finger that moves before the hold scrolls and selects nothing | `gui/web/e2e-compat/transcript-touch-range.spec.ts` | CSS / layout | Pass | Pass | Not run |
| an iPad Pro 11 1194 wide in landscape keeps Select range in the corner and the add-track button (#1674) | `gui/web/e2e-compat/phone-chrome.spec.ts` | CSS / layout | Pass | Pass | Not run |
| native Tab keeps every Stage bar indicator inside its clip | `gui/web/e2e-compat/phone-navigation-focus.spec.ts` | CSS / layout | Pass | Pass | Not run |
| Smooth all joins in the track bar More menu stays inside a 390 and a 393 wide phone viewport in both detents and works | `gui/web/e2e-compat/menu-viewport.spec.ts` | CSS / layout | Pass | Pass | Not run |
| an app toast stays topmost and tappable over the Project menu opened after it | `gui/web/e2e-compat/menu-viewport.spec.ts` | CSS / layout | Pass | Pass | Not run |
| an app toast stays topmost and tappable over the Project menu that was open before it | `gui/web/e2e-compat/menu-viewport.spec.ts` | CSS / layout | Pass | Pass | Not run |
| every native compact Tab target paints its focus indicator inside actual clips | `gui/web/e2e-compat/compact-painted-focus.spec.ts` | CSS / layout | Pass | Pass | Not run |
| one finger moving never edits; a long-press arms, and the armed point drags in time and level | `gui/web/e2e-compat/touch-grammar.spec.ts` | Core flow | Pass | Pass | Not run |
| at 390x844 by default, one finger dragging a selected clip's trim end trims it at once and the drawer still opens at half height | `gui/web/e2e-compat/touch-grammar.spec.ts` | Core flow | Pass | Pass | Not run |
| a long-press arms a clip, which moves in time only, holds at its neighbour's edge and saves there | `gui/web/e2e-compat/touch-grammar.spec.ts` | Core flow | Pass | Pass | Not run |
| an armed drag holds at a soft boundary, and saves there | `gui/web/e2e-compat/touch-grammar.spec.ts` | Core flow | Pass | Pass | Not run |
| a second finger cancels an armed clip move | `gui/web/e2e-compat/touch-grammar.spec.ts` | Core flow | Pass | Pass | Not run |
| a long-press on empty space opens the create menu; Add volume point adds one there | `gui/web/e2e-compat/touch-grammar.spec.ts` | Core flow | Pass | Pass | Not run |
| a long-press past the last clip opens the create menu and selects no text | `gui/web/e2e-compat/touch-grammar.spec.ts` | Core flow | Pass | Pass | Not run |
| in a short viewport the create menu stays in view off the finger, and lifting without moving saves nothing | `gui/web/e2e-compat/touch-grammar.spec.ts` | Core flow | Pass | Pass | Not run |
| tablet landscape at 200% text still lets Zoom hit the ruler | `gui/web/e2e-compat/touch-grammar.spec.ts` | CSS / layout | Pass | Pass | Not run |
| the create menu reaches every item and stays off the finger at every text size and screen height | `gui/web/e2e-compat/touch-grammar.spec.ts` | Core flow | Pass | Pass | Not run |
| a create menu taller than 90% of the screen, with room beside the finger, is not cut to 90% | `gui/web/e2e-compat/touch-grammar.spec.ts` | Core flow | Pass | Pass | Not run |
| a second finger cancels an armed drag and the create menu | `gui/web/e2e-compat/touch-grammar.spec.ts` | Core flow | Pass | Pass | Not run |
| #1135: a long-press at a join offers the ripple trim, which shows where later clips go | `gui/web/e2e-compat/touch-grammar.spec.ts` | Core flow | Pass | Pass | Not run |
| #1154: a touch ripple trim over the guest's speech applies as one manual trim | `gui/web/e2e-compat/touch-grammar.spec.ts` | Core flow | Pass | Pass | Not run |
| #1135: a plain mouse grab at a join rolls it, as on main | `gui/web/e2e-compat/touch-grammar.spec.ts` | Core flow | Pass | Pass | Not run |
| the sheet follows the finger on its grip; a flick opens or closes it, the arrow keys step it | `gui/web/e2e-compat/touch-grammar.spec.ts` | Core flow | Pass | Pass | Not run |
| iPhone envelope Time field is at least 16px | `gui/web/e2e-compat/touch-field-size.spec.ts` | CSS / layout | Pass | Pass | Not run |
| iPhone comment field is at least 16px | `gui/web/e2e-compat/touch-field-size.spec.ts` | CSS / layout | Pass | Pass | Not run |
| chip: slid on, settled, slid along the axis | `gui/web/e2e-compat/touch-drawer.spec.ts` | Core flow | Pass | Pass | Not run |
| chip: lifted at the origin, chip pressed again, slid along the axis | `gui/web/e2e-compat/touch-drawer.spec.ts` | Core flow | Pass | Pass | Not run |
| chip: slid on and lifted without moving | `gui/web/e2e-compat/touch-drawer.spec.ts` | Core flow | Pass | Pass | Not run |
| chip: rested a long press, then dragged off the axis (no grab) | `gui/web/e2e-compat/touch-drawer.spec.ts` | Core flow | Pass | Pass | Not run |
| no grab while passing over chips or moving off the axis | `gui/web/e2e-compat/touch-drawer.spec.ts` | Core flow | Pass | Pass | Not run |
| the half sheet leaves the selection in view; the dock detent keeps its verbs; the grip toggles them | `gui/web/e2e-compat/touch-drawer.spec.ts` | Core flow | Pass | Pass | Not run |
| dragging the grip down past the dock clears the selection: portrait-390 | `gui/web/e2e-compat/touch-drawer.spec.ts` | Core flow | Pass | Pass | Not run |
| a pending edit's Cut and Keep stay reachable on the sheet at enlarged text sizes | `gui/web/e2e-compat/touch-drawer.spec.ts` | Core flow | Pass | Pass | Not run |
| both themes and reduced motion with the sheet open | `gui/web/e2e-compat/touch-drawer.spec.ts` | Core flow | Pass | Pass | Not run |
| a timeline tap while a track's sheet is open selects, and Inspect opens the sheet at half: portrait-390 | `gui/web/e2e-compat/touch-drawer.spec.ts` | Core flow | Pass | Pass | Not run |
| a point added from a track's sheet shows its fields in the sheet: portrait-390 | `gui/web/e2e-compat/touch-drawer.spec.ts` | Core flow | Pass | Pass | Not run |
| a second finger cancels the drag and pinches (portrait-360) | `gui/web/e2e-compat/touch-pinch.spec.ts` | Core flow | Pass | Pass | Not run |
| a second finger cancels the drag and pinches (landscape-844) | `gui/web/e2e-compat/touch-pinch.spec.ts` | Core flow | Pass | Pass | Not run |
| timeline text takes no selection or callout | `gui/web/e2e-compat/touch-selection.spec.ts` | CSS / layout | Pass | Pass | Not run |
| no shell row draws over the strip, nor the strip over it: portrait-360 | `gui/web/e2e-compat/touch-strip-stacking.spec.ts` | CSS / layout | Pass | Pass | Not run |
| no shell row draws over the strip, nor the strip over it: landscape-636 | `gui/web/e2e-compat/touch-strip-stacking.spec.ts` | CSS / layout | Pass | Pass | Not run |
| the Cut anyway waiver survives a short to tall tablet resize | `gui/web/e2e-compat/action-bar-lifecycle.spec.ts` | Core flow | Pass | Pass | Not run |
| the Action bar keeps Cut and Keep reachable beside the selection | `gui/web/e2e-compat/action-bar-ruler.spec.ts` | CSS / layout | Pass | Pass | Not run |
| Action bar: a marker added while it floats leaves the one-row lane where it was and the bar clear of it | `gui/web/e2e-compat/action-bar-reflow.spec.ts` | CSS / layout | Pass | Pass | Not run |
| Action bar: Cut and Keep stay reachable after 720 to 360 to 260 | `gui/web/e2e-compat/action-bar-reflow.spec.ts` | CSS / layout | Pass | Pass | Not run |
| Auto drags directly when a step is 4 px wide at a deep zoom | `gui/web/e2e-compat/precision-drag.spec.ts` | Core flow | Pass | Pass | Not run |
| jog: a ripple over the guest's speech applies as one manual trim | `gui/web/e2e-compat/precision-drag.spec.ts` | Core flow | Pass | Pass | Not run |
| jog: a second finger cancels the drag and saves nothing | `gui/web/e2e-compat/precision-drag.spec.ts` | Core flow | Pass | Pass | Not run |
| jog: moves a trim end exactly one 10 ms step and saves it | `gui/web/e2e-compat/precision-drag.spec.ts` | Core flow | Pass | Pass | Not run |
| jog: a tap outside the pad finishes and saves | `gui/web/e2e-compat/precision-drag.spec.ts` | Core flow | Pass | Pass | Not run |
| a document state load the server never answers shows the project failure cover whose Try again recovers | `gui/web/e2e-compat/initial-load-recovery.spec.ts` | Core flow | Pass | Pass | Not run |
| the failure cover sits in view, not under the fixed shell, and its Try again recovers | `gui/web/e2e-compat/initial-load-recovery.spec.ts` | Core flow | Pass | Pass | Not run |
| saved feedback stays clear of the sheet's dock and grip at half and full | `gui/web/e2e-compat/compact-feedback-detents.spec.ts` | CSS / layout | Pass | Pass | Not run |
| automatic Full returns to Half after a short phone returns to portrait | `gui/web/e2e-compat/inspector-auto-fit.spec.ts` | CSS / layout | Pass | Pass | Not run |
| manual Full remains Full after a short phone returns to portrait | `gui/web/e2e-compat/inspector-auto-fit.spec.ts` | CSS / layout | Pass | Pass | Not run |
| Undo and Redo stay reachable in the App header with the Inspector sheet open | `gui/web/e2e-compat/compact-history-persistence.spec.ts` | CSS / layout | Pass | Pass | Not run |
| holding A with nothing selected plays the original and restores on keyup | `gui/web/e2e-compat/hold-a-original.spec.ts` | Core flow | Pass | Pass | Not run |
| A restores the original when the window loses focus | `gui/web/e2e-compat/hold-a-original.spec.ts` | Core flow | Pass | Pass | Not run |
| A restores the original when the tab is hidden | `gui/web/e2e-compat/hold-a-original.spec.ts` | Core flow | Pass | Pass | Not run |
| the guest keep-alive loads from a blob under the page CSP | `gui/web/e2e-compat/guest-keep-alive.spec.ts` | Audio playback | Pass | Pass | Not run |
| a scrolled reader's word stays where it was through a host cut above it | `gui/web/e2e-compat/guest-transcript-reading.spec.ts` | CSS / layout | Pass | Pass | Not run |
| a scrolled reader's word stays where it was through a refresh for a host cut above it | `gui/web/e2e-compat/guest-transcript-reading.spec.ts` | CSS / layout | Pass | Pass | Not run |
| a following guest, paused, keeps its view still while the Script refreshes | `gui/web/e2e-compat/guest-transcript-reading.spec.ts` | CSS / layout | Pass | Pass | Not run |
| a following guest, playing, keeps its view still while the Script refreshes | `gui/web/e2e-compat/guest-transcript-reading.spec.ts` | CSS / layout | Pass | Pass | Not run |
| a following guest holds its view still through a second refresh, wherever the playhead went | `gui/web/e2e-compat/guest-transcript-reading.spec.ts` | CSS / layout | Pass | Pass | Not run |
| stays strictly absent with zero /api/video requests when PODCAST_VIDEO is off | `gui/web/e2e-compat/video-studio-compat.spec.ts` | Core flow | Pass | Pass | Not run |
| opens Video studio sheet, switches tabs, previews a camera while Alt+1 is held, closes on Escape, and passes axe on Chromium and WebKit | `gui/web/e2e-compat/video-studio-compat.spec.ts` | Core flow | Pass | Pass | Not run |
| keeps phone strictly audio-only with zero /api/video requests when PODCAST_VIDEO is off | `gui/web/e2e-compat/video-studio-compat.spec.ts` | CSS / layout | Pass | Pass | Not run |
| renders PhoneVideoControls and exercises Off -> Mini and Workspace toggles on Chromium and WebKit | `gui/web/e2e-compat/video-studio-compat.spec.ts` | CSS / layout | Pass | Pass | Not run |
| exercises Monitor preview preparation, live lower-third overlay, and Reframe crop, captions, and arrow keys on Chromium and WebKit | `gui/web/e2e-compat/video-studio-compat.spec.ts` | Core flow | Pass | Pass | Not run |
| fills overlay times from the playhead, picks a person, saves an inline edit, and jumps to Monitor on Chromium and WebKit | `gui/web/e2e-compat/video-studio-compat.spec.ts` | Core flow | Pass | Pass | Not run |
| scans Riverside folder, shows Cameras badges, Monitor framing/filmstrip sprites, and hydrates Reframe framing and captions on Chromium and WebKit | `gui/web/e2e-compat/video-studio-compat.spec.ts` | Core flow | Pass | Pass | Not run |
| exports the episode and a clip with Burn captions, then opens Monitor on Chromium and WebKit | `gui/web/e2e-compat/video-studio-compat.spec.ts` | Core flow | Pass | Pass | Not run |
| Auto-frame crops the show in the Phone preview, and a picked camera shows its crop box on Chromium and WebKit | `gui/web/e2e-compat/video-studio-compat.spec.ts` | CSS / layout | Pass | Pass | Not run |
| opens the show's picture in its own window, takes keys there, and comes back on Chromium and WebKit | `gui/web/e2e-compat/video-edit-compat.spec.ts` | Core flow | Pass | Pass | Not run |
| moves and trims an overlay on the timeline with the mouse on Chromium and WebKit | `gui/web/e2e-compat/video-edit-compat.spec.ts` | Core flow | Pass | Pass | Not run |
| changes a shot's camera from the timeline, and frames a shot by dragging the crop on Chromium and WebKit | `gui/web/e2e-compat/video-edit-compat.spec.ts` | Core flow | Pass | Pass | Not run |
| gives shots and overlays on the timeline the touch floor on Chromium and WebKit | `gui/web/e2e-compat/video-edit-compat.spec.ts` | CSS / layout | Pass | Pass | Not run |
| keeps Guest Review strictly audio-only with zero /api/video requests when PODCAST_VIDEO is off | `gui/web/e2e-compat/video-guest-compat.spec.ts` | Core flow | Pass | Pass | Not run |
| renders Guest Review picture, toggles data saver, attaches/removes frame, and passes axe on Chromium and WebKit | `gui/web/e2e-compat/video-guest-compat.spec.ts` | Core flow | Pass | Pass | Not run |
| renders Guest Review picture with 9:16 portrait aspect geometry, passes axe, and avoids overflow on Chromium and WebKit | `gui/web/e2e-compat/video-guest-compat.spec.ts` | CSS / layout | Pass | Pass | Not run |
| keeps Record room strictly audio-only with zero camera requests when PODCAST_VIDEO is off | `gui/web/e2e-compat/video-guest-compat.spec.ts` | getUserMedia | Pass | Pass | Not run |
| renders Record room Live video with deny-by-default camera and preflight, passing axe on Chromium and WebKit | `gui/web/e2e-compat/video-guest-compat.spec.ts` | getUserMedia | Pass | Pass | Not run |
| keeps /rec/<token> strictly audio-only with zero video DOM or camera requests when video_enabled is off | `gui/web/e2e-compat/video-record-compat.spec.ts` | getUserMedia | Pass | Pass | Not run |
| fails closed with zero Live room video DOM when video_enabled is true without video capability | `gui/web/e2e-compat/video-record-compat.spec.ts` | Core flow | Pass | Pass | Not run |
| renders Live room video on desktop with preflight, camera mode toggle, and OPFS context on Chromium and WebKit | `gui/web/e2e-compat/video-record-compat.spec.ts` | getUserMedia | Pass | Pass | Not run |
| adapts Live room video cleanly to 390x844 phone viewport with touch controls, zero overflow, and axe clean | `gui/web/e2e-compat/video-record-compat.spec.ts` | CSS / layout | Pass | Pass | Not run |
| keeps InviteSheet audio-only with zero Record video checkbox or Video badge when PODCAST_VIDEO is off | `gui/web/e2e-compat/video-record-compat.spec.ts` | Core flow | Pass | Pass | Not run |
| shows unchecked Record video opt-in on InviteSheet when PODCAST_VIDEO is on, forwards with_video only when checked, and renders Video room pill on Chromium and WebKit | `gui/web/e2e-compat/video-record-compat.spec.ts` | Core flow | Pass | Pass | Not run |
| pauses Live room video preview cleanly with Camera paused in Audio-only mode and resumes on Camera on across Chromium and WebKit | `gui/web/e2e-compat/video-record-compat.spec.ts` | getUserMedia | Pass | Pass | Not run |
| enforces single overlay row on phone viewports with Single row pill, no Row field, and a hint that Save moves an overlay to row 1 on Chromium and WebKit | `gui/web/e2e-compat/video-overlays-review-compat.spec.ts` | CSS / layout | Pass | Pass | Not run |
| wraps Overlays segmented controls, font picker, and m:ss.s fields cleanly at 200% text on phone 390x844 on Chromium and WebKit | `gui/web/e2e-compat/video-overlays-review-compat.spec.ts` | CSS / layout | Pass | Pass | Not run |
| renders Overlays tab cleanly at 200% text on desktop 1280x800 and 1024x768 with long names and m:ss.s time inputs on Chromium and WebKit | `gui/web/e2e-compat/video-overlays-review-compat.spec.ts` | CSS / layout | Pass | Pass | Not run |
| recovers Export readiness via Retry and forwards optional output_path on Export video on Chromium and WebKit | `gui/web/e2e-compat/video-overlays-review-compat.spec.ts` | Core flow | Pass | Pass | Not run |
| renders Guest Review portrait 9:16 stage and recovers still image via Retry picture on Chromium and WebKit | `gui/web/e2e-compat/video-overlays-review-compat.spec.ts` | Core flow | Pass | Pass | Not run |
| recovers Settings -> Video cache via Retry and updates usage via Refresh on Chromium and WebKit | `gui/web/e2e-compat/video-overlays-review-compat.spec.ts` | Core flow | Pass | Pass | Not run |
| recovers VideoMonitor via Retry after initial cameras failure and refreshes cameras via toolbar Refresh on Chromium and WebKit | `gui/web/e2e-compat/video-monitor-consent-compat.spec.ts` | Core flow | Pass | Pass | Not run |
| recovers VideoIngestPanel via Refresh cameras after initial cameras failure and renders camera cards cleanly on Chromium and WebKit | `gui/web/e2e-compat/video-monitor-consent-compat.spec.ts` | Core flow | Pass | Pass | Not run |
| renders video-aware JoinSheet consent copy when video-capable, keeps audio-only copy for J3 rooms, and enforces reduced-motion tile guard on Chromium and WebKit | `gui/web/e2e-compat/video-monitor-consent-compat.spec.ts` | CSS / layout | Pass | Pass | Not run |
| shows VideoPrepareStatus building, cache-full, and disk-low states with Cancel and Try again controls on Chromium and WebKit | `gui/web/e2e-compat/video-monitor-consent-compat.spec.ts` | Core flow | Pass | Pass | Not run |
| releases detached HTMLVideoElement sources cleanly via releaseVideoOnceGone on layout switch and sheet close on Chromium and WebKit | `gui/web/e2e-compat/video-monitor-consent-compat.spec.ts` | Core flow | Pass | Pass | Not run |
| shows zero-camera fallback with Open Cameras on Reframe, Overlays, and Export tabs and switches to Cameras on Chromium and WebKit | `gui/web/e2e-compat/video-workspace-reload-compat.spec.ts` | Core flow | Pass | Pass | Not run |
| recovers VideoReframePanel via Retry after initial cameras failure and updates cameras via toolbar Refresh on Chromium and WebKit | `gui/web/e2e-compat/video-workspace-reload-compat.spec.ts` | Core flow | Pass | Pass | Not run |
| recovers failed VideoMonitor slot still image on the exact same URL via toolbar Refresh on Chromium and WebKit | `gui/web/e2e-compat/video-workspace-reload-compat.spec.ts` | Core flow | Pass | Pass | Not run |
| recovers failed PhoneVideoControls preview still image on the exact same URL via Refresh cameras on Chromium and WebKit | `gui/web/e2e-compat/video-workspace-reload-compat.spec.ts` | CSS / layout | Pass | Pass | Not run |
| keeps Deliver readiness free of /api/video/export/readiness and omits the Video row when PODCAST_VIDEO is off on Chromium and WebKit | `gui/web/e2e-compat/video-workspace-reload-compat.spec.ts` | Core flow | Pass | Pass | Not run |
| shows Deliver Video readiness row in needs-you and done states and routes Fix to Edit on Chromium and WebKit | `gui/web/e2e-compat/video-workspace-reload-compat.spec.ts` | Core flow | Pass | Pass | Not run |
| renders PhoneVideoControls cleanly at 320x568 with 44px tap targets, 56x44 angle tiles, and axe clean on Chromium and WebKit | `gui/web/e2e-compat/video-phone-ergonomics-compat.spec.ts` | CSS / layout | Pass | Pass | Not run |
| clamps PhoneVideoControls Full preview height at 667x375 short landscape without overflow on Chromium and WebKit | `gui/web/e2e-compat/video-phone-ergonomics-compat.spec.ts` | CSS / layout | Pass | Pass | Not run |
| scales PhoneVideoControls cleanly at 200% text with zero overflow and 44px tap targets on Chromium and WebKit | `gui/web/e2e-compat/video-phone-ergonomics-compat.spec.ts` | CSS / layout | Pass | Pass | Not run |
| renders long camera names cleanly at 200% text on 320x568 narrow phone with zero overflow and 44px tap targets on Chromium and WebKit | `gui/web/e2e-compat/video-phone-ergonomics-compat.spec.ts` | CSS / layout | Pass | Pass | Not run |
| renders long camera names cleanly at 200% text on 390x844 across PhoneVideoControls and phone VideoMonitor with zero overflow on Chromium and WebKit | `gui/web/e2e-compat/video-phone-ergonomics-compat.spec.ts` | CSS / layout | Pass | Pass | Not run |
| renders 5-up, 6-up, and 9-up grid layouts in VideoMonitor with expected row geometry, zero overflow, and axe clean on Chromium and WebKit | `gui/web/e2e-compat/video-grid-9up-compat.spec.ts` | CSS / layout | Pass | Pass | Not run |
| advances 9-up grid playback across a proxy piece boundary with early-next-piece fetch, zero slates, and zero blank tiles on Chromium and WebKit | `gui/web/e2e-compat/video-grid-9up-compat.spec.ts` | Core flow | Pass | Pass | Not run |
| wraps 6-up and 9-up grids and toolbar controls cleanly on a 390x844 phone viewport with zero overflow and axe clean on Chromium and WebKit | `gui/web/e2e-compat/video-grid-9up-compat.spec.ts` | CSS / layout | Pass | Pass | Not run |
| desktop Video studio holds 200% text and very long camera names cleanly at 1280x800 | `gui/web/e2e-compat/video-desktop-200pct-compat.spec.ts` | CSS / layout | Pass | Pass | Not run |
| desktop Video studio holds 200% text and very long camera names cleanly at narrow 1024x768 | `gui/web/e2e-compat/video-desktop-200pct-compat.spec.ts` | CSS / layout | Pass | Pass | Not run |
| Reframe, Captions, and Export hold 200% text and very long camera names at 1280x800 | `gui/web/e2e-compat/video-reframe-export-200pct-compat.spec.ts` | CSS / layout | Pass | Pass | Not run |
| Reframe, Captions, and Export hold 200% text and very long camera names at narrow 1024x768 | `gui/web/e2e-compat/video-reframe-export-200pct-compat.spec.ts` | CSS / layout | Pass | Pass | Not run |
| Reframe, Captions, and Export hold 200% text and very long camera names at 390x844 phone | `gui/web/e2e-compat/video-reframe-export-200pct-compat.spec.ts` | CSS / layout | Pass | Pass | Not run |
| wraps ExportRangeOptions inside split popover at 1024x768 desktop without horizontal overflow on Chromium and WebKit | `gui/web/e2e-compat/ui-segmented-forced-colors-compat.spec.ts` | CSS / layout | Pass | Pass | Not run |
| wraps Settings Appearance and grows Deliver Range segments cleanly at 200% text across 1024x768 and 320x568 on Chromium and WebKit | `gui/web/e2e-compat/ui-segmented-forced-colors-compat.spec.ts` | CSS / layout | Pass | Pass | Not run |
| marks a gated, pressed icon-only choice while a save is held | `gui/web/e2e-compat/ui-segmented-forced-colors-compat.spec.ts` | CSS / layout | Pass | Pass | Not run |
| distinguishes active segmented and standalone ToggleButton controls in forced-colors mode on Chromium and WebKit | `gui/web/e2e-compat/ui-segmented-forced-colors-compat.spec.ts` | CSS / layout | Pass | Pass | Not run |

Two compat Chromium specs have exact main Chromium owners:

| Omitted compat spec | Retained main spec and helper | Exact shared profile |
| --- | --- | --- |
| `comment-undo.spec.ts` | `gui/web/e2e/comment-undo.spec.ts`, `exerciseCommentUndo` | 360x800, dark, default motion |
| `transcript-wordbar.spec.ts` | `gui/web/e2e/transcript-wordbar.spec.ts`, `checkWordbarOutsideRelease` | inherited Desktop Chrome viewport, default theme and motion |

Dated macOS local snapshot (not a threshold, #739/#747): core-flow landed track peaked at ~0.9999 (Chromium) / ~0.636 (WebKit), bounced WAV at ~0.892 (both), taking ~12.5–13.3 s on Chromium and ~15.5–18 s on WebKit.

Still manual (not covered by compat CI):
- Apple Safari (including Private Browsing), native mic permission prompts, and hardware capture.
- Firefox (pending-inspector layout tracked in [Follow-up](../ROADMAP.md#after-the-beta)).
- Physical mobile devices (#301; phone row emulates `iPhone 13`).
- Server-side live ASR and filler detection (`make e2e-slow`, `tests/test_tighten.py`).

`tests/test_browser_acceptance_matrix.py` enforces this table, the closed two-entry `CHROMIUM_MAIN_OWNERS` omission map, zero skips/filters, required #30 area coverage on both engines, and CI dispatch/aggregate wiring (fails loudly on non-literal `test.step`/test titles, `test()` + `test.step()` in one spec, or non-`"**/file.spec.ts"` `testIgnore` globs).

### E2E shard plan

`gui/web/e2e/shard-plan.json` assigns main Playwright specs by recorded seconds instead of Playwright's test-count `--shard`, which skews finish times. New specs run in the lightest shard until rebuilt (`python3 scripts/e2e_shards.py check`, guarded by `tests/test_e2e_shards.py`). Rebuild after adding/deleting specs or shard drift:

```sh
gh run download <run-id> --repo calebn/sharecut-studio \
  --pattern 'playwright-reports-main-*' --dir /tmp/e2e-reports/<run-id>
python3 scripts/e2e_shards.py build --shards <n> /tmp/e2e-reports/<run-id> [/tmp/e2e-reports/<other-run-id> ...]
python3 scripts/e2e_shards.py show
```

### Pytest shard plan

`tests/pytest-shard-plan.json` stores per-module durations for duration-balanced pytest sharding (`tests/test_pytest_sharding.py`, `tests/test_pytest_shard_plan.py`). Unlisted modules hash by test id until rebuilt, and stale keys are tolerated so deletions never break PRs. Rebuild from at least three recent full `pytest-reports-*` runs (`build` skips `<1000`-case `--no-cov` reports):

```sh
python3 scripts/pytest_shards.py build <run-id> <run-id> <run-id> [...]
python3 scripts/pytest_shards.py show
```

### Browser compatibility matrix notes

- WebKit compat requires `RECORDER_CONTEXT` (`permissions: ["microphone"]` → "Mock audio device 1") and `keeperContextSource` (`launchPersistentContext("")`, because ephemeral `browser.newContext()` raises `UnknownError` on `navigator.storage.getDirectory()` in WebKit). Both are harness-only in `gui/web/e2e/keeperContexts.ts`.
- Run locally via `cd gui/web && npm ci && npm run test:e2e:install && npm run build && npm run test:e2e:compat` (or `make test-web-e2e`; `E2E_BRANDED_CHROME=1` adds installed Chrome).

### Browser result publication

Browser CI jobs hold no secrets, run with read-only `GITHUB_TOKEN`, strip relay/object-store env vars, and mint synthetic per-run tokens, so full Playwright logs, `playwright-reports-<name>`, and `playwright-test-results-<name>` (traces, screenshots, `error-context.md`, 7-day retention) are published openly.

- **Axe policy:** never silence violations with ignore comments. `expectPageAxeClean` disables only `color-contrast` and `region` for dense DAW chrome; `expectReadingSurfaceAxeClean` keeps both enabled (`gui/web/e2e/axe.ts`).
- **Golden-ear:** `scripts/golden_ear_harness.py` is an owner listening harness, not a `make ci` job ([filler-cut-quality.md](filler-cut-quality.md) § Golden-ear protocol).

#### Decision: CI shows full failure details

<!-- decision
id: D-ci-shows-failures
status: accepted
date: 2026-11-20
decided-by: calebn
evidence:
- Owner: "Why would we hide literally anything?"
- #4006, #4048: a change that hid failure output was reverted
manual-review: the reviewer of a workflow change rejects hidden or suppressed test output
-->

CI on the public repository shows failing test names, errors and traces. Output is not hidden.

#### Fetching diagnostics from a cloud session

Cloud sessions lack GraphQL; query REST via `gh api`:

```sh
gh api 'repos/calebn/sharecut-studio/actions/runs?branch=<branch>&per_page=5'
gh api repos/calebn/sharecut-studio/actions/runs/<run>/jobs --jq '.jobs[] | select(.conclusion=="failure") | {id,name}'
gh api repos/calebn/sharecut-studio/actions/jobs/<id>/logs > job.log
gh api repos/calebn/sharecut-studio/actions/runs/<run>/artifacts --jq '.artifacts[] | {id,name}'
gh api repos/calebn/sharecut-studio/actions/artifacts/<artifact>/zip > a.zip && unzip -q a.zip -d a
```

### Decision: Keep develop CI under 10 minutes and run the full suite on the way to main

<!-- decision
id: D-ci-quick-develop-full-main
status: accepted
date: 2026-12-29
decided-by: calebn
evidence:
- Owner: "We need develop CI quicker" and the full suite runs on merge to main
- Owner: "I'd prefer to keep develop CI under 10 minutes if at all possible."
- decided 2026-12-15: develop ci under ten minutes
enforced-by:
- tests/test_ci_plan.py::test_every_pull_request_runs_the_smoke_tests
manual-review: whoever adds work to develop CI checks the run time
-->

A pull request into develop runs smoke checks and the tests for what changed.
The full suite runs on the way to main. The develop run should finish in under
10 minutes if at all possible; this is a target, not a hard timeout.

## PR pytest selection

`scripts/ci_plan.py` keeps ordinary PRs fast (`--no-cov`, no 95% floor; promotion runs the full suite): `docs`/`gui/web` subsets run only tests reading those paths, and other ordinary PRs run `SMOKE_TESTS`, changed test files, fast/named `src/` scans when `src/` changes, and reached test files up to `REACHED_BUDGET_SECONDS`. Unreached files wait for nightly promotion.

## PR Vitest selection

`gui/web/scripts/vitestSelection.ts` runs `vitest related` on PRs into `develop` (plus modules reading files via `fs`/`child_process`/`?raw`), falling back to the full Vitest suite on pushes, release PRs, dispatches, local `npm test`, or changes to `test.yml`, `src/test/setup.ts`, stylesheets setup imports, package/Vite/Vitest configs, or files outside `src/` and `e2e/`.

## Native workload selection

`scripts/ci_native.py` emits positive skip proofs (`"1"` skips; any other value or failed plan runs work) for `.github/workflows/desktop.yml` and `registry-backup-windows.yml`.

- `desktop.yml` PR `paths` exclusions must match `DESKTOP_PR_EXCLUSIONS` (`tests/test_native_ci_plan.py`); unknown paths/contracts fail safe to all families.
- Keep a native family whenever backend changes can reach its tests, fixtures, or autouse imports unless a clean boundary is proved.
- `debleed-kernels` (`PODCAST_BUILD_KERNELS=1`) compiles across Linux, macOS, and Windows and verifies byte-parity against numpy.
- `desktop.yml` does not trigger on push; dispatch runs all families (and `packaged-cli` builds unsigned installers for [packaged CLI smoke](desktop-packaging.md#packaged-cli)).

## Release refreshes and final validation

Version-only `release-please` refreshes proven by `scripts/ci_plan.py` skip advisory `pytest-python-floor` and native/extras-import jobs while keeping the four required checks (`pytest`, `frontend`, `frontend-e2e`, `gitleaks-history`).

Because a post-merge `main` run can lose a race with release-please tagging, the Shipping verifier must capture a full pre-merge receipt for release head `H` atop current base tip `B` (contributor procedure, not server-enforced; do not arm auto-merge first):

1. Ensure `B` is an ancestor of `H` and freeze `H` during validation.
2. Dispatch `test.yml` on the release ref with `compatibility-base=B` and `compatibility-base-ref=refs/heads/<base>` (full pytest with 95% floor + both browser engines).
3. Dispatch `desktop.yml`, `extras-import.yml`, `registry-backup-windows.yml`, `release-wheel.yml`, and `secret-scan.yml` on that release ref and retain full passing runs (no skipped required work).
4. Record repo, PR, `H`, `B`, run IDs/attempts, events, checkout SHAs, full scope, and terminal job results.
5. Re-read `H` and current `B` immediately before the authorized merge (either moving invalidates the receipt), alongside the four exact-head PR checks, Shipping verdict, and owner gates.

## SQLite registry failure diagnostics

For concurrent registry initialization failures, inspect the first child-process traceback before the parent queue timeout. Terminal `retry_transient` notes (`src/podcast_mcp/util/sqlite_wal.py`) log error metadata without DB paths, SQL, or secrets; a passing native run proves non-reproduction in that run, not the cause of an earlier Windows failure.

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
