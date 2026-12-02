# GUI styling

Sharecut Studio chrome and reading surfaces use **theme tokens**, **rem**, and **named `@container` queries**. The timeline mixer is **not** maximally intrinsic — keep a Reaper-style grid with sticky headers beside the time reel.

Lint: Stylelint in `gui/web` (`meowtec/no-px`, `declaration-strict-value`, viewport-size `media-feature-name-disallowed-list`, `declaration-no-important`, `at-rule-disallowed-list: layer`, `font-size` 62.5% ban, `declaration-property-unit-disallowed-list` for raw motion durations) plus `tests/test_css_policy.py` (which also keeps every transition and animation inside `prefers-reduced-motion: no-preference`). Detail: [docs/contributing.md](../../docs/contributing.md) § Sharecut Studio frontend, [gui/web/README.md](../../gui/web/README.md) § Theme tokens, [ux/pages/brand.md](../../ux/pages/brand.md) § Units.

## Source of truth

| Token | Where |
| ----- | ----- |
| Shared type / space / brand color | `deploy/brand/brand-tokens.css` (synced to the Studio theme, the splash and the relay static dir) |
| Primitive color values (raw literals, no `var()`) | `gui/web/src/styles/theme/primitives.css` |
| Studio density (`--space-*`, `--font-size-*`, `--radius-xs/sm/xl`, `--focus-ring-*`, `--z-*`, stage layout: regions, sheets, targets) | `gui/web/src/styles/theme/tokens.css` |
| Light / dark functional colors (semantic roles mapped onto primitives) | `theme-dark.css` / `theme-light.css` |
| Theme-invariant color roles (the fixed-dark transport strip and Listen card) | `theme-fixed.css` |

Placeholder ink is the `--color-placeholder` role, applied once by `partials/base.css` to input and textarea `::placeholder` (`opacity: 1`); components do not restyle it, and disabled or locked inputs are exempt from 4.5:1 (WCAG 1.4.3). Tier discipline: primitives are raw values; theme files (`theme-dark/light/fixed.css`) reference primitives, never raw hex; `tokens.css` holds scale, layout, and composite tokens, not short color aliases or `--color-*` roles that map primitives; partials never read `--primitive-*` (`tests/test_css_policy.py` enforces these boundaries). Components use semantic `--color-*` roles directly. `brand-tokens.css` is exempt — its copies ship to splash/relay static contexts that never load `primitives.css`, so it stays self-contained; Studio primitives may restate a brand hex (marked `twin:`) rather than cross-reference it. Full naming system: [docs/design-tokens.md](../../docs/design-tokens.md).

Partials, TSX `style={{…}}`, and marketing copies consume `var(--…)`. If a **themed** value is missing, **add a token** — do not hardcode padding, margin, gap, font-size, radius, or color. Snap to the nearest existing step rather than minting a 1–4px rung. Promote a reused a11y recipe (`--focus-ring-width` / `--focus-ring-offset`) so density tweaks cannot shrink focus rings.

Do **not** author CSS in Python strings. Relay/splash offline pages load `.css` files (`src/podcast_relay/static/offline.css`, splash `index.html`) that use `var(--…)`; hex stays in `brand-tokens.css`. `tests/test_css_policy.py` flags `color:#` / `background:#` in `src/**/*.py`.

Stylelint `declaration-strict-value` applies to Studio partials (`gui/web/src/styles/`, excluding `theme/`). `deploy/` / `ux/` / `docs-site` / relay static / splash are pytest-only for px, viewport `@media`, `!important`, `@layer`, and `62.5%` — marketing may keep raw rem/hex by design.

## Hairline allowlist (Stylelint ↔ pytest)

Keep these in lockstep. Do not invent a third engine.

| Exception | Stylelint (`gui/web/stylelint.config.js`) | Pytest (`tests/test_css_policy.py`) |
| --------- | ---------------------------------------- | ----------------------------------- |
| `1px` / `-1px` hairlines | `meowtec/no-px` `ignore: ["1px", "-1px"]` | `abs(float(px)) == 1` |
| Other `px` | `stylelint-disable` + `-- user-approved:` including rule `meowtec/no-px` | same rule ID must be in the disable on that line |

Theme files are Stylelint-ignored; pytest is the only theme/deploy/ux/docs-site enforcer.

**Motion has no exceptions.** In partials, every `transition*` and `animation*` times with a token (`--motion-press/hover/toggle/panel/state` and `--motion-ease-out` for chrome, `--motion-loop-*` for status loops), never a literal time, `0s` included. Stylelint's `declaration-property-unit-disallowed-list` (any case, `-webkit-`/`-moz-` too) and `tests/test_css_policy.py::test_partial_motion_uses_motion_tokens` both enforce it; to stop motion, write `none`. Only pytest checks that each one sits inside exactly `@media (prefers-reduced-motion: no-preference)`, loops included. Detail: [docs/design-tokens.md](../../docs/design-tokens.md) § Motion.

## Form fields on touch

