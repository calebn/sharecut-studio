# E2E and browser fixture tests

End-to-end fixture tests, beta user-story coverage, lab verification, and browser profiles. [testing.md](testing.md) owns local test commands, quality tooling, and coverage policy; [testing-ci.md](testing-ci.md) owns CI job definitions and the compat browser acceptance matrix.

## E2E fixture tests

`tests/test_ingest_recorder_import_e2e.py` automates US-3: synthetic recorder folder (guest recorder starts 4 s early) → `ingest import` → `episode init` → `ingest consolidate` with default flags → asserts clip placement via the project and `/api/project`, then an `ingest verify` smoke.

### Beta user stories (US-1 … US-9)

The beta user stories come from `ux/pages/brief.md`, `ux/pages/screens/`, `ux/pages/guest-journeys.md`, and `ROADMAP.md`. Each story's issue holds its Given/When/Then, steps, and run log; bugs found while working a story get their own issues. "Still manual" lists every step that has no automated check yet, including hardware-only steps (Tauri recording) and listening by ear.

"Automated" means every step except Tauri recording and listening by ear has an automated check. "Partial" means some other step still needs a manual run, and that step is named under "Still manual". Cite each coverage file by its full repo-relative path. Update a story's row in the same change that automates one of its steps. `tests/test_beta_story_matrix.py` guards this table: every cited path must exist, an "Automated" row may list only Tauri recording or listening by ear under "Still manual", and a "Partial" row must list at least one other step.

| Story | Issue | Status | Automated coverage | Still manual |
| --- | --- | --- | --- | --- |
| US-1 | #3 | Automated | `gui/web/e2e/record-lobby.spec.ts`, `gui/web/e2e/record-host-reconnect.spec.ts` | Tauri recording (#193) |
| US-2 | #9 | Automated | `tests/test_record_host_reconnect.py`, `gui/web/src/stage/hosts/RecordStage.test.tsx`, `gui/web/src/record/GuestRoomApp.test.tsx`, `gui/web/e2e/record-host-reconnect.spec.ts` | Tauri recording (#193), listening by ear |
| US-3 | #10 | Automated | `tests/test_ingest_recorder_import_e2e.py` | Tauri recording (#193) |
| US-4 | #4 | Automated | `gui/web/e2e/transcript-inline-edit.spec.ts`, `gui/web/e2e/transcript-ignore.spec.ts`, `gui/web/e2e/transcript-refine-recovery.spec.ts`, `gui/web/e2e/sharecut.mobile.spec.ts`, `gui/web/src/stage/edit/script/ScriptHost.test.tsx`, `gui/web/src/stage/frame/saveState.test.ts`, `tests/test_transcript_correct.py`, `tests/test_transcript_reconcile.py` | Listening by ear |
| US-5 | #5 | Automated | `gui/web/e2e/sharecut.smoke.spec.ts`, `gui/web/src/stage/edit/PendingEditBody.test.tsx`, `gui/web/src/stage/hosts/ReviewHost.test.tsx`, `tests/test_tighten.py`, `tests/test_mute_in_place.py` | Listening by ear |
| US-6 | #6 | Partial | `gui/web/e2e/fade-curves.spec.ts`, `gui/web/e2e/applied-edit-seams.spec.ts`, `gui/web/e2e/transcript-inline-edit.spec.ts`, `gui/web/src/panels/HistoryPanel.test.tsx`, `tests/test_history.py`, `tests/test_pending_preview.py` | Listening by ear, a mid-run Cancel |
| US-7 | #7 | Partial | `gui/web/e2e/review-surface.spec.ts`, `tests/test_review_share.py`, `tests/test_relay_proxy.py` | Host visibility of time-anchored playback feedback and host-offline fallback |
| US-8 | #11 | Partial | `gui/web/src/shareMode.test.ts`, `tests/test_share_pending_preview.py` | Two-browser suggest/approve |
| US-9 | #8 | Partial | `gui/web/src/stages/prepare/usePrepareRun.test.tsx`, `gui/web/e2e/prepare.spec.ts`, `tests/test_pipeline_run_result.py`, `tests/test_gui_export_jobs.py`, `tests/test_bounce.py` | A mid-run Cancel |

