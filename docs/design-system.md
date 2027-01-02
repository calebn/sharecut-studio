# Design system — Storybook source of truth

The visual catalog for ShareCut Studio's component library. Storybook is **dev-only**: it renders the real production components (`gui/web/src/ui/` and domain surfaces) against the live theme tokens, and is never bundled into app or desktop builds.

- **Run locally:** `cd gui/web && npm run storybook` (`http://localhost:6006`)
- **Static build:** `npm run build-storybook` → `gui/web/storybook-static/`
- **Published:** GitHub Pages, deployed from `main` by [`.github/workflows/storybook.yml`](../.github/workflows/storybook.yml) on pushes touching `gui/web/`. Matching PRs build Storybook and run `npm run test:e2e:storybook` without deploying. First-time repository setup requires **Settings → Pages** set to **GitHub Actions** (the workflow builds with a read-only token and grants Pages write permission only to `deploy` on `main`).

## Interaction quality requirements

These requirements define the intended experience. They do not claim that every existing control meets it; track product UI requirements in [UI philosophy](ui-philosophy.md) (historical editor boundary/precision issues [#877](https://github.com/calebn/sharecut-studio/issues/877) and [#878](https://github.com/calebn/sharecut-studio/issues/878) are closed).

- Keep the original grab point attached to the pointer throughout a drag. Preview labels and restored words must not shift the handle's layout origin. Explain legal limits and snapping without unexplained jumps.
- Provide accurate values, fine adjustment, and keyboard and click/tap alternatives for precision edits. Let editors audition audio consequences through existing playback commands where relevant.
- Distinguish preview, pending, committed, and failed state. A completed gesture commits once. Cancellation discards the preview, and a no-op creates no edit. Preserve undo and give a clear recovery action after failure.
- Test intermediate gesture geometry, reversals, scrolling, wrapping, pointer cancellation, and cleanup. Final callback assertions alone do not establish a smooth interaction. Cover supported input methods, shells, and themes.
- Measure latency and rendering cost before optimizing. Respect reduced motion and use motion to communicate state. Do not add decorative delays to direct manipulation.

## What's in it

Start at **Style guide → Start here** (`gui/web/src/storybook/StartHere.mdx`) for a task-oriented catalog map and live token/control samples. See [component consistency audit](design-system-audit.md) and [full GUI audit](gui-surface-audit.md) for historical audit records.

| You need to… | Start with… |
| --- | --- |
| Choose colors, space, or type | **Style guide → Start here**, then [token ownership](design-tokens.md) |
| Compose controls or overlays | Component stories, then the [library contract](../gui/web/docs/ui-library.md) |
| Match product voice and density | [Brand guidance](../ux/pages/brand.md) |
| Check beta UI requirements | [UI philosophy](ui-philosophy.md) |
| Add or change a story | [Adding a story](#adding-a-story) and [Governance](#governance) |

Stories live next to their components under Atomic Design levels (`src/ui/*.stories.tsx` for primitives; domain folders for `Templates/`) plus the `System/` and `Stages/` groups from [design/stages/](design/stages/design-system.md):

| Group / Level | Title format | Contents | Examples |
| --- | --- | --- | --- |
| **System** | `System/<Element>` | Shared frame and cross-stage elements (props in, UI out; no store) | `AppHeader`, `Player`, `StageBar`, `Sheet`, `Menu`, `Toast`, `StatusRow`, `SaveIndicator`, `TrackHeader`, `Ruler`, `MarkerLane`, `Presence`, `Envelope`, `CommentCard`, `Composer`, `ScriptPane`, `Seam` |
| **Stages** | `Stages/<Stage>/<Surface>` | Stage compositions (`Home`, `Record`, `Prepare`, `Edit`, `Review`, `Deliver`, `Guest`, `Frame`, `Settings`) | `Stages/Edit/Frame`, `Stages/Edit/Workspace`, `Stages/Frame/InviteSheet`, `Stages/Frame/Presence`, `Stages/Settings/SettingsSheet`, `Stages/Deliver/Podcast listing` |
| **Atoms** | `Atoms/<Name>` | Irreducible UI primitives | `Avatar`, `BrandMark`, `Button`, `ClipLed`, `CloseButton`, `EmptyState`, `Icon`, `InlineError`, `LevelMeter`, `Pill`, `SurfaceLadder` (token reference), `Timecode`, `ToggleButton` |
| **Molecules** | `Molecules/<Name>` | Small groups doing one job | `DefinitionList`, `Field`, `FieldRow`, `FocusPull`, `InlineConfirm`, `Menu`, `ParticipantMeter`, `SegmentedControl`, `Toast` |
| **Organisms** | `Organisms/<Name>` | Complex, generic, reusable dialogs/screens | `AskDialog`, `BottomSheet`, `CoverScreen`, `Dialog`, `ErrorScreen`, `LoadingScreen` |
| **Templates** | `Templates/<Name>` | Assembled, context-specific domain surfaces (props-only or `withEpisode`-hydrated) | `UploadStatus`, `TimelineRange`, `AppliedEditOverlay`, `PendingEditOverlay`, `MarkerLaneHost`, `ClipBlock`, `CommentPlaybackBubble`, `InspectorSeekFooter`, `HostMcpDialog`, `CommandPalette`, `TrackMix`, `TrackFader`, `Timeline` |

Design traversal order is **Atoms → molecules → organisms → templates**: verify primitives in isolation before composing them into domain screens. Shared chrome elements (`AppHeader`, `Player`, `StageBar`, etc.) live under `System/`; frame-wide sheets and covers (`InviteSheet`, `Presence`, `Loading`, `StatusCover`, `LoadFailureCover`) use `Stages/Frame/`; settings sheets use `Stages/Settings/`.

### Domain surfaces (Templates)

- **Props-in, UI-out by default:** Domain components get colocated stories (`<Name>.stories.tsx`) when renderable from props alone without a store, socket, `AudioContext`, or router. Extract a props-only `XView` rendered by a live adapter only where rendering crosses an I/O seam that store state cannot fake (`api.ts`, providers such as `useModels`, timers, or media). Pure views never read the keymap registry or DAW store directly. `timeline/liveOverlayViews.test.ts` (via `importSpecifiers` in `src/test/storyGovernance.ts`) enforces zero direct `../state`, `../api`, or `timelineMetrics` imports on `timeline/CommentPlaybackBubbleView.tsx`. `CommandButton` and `CommandMenuItem` are thin command-bus adapters over `Button` and `MenuItem` and need no separate stories.
- **Hydrated exception:** Components that require live app/session/sync context (`TimelineView`, inspectors, `StageFrame`, stage hosts) hydrate the shared DAW store through `withEpisode` + `episodeBeforeEach` ([Shell chrome](#shell-chrome)).
- **Production shell and decorators:** `.storybook/preview.ts` imports `src/styles/daw.css`, so stories render against production stylesheets.
  - Phone record views use `recordMobileViewport` (`src/record/recordStoryDecorator.tsx`, 360px viewport).
  - Frame banner stories use `frameStoryDecorator` (`src/stage/frame/frameStoryDecorator.tsx`), which wraps the story inside `.stage-frame` (or `.stage-frame--phone` at `360px` via `parameters.framePhone`) at fixed `20rem` height (needed because `container: app / size` collapses at `height: auto`) alongside `<main aria-label="Stage" />` so the banner is not the story's sole landmark. Any template rendering a page banner must include a `<main>` region beside it.
  - Timeline overlay and marker-row stories use `timelineLaneStoryDecorator` and `timelineMarkerStoryDecorator` (`src/timeline/timelineLaneStoryDecorator.tsx`; `MarkerLanePreviewShell` sets `--marker-row-height` and `--marker-lane-height` via `useRem(hostRef)`, while `System/MarkerLane` mounts the `.sys-markers-rem` `1rem` probe span).
  - Full-viewport `.cover` screens (`min-block-size: 100dvh`) set `parameters: { layout: "fullscreen" }`.
- **Static, safe fixtures:** Use fictional placeholder factories from `src/test/fixtures.ts` (`recordParticipant`, `recordSnapshot`, `sampleComment`, …) — never real share tokens, guest names, or relay URLs. Keep hardware, storage, network, and clocks deterministic in stories (e.g., pass a fixed `nowSec` for ticking status copy, stub `navigator.storage.estimate`, and avoid live streams).
- **Dialogs and unique IDs:** Dialog `play` functions open dialogs with `openDialogViaLauncher` (`src/storybook/openDialog.ts`), which clicks the launcher only if the dialog is not already open in `document.body` so examples work in both standalone Canvas and autodocs. Components mounted multiple times on an autodocs page must use `useId()` for `aria-describedby` / label targets.
- **Token reference & test boundary:** `Atoms/SurfaceLadder` (`src/ui/SurfaceLadder.stories.tsx`) renders the live surface ladder, field, selected chip, stage/transport, accent, and danger tokens; iterate on palette changes there in both themes before editing components. Stories never replace colocated Vitest + axe (`*.test.tsx`) or browser layout (`*.layout.browser.test.tsx`) tests.

### Shell chrome

The stage frame (`src/stage/frame/`) owns the shared application shell across viewport sizes (`Stages/Edit/Frame`, stage hosts under `Stages/Record|Prepare|Review|Deliver/Host`, and presentational parts under `src/system/`). `src/system/` stays presentational; `src/stage/` holds app-wired adapter/view pairs (navigation, pressed states, guest visibility, selectors, command dispatch, presence, and sheet eligibility).

Store-bound stories hydrate the shared fictional episode (`src/test/episodeFixture.ts`) via `withEpisode` and `episodeBeforeEach` (`src/test/withEpisode.tsx`, `src/test/hydrateEpisode.ts`) paired on the story `meta`:

- `parameters.episode` sets `role` (`host` or guest share role), `features`, `selection`, `state`, `record`, and canned offline HTTP JSON (`responses`, `noContent`, `hang`, matched by exact path or `METHOD /path`).
- `beforeEach` registers app commands and replaces `fetch` and `WebSocket` with offline stubs; Storybook runs cleanup after unmount to restore the store, stubs, and `localStorage` and abort its own hanging requests. Because Storybook may start the next story's `beforeEach` before an earlier cleanup finishes, hydration resets prior episode state first and an older cleanup only aborts its own hanging requests.
- **Never add `tags: ["autodocs"]` to a hydrated story file:** hydrated stories share one DAW store, so rendering multiple stories on one autodocs page overwrites their hydration (enforced by `gui/web/src/test/storyGovernance.test.ts` when `episodeBeforeEach` or `.hydrate(` is present).
- Group template titles under a screen prefix with a single slash after the level (e.g., `Templates/Editor · Inspector · Range`, `Templates/Editor · History panel`).

## Theme toolbar

The toolbar's paintbrush toggle switches `light` / `dark` / `system` via `StudioStoryTheme` (`src/storybook/StudioStoryTheme.tsx`) and `applyTheme` (`src/hooks/useTheme.ts`), setting or deleting `data-theme` on `<html>` (`system` follows `prefers-color-scheme` with a dark baseline). `.storybook/preview.ts` `beforeEach` syncs `THEME_STORAGE_KEY` (`daw_theme`) in `localStorage` so shell stories do not overwrite the toolbar choice.

Autodocs and standalone MDX pages render inside `StudioDocsContainer` (`src/storybook/StudioDocsContainer.tsx`), which uses `useDocumentTheme` and `studioDocsTheme` (`src/storybook/docsTheme.ts`) over `resolvedDocumentTheme` to build Storybook's docs theme from live `--color-bg-canvas`, `--color-text-primary`, and `--color-border` tokens. Those three tokens must remain valid hex values across all three theme selectors in [`deploy/brand/brand-tokens.css`](../deploy/brand/brand-tokens.css) (Storybook's theme helpers require real color values; verified by `tests/test_brand_color_roles.py`). Review every new or updated component in both themes, in story mode and on its docs page, before merging.

## Adding a story

### Preview space and isolation

Helpers in `gui/web/src/storybook/storyLayout.tsx` and `story-layout.css` keep floating overlays and wide chrome clean in Docs and Canvas:

| Export / Pattern | Effect | Use for |
| --- | --- | --- |
| `menuStoryDecorator` | End-aligned flex box with `18rem` min block size and `--space-5` inline padding | End-aligned menu triggers that need room to open |
| `columnStoryDecorator` | `30rem` max inline size with `--space-5` padding | Narrow panel/card previews |
| `viewportStoryParameters` | `layout: "fullscreen"` and `22.5rem` min inline size (`studio-story-viewport`) | Inline hosts (e.g., avatar transport) needing horizontal scroll protection |
| `isolatedStoryParameters` | `viewportStoryParameters` + separate `40rem` Docs iframe (`story: { inline: false, height: "40rem" }`) | Fixed overlays, body portals, document-level state, `100dvh` shells |
| `desktopStoryParameters` | `isolatedStoryParameters` + `70rem` min inline size (`studio-story-viewport--desktop`) | Desktop-only chrome in Docs |
| `portaledOverlayParameters` | Disables axe `region` rule for portals attached to `document.body` outside landmarks | Portaled overlays (matches `gui/web/e2e/axe.ts`) |
| `studioViewports` | `desktop` (`1440×900`), `tablet` (`834×1112`), `mobile360` (`360×740`), `mobile390` (`390×844`) | Viewport presets |

Isolated iframe examples use standalone Canvas Controls rather than inline Docs Controls (Storybook iframe limitation). When merging a preset with a local `docs` object, spread both `docs.story` and `docs.canvas` so isolation and viewport sizing stay intact. `StudioStoryTheme` keeps isolated frames synchronized with the parent Docs theme toolbar.

`gui/web/e2e-storybook/` (`npm run test:e2e:storybook`) is reserved for catalog smoke and docs-theme checks (`smoke.spec.ts`, `docs-theme.spec.ts`); place floating-content, overlap, and viewport geometry checks in colocated `*.layout.browser.test.tsx` files (`npm run test:layout`; see [CI § Storybook smoke](testing-ci.md#storybook-smoke)).

### Story conventions

1. **Colocate:** `<Name>.stories.tsx` next to `<Name>.tsx` (`src/ui/` for the library, the feature folder for domain surfaces).
2. **Title by group/level:** `Atoms|Molecules|Organisms|Templates/<Name>`, `System/<Element>`, or `Stages/<Stage>/<Surface>` where `<Stage>` is `Home`, `Record`, `Prepare`, `Edit`, `Review`, `Deliver`, `Guest`, `Frame`, or `Settings`. Standalone orientation MDX pages live under `Style guide/`. `storySorts` in `.storybook/main.ts` orders `Style guide → System → Stages → Atoms → Molecules → Organisms → Templates`; do not add top-level categories without updating `.storybook/main.ts`, `src/test/storyGovernance.ts`, and this doc.
3. **Import paths:** Library stories import from `./index` (the public API); feature folders without a barrel import sibling modules directly (`./UploadStatus`).
4. **State-local or `withEpisode`:** Keep pure stories state-local (`useState` + `fn()` spy wrappers kept inside the story file; if a fourth story needs the same wrapper, extract a helper and register it in `STORY_SUPPORT_MODULES` in `src/test/storyGovernance.ts`). Store-bound stories use `withEpisode` + `episodeBeforeEach` and omit `autodocs`.
5. **Production context:** Render inside the component's production shell classes (`review-shell`, decorators under [Domain surfaces (Templates)](#domain-surfaces-templates)).
6. **Locked copy:** Reuse copy constants beside the component rather than inventing UI text.
7. **Spy callbacks:** Use `fn()` from `storybook/test` for action callbacks.
8. **Unique IDs:** Use `useId()` or story-unique fixture IDs (autodocs mounts all stories of a file on one page).
9. **Interactive `play` + a11y:** Give interactive stories a `play` function only to drive the UI into the state the story shows — story files forbid `expect(` assertions (`gui/web/src/test/storyGovernance.test.ts`; see [CI § Storybook smoke](testing-ci.md#storybook-smoke)). Behavior, key, focus, and ARIA assertions belong in colocated `*.test.tsx` files, and layout assertions belong in `*.layout.browser.test.tsx` (jsdom has no layout). `src/test/allStories.test.tsx` discovers all `*.stories.ts(x)` files, runs `play` under jsdom, checks axe violations (`expectNoA11yViolations`), and verifies zero native `[title]` / SVG `<title>` attributes (`expectNoNativeTips`).
10. **Verify build:** Run `cd gui/web && npm run build-storybook` before pushing.

## Governance

- **Title & metadata safety (`gui/web/src/test/storyGovernance.test.ts`):** Every `src/**/*.stories.ts(x)` file must default-export a local `const` metadata object with a literal `title` matching `STORY_TITLE_RE` (`Atoms|Molecules|Organisms|Templates/<Name>`, `System/<Element>`, or `Stages/<Stage>/<Surface>` with one nonempty segment after the group/stage). Computed, missing, blank, overridden, aliased, or mutated metadata fails Vitest (local shadowed `meta` bindings inside functions, `catch`, and `for…in`/`for…of` are allowed unless mutated in a computed object-method key before parameter binding).
- **Public-safe fixtures:** Built Storybook is published publicly; never copy real project IDs, share tokens, relay URLs, or guest names into stories.
- **No stories or test helpers in app code (`storyGovernance.test.ts`):** App code under `gui/web/src/` and root configs (`gui/web/*.config.*`) must never import `*.stories.*`, `storybook`/`@storybook/*`, `STORY_SUPPORT_MODULES`, `CATALOG_ONLY_MODULES`, or `src/test/*` / `*.test.*` modules, nor glob stories via `import.meta.glob` (only `.storybook/main.ts` may glob stories). New story-support helpers belong in `STORY_SUPPORT_MODULES` and catalog-only components without Storybook imports (e.g., `storybook/StyleGuide.tsx`, `storybook/StudioStoryTheme.tsx`) belong in `CATALOG_ONLY_MODULES` in `src/test/storyGovernance.ts`. Keep story-adjacent imports literal and relative (AST checks inspect literal specifiers and static globs, not dynamic variables or aliases).
- **Build-graph & `public/` guard (`gui/web/scripts/build-app.ts`, `scripts/check-bundle-no-stories.ts`):** `npm run build` runs `forbidStoryModules()`, rejecting any resolved `*.stories.*`, `@storybook`/`storybook`, `STORY_SUPPORT_MODULES`, or `CATALOG_ONLY_MODULES` module in Vite's production build graph, plus any JavaScript file or symlink under `gui/web/public/` (add scripts under `src/` instead).
- **Production code and catalog-only stories:** Stories render production components (never story-only forks), and story files contain no `\bexpect\(` assertions (`storyGovernance.test.ts` checks every `*.stories.ts(x)` file; `play` only puts the component into the shown state, while behavior and layout assertions live in `*.test.tsx` and `*.layout.browser.test.tsx`). Component tweaks needed by a story go into the production component with its Vitest/axe tests.
- **Accessibility & tokens:** `.storybook/preview.ts` configures `@storybook/addon-a11y` for `wcag2a`, `wcag2aa`, `wcag21a`, and `wcag21aa` (matching `STORY_AXE_TAGS` / `expectStoryAxeClean` in `gui/web/e2e/axe.ts`); `src/test/a11y.ts` (`expectNoA11yViolations`) runs `axe.run()` with per-story `parameters.a11y.config.rules` overrides and no `runOnly` tag filter. Token tiers, CSS units (`rem` + `1px` hairlines), `@layer`/`!important`/viewport-media `-- user-approved:` Stylelint exemptions, and hex isolation in `gui/web/src/styles/theme/primitives.css` vs `theme-*.css` / `deploy/brand/brand-tokens.css` are governed by [design-tokens.md](design-tokens.md) and enforced by `tests/test_css_policy.py` and `tests/test_brand_color_roles.py`.