A focused field under 16px makes iOS Safari zoom the page. Field rules (`input`, `select`, `textarea`, and classes that style one) set text size only through `--font-size-field`, `--font-size-field-small` or `--font-size-field-current`; each is `max(<size>, var(--font-size-field-min))`, and `--font-size-field-min` is `1rem` under `@media (pointer: coarse)`. Do not shrink a field below it on touch, and do not set `maximum-scale` or `user-scalable=no` in the viewport meta. `tests/test_css_policy.py` enforces it. Detail: [docs/gui-mobile.md](../../docs/gui-mobile.md) § Software keyboard.

## Token vs layout geometry

Lint **theme** properties (color, type, space, radius). Do **not** force `width` / `height` / `min-*` / `max-*` / `flex-basis` / `inline-size` / `block-size` onto `--space-*`. Those are element geometry: `%`, `auto`, `min-content`, `max-content`, `fit-content`, `100dvh`, `minmax()`, and one-off rem sizes are fine.

Promote a size to a **layout token** only when the same chrome dimension is reused (`--header-width`, `--inspector-width`, `--player-height`, `--lane-height`). A single control’s `min-height: 1.5rem` tap target does not need a new token.

Other values lint should not swallow:

| Leave as literals / keywords | Why |
| --- | --- |
| `line-height` unitless (`1.2`, `1.4`) | Multiplier of font-size, not a spacing step ([DTCG typography](https://www.designtokens.org/TR/2025.10/format/#typography)) |
| `font-weight` (`400`/`500`/`600`/`700`) | Small closed set; not a color/space theme |
| `letter-spacing` in `em` | Relative to glyphs |
| `opacity` | Often a one-off fade; tokenize only if a named mute recipe repeats |
| `box-shadow` offsets | Shape, not inset; colors in the shadow still `var(--…)` |
| `z-index` | A `Menu` panel is a top-layer popover and ignores `z-index`; `ui/topLayerFloor.ts` keeps the toast above open menus ([docs/design-tokens.md](../../docs/design-tokens.md) § Top layer), so never raise a z-index to order against a menu. The timeline, layout, panel, ingest, and command-palette partials require `--z-*` roles for positive layers; raw `0`/`auto` stay literal |
| Canvas `left` / `width` / `height` in TS | Time × zoom math, not chrome |

## Layout judgment (not a linter)

- Chrome and reading: wrap + `gap` (Every Layout) first. `@container` is the escape hatch when leftover-space wrap is not enough.
- Named containers: `container: app / size` on `.daw-shell`; `container: timeline / inline-size` on `.timeline-area`. Pane density (status chips, pipeline, header rail) follows those — not `window` width `@media`.
- Shell product breakpoints (phone / tablet / desktop) stay JS `useViewportClass` (`PHONE_MAX_PX` 767, `TABLET_MAX_PX` 1194) + `data-shell`. Do not duplicate that as CSS viewport-width queries.
- Do **not** make the DAW mixer a maximally intrinsic stack. Track headers stay `flex-wrap: nowrap` beside lanes.
- Capability media (`hover`, `pointer`, `prefers-*`) may stay `@media`.
- Control placement (bottom zone for doing), the 44 CSS px target floor, phone bottom-sheet dialogs, and copy rules live in [docs/communication-philosophy.md](../../docs/communication-philosophy.md) § Control placement rules and § Mobile ergonomics checklist.

## Units

- Type and chrome space: `rem` via tokens. Never `html { font-size: 62.5% }`.
- `1px` / `-1px` hairlines may stay `px`.
- Timeline canvas math stays CSS `px` (`--lane-height` and clip/overlay insets vs that token, e.g. `--clip-inset-top`, which the `.clip-block` top inset and the join glyph's button share (the visible tag shrinks inside it by tier), and `--join-hit-min`, the glyph's 24 px hit width derived from it). Lane and marker-lane heights are live values from `useTimelineMetrics()` (defaults in `gui/web/src/utils/layout.ts`); `.timeline-area` sets the CSS vars. Inline `left` / `width` / `height` on canvas overlays may stay computed px — do not oxlint those.
- Box-shadow offsets may stay numeric; colors in shadows still use `var(--…)`.

## Consent-gated exceptions

Default is fix the code (or add a token). `!important` and `@layer` are useful sometimes — consider cascade first; they are **not** a hard forever-ban.

Allowed only with **explicit user approval** and:

```css
/* stylelint-disable-next-line RULE -- user-approved: reason */
```

Block form: `stylelint-disable RULE -- user-approved: reason` … `stylelint-enable RULE`.

Typical approved cases: canvas px, playhead half-width rem offset, short-viewport `@media (max-height: …)` for portaled sheets, list indent in `em` that tracks parent font-size, a documented `!important` / `@layer` after cascade review.

Do not add `stylelint-disable` / `oxlint-disable` / `biome-ignore` without that phrase and a real reason. Pytest does **not** strip comments when gating `!important` / `@layer`.