Determinism notes:
- `gui/web/e2e/record-lobby.spec.ts` holds guest room-sync frames until asserting an empty connecting view, then waits for **Allow microphone** before measuring touch-target heights.
- `gui/web/e2e/transcript-ignore.spec.ts` exercises **More → Mute** / **More → Restore ignored words** (`SetTranscriptWordsIgnored`), rendered stem RMS (`rerender=true`), and Script accessibility.

### GUI surface regressions

Build E2E assets first (`cd gui/web && VITE_SHARECUT_E2E=1 npm run build`, or `make test-web-e2e` for the full main + compat run), then run focused specs with `npm --prefix gui/web run test:e2e -- e2e/<spec>` or `npm --prefix gui/web run test:e2e:compat -- e2e-compat/<spec>`.

| Spec | Scope & key invariants |
| --- | --- |
| `gui/web/e2e/gui-surfaces.spec.ts` | History, Queue, Pipeline (Prepare) panels and chapter inspectors at desktop (`1440×900`), tablet (`820×1024`), phone (`360×800`) via `withAppearance`; WCAG 2A/AA contrast, long comments/vocabulary, tablet failed-save Retry touch target, Project menu trigger close |
| `gui/web/e2e/review-surface.spec.ts` | Commenter link in light/dark at `1440×900` and `320×568` (phone Listen/Review comment flow, horizontal-overflow check, axe); `gui/web/src/App.review.test.tsx` pins missing-`view` share error |
| `gui/web/e2e/comment-undo.spec.ts`, `gui/web/e2e-compat/comment-undo.spec.ts` | Host Resolve/Undo persistence, sticky toast hit-testing after panel scroll, Dismiss focus without scroll jump; compat runs phone (`360×800`) dark flow in WebKit (`chromium` ignores `comment-undo.spec.ts` and `transcript-wordbar.spec.ts`) |
| `gui/web/e2e/envelope-recovery.spec.ts`, `gui/web/e2e-compat/envelope-recovery.spec.ts` | Native mouse capture/Escape/focus-departure cancel, zero-command invariant, Undo restoration, synthetic foreign pointer ID 99 rejection (desktop/tablet/phone in main; desktop in compat Chromium/WebKit) |
| `gui/web/e2e-compat/envelope-short-phone.spec.ts` | `568×320` phone wheel scroll on Inspector body to reach Time, Level, Remove in Chromium/WebKit |
| `gui/web/e2e-compat/phone-chrome.spec.ts` | Phone (`360` / `932×432`) and landscape iPad touch chrome, 44 px Keep target, transcript-status hold, Keep (`2 of 4` → `3 of 4`) and toast Undo persistence |
| `gui/web/e2e/inspector-responsive.spec.ts` | `#961` across `360×740`, `360×800`, `667×360`, `820×1180`, `1440×900` with `16px`/`32px` CSS root via `withAppearance`; wheel scrolling, full control bounds, keyboard (`Tab`/`Alt+Tab` in WebKit) point edit + Undo |
| `gui/web/e2e/track-inspector-a11y.spec.ts` | Track Inspector metadata/reorder + full-sheet axe across phone (`360×800`) and desktop (`1440×900`) at `16px`/`32px` CSS root via `withAppearance` |
| `gui/web/e2e/marker-inspector-a11y.spec.ts` | Chapter and social-clip Inspectors across phone (`360×800`) and desktop (`1440×900`) at `16px`/`32px` CSS root; single-command edits, Undo, Escape, 44 px phone Title box, axe |
| `gui/web/e2e/touch-affordances.spec.ts` | Invite sheet (`.sys-sheet-scroll`) and Clip Inspector (`.sys-inspector-scroll`) touch targets, detents, dismissal focus, storage, and axe across phone/short-landscape/tablet/desktop; paired compat check at `390×844` |
| `gui/web/e2e/sheet-header-clearance.spec.ts` | Invite sheet vs header clearance/hit-testing across `16px`/`32px` root, fine/coarse pointers, pan/synthetic viewport metadata |
| `gui/web/e2e/prepare-large-text.spec.ts` | Phone (`390×844`, touch, `16px`/`32px` root) Prepare fold, pinned handoff (`>=422px` list floor), Deliver tab label gaps (`>=8px`), `elementFromPoint` reachability; paired with `gui/web/src/stage/frame/useShortFrame.test.ts` |
| `gui/web/e2e/desktop-splash.spec.ts` | Native desktop startup HTML with long error text at `360px` and `820px` (both themes across pair, `wcag2a`/`wcag2aa` axe) |

