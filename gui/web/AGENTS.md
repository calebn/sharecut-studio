# ShareCut Studio web rules

Scripts, layout and the UI library: [README](README.md).

## Tests and accessibility

- Add Vitest tests in the same change, with axe checks for shared `ui/` and shells. Use native controls and the shared helpers
  (`src/test/a11y.ts`, `e2e/axe.ts`). Full-page axe lives in Playwright.
- Do not silence a11y or other lint with ignore comments. Fix the markup or styles, or get **explicit user approval** before any
  `*-disable` / `biome-ignore`.
- Run focused Vitest tests and static checks locally; CI runs the steps of `make test-web` (lint, format check, typecheck, Vitest, build) as separate jobs;
  on a PR, Vitest runs [related files only](../../docs/testing-ci.md#pr-vitest-selection).
  For viewer shell, launch, axe or cross-browser regressions use `make test-web-e2e` (Chromium plus the Chromium/WebKit compat matrix).

## Storage, theme and keyboard

- Browser storage goes through `src/utils/storage.ts` / `tabStorage.ts` (`utils/storageGuard.test.ts`).
- Theme colors, space and type belong in `src/styles/theme/` and `../../deploy/brand/brand-tokens.css`; partials and inline styles use `var(--…)` only.
  Chrome is rem plus named `@container`. Canvas `px`, `!important` and `@layer` need a `-- user-approved:` Stylelint disable
  (Stylelint and `tests/test_css_policy.py`). See [GUI styling](../../.agents/rules/gui-styling.md).
- Keyboard goes through the command bus (`execute`). Never add a second window `keydown` listener (`src/commands/governance.test.ts`).

## Product rules

- [UI philosophy](../../docs/ui-philosophy.md) is binding; distinguish requirements from shipped behavior. It wins over the two docs below.
- [Communication philosophy](../../docs/communication-philosophy.md): copy, terminology, control placement, mobile checklist. A change that adds or
  renames a concept updates its Terminology table in the same PR; a changed rule goes in its Changelog. Partner terms live in the
  [domain glossary](../../ux/pages/domain-glossary.md).
- [Interaction system](../../docs/interaction-system.md): one path per interaction. A new or changed interaction passes its checklist.
