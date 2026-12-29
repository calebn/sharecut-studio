# Agent instructions

ShareCut Studio is a non-destructive podcast editor: a Python toolkit (CLI and MCP server), a React web app and a Tauri desktop app.
This file is the map and the rules for every change. Rules for one area are in that folder's `AGENTS.md`.

## Where things live

| Path | What |
| --- | --- |
| `src/podcast_mcp/` | Domain (`edits/`, `clips/`, `pipeline/`, `engines/`), orchestration (`services/`), adapters (`cli/`, `mcp/tools/`, `gui/`) |
| `src/podcast_relay/` | Host-online relay ([docs/host-online-relay.md](docs/host-online-relay.md)) |
| `gui/web/` | ShareCut Studio web frontend (React, Vite) |
| `gui/desktop/` | Desktop and iOS host (Tauri) |
| `tests/` | Python tests |
| `contracts/`, `schemas/` | Shared machine-readable contracts and generated schemas |
| `.agents/` | Skills, rules, pipeline defaults, MCP config |
| `docs/`, `ux/`, `docs-site/` | Docs, UX onboarding pack, public developer docs |

## Read the area rules

Read the folder's file before you edit there. Some harnesses load it only when the session starts in that folder.

- [src/podcast_mcp/AGENTS.md](src/podcast_mcp/AGENTS.md): Python layering, history, stores, MCP/CLI, host platform
- [gui/web/AGENTS.md](gui/web/AGENTS.md): UI tests, accessibility, theming, copy, interactions, keyboard
- [gui/desktop/AGENTS.md](gui/desktop/AGENTS.md): Tauri checks and packaging
- [tests/AGENTS.md](tests/AGENTS.md): how to write and run tests

## Every change

