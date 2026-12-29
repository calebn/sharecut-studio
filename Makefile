.PHONY: setup doctor hooks worktree-setup test test-fast test-quick test-e2e test-e2e-slow test-e2e-real test-web test-web-e2e profile-seek-trim test-desktop ios-sim ios-sim-proof ios-testflight ios-release-rehearsal ios-ffmpeg ios-ffmpeg-device ios-ffmpeg-sim ios-whisper ios-whisper-device ios-whisper-sim desktop-build desktop-linux-appimage-docker ci typecheck lint-py format-py format-py-check install ux-demo ux-demo-screens cheatsheet cheatsheet-check schema-export generated-check docs-sync doc-links docs-sync-replay decisions-index golden-ear

BASE ?= $(shell python3 scripts/branches.py base)

setup:
	./install.sh

# lint-staged formats staged Ruff/Biome files on commit, then check-only pre-commit.
hooks:
	git config core.hooksPath .githooks
	chmod +x .githooks/pre-commit

# Idempotent per-checkout/worktree provisioning: hooks + venv (CI extras) + gui/web node_modules.
# The pre-commit hook stops and asks for this in an unprovisioned worktree.
worktree-setup:
	sh scripts/worktree-setup.sh

doctor:
	uv run podcast doctor 2>/dev/null || .venv/bin/podcast doctor 2>/dev/null || podcast doctor

# Full coverage gate, parallelized across CPU cores (pytest-cov merges worker data).
# Matches CI: keep fast e2e for coverage; exclude HF/nightly e2e_slow and e2e_real.
# Use `uv run` only — `cmd || fallback` would treat coverage failures as "tool missing".
test:
	uv run pytest -n auto -m "not e2e_slow and not e2e_real"
	uv run coverage report --fail-under=95

# Fast inner-loop: parallel, no coverage, skips e2e/slow tiers. Use during development.
test-fast:
	uv run pytest -n auto --no-cov -m "not e2e and not slow" -q 2>/dev/null || .venv/bin/pytest -n auto --no-cov -m "not e2e and not slow" -q 2>/dev/null || pytest -n auto --no-cov -m "not e2e and not slow" -q

test-quick:
	uv run pytest --no-cov -q 2>/dev/null || .venv/bin/pytest --no-cov -q 2>/dev/null || pytest --no-cov -q

e2e:
	uv run pytest -m e2e --no-cov -q 2>/dev/null || .venv/bin/pytest -m e2e --no-cov -q 2>/dev/null || pytest -m e2e --no-cov -q

e2e-slow:
	uv run pytest -m "e2e and e2e_slow" --no-cov -q 2>/dev/null || .venv/bin/pytest -m "e2e and e2e_slow" --no-cov -q 2>/dev/null || pytest -m "e2e and e2e_slow" --no-cov -q

e2e-real:
	uv run pytest -m e2e_real --no-cov -q 2>/dev/null || .venv/bin/pytest -m e2e_real --no-cov -q 2>/dev/null || pytest -m e2e_real --no-cov -q

# ShareCut Studio frontend: oxlint + Stylelint + Biome format check + typecheck +
# vitest (component axe) + production build. Mirrors CI `frontend-suite` job.
test-web:
	cd gui/web && npm ci && npm run lint && npm run format:check && npm run typecheck && npm test && npm run build && npx vite-node scripts/generate-keymap-cheatsheet.ts --check

# ShareCut Studio Playwright smoke + full-page axe gate against aligned_dialogue
# + Chromium/WebKit compat matrix (requires `[gui]` extra). Mirrors CI `frontend-e2e` job.
test-web-e2e:
	cd gui/web && npm ci && VITE_SHARECUT_E2E=1 npm run build && npm run test:e2e:install && npm run test:e2e && npm run test:e2e:compat

# Profile ruler seek and clip-trim (Cancel, save, Undo) on a disposable fixture:
# `make profile-seek-trim OUT=/tmp/seek-trim [REPEAT=2] [PRESET=small]`.
# Prints a summary table and keeps every report.json under OUT. Not part of CI.
PRESET ?= small
REPEAT ?= 2
profile-seek-trim:
	@test -n "$(OUT)" || { echo "usage: make profile-seek-trim OUT=/tmp/seek-trim [REPEAT=2] [PRESET=small]"; exit 2; }
	@if [ -e "$(OUT)" ]; then echo "refusing: $(OUT) already exists; choose a new OUT (nothing was built or run, and summary.txt was not written)" >&2; exit 1; fi
	cd gui/web && npm run build && { npm run profile:remaining -- --preset $(PRESET) --repeat $(REPEAT) --scene seek,trim --out $(abspath $(OUT)); status=$$?; npm run profile:summary -- $(abspath $(OUT)) || status=1; exit $$status; }