Common rules and coverage limits:
- **Playwright compat projects (`gui/web/playwright.compat.config.ts`):** `chromium` and `chrome` (enabled when `E2E_BRANDED_CHROME=1`) inject `CHROMIUM_FAKE_MEDIA_ARGS`; `chromium` excludes `comment-undo.spec.ts` and `transcript-wordbar.spec.ts`, while `webkit` runs all `e2e-compat/` specs.
- **Scroll owners:** Desktop modifier inspectors scroll on their outer aside and sheets/inspectors own `.sys-sheet-scroll` / `.sys-inspector-scroll` (`.modifier-body` no longer owns scrolling).
- **Axe scope:** `expectPageAxeClean` (`gui/web/e2e/axe.ts`) excludes `color-contrast` and `region`; `gui-surfaces.spec.ts` checks WCAG 2A/AA contrast explicitly and `desktop-splash.spec.ts` checks `wcag2a`/`wcag2aa`.
- **Simulation boundaries:** `32px` CSS root simulates 200% text size, not browser/OS zoom (historical `chrome.tabs.setZoom` baseline in [PR #963 comment](https://github.com/calebn/sharecut-studio/pull/963#issuecomment-5998148488)). Touch emulation, synthetic pointer ID 99, synthetic viewport metadata, and WebKit do not prove physical iPhone/iPad Safari, stylus, hardware/software keyboard, WebView, or assistive technology (`#960`).
- **Sequential runs:** Run browser wrappers sequentially with fixture/environment unit tests so workspace-marker lifecycles do not overlap. See [GUI surface audit](gui-surface-audit.md) for the full source/render/live coverage map.

### Playwright project isolation

Specs that mutate saved episode state use `isolatedProject` (`gui/web/e2e/isolatedProject.ts`) or `withShareableProject` (`gui/web/e2e/shareableProject.ts`) and pass that isolated path to the page and to document, history, and transcript-refine requests. `isolatedProject` asserts the original suite project file remains byte-for-byte identical. Pending-edit tests create one suggestion per scenario and match the server-returned edit ID (refused suggestions log HTTP status and response body). Opt-in editor profiles generate their own disposable project per run.

### Stage navigation helpers

Specs reach app chrome only through `gui/web/e2e/stageNav.ts` (#2292). Helpers name the user intent rather than DOM chrome:

| Helper | Does |
| --- | --- |
| `goToStage(page, stage)` | Clicks Stage bar tab (or header Stage menu when folded) for `record`, `prepare`, `edit`, `review`, or `deliver` (browsers reserve `Mod+1`–`Mod+9`) |
| `openProject(page, { stage? })` | Opens project, waits for mounted semantic Save status (`saveStatus`), then goes to `edit` unless told otherwise |
| `openPanel(page, panel)` | Opens `transcript` (Edit Script), `history` (Edit sheet), `queue`, `comments` (Review queue), or `pipeline` (Prepare) |
| `phone.show*`, `phone.openMix`, `phone.openMore` | Phone one-at-a-time Edit views (`timeline`, `text`, or `listen` -> Review), Mix sheet, and Project menu |
| `openProjectMenu`, `openProjectMenuItem`, `openProjectDialog`, `openRecordRoom` | Project menu, Share/Invite, Record, and Commands and shortcuts palette |
| `openViewPopover`, `closeViewPopover`, `setLayer`, `stepTrackHeight` | Edit corner eye popover (Escape closes popover only; also call `closeTools` if opened from Tools sheet) and `Alt+=`/`Alt+-` track height |
| `altClickSplit`, `runPaletteCommand`, `armRange`, `addTrack` | Alt-click split, palette execution, touch Select range toggle, and `+` New track menu |
| `setAudition(page, mode)` | Player hear menu (`mix` / `fx` / `raw`) |
| `expandPlayer`, `collapsePlayer` | Phone Player expanded form with skip buttons |

Spec rules: never reference removed `.daw-shell`, `.transport-*`, dock tab, or More hub selectors; wait on conditions (`saveStatus` attachment, dialog role, `aria-pressed`), never fixed timeouts. The quiet Saved state intentionally hides its check glyph after expiring; attached `saveStatus` remains the readiness signal.

### Committed fixtures (Tier A)

- `tests/fixtures/aligned_dialogue/` — smoke/edits (human LibriSpeech utterances and MFA-derived corpus boundaries; regenerate audio offline with `uv run python scripts/build_aligned_dialogue_audio.py`, then `uv run python scripts/build_ux_demo_fixture.py`; `provenance.json` pins hashes). Utterances sit in separate 30 s windows; live CPU/int8 Whisper `base` regression enforces a `12%` WER ceiling per track; golden-ear smoke seeds a pause cut over verified silence in a temp copy without skipping. See [aligned_dialogue README](../tests/fixtures/aligned_dialogue/README.md).
- `tests/fixtures/synthetic_bleed_60s/` — bleed/reconcile/precorrect gold.
- `tests/fixtures/asr_gold/` — LibriSpeech WER regression (`12%` ceiling).
- `tests/fixtures/lab_bleed/`, `tests/fixtures/lab_tighten/` — short reviewed real lab mic windows.

```bash
make e2e          # pytest -m e2e (aligned_dialogue + synthetic bleed)
make e2e-slow     # pytest -m "e2e and e2e_slow" (live transcribe + asr_gold WER)
make e2e-real     # pytest -m e2e_real (nightly: ami_bleed_60s + benchmark shape regression)
./scripts/run_e2e_battery.sh
./scripts/run_bleed_debug_battery.sh   # bleed listen + CLI reports
```

Override the fixture project via `PODCAST_E2E_PROJECT=/path/to/episode` (resolved in `tests/e2e_fixture.py`, not shipped code). Manual listen checklists: [e2e-fixture-manual.md](e2e-fixture-manual.md) and [bleed debugging](e2e-fixture-manual.md#bleed-debugging). Fixture registry: [fixture-catalog.md](fixture-catalog.md); expansion plan: [e2e-real-data-plan.md](e2e-real-data-plan.md).

| Marker | Meaning |
| --- | --- |
| `e2e` | Tier A fixtures (`aligned_dialogue`, `synthetic_bleed_60s`, or `PODCAST_E2E_PROJECT`) |
| `e2e_slow` | Live transcribe / heavier pipeline (`asr_gold` WER) |
| `e2e_real` | Nightly (`ami_bleed_60s`, benchmark shape); `tests/test_hf_real_tiny.py` also requires `PODCAST_TEST_NETWORK=1` and runs manually (no CI job) |

All E2E runs pass `--no-cov` so standalone runs do not affect the coverage gate.

### Local lab verification (private tape)

For audio, pipeline, and DAW behaviour that Tier A fixtures are too small to show, verify locally against the maintainer's private practice tape (`calebn/sharecut-podcast-lab`, checked out at `~/projects/ShareCut_Podcast_Test`): 28 min of 3-speaker Zoom stems locked at offset 0, a 2-min excerpt, seeded Whisper transcript, and human "gold" edit.

- **Local only:** Never CI-dependent and never copy lab media into this repo; add Tier A tests for fixes.
- **Disposable runs:** Isolate runs per worktree rather than editing `$LAB/runs/baseline` or `$LAB/source/`:

  ```bash
  export LAB=~/projects/ShareCut_Podcast_Test
  export LAB_RUNS_DIR=$PWD/.lab-runs                  # gitignored here; removed with the worktree
  $LAB/scripts/make-run.sh repro --prep               # bare + stems/reconcile/precorrect, gates waived
  cp -ac $LAB/runs/baseline $LAB_RUNS_DIR/scratch      # or clone the shared bare baseline (APFS, instant)
  ```

- **Branch CLI & ports:** `make-run.sh` picks `$PODCAST` else `./.venv/bin/podcast` and prints a free `--port` (`podcast gui … --port N --no-open`, not 8765).
- **Transcription:** Use `--source excerpt` (~2 min) for ASR checks; serialize full-length ASR or `pipeline run` through `$LAB/scripts/with-asr-lock.sh`.
- **Alignment:** See [Lab tape: alignment testing grounds](test-results.md#lab-tape-alignment-testing-grounds).

### Holdout recordings (owner catalogue)

Rules written against the lab tape must also run on a private holdout recording from the owner's catalogue. Development vs holdout classification lives in [fixture-catalog.md](fixture-catalog.md#source-sessions-provenance-and-developmentholdout-status); metamorphic checks (gain, offset, track reorder), bounded sweeps, and commands live in [holdout-evaluation.md](holdout-evaluation.md). Holdouts run on demand (never per-PR CI); never tune thresholds on a holdout without moving it to development in the same PR.

### Large-project browser profile (opt-in)

Issue #29 and #879 provide disposable long-form fixtures built by `scripts/build_large_project_fixture.py` from `aligned_dialogue` via `load_project` / `ProjectStore` (sparse silent WAVs plus prebuilt `.wfpk` pyramids, optional `--tone-seconds 20` audio prefix for playback).

**Builder presets (`gui/web/e2e/editorProfilePresets.ts`):**

| Preset | Duration | Tracks | Clips | Utterances | History steps (entries) |
| --- | --- | --- | --- | --- | --- |
| `small` | 120 s | 2 | 24 | 200 | 20 (40) |
| `large` | 7200 s | 2 | 1200 | 10000 | 200 (400) |
| `three-hour` | 10800 s | 4 | 3600 | 15000 | 200 (400) |

Builder contracts (`tests/test_large_project_fixture.py`; `test_large_project_fixture_default_two_hour_shape` runs under `e2e_real`):
- Flags: `--tracks N` (adds `t2…`, default 2; `--clips` must divide evenly), `--waveform synthetic|silent` (default `synthetic`), `--history N` (default and max `HISTORY_ENTRY_LIMIT // 2` = `200`, matching `VIRTUALIZE_ON_ROWS` = `200`; `0` for empty).
- Seeded history uses 12-char lowercase hex IDs (`f"{n:012x}"`) pointing to shared `history/snapshots/benchmark-base.json` and `benchmark-faded.json` so commits prune cleanly without warnings.
- Refuses output under `tests/fixtures`, existing output dirs, sub-2 ms spans, or WAVs exceeding the RIFF size limit; builds in staging so failures leave no partial directory.

**Running `large-project.spec.ts` (`editor-response-v1`, wheel/zoom/ruler-seek & memory endurance):**

```bash
tmp_dir=$(mktemp -d)
trap 'rm -rf "$tmp_dir"' EXIT
uv run python scripts/build_large_project_fixture.py --out "$tmp_dir/project"
(cd gui/web && npm run build)
DAW_E2E_PROJECT="$tmp_dir/project/episode.sharecut" \
  DAW_BENCHMARK_PROJECT=1 \
  DAW_PROFILE_OUT="$tmp_dir/report" \
  npm --prefix gui/web run test:e2e -- large-project.spec.ts --retries=0 --trace=off
```

- Keep the `large-project.spec.ts` filter (`DAW_E2E_PROJECT` applies globally; `large-project.spec.ts` skips unless `DAW_BENCHMARK_PROJECT` is set and rejects non-benchmark projects). Use fresh output dirs per run (GUI mutates `sync.db` and history; never use `--repeat-each`).
- Exercises `initial-load` (with `phase=detail`), `timeline-scroll-seek`, `transcript-open`, `transcript-scroll-seek`, `history-load`, `history-diff`, `history-undo-redo`, `history-keyboard` (when seeded history `>= 200`), and `scrub-endurance` (`DAW_BENCHMARK_SCRUB_ROUNDS` rounds, default `20`). Diagnostic only (no timing pass/fail thresholds); retains `EditorProfileReport` and diagnostic `chrome-trace.json` under `DAW_PROFILE_OUT`.

**Running `editor-workloads.spec.ts` (`editor-workloads-v2` scenes & local budget comparison):**

```sh
npm --prefix gui/web run build
npm --prefix gui/web run profile:remaining -- --preset small --repeat 5 --out /tmp/editor-small-baseline
npm --prefix gui/web run profile:remaining -- --preset three-hour --repeat 5 --scene seek --out /tmp/editor-three-hour-baseline
npm --prefix gui/web run profile:remaining -- --preset small --out /tmp/editor-small-holdout
npm --prefix gui/web run profile:compare -- --baseline /tmp/editor-small-baseline --holdout /tmp/editor-small-holdout --out /tmp/editor-small-budget.json
npm --prefix gui/web run profile:remaining -- --preset small --out /tmp/editor-small-candidate
npm --prefix gui/web run profile:compare -- --budget /tmp/editor-small-budget.json --candidate /tmp/editor-small-candidate --out /tmp/editor-small-comparison.json
npm --prefix gui/web run profile:soak -- --out /tmp/editor-soak-smoke
DAW_SOAK_DURATION_SEC=1800 npm --prefix gui/web run profile:soak -- --out /tmp/editor-soak-30m
```

- `profile:remaining` scenes (`--scene`): default runs `clip,boundary,playback,cold-waveform`; `seek`, `trim`, and `soak` run only when named (`--trace` records a diagnostic Chrome trace excluded from primary budgets; `cold-waveform` deletes only its owned `artifacts/peaks` before open).
- `profile:soak` (`soak` scene on `three-hour` for `DAW_SOAK_DURATION_SEC` / `--duration-sec`, default `15` s smoke, `1800` s for `#4461` 30-min stability) cycles ruler seeks, zoom + horizontal wheel scroll, Script toggle, `MoveClips` + `UndoHistory`, and rAF heartbeats; retains `soak-summary.json` and requires zero crashes, zero page errors, `>= 1` cycle, `maxHeartbeatMs < 5000`, and bounded post-GC heap/DOM growth.
- Note on reference shapes: `large` (`trim`) and `three-hour` (`seek`, 60 s setup allowance in `project-open-before-workload.json`) completed in reference cloud Chromium runs, whereas `three-hour` (`trim`) remained incomplete. Removed Pipeline-panel progress scenes stay retired; `prepare-progress.spec.ts` covers Prepare transcription progress bar visibility without overflow (`1280×600` and `390×844`, normal/reduced motion).
- **Validity & comparison contracts (`editorProfileReport.ts`, `editorProfileBudget.ts`):**
  - Reports retain served asset hashes, revision/dirty state, machine/browser metadata, canonical + raw fixture hashes, and prebuilt `.wfpk` hashes. `compatibilityReasons` rejects mismatched definitions, fixture/waveform identity, machine, browser, viewport, motion, cache/GC policy, instrumentation, or unknown provenance.
  - Driver wall time, rAF scheduling intervals (not displayed FPS; percentile budgets require `>= 2` uncapped intervals), long tasks, and overlapping CDP counters (`TaskDuration`, `ScriptDuration`, `LayoutDuration`, `RecalcStyleDuration` — never sum) are recorded separately; missing/unavailable CDP fields stay unavailable, never zero.
  - `profile:compare` requires `>= 5` compatible baseline reps + an independent holdout, setting local envelope `max + largest_adjacent_diff` (exceeding holdouts mark the baseline unstable; limits are never padded or recalibrated). Budget creation/comparison requires clean source and a production build without E2E hooks.

### Seek and trim profile (opt-in)

Focused wrapper over `editor-workloads.spec.ts` (`seek` and `trim` scenes):

```sh
make profile-seek-trim OUT=/tmp/seek-trim            # REPEAT=2 PRESET=small by default
```

Builds `gui/web`, runs `seek` and `trim` `REPEAT` times against disposable fixtures in headless desktop Chromium (`1280×720`, host, light theme, reduced motion), prints `profile:summary`, and writes `OUT/summary.txt`. Refuses an existing `OUT` before building or running. Passing runs delete their fixture; failed runs keep `run-N/<scene>/fixture`, `report.json`, `invocation.json`, and `failure.png`. Re-print later with `npm --prefix gui/web run profile:summary -- OUT`.

| Task | Sample | Action | Pass criteria (else `INCOMPLETE`, exit non-zero) |
| --- | --- | --- | --- |
| Seek | `ruler-seek` | From 0 s, click ruler at 25% of session | Slider and transport clock land within 1 px (`targetSeconds`, `toleranceSeconds`) |
| Trim | `trim-cancel` | Drag first clip in-handle 20 px, press Escape, release | Zero `TrimClipEdge` sent, saved clips/history unchanged, no ghost |
| Trim | `trim-save` | Same drag and release (human ripple trim) | Saved `source_start` equals sent `source_sec` and moved, `source_end` unchanged; Undo (outside window) restores exact clips/history |

Interpreting columns: `frames` are page rAF intervals (60 Hz vsync floor `16.7 ms`; late frames show `33.3 ms`; `ruler-seek` has only 5–6 frames so `p95 == max`); `long tasks` are `> 50 ms`; CDP `task/script/layout/style ms` overlap; `driver ms` includes Playwright assertions, backend round trips, and two settle frames (compare only within one host/browser/revision and idle machine). Limits: desktop Chromium only (no touch, phones, dark theme, WebKit, audio, or held-pointer scrubbing).

### Retained responsiveness findings (#879)

Retained desktop Chromium observations establish workload coverage, not input-latency SLAs or FPS targets (`small` = 120 s / 24 clips / 200 utterances; `large` = 7200 s / 1200 clips / 10000 utterances):

- **Baseline/control envelopes:** All 8 `editor-workloads-v2` supplemental budgets validated against holdouts while both `editor-response-v1` budgets were unstable; a later control pass had 6 within-envelope results and 2 literal diagnostic exceedances (`small` clip save `327.230953` vs `313.364891 ms`; `small` boundary preview rAF p95 `16.8` vs `16.7 ms`).
- **Cold loading & scrub memory:** `large` cold decode + detail paint took `69.8–79.8 s` across 5 baseline runs (`77.4 s` holdout, `77.729 s` control; frozen rAF p95 limit `1433.1 ms` — a material responsiveness finding). Scrub endurance (`1→20` rounds) showed positive post-GC heap deltas (`+965,968 B` small at 752 nodes; `+6,198,712 B` large at `8760→8755` nodes) without establishing a leak or plateau. Original playback verified media responses, advancing clocks, meters, and Pause (not audio quality).
- **Progress & rejected experiments:** Flex-bar `0.5rem` floor fixed zero-height collapse (`prepare-progress.spec.ts` covers active Prepare bars; earlier real-job/replay/passive-observer runs distinguish POST, SSE receipt, status, mutation, and clipped layout without proving speedup). A separate renderer prototype and a `v5` phone A/B (`SetClipFade` preview focus failure) were rejected and retain no production gain or pending optimization claim.

## Exact selected-range checks

- `tests/test_selected_range.py` covers repeated recordings, same-baseline bulk approval, mixed cuts/mutes, stale atomic rejection, unknown implicit extents, canonical microfades, and whole-action Undo.
- `tests/test_range_audio.py` decodes actual PCM to verify selected-lane/full-mix isolation, gain parity, silent island gaps, full-lane duration, and all-muted pending A/B.
- `tests/test_timed_clip_callers.py` and `tests/test_applied_edit_restore.py` cover `selected_range` mutes across timing skips, preserved playable source pieces, and single-step restore (replacing the legacy `test_bleed_review.py` suite removed with `#5631`; see [reviewed bleed ranges](transcript-reconcile.md#reviewed-bleed-ranges)).
- `tests/test_media_probe.py` verifies first-audio extent and stream-level duration over shared probe metadata, revision invalidation, conservative multistream/estimated-extent refusal, single-flight probe deduplication, and failed-probe retries.
- `gui/web/e2e/contextual-range.spec.ts` walks Editor (`POST /api/shares`, `role: "editor"`) range cut + host Undo, host repeated-copy Cut/Mute, phone armed clip-body selection, orphan edit reachability via the Review queue, and action-surface axe; `gui/web/e2e/guest-editor-edits.spec.ts` covers Commenter (`role: "commenter"`) `EditSelectedRange` suggestions and Review approval/rejection.
- `gui/web/src/hooks/useProxyTransport.test.tsx` tests preview ownership, paused proxy, unchanged session playhead/intent, suppressed timeline clock/meters, explicit release, and project-switch disposal.

### Native registry storage privacy

`.github/workflows/registry-backup-windows.yml` (`native-registry-backup` on `windows-latest`) provisions a run-owned NTFS VHDX via `./scripts/registry_windows_storage.ps1` with a protected trusted root DACL (`OI|CI` inheritance), acquires pinned FFmpeg, and runs NTFS backup, cancellation, collision, reparse-point, and second-account (`New-LocalUser`) denial tests across 17 registry/SQLite test modules (including `tests/test_share_registry.py`, whose 11 `@requires_safe_failed_cleanup` review-share publication tests / 14 parameterized cases skip on Windows). An `always()` step detaches only the run-owned VHDX and teardown removes only the disposable local account. Other Windows Python jobs in `.github/workflows/desktop.yml` share `./scripts/registry_windows_storage.ps1`. Portable policy mocks and macOS extended-ACL grant-refusal tests do not prove NTFS or Windows account denial.