Follow **SOLID** and **DRY**, and add or update tests **in the same change** as the feature or fix.
Before coding, state the outcome, acceptance proof, affected areas and non-goals, and hold to them through review and PR delivery
([contributing § Bound the outcome](docs/contributing.md#bound-the-outcome-before-coding)).

- Run focused tests for changed behavior. CI runs a selection of related tests on a PR, without the coverage floor; the full suite runs at the nightly promotion ([docs/testing.md](docs/testing.md)).
- For any Python change, run `make lint-py`, `make format-py-check` and `make typecheck`.
- Before adding or changing user-facing copy or controls on any surface (CLI help and user docs included), read
  [UI philosophy](docs/ui-philosophy.md) and [communication philosophy](docs/communication-philosophy.md). UI philosophy is binding and wins.
- Do not add `# noqa`, `# nosec`, `*-disable`, `biome-ignore` or any other lint or detector suppression without **explicit user approval**.
- A new top-level or `src/podcast_mcp` directory needs a rule in `scripts/ci_plan.py` ([testing § CI jobs](docs/testing.md#which-jobs-a-run-needs)).
- Enter external workspace admission before workspace opens, filesystem writes and lower project locks. Bind asynchronous work and open handles
  to the admitted incarnation. See [Workspace admission](docs/persistence.md#workspace-admission).
- Branch names come from `config/branches.json` (`python3 scripts/branches.py base|release`). Do not hardcode them in scripts or tests.
  PRs, diffs and rebases target the base branch. The release branch moves only through the nightly promotion; hotfixes go to the base branch first
  ([contributing § Branches](docs/contributing.md#branches-and-promotion)).

## Docs

- Update a doc only if a reader would now be misled, and fix it before you finish. Rewrite the sentence instead of appending to it.
  Doc bodies carry no history, issue numbers or past fixes (decision blocks keep their evidence).
- Run `python3 scripts/docs_sync.py check --staged` before you commit, or `make docs-sync` after. For a rule your change has not met, it names the docs to read.
  CI fails a fired gate rule with no doc change: update the doc, or waive it with a `Docs-Sync-Waive: <rule-id> <reason>` commit trailer.
- **The stage specs are not documentation of the code.** `docs/design/stages/` is the design. Never edit it to match what shipped.
  When code and spec disagree, put the gap on the spec-deviation list and fix the code, or ask the owner. An edit there needs a
  `Stage-Spec-Approved: <owner message or decision>` commit trailer (`scripts/check_stage_spec_frozen.py`).
- After adding or changing a decision block, run `make decisions-index`.

## Beta interfaces

The product is in beta and has no users. Breaking changes are allowed; backward compatibility is not a requirement. Migrate all current callers,
tests and docs to the new contract, then delete obsolete implementations. Do not keep compatibility-only overloads, aliases or runtime fallbacks
for old APIs; project files a shipped build wrote are the exception below. Keep distinct paths only when they serve a current product workflow.

**Upgrade rule (owner, 2026-10-17).** It takes effect once the first beta tester build ships. Until then, format breaks need no migration and no
upgrade tooling. After that build ships, a change to the project file's shape, or anything else that breaks backward compatibility of data a user
already has, ships in the same change with a migration that runs when the project loads: an older project file opens and is upgraded in memory,
and the file is written at the new version on its next save. Tests open a fixture of the old shape through the real loader.
`podcast episode upgrade` stays as the explicit copy command. A project format that a shipped build wrote is never rejected at runtime, and the
migration table is the only compatibility code kept for it (owner, 2026-11-12: migrations on load are required).
Enforced by #1702 and `scripts/project_compat.py`. See [beta plan § Compatibility](docs/beta-plan.md#compatibility).

## Choosing and delivering work

- Read [docs/beta-plan.md](docs/beta-plan.md) before you choose work: the nine journeys (J1 to J9), their bars, and what is not in the beta.
- Any open issue without a `v1` or `deferred-v1` label is eligible. Skip `v1` and `deferred-v1`. Beta labels never exclude an issue. Take
  `beta:blocker` first, then `beta:quality` ordered by milestone and then by the journey whose bar is furthest away, then the rest.
- Skip `needs-user-input` (unanswered owner decision) and `owner-check` (owner-only device, browser, listening or private-ops checks).
  Never overload `needs-user-input` for device or ops checks.
- Label every issue you file: a beta bucket, a `journey:J#`, and a `cause:` label when one fits.
- Triage every finding per [File follow-ups](.agents/skills/sharecut-poteto/references/issue-claims.md#file-follow-ups); file only for reachable harm
  (the six filing rules are there and in the plan).
- Close what you fix: [Close issues](.agents/skills/sharecut-poteto/references/issue-claims.md#close-issues) at every merge and after every issue you file.
- Check your work against the bar of the issue's journey.
- For contributor work use [sharecut-poteto](.agents/skills/sharecut-poteto/SKILL.md), and read its
  [Git policy](.agents/skills/sharecut-poteto/references/git-workflow.md) and [issue claims](.agents/skills/sharecut-poteto/references/issue-claims.md)
  before implementation. Native Poteto owns the procedure. Qualify issue-backed handoffs while the PR is in review, before publishing its merging
  label. Repository engineering, product, security and CSS approval rules still apply.

## Key docs

- [Architecture](docs/architecture.md): layers. Update it when layers, packages or service boundaries change.
- [Contributing](docs/contributing.md): where new code goes; no duplicated I/O in adapters. Also owns the contributor workflow.
- [Decisions](docs/decisions/README.md): index of decisions. Each is a block in the doc it governs, naming its evidence and enforcement
  (a test, docs-sync rule or make target). A later decision supersedes it in place.
- [UI philosophy](docs/ui-philosophy.md), [communication](docs/communication-philosophy.md), [interaction system](docs/interaction-system.md)
- [Roadmap](ROADMAP.md) (future work), [setup](docs/setup.md), [testing](docs/testing.md), [persistence](docs/persistence.md)

## Agent bundle

Skills, [rules](.agents/rules/) (engineering rules live there, not in `.cursor/rules/`), [pipeline defaults](.agents/defaults/pipeline.yaml) and
[MCP config](.agents/mcp.json) are tool-agnostic under `.agents/`. Claude Code sees the skills through the `.claude/skills` symlink.
Per-harness model setup and hooks: [.agents/README.md](.agents/README.md). UI design feedback uses the `impeccable` skill
([setup](docs/setup.md#impeccable-design-hooks)); repo rules win over its advice.