# Tauri host: scaffold verify + sidecar launcher (rustfmt/clippy/rustc --test) +
# rustfmt + clippy --lib --no-default-features +
# cargo test --lib --no-default-features (no GTK/WebKit). Mirrors path-filtered
# CI `desktop` → desktop-scaffold (needs rustup + rustfmt/clippy).
# Not part of `make ci` — desktop workflow is path-filtered and Rust is optional for Python-only work.
test-desktop:
	./scripts/desktop/check_desktop.sh

# iOS Simulator app (macOS with Xcode, xcodegen, rustup iOS targets). IOS_SIM_DEVICE names the
# simulator (default: the booted one). See docs/desktop-packaging.md § iOS.
ios-sim:
	./scripts/ios/ios_sim.sh run

# Launch the app on the Simulator and assert what the iOS stage promises, saving evidence.
ios-sim-proof:
	./scripts/ios/ios_sim.sh proof

# Signed iOS build, then App Store Connect validation. It can never upload: run
# `scripts/ios/ios_release.py upload --confirm <build>:<sha12>` yourself afterwards.
# docs/desktop-packaging.md § iOS release has the owner's runbook.
ios-testflight:
	uv run python scripts/ios/ios_release.py build
	uv run python scripts/ios/ios_release.py validate

# The same release build unsigned, with every local check. Contacts nobody. Needs
# PODCAST_DISTRIBUTION_PROFILE to name a profile outside the repository.
ios-release-rehearsal:
	uv run python scripts/ios/ios_release.py build --unsigned

ios-ffmpeg-device:
	./scripts/ios/build_ffmpeg.sh device
	uv run python scripts/ios/ffmpeg_framework.py assemble

ios-ffmpeg-sim:
	./scripts/ios/build_ffmpeg.sh sim
	uv run python scripts/ios/ffmpeg_framework.py assemble

ios-ffmpeg:
	$(MAKE) ios-ffmpeg-device
	$(MAKE) ios-ffmpeg-sim

ios-whisper-device:
	./scripts/ios/build_whisper.sh device
	uv run python scripts/ios/ffmpeg_framework.py --framework whisper assemble

ios-whisper-sim:
	./scripts/ios/build_whisper.sh sim
	uv run python scripts/ios/ffmpeg_framework.py --framework whisper assemble

ios-whisper:
	$(MAKE) ios-whisper-device
	$(MAKE) ios-whisper-sim

# Optional full installer build (needs platform WebView deps). Not CI.
# macOS signs+notarizes when APPLE_* env vars are set (see docs/desktop-packaging.md).
desktop-build:
	./scripts/desktop/build_desktop.sh

# Unsigned Linux AppImage in Ubuntu 22.04 Docker (iterate before GHA).
desktop-linux-appimage-docker:
	./scripts/desktop/build_linux_appimage_docker.sh

# Optional local mirror of required GitHub CI: Python quality + coverage +
# ShareCut Studio unit/a11y + Playwright axe. GitHub Actions remains the gate
# for public pushes and pull requests.
.PHONY: ci-body ci-full test-related test-storybook
ci:
	@$(MAKE) --no-print-directory ci-body

ci-body: lint-py format-py-check typecheck generated-check docs-sync doc-links test test-web test-web-e2e

# The Python test files CI picks for a PR with this branch's commits.
test-related:
	files="$$(python3 scripts/ci_plan.py changed-tests --base origin/$(BASE) --head HEAD)" && uv run pytest -n auto --no-cov -m "not e2e_slow and not e2e_real" $$files

# Story sweep, layout tests and Storybook geometry. Mirrors storybook.yml.
test-storybook:
	cd gui/web && npm ci && npm run test:e2e:install && npm run test:stories && npm run test:layout && npm run test:e2e:storybook

# `make ci` plus the Storybook and video-upload suites: run it for risky changes.
ci-full: ci test-storybook
	cd gui/web && npm run test:e2e:video-upload

# Regenerate docs/daw-shortcuts.md + ux/pages/shortcuts.md from KEYMAP_COMMANDS.
cheatsheet:
	cd gui/web && npx vite-node scripts/generate-keymap-cheatsheet.ts

cheatsheet-check:
	cd gui/web && npx vite-node scripts/generate-keymap-cheatsheet.ts --check

# Every generated artifact and contract check: capability manifest, schemas and docs-site
# contract, the direct project-writer ratchet, extension caps, progress framework compliance (warn by default;
# PODCAST_PROGRESS_COMPLIANCE=error to hard-fail) and the decision index. The
# Biome-formatted exporters need gui/web/node_modules, so CI runs them in the frontend job.
generated-check:
	uv run pytest -q --no-cov tests/test_generated_artifacts.py
	uv run python scripts/export_capabilities_copy.py --check
	uv run python scripts/check_project_writers.py --base origin/$(BASE)
	uv run python scripts/check_route_inventory.py --check
	uv run python scripts/export_timeline_zoom.py --check
	uv run python scripts/export_limit_contracts.py --check
	uv run python scripts/export_project_types.py --check
	uv run python scripts/export_pipeline_params.py --check
	uv run python scripts/export_bootstrap_unsupported.py --check
	uv run python scripts/export_roles.py --check
	uv run python scripts/export_actor_policy.py --check
	uv run python scripts/export_persistent_stores.py --check
	uv run python scripts/export_api_types.py --check
	uv run python scripts/export_entitlement_lease_vectors.py --check

