# Design tokens — naming system

How we name CSS custom properties in ShareCut Studio, so a new contributor can
tell where a token lives, what it's for, and whether they may mint a new one.

For visual examples, open Storybook **Style guide → Start here**. Its space
and type samples consume the live CSS variables. This document owns naming
and editing rules; [the catalog guide](design-system.md) owns navigation and
story conventions.

Research basis (naming conventions only — we don't use Figma; the Figma
pipeline notes in these sources don't apply to us):

- John "Ojanti" Itebu, "Color token naming: what works, what fails & the best
  approach for your design system" (Design Systems Collective, Feb 2025) —
  https://www.designsystemscollective.com/color-token-naming-what-works-what-fails-the-best-approach-for-your-design-system-50f844d25f01
- Adobe Spectrum on semantic color naming; Shopify Polaris
  element/role/prominence/state pattern; GitHub Primer's five-part convention;
  Salesforce Lightning's semantic styling hooks — surveyed for the patterns
  below, not copied wholesale. Itebu's warning stands: don't blindly copy a
  big-company system; this system is sized for a small team, two themes
  (light/dark), CSS custom properties, no design-tool pipeline.

## The three tiers

| Tier | Names look like | Lives in | Rule |
| ---- | --------------- | -------- | ---- |
| **1 · Primitive** | `--primitive-amber-400` | `gui/web/src/styles/theme/primitives.css` | Raw literals only. Never `var()`. Never consumed directly by components — only by tier 2. |
| **2 · Semantic** | `--color-text-primary` | `theme-dark.css` / `theme-light.css` (same names, per-theme values) | Roles, not appearances. This is where theming lives: the token name never contains the theme (`--color-warning`, not `--color-warning-dark`). |
| **2 · Semantic (fixed)** | `--color-transport-text` | `theme-fixed.css` | Roles that stay the same in both themes (the fixed-dark transport strip and the phone Listen card). Same rules as tier 2; its warning, ok and text inks restate dark-theme values on purpose, so retune both together. |
| **3 · Component** | `--timeline-playhead-width` | Component CSS, sparingly | Only when a value is truly component-local *and* themeable. Prefer tier 2. |

Shared brand colors are the exception: `deploy/brand/brand-tokens.css` is both
primitive and semantic for brand values, and must stay self-contained — its
copies ship to splash/relay static contexts that never load `primitives.css`.
Studio primitives may restate a brand hex (marked `twin:` in the source);
do not "fix" this by cross-referencing.

The light theme uses a cool sage neutral ramp: canvas `#fbfdfc`, base
`#f7f9f8`, sunken `#eef1f0`, with muted timeline lanes at `#e9edeb`. Dark
theme colors remain warm stone. Timeline text uses `#5f6e68`: the proposed
`#5f6f68` measures 4.489:1 against the muted lane, while one darker green
step measures 4.539:1 and clears normal-text AA.

Shared brand values have one editing source (`deploy/brand/brand-tokens.css`)
and byte-identical copies for the Studio, marketing, splash, and relay bundles;
`tests/test_public_sites.py` checks those copies. The docs site keeps its
independent light roles in `docs-site/assets/site.css`, matched to the shared
sage ink, base, and border.

Tier discipline is enforced by `tests/test_css_policy.py`
(`test_primitives_are_raw_values`, `test_theme_files_use_primitives_not_raw_hex`).

## Naming patterns

Dot-notation thinking, kebab-case in CSS: `color.text.primary` →
`--color-text-primary`. Segments go **category → element/role → prominence →
state**, most significant first.

**Color** — `--color-<category>-<role>[-<modifier>]`

- Categories: `bg`, `text`, `border`, `accent`, `selection`, `warning`,
  `danger`, `success`, plus domain families (`clip-*`, `presence-*`,
  `marker`, `waveform-*`, `envelope-*`). Recording clipping uses the danger family: the marker-lane flag and clip-edge stripes use `--color-danger`; the clip tint (`--clipping-tint`) layers `--clipping-hatch` (opaque danger 45deg stripes, defined in `tokens.css`) over `--color-clipping-region` (danger at 45% dark / 40% light). An alpha tint alone blends toward grey over the teal dialogue fill, so the opaque hatch and edges carry the red.
- Prominence modifiers: `-subtle`, `-muted`, `-strong`, `-solid`, `-emphasis`
  (established set — don't invent new ones; pick the nearest).
- State modifiers as suffixes, at the **semantic** tier, from day one:
  `-hover`, `-active`, `-disabled`, `-focus`.
- Contrast pairs use `on-*`: `--color-accent-on-solid` is the pattern
  (cf. Material's `on-primary`). Any new solid/filled token needs its `on-*`
  twin, with a documented contrast target (≥4.5:1, noted in a comment).

**Space** — `--space-<step>` (`--space-0…--space-6`) on a 4px rhythm: 2, 4, 8, 12, 16, and 24px. The legacy `--space-2` / `--space-05` / `--space-45` names are gone (they duplicated space-3/4/5); use `--space-0/1/3/4/5/6`. Chrome geometry that
repeats becomes a layout token (`--header-width`, which the Edit workspace redeclares as a 200 px cap from a 24 px root in a timeline pane under 30rem only); one-off element sizes stay
literals. The Studio-only `--editor-main-min-height` supplied the desktop grid
floor for the removed bottom-dock splitter (#2292); the stage frame sizes the
Edit body from `--frame-bottom-chrome` and the header and Player heights instead.
Never force layout geometry (`width`, `min-height`) onto `--space-*`.

**Type** — `--font-size-<role>` (`--font-size-ui`, `--font-size-body`, …),
`--font-family-<role>`. Text typed into a field uses `--font-size-field`
(`-small`, `-current`), which never drops below `--font-size-field-min`
(`1rem` on coarse pointers, so iOS Safari does not zoom on focus). `line-height` stays a unitless literal;
`font-weight` stays numeric — small closed sets, not theme values.

**Radius** — `--radius-<size>` (`xs`/`sm`/`md`/`lg`/`xl`).

### Elevation

Elevation uses `--shadow-<role>` and `--z-<role>`. In the mixer, positive
z-index declarations in the timeline, layout, panel, ingest, and command-
palette partials use named roles; `0` and `auto` remain literal. These roles
describe layers inside local stacking contexts, so distinct roles can share
an integer.

| Value | Role | Use |
| ---: | --- | --- |
| `0` | `--z-timeline-edge` | Stage edge wash at the lane floor; tree order places it over the `auto` lane floor. |
| `1` | `--z-content`, `--z-clip` | Local content and the clips or markers above the lane floor. |
| `2` | `--z-clip-overlay`, `--z-local-chrome`, `--z-fade` | Clip hit/paint overlays, local chrome, and fade artwork in their own stacks. |
| `3` | `--z-overlay` | Clip bodies and general overlays. |
| `4` | `--z-edit-overlay`, `--z-handle` | Applied edits, envelopes, audition/comment overlays, and clip handles. |
| `5` | `--z-status-overlay`, `--z-join` | Status/drop overlays and join controls. |
| `6` | `--z-moving-clip`, `--z-bubble` | Moving clips and playback bubbles. |
| `8` | `--z-timeline-interaction` | Active trim/fade drags and blade guides. |
| `9` | `--z-timeline-chrome` | Pinned ruler, marker row, and track-header chrome. |
| `10` | `--z-playhead` | Playhead above the pinned timeline rows. |
| `12` | `--z-track-header` | Sticky track headers. |
| `20` | `--z-timeline-popover` | Timeline action panels above headers and below sheets. |
| `30` | `--z-shell-status` | The phone status row (REC, Solo on), sticky over the mode body and under sheets. |
| `40` | `--z-sheet` | Dialog and sheet layer. |
| `50` | `--z-shell-chrome` | Shell navigation above sheet scrims. |
| `51` | `--z-presence-ghost` | Remote presence cursors. |
| `55` | `--z-sheet-docked` | The compact phone inspector (#1051), docked above the nav or status row beside it; its slot clips its slide so it never draws over them. |
| `60` | `--z-menu` | Floating edit previews and API-unavailable Menu panels, which portal to the body. Native Menu panels use the browser top layer (see Top layer below). |
| `70` | `--z-toast` | The app toast, over shell chrome and menus, under dialogs and Commands and shortcuts. Over the History dialog, and for Invite's share Undo, it is raised above Commands and shortcuts so it stays pressable. |
| `80` | `--z-command-palette` | Commands and shortcuts root. |

### Motion

`--motion-press` (80ms), `--motion-hover` (150ms),
`--motion-toggle` (200ms), `--motion-panel` (200ms), and `--motion-state`
(250ms) with `--motion-ease-out`. Pro-tool chrome stays quick. Only three
status indicators loop, each on its own slower period: `--motion-loop-pipeline`
(1.2s, a running pipeline), `--motion-loop-skeleton` (1.6s, loading lanes),
and `--motion-loop-rec` (1.8s, the REC dot). With reduced motion nothing
loops, and essential state changes are immediate.

| Token | Used for |
| --- | --- |
| `--motion-press` | Press-in on standalone `.ui-control`s (a 1px sink and 0.98 scale) and on Play, in the transport and on Listen (0.96). Menu rows (in a menu panel or not), segments and phone nav tabs keep a color-only press: a row that wide, or controls sharing an edge, would move their hit edge under the pointer. Release eases back on `--motion-toggle`. |
| `--motion-hover` | Hover and color washes; menus dropping 0.25rem from their trigger (`drop-in`); stale highlights; edit-boundary chips. |
| `--motion-toggle` | Control and track-row transforms; phone nav tab color; the pipeline progress bar. |
| `--motion-panel` | Dialog panels rising in (`fade-in` with `rise-in`); dialog and bottom-sheet scrims fading in (`fade-in`); bottom sheets; undo toasts rising 0.5rem (`rise-in`); focus-pull out. |
| `--motion-state` | Play's playing glow; track-row and empty-stage shadows; the ruler glow; focus-pull in; a bottom sheet's height between half and full. |
| `--motion-hold-to-stop` | The Record button's ring filling while a live take is held to stop. It equals `HOLD_TO_STOP_MS` (600ms) in `system/RecordButton.tsx`, and a Vitest test keeps them equal. |
| `--motion-pre-roll` | The Record button ring draining over the "Quiet please" countdown. It equals `PRE_ROLL_MS` (3s) in `record/types.ts` and the server's `PRE_ROLL_MS`, and a Vitest test keeps the token and the constant equal. Reduced motion leaves the ring still. |
| `--motion-loop-*` | The pipeline pulse, the loading shimmer, and the REC dot. |
| `--motion-long-press` | The length of a touch hold that ends when the hold fires. No stylesheet uses it since the system target chooser has no arming ring; it is kept because it equals `LONG_PRESS_MS` (500ms) in `hooks/gestureConstants.ts`, and a Vitest test keeps them equal. |

The shared entrances (`fade-in`, `rise-in`, `drop-in`) live in `ui.css`, and
each component opts in beside its own rules. Menus and toasts animate
transform only, so their text never renders half-faded (axe and pointer tests
measure them as they open; tests that measure their geometry wait for the
entrance to finish, `e2e/motion.ts`). Every transition and animation in a
partial, loops included, times with a `--motion-*` token and sits inside
exactly `@media (prefers-reduced-motion: no-preference)`; anywhere else,
`reduce` blocks included, motion may only stop (`none`, not `0s`). Stylelint
rejects any literal time on `transition*` and `animation*`, vendor-prefixed or
not (`declaration-property-unit-disallowed-list`), and
`tests/test_css_policy.py` checks both rules. FocusPull's timers
(`FOCUS_PULL_EXIT_MS`, `FOCUS_PULL_ENTER_MS`) mirror `--motion-panel` and
`--motion-state`, and a Vitest parity test keeps them equal. FocusPull keeps
each view in a keyed grid slot while its phase changes, so view components
keep their mount state and focus. A new destination during exit uses the
remaining exit time; a new destination during enter starts its entrance
immediately. The reduced-motion media rule shows the destination at once, and
the component skips the timers when that preference is active. Switching to
reduced motion during a transition completes it immediately. If focus was in
the outgoing view, it moves to the incoming view when that view becomes
visible, using the first visible, non-inert control. An exit canceled by
returning to the original view keeps its focus, and focus moved outside the
view during an exit stays outside.

## Surface ladder

Backgrounds stack in five named rungs — a fixed semantic ladder, not an open
numbered scale. The ladder lives at the **semantic** tier
(`--color-bg-<rung>`, both theme values in the theme files), following the
category-first pattern (`bg` category, rung as role).

| Rung | Token | Used for |
| ---- | ----- | -------- |
| **canvas** | `--color-bg-canvas` | App background; the bottom of the stack. |
| **base** | `--color-bg-base` | Panes, chrome, sidebars: track headers, Script pane. (Studio name for the shared `--color-bg-surface`.) |
| **raised** | `--color-bg-raised` | Inspector, cards, and badges that sit above base. (Studio name for the shared `--color-bg-elevated`.) |
| **overlay** | `--color-bg-overlay` | Menus, dialogs, popovers, toasts, bottom sheets — anything floating above the app. |
| **sunken** | `--color-bg-sunken` | Recessed wells, inputs, code blocks — visually *below* base. |

Every rung has a contrast partner, `--color-text-on-<rung>`, held at ≥4.5:1
(`tests/test_brand_color_roles.py` resolves the chains and checks each pair,
plus sunken < base and overlay ≥ raised). Studio stylesheets consume the rungs
directly; the old `--bg-app`, `--bg-panel`, `--bg-elevated`, `--bg-lane`, and
`--bg` aliases are gone (#135). The shared brand names (`--color-bg-surface`,
`--color-bg-elevated`) stay in `brand-tokens.css` because marketing, relay, and
splash pages use them without the Studio ladder.

The Action dock's Inspect grip, Inspector sheet grip and BottomSheet drawer
grabber share the Studio paint recipe `--color-sheet-grip` in `tokens.css`:
75% of secondary text ink over the actual adjacent base or overlay surface,
with at least 3:1 non-text contrast in each theme (WCAG 1.4.11). The Inspector's
hover and drag use `--color-sheet-grip-active` (full secondary ink). In forced
colors the grip bars preserve system `ButtonText` at rest and the Inspector
uses `Highlight` while active; the BottomSheet focus ring preserves that
system highlight too. The measured surface pairs and shared rules are
enforced by `inspectorGripContrast.test.ts` and the built-app phone regression
`e2e/phone-grip-contrast.spec.ts`.

Four roles sit beside the ladder:

- `--color-field` — form fields. White with a strong border in light mode;
  recessed below the pane in dark mode. `base.css` applies it (and the Plex
  sans family) to every input, select, and textarea at zero specificity.
- `--color-placeholder` — placeholder ink. `base.css` applies it, with
  `opacity: 1`, to every input and textarea `::placeholder` at zero
  specificity. Dark `--primitive-neutral-425` (5.5 to 7.5:1 on every ground),
  light `--primitive-neutral-700` (4.7:1 on the Commands and shortcuts Remap input,
  which paints at 0.85 opacity over its hover row; 5.3 to 6.7:1 elsewhere).
  Both stay at least 2:1 from typed ink. It is not `--color-text-secondary`:
  that is the `.ui-field-hint` ink, and a placeholder in it would read like
  hint copy. Disabled and locked inputs (the LanguagePicker at 0.55 opacity)
  are inactive components, exempt from 4.5:1 under WCAG 1.4.3, and are not
  special-cased.
- `--color-chip-selected` / `--color-chip-selected-fg` — the default selected
  state for toggles, grouped segments, and selected rows: a neutral chip with
  full-strength text. Selection never uses the accent. `.ui-control`'s base
  pressed rule paints it (with a `--color-text-secondary` border), so
  components never restate it; checked menu radios add a check mark, and
  pressed chips in the Deliver `.dv-chips` groups lead with one.
  Quiet standalone toggles and tabs use full-strength text and a neutral
  underline instead; grouped `.ui-segmented` controls retain the chip.
  Another exception: the phone Stage tab bar marks the current
  location with an accent top indicator and accent label, following the iOS
  and Android tab-bar convention; it is navigation, not a selected value.
- `--color-hover` — the hover wash: a faint `--color-text-primary` tint that
  reads on every rung. Hover is a wash and selected is a chip, so a hovered
  control never looks selected.

**Palette.** Dark warm stone and light cool sage neutrals share the
`primitives.css` family (roughly ordered dark → light); a separate
warm-charcoal ramp (`--primitive-warm-*`) serves only the fixed-dark transport
(`theme-fixed.css`). Light mode is near-white sage with green-tinted near-black
ink; dark mode is warm stone, never a cool reskin of light. Orange belongs to
Play, the playhead, and one primary action per context; teal marks positive
signals and dialogue. The light decorative orange `#df4b28` is too light for
small white button text, so filled controls use `#c33b1f` with `#fff9f5`
(at least 4.5:1); `--color-accent-fg` uses a darker orange for small text on
light surfaces. Danger is crimson (`--primitive-red-650` light,
`--primitive-red-350` dark), at least 20° of hue from the accent so a primary
button never reads as destructive. The modal scrim is black in both themes.
Studio bundles IBM Plex Sans and IBM Plex Mono locally; timecodes and numeric
inspector values use the mono family and tabular numerals. Dialog titles use
Plex Sans; the display serif is limited to cover-layout headings. The static
relay, splash, and marketing copies of `brand-tokens.css` name IBM Plex first
and fall back to the system UI font where Plex is not installed.

**Stage.** `--color-timeline-*` roles paint the track area. Light mode uses a
light stage: the well one recessed step below the panes and lanes near paper,
so clips carry the color and each track header reads as one row with its lane.
Dark mode keeps the stage darkest with lanes one step up. The playhead is the
accent in each theme. Waveforms take their tints from each clip's own fill
(`clipWaveformFill`), mirrored around the midline.
A blending crossfade join draws two waveforms across its overlap, tinted from
`--color-join-wave-left` (white, fixed tier) and `--color-join-wave-right`
(the accent, per theme); `--color-join-seam-left` / `-right` colour the
hairline drawn below 1 CSS px. The Seam diamond takes its hue from `--color-mark-cut` (the danger role) for a cut and `--color-mark-split` (the warning role) for a split, declared once per theme block beside `--color-applied-edit` (`--color-mark-mute`, the accent, colours the pending and applied mute). The diamond's button is `--clip-inset-top` (12 px) tall so it fills the gutter above the clip, and its visible face is a 6 px diamond. Color is the type and treatment is the state: a Seam diamond is filled for a cut and outlined for a split, a pending region borders in its hue with a stripe or wash fill, and an applied tick keeps its warning body and takes the hue on its cap only for a mute. The empty-session stage
keeps a decorative grid; lanes do not, because a grid that ignores the ruler
reads as false time divisions. The lane floor falls off toward the well's
inline edges (#387): two 1.5rem `.timeline-edge` strips
(`--bg-timeline-edge-start` and `-end`, from `--color-timeline-edge`), from
below the ruler and inside the header column and the classic scrollbars,
which TimelineView measures. The wash is black, 24% in the dark theme and 6%
in the light (`tests/test_brand_color_roles.py` caps it at 24% and 8%). The
strips sit at `--z-timeline-edge` (0), the lane floor's own level, where tree
order decides what paints on top, so TimelineView renders them after the
scroller: they darken the lane rows and the marker lane, and clips and
markers (`--z-clip`) paint over them and keep their contrast. Non-text lane
outlines, such as a drop target or a blade target, dim faintly at the edges.
`tests/test_css_policy.py`, the TimelineView tests, and an e2e pixel check
in `design-polish.spec.ts` hold this. Forced colors hide the strips. They are
not `--color-timeline-vignette`, the empty stage's inset hover shadow
(transparent in the light theme).

**Unheard tracks.** A track this listener doesn't hear (a saved mute, a
listen-only mute, or a track their solo silences) goes grey, as DAWs grey a
muted region (#1102). `--color-track-muted` fills its timeline lane and Mix-sheet row (light `--primitive-neutral-225`, dark
`--primitive-neutral-975`); text on it stays at least 4.5:1.
`--color-clip-muted` (light `--primitive-neutral-650`, dark
`--primitive-neutral-750`) is painted over each clip's lane colour as a
`background-image`, with the sheen dropped, so the white `--color-clip-label`
stays at least 4.5:1 and the waveform still reads its tint from the clip's
`background-color`. The waveform turns grayscale at `--mute-waveform-opacity`
(0.5, in `tokens.css`). Text never fades. Solid versus dashed outlines, not
colour, tell a saved mute from an only-you mute.
`test_muted_track_keeps_text_contrast` checks the contrast, the clip fill's
near-zero saturation, and the row's separation from `--color-bg-base`.

**Lit solo.** The active S button paints `--color-warning-surface` (an opaque
18% amber tint over `--color-bg-surface`) with `--color-warning-on-surface`
text and a `--color-warning` border (#1113). It used to set warning text on the
translucent `--color-warning-strong` wash, so its ratio moved with the row
beneath (2.76:1 on a hovered light row, 3.77:1 in dark). The opaque pair holds
5.0:1 in light and 6.5:1 in dark on every row paint.
`test_active_solo_button_keeps_text_contrast` reads the real rule from
`layout.css`, fails on a translucent fill, and also holds the border at 3:1
against the base, selected and muted rows.

**Transport.** The transport is fixed dark in both themes (`--color-transport-*`,
`--bg-transport`). Play is the only orange control and
glows only while playing (static, never pulsing); selected audition segments
and tools use `--color-transport-chip` with full-strength text. Transport status
pills use their own light-on-dark warning and success inks.

Use `--color-accent-fg` for small accent text, including links and status labels;
`--color-accent` remains the default non-text decoration and focus-ring color.
Bottom sheets inset focus outlines inside their border boxes. In a sheet, primary
controls use `--color-accent-on-solid` for the inset outline so it stays visible
against the solid accent fill; this applies to both `.primary` and
`[data-variant="primary"]` controls. Studio components use semantic `--color-*`
roles directly. `tokens.css` keeps Studio scale, layout, motion, and composite
paint tokens; it does not define short color aliases. Shared
empty-state chrome lives in `.ui-empty-state`. The live playhead position comes
from the transport animation frame and changes immediately for seeks; CSS
motion applies to controls and panels, not that time coordinate.

Research basis (surface conventions only): Material Design 3's tonal surface
scale (`surface-dim` → containers → `surface-bright`, elevation as tone
shifts, not shadows); Radix's `*-aN` alpha steps that composite over any
parent; GitHub Primer / Windows Fluent's hairline-contour separation. The
industry consensus is a small fixed ladder of semantic roles backed by tonal
ramps — which is what this is.

**Stacking rules:**

1. **Named layers use absolute rungs.** A dialog is `--color-bg-overlay` no
   matter what its parent is. Never derive a layer's rung from its parent —
   the mapping is deterministic.
2. **Contextual nesting uses relative tints, not new tokens.** Card-in-card,
   hover washes, and selected rows derive from the rung beneath them with
   `color-mix(in oklch, …)` alpha tints — never hand-picked per-parent hexes.
   Example: `color-mix(in oklch, var(--color-bg-raised) 88%, white)` for a
   nested card. If a nesting pattern repeats, it becomes one named semantic
   token with both theme values — not a one-off `style`.
3. **Stacking reads via hairlines, not tint alone.** Layer boundaries get a
   1px `--color-border-subtle` contour (Primer/Fluent school). Tint steps
   compress in dark mode; borders don't.
4. **Every rung gets an `on-*` text partner.** `--color-text-on-raised`,
   etc., each documented with its contrast target (≥4.5:1 WCAG 2.2 AA —
   still the certifiable gate; APCA as design compass). The CSS-policy test
   should compute these ratios, not just assert the comments exist.

**Migration status (#135): done.** Components read the five rungs directly.
The shared brand names `--color-bg-canvas` / `--color-bg-surface` /
`--color-bg-elevated` stay in `brand-tokens.css` (marketing, relay and splash
use them) and the Studio ladder maps onto them; the `--bg-app` / `--bg-panel`
/ `--bg-elevated` / `--bg-lane` aliases and `--color-bg-lane*` are gone, and
lanes use the timeline stage roles (`--color-timeline-*`).

**Not this:** user-created themes remain future work (parked 2026-09-21).
The ladder needs no new theme machinery — another `[data-theme="…"]` block
re-points the same five rungs when that day comes.

## Do / don't

- ✅ `--color-warning-surface` — category, role, prominence; themeable.
- ✅ `--primitive-teal-400` — raw value, ordinal step, nobody consumes it directly.
- ❌ `--color-accent-1` — generic; *which* accent? Fails the newcomer test.
- ❌ `--button-primary-background-color-light-theme` — hyper-specific,
  non-reusable chain; theme goes in the value, not the name.
- ❌ `--color-warning-dark` — theme duplication; one token, two themed values.
- ❌ `--modal-overlay-bg` next to `--color-scrim` — functional redundancy;
  reuse `--color-scrim`.
- ❌ `color: var(--primitive-red-400)` in a component — primitives are
  off-limits to product code; go through a semantic role.

## Minting a new token

Every candidate must pass two tests (from the research):

1. **Can a newcomer tell where it's used?** If not, the name is wrong.
2. **Will it need a twin next month?** If yes, it's too specific — lift it a tier.

And the repo's standing rules (`.agents/rules/gui-styling.md`):

- If a themed value is missing, **add a token** — never hardcode color, space,
  type, or radius in partials or `style={{…}}`.
- **Snap to the nearest existing step** rather than minting a 1–4px rung.
- A new primitive needs a family and an ordinal step; a new semantic role
  needs both theme values; a new `solid` needs its `on-*` twin.

Grandfather clause: existing names that predate this system
(`--color-clip-dialogue-0`, `--bg-panel` aliases, `--color-overlay-white-*`
using black in the light theme) stay until their component is touched — then
rename to the system. Don't do drive-by renames across the codebase.

## Changelog

- 2026-12-02 — `--color-placeholder` role added (#5078): `base.css` paints
  input and textarea placeholders with it at `opacity: 1`; new light primitive
  `--primitive-neutral-700`; checked by `placeholderContrast.test.ts`,
  `tests/test_brand_color_roles.py`, and `e2e-storybook/placeholder-contrast.spec.ts`.
- 2026-09-21 — System established; primitive tier extracted
  (`primitives.css`, 70 values); `theme-dark.css`/`theme-light.css` rewired to
  reference primitives (all 154 tokens verified value-identical, zero visual
  change); tier checks added to `tests/test_css_policy.py`.
- 2026-09-21 — Surface ladder specced: five semantic rungs
  (`canvas/base/raised/overlay/sunken`) with stacking rules (absolute rungs
  for named layers, `color-mix()` relative tints for nesting, hairline
  contours, `on-*` contrast pairs). Implementation (renames, `on-*` partners,
  computed contrast test) is follow-up work; legacy `--color-bg-*` names
  grandfathered.

### Phone Mix geometry

`--mix-row-height`, `--mix-identity-size`, and `--mix-volume-width` set the
normal row, initials chip, and compact fader widths. M/S/range targets use
`--touch-min`. The named `track-mix` container puts the name on its own line
above M, S and Volume at 28rem and under, and moves Volume to a third line at
14rem and under (text scaling reaches both). Rows grow rather than clip. Track
names wrap to two lines in the single row and three lines when stacked, then
ellipsise, and the full name is in the name's title.

The compact Volume field reserves room for its reset control inside the Mix
column. Its number field and reset both keep the `--touch-min` target floor,
including with a fine pointer. Read-only values and units use primary text so
the level fill over a muted row retains at least 4.5:1 contrast in both themes.

### Save-state light

The save-state light is a `.sys-save-btn` with a 0.75rem glyph (1rem for the
Failed, Offline, Unreachable, Unkept and Away glyphs). It is at least 1.5rem
with a fine pointer. On a phone shell and on any coarse pointer it is at least
`--touch-fixed` (44 CSS px at every text size), so it adds no header row.
Colours are `--color-success`, `--color-warning`, `--color-danger` and
`--color-text-secondary`; shape carries the state too.

### Fixed touch target

`--touch-fixed` is `calc(44 * 1px)`, a 44 CSS px target that text size never
scales. It is the one px token in the touch set and an exception to the rem-only
rule: `--touch-min` (2.75rem) grows with text size, so it would reach 88 px at
200% text. Targets that sit in a fixed-height cell use `--touch-fixed` instead:
the Snap magnet (on touch only; with a mouse it is `--control-height`, and both
are capped by the corner cell's px `--corner-snap-max`) and the corner Clear
solo chip, which stay inside the 48 px corner cell, and the Player pill's x
(Stop following, Clear solo), whose hit area must stay inside the screen. The
header save light is another (44 px, so it adds no row at any text size). So is
the compact app toast's Dismiss, whose floor is `--touch-fixed` and which grows
toward `--touch-min` only as far as the 25svh cap leaves room for one message
line. At 150% text and up the Edit stage also gives the Script header buttons
this floor, so they stay 44 px.

### Stage layout tokens

The stage redesign adds one block to `tokens.css`, headed "Stage layout", from
[section 4 of the stage design system](design/stages/design-system.md). It is
additive: no existing declaration changes, and `src/system/tokens.test.ts`
freezes the existing values. All values are rem or a percentage.

| Family | Tokens |
| ------ | ------ |
| Regions | `--app-header-height`, `--app-header-height-phone`, `--alert-slot-height`, `--script-pane-width` (+ `-min`, `-max`, `-wide`), `--action-bar-height` (+ `-touch`), `--action-dock-height`, `--tab-bar-height` |
| Spacing | `--space-7` (2rem), `--space-8` (3rem), `--content-max-wide`, `--content-max-narrow` |
| Sheets and widths | `--sheet-peek-min/max`, `--sheet-detent-half/full`, `--sheet-grip-width/height`, `--menu-width`, `--anchored-card-width`, `--side-panel-width`, `--centered-card-width`, `--palette-width` |
| Targets | `--target-dock-button`, `--target-dock-primary`, `--target-primary-phone/desktop/page`, `--handle-visual-width/height` |
| Type | `--font-size-card-title`, `--font-size-page-title`, `--font-size-reading-phone` |
| Selection | `--selection-outline-width`, `--selection-row-edge-width`, `--selection-remote-width` |

The Player bar reuses `--player-height`, touch targets reuse `--touch-min`,
the desktop icon button reuses `--control-height`, and keyboard focus keeps
`--focus-ring-width` and `--focus-ring-offset`. The phone Stage tab bar uses
`--tab-bar-height` (3.5rem); `--mobile-nav-height` was removed with the old
mode nav (#2292), and `--frame-bottom-chrome` sums the tab bar and Player for
sheet, jog and toast offsets.

`--color-record` and `--color-record-subtle` are the two new colour roles,
declared in all three theme views next to `--color-danger`. `--color-record`
starts on the same primitive as danger. `--color-record-subtle` is the fill for
the provisional take band, a `color-mix` of `--color-record` at 28% in light and
35% in dark. Record red marks things that record; danger red marks failures.

### Top layer

One model orders floating UI. Fixed layers (sheets, dialogs, Commands and
shortcuts, the toast) stack by `--z-*`. A native `Menu` panel is a `popover`,
which the browser draws in the top layer above every z-index, so `--z-menu`
does not order it. API-unavailable menus portal an ordinary fixed panel to the
document body and use `--z-menu`. Among top-layer elements the one shown last
is on top. To keep the
`--z-toast` promise that a visible toast sits above a menu, `ui/topLayerFloor.ts`
makes the toast region a manual popover while any top-layer panel (a Menu, the
create menu, the target chooser or an anchored Dialog) is open and
re-shows it after each panel opens (a toast that appears later is claimed the
same way). Closed menus leave the toast on plain `--z-toast` stacking, so
dialogs and Commands and shortcuts still cover it. A new top-layer surface that
can open while a toast shows must go through that module rather than raise a
z-index. Without the Popover API (see [gui-mobile.md](gui-mobile.md#menu-popover-support)),
the body-level toast stays above the body-level menu because `--z-toast` is
above `--z-menu`.

A `Dialog` that sits beside its trigger (the join editor) is also a manual
`popover` in the top layer, placed by `ui/useAnchoredPanel.ts` through
`ui/useTopLayerPanel.ts`, so it draws above the timeline and the sheet host
without a z-index and goes through `ui/topLayerFloor.ts` like a Menu panel. The
touch `TargetChooser` and the `CreateMenu` are menu-shaped, not dialogs: they
take `useTopLayerPanel` directly and tell `ui/modalGate.ts` they are open through
`useMenuKeyboard`. Every top-layer panel registers with `ui/modalGate.ts`, which
is why one `overlayOpen()` predicate answers for menus and dialogs alike. The
toast floor only treats a region still in the document as claimed: a detached
one is skipped, because showing or hiding it throws.

### Menu placement

`--menu-edge-margin` is the clear space a Menu panel keeps from every edge of
the visual viewport and `--menu-anchor-gap` is the space between it and its
trigger. `ui/anchoredPlacement.ts` reads both as px (`tokenPx`) to place the
popover panel, then sets `--menu-available-height` and
`--menu-available-width` on it; the panel never leaves the screen at any root
font size.