# Docs-sync gate for this branch (the same check CI runs on the PR diff). Judges commits,
# not uncommitted worktree edits; commit first, then run this before opening a PR.
docs-sync:
	uv run python scripts/docs_sync.py check --range origin/$(BASE)...HEAD

# Every relative link and heading anchor in tracked Markdown resolves.
doc-links:
	uv run python scripts/check_doc_links.py

# Regenerate the decision index in docs/decisions/README.md from the decision blocks in docs/.
decisions-index:
	uv run python scripts/decisions_index.py

# Replay the working-tree contract over the last LIMIT merged PRs (default and max 100) for
# triage. Needs gh and full history (`git fetch --unshallow`). The units go through a temp
# file, not a pipe, so a gh failure fails the target instead of replaying nothing.
docs-sync-replay:
	@units=$$(mktemp) && \
	gh api graphql -F owner='{owner}' -F repo='{repo}' -F n=$(or $(LIMIT),100) \
	  -f query='query($$owner:String!,$$repo:String!,$$n:Int!){repository(owner:$$owner,name:$$repo){pullRequests(states:MERGED,last:$$n){nodes{number mergeCommit{oid} commits{totalCount}}}}}' \
	  --jq '.data.repository.pullRequests.nodes[] | select(.mergeCommit != null) | {label: "#\(.number)", range: "\(.mergeCommit.oid)~\(.commits.totalCount)..\(.mergeCommit.oid)"} | tojson' \
	  > "$$units" && \
	uv run python scripts/docs_sync.py replay --units "$$units"; \
	status=$$?; rm -f "$$units"; exit $$status

# Document-command JSON Schema + docs-site catalog / guest OpenAPI from code.
schema-export:
	uv run python scripts/export_document_command_schema.py
	uv run python scripts/export_docs_site_contract.py
	uv run python scripts/export_capabilities_docs.py
	uv run python scripts/export_capabilities_copy.py
	uv run python scripts/export_timeline_zoom.py
	uv run python scripts/export_limit_contracts.py
	uv run python scripts/export_project_types.py
	uv run python scripts/export_pipeline_params.py
	uv run python scripts/export_roles.py
	uv run python scripts/export_actor_policy.py
	uv run python scripts/export_persistent_stores.py
	uv run python scripts/export_api_types.py

# Static type checks; global strict across src/podcast_mcp, src/podcast_relay, and scripts (see [tool.mypy]).
typecheck:
	uv run mypy 2>/dev/null || .venv/bin/mypy 2>/dev/null || mypy

# Python quality: Ruff lint, Bandit (medium+), Vulture, Deptry. Mirrors CI pytest job.
# Use `uv run` only — `cmd || fallback` would treat lint failures as "tool missing".
lint-py:
	uv run ruff check src tests scripts
	uv run python scripts/check_level_literals.py
	uv run python scripts/check_test_waits.py
	uv run python scripts/check_terminology.py
	uv run bandit -c pyproject.toml -r src -ll
	uv run vulture
	uv run deptry .
	uv run python scripts/check_coded_errors.py

format-py:
	uv run ruff format src tests scripts

format-py-check:
	uv run ruff format --check src tests scripts

install:
	uv sync --all-extras 2>/dev/null || .venv/bin/pip install -e ".[dev]" 2>/dev/null || pip install -e ".[dev]"

# Blind A/B golden-ear harness (leave-in vs edit). Example:
#   make golden-ear ARGS='build --project tests/fixtures/aligned_dialogue --out /tmp/golden --limit 8'
#   make golden-ear ARGS='score --dir /tmp/golden --answers listen/answers.csv'
# Untrusted args: uv run python scripts/golden_ear_harness.py …
golden-ear:
	uv run python scripts/golden_ear_harness.py $(ARGS)

# Rebuild UX showcase fixture (symlinked audio from aligned_dialogue).
ux-demo:
	uv run python scripts/build_ux_demo_fixture.py

# Capture ShareCut Studio screenshots into ux/assets/screens for the UX site.
# Uses port 8777 by default so a local :8766 GUI does not block Playwright.
ux-demo-screens:
	cd gui/web && npm run build && \
		DAW_E2E_PORT=$(or $(DAW_E2E_PORT),8777) \
		UX_DEMO_SCREENSHOTS=1 \
		npm run test:e2e -- e2e/ux-demo-screenshots.spec.ts
