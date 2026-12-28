# Design system — Storybook source of truth

The visual catalog for ShareCut Studio's component library. Storybook is
**dev-only**: it renders the real production components (`src/ui/`) against the
real theme tokens, and publishes to GitHub Pages. It is never bundled into the
app or desktop builds.

- **Run locally:** `cd gui/web && npm run storybook` (http://localhost:6006)
- **Static build:** `npm run build-storybook` → `gui/web/storybook-static/`
- **Published:** GitHub Pages, deployed from `main` by
  [`.github/workflows/storybook.yml`](../.github/workflows/storybook.yml) on
  every push that touches `gui/web/`. Matching pull requests build Storybook
  without deploying it.

Before the first deployment, enable Pages for this repository with **GitHub
Actions** as the publishing source in Settings → Pages. The workflow uses a
read-only token for building and grants Pages deployment permission only to its
`main` deploy job. After merging, check the `storybook` workflow's deploy job
and open the URL it reports.

## Interaction quality requirements

These requirements define the intended experience. They do not claim that every
existing control meets it. Track gaps in the [editor interaction review](https://github.com/calebn/sharecut-studio/issues/878).

- Keep the original grab point attached to the pointer throughout a drag.
  Preview labels and restored words must not shift the handle's layout origin.
  Explain legal limits and snapping without unexplained jumps.
- Provide accurate values, fine adjustment, and keyboard and click/tap
  alternatives for precision edits. Let editors audition audio consequences
  through existing playback commands where relevant.
- Distinguish preview, pending, committed, and failed state. A completed gesture
  commits once. Cancellation discards the preview, and a no-op creates no edit.
  Preserve undo and give a clear recovery action after failure.
- Test intermediate gesture geometry, reversals, scrolling, wrapping, pointer
  cancellation, and cleanup. Final callback assertions alone do not establish
  a smooth interaction. Cover supported input methods, shells, and themes.
- Measure latency and rendering cost before optimizing. Respect reduced motion
  and use motion to communicate state. Do not add decorative delays to direct
  manipulation.

The [UI philosophy](ui-philosophy.md) remains the product requirement source.
The [boundary drag defect](https://github.com/calebn/sharecut-studio/issues/877)
is covered by intermediate browser geometry regressions. The glyph retains its
inline size while a bounded body portal shows feedback. Ripple cuts retain a source-scoped word archive for restored-word previews.
Precision editing and draft audition remain part of [#878](https://github.com/calebn/sharecut-studio/issues/878).

## What's in it

Start at **Style guide → Start here** for a task-oriented map of the catalog,
live typography and spacing samples, and interactive action/selection examples.
The [component consistency audit](design-system-audit.md) records reviewed coverage,
fixed mismatches, and the remaining work. The [full GUI audit](gui-surface-audit.md)
records final verification and tracked follow-ups.

The standalone MDX page uses the current theme tokens and production controls;
it links to component docs rather than reproducing their state galleries.
The theme toolbar applies to this page in both light and dark modes.

| You need to… | Start with… |
| --- | --- |
| Choose colors, space, or type | The visual starting page, then [token ownership](design-tokens.md) |
| Compose controls or overlays | Component stories, then the [library contract](../gui/web/docs/ui-library.md) |
| Match the product's voice and density | [Brand guidance](../ux/pages/brand.md) |
| Plan beta behavior | [UI philosophy](ui-philosophy.md), which distinguishes requirements from shipped behavior |
| Add or change a story | [Adding a story](#adding-a-story) and [Governance](#governance) |

Stories live next to their components and are organized by Atomic Design
level, plus two groups for the stage redesign: `System/<Element>` for shared
elements and `Stages/<Stage>/<Surface>` for stage compositions. Library stories (`src/ui/*.stories.tsx`) are atoms, molecules or
organisms; domain screens are templates, colocated with their domain component
(`src/<area>/*.stories.tsx`, e.g. `src/record/`):

| Level | Contents | Examples |
| ----- | -------- | -------- |
| **Atoms** | Irreducible UI elements | Button, ToggleButton, Icon, Avatar, InlineError, LevelMeter, ClipLed, Pill, Timecode, EmptyState, SurfaceLadder (token reference), CloseButton |
| **Molecules** | Small groups doing one job | Menu, DefinitionList, Field, FieldRow, SegmentedControl, Toast, FocusPull, InlineConfirm |
| **Organisms** | Complex, generic, reusable components / sections | Dialog, AskDialog, BottomSheet, CoverScreen, LoadingScreen, ErrorScreen |
| **Templates** | Assembled, context-specific domain screens and their shipped chrome, shown with static / representative content and locked domain copy; a store-bound one hydrates the shared episode instead (see [Catalog boundary](#shell-chrome)) | UploadStatus, Transport, TransportPlayControls, PipelineStatusChip, ListenHero, TimelineRange, AppliedEditOverlay, PendingEditOverlay, MarkerLaneHost, ClipBlock, CommentPlaybackBubble, TrackHeader, TranscriptTurn, InspectorSeekFooter, HostMcpDialog, CommandPalette |

**Organisms vs Templates:** an organism is generic and reusable anywhere in the
app; a template is one specific domain screen or panel (record room, review
page) assembled from atoms, molecules and organisms. Atoms → molecules →
organisms → templates is the traversal order: design the atom in isolation,
check it composed, then check it in a real screen.

**System and Stages** come from the stage redesign specs in
[design/stages/](design/stages/design-system.md).

| Group | Title | Contents |
| ----- | ----- | -------- |
| **System** | `System/<Element>` | Shared Frame and cross-stage elements (App header, Stage bar, Player, Sheet, Toast, Cover and so on), props in and UI out, no store |
| **Stages** | `Stages/<Stage>/<Surface>` | One stage's compositions. Stage is one of Home, Record, Prepare, Edit, Review, Deliver or Guest |

Frame elements live under `System/`, so `Frame` is not a Stage title. A System
story follows the same rules as any other: static fixtures, 360 and 1280 px in
both themes, `Phone` in the name of a 360-only variant, and a
`wideOnlyReason` for a `wide-only` one. Existing `Atoms/*` stay as primitives.

### Domain surfaces (Templates)

Domain components get stories by default when they are **props in, UI out**
(scope rule from #172/#173): renderable from a pure prop contract alone — no
store, socket, AudioContext or router. The exception is a component that needs
live app, session or sync context (the live `TimelineView`, `inspector/`, the
live `StageFrame`, the full DAW page): it gets a story that hydrates the DAW
store through `withEpisode`, as described under [Catalog
boundary](#shell-chrome). Those components compose
the library (see `gui/web/docs/ui-library.md`), and Playwright still covers
their integration. A domain screen that
renders fully state-local — per the rules under [Adding a story](#adding-a-story):
state in the story, no app providers, no network, no store — belongs under **Templates**,
with its story colocated in the feature folder (for example
`src/record/UploadStatus.stories.tsx` → `Templates/UploadStatus`,
`src/record/RecordNotices.stories.tsx` → `Templates/Record · Notices`).

- Render the surface in its production shell and stylesheet so the story
  renders what ships. Storybook loads the full app stylesheet
  (`.storybook/preview.ts` imports `styles/daw.css`, as `App.tsx` does), so a
  record surface needs no shell decorator; `recordMobileViewport`
  (`src/record/recordStoryDecorator.tsx`) gives a 360px phone view. Frame banners use
  `frameStoryDecorator` (`src/stage/frame/frameStoryDecorator.tsx`), which
  renders the story inside a real `.stage-frame` (or
  `.stage-frame--phone` at 360px with `parameters.framePhone`) at a
  fixed `20rem` height, since `.stage-frame` is `container: app / size` and size
  containment collapses at `height: auto`, plus an empty
  `<main aria-label="Stage" />` sibling so the banner isn't the story's only
  landmark.
- Full-viewport screens (`.cover`, `min-block-size: 100dvh`) set
  `parameters: { layout: "fullscreen" }`.
- Use made-up fixtures only — never real share tokens, guest names, or relay
  URLs. Build them from the shared factories in `src/test/fixtures.ts`
  (`recordParticipant`, `recordSnapshot`, `sampleComment`, …), not new literals.
- Record previews keep hardware and time fixed: the Join sheet and room
  stories take static models (no stream, no storage query, a fixed clock), and
  `RecordNotices.stories` stubs `navigator.storage.estimate` for
  `StorageHeadroomWarning`. The live components use their normal defaults.
- If a surface starts reading session or sync context, it needs a decorator
  that provides that context before its story can stay standalone.
- The story does not replace the component's own Vitest + axe test.

A live surface can still get a template when its chrome is split into a
presentational frame that the live component renders. `System/Player` and
`System/AppHeader` (`src/system/`) are props-only: `Player` carries Play and
Pause, time, edited length, Original and Edited (A and B, with the hear menu on
long-press or right-click; the words fold to bare letters, named "A Original"
and "B Edited", only at a measured level, after the cuts and before the Hear
options chevron goes), the mix ring and the Solo chip, and `AppHeader` carries
the Project menu, save indicator, Undo and Redo, a people slot (the live frame
mounts `AvatarStack` there: up to three 24 px faces, each opening its own menu,
then a count, and the Following pill; on a phone one face plus a count), Invite and
search. `StageFrame` (`src/stage/frame/`) adds command wiring, the store
selectors and the sheets around them. Templates that render a page banner also
render a `<main>` region beside it, so the story harness does not nest the
banner inside its fallback main landmark.

`System/StatusRow` and `System/SaveIndicator` show the pipeline and activity
status and the save light with fictional pipeline and activity jobs. They accept
props alone; the live pipeline chip omits `nowSec` and ticks its stall copy
once a second, and most running examples omit a progress timestamp entirely so
the catalog does not depend on a moving clock. The `Stalled` example instead
passes a fixed `nowSec` so its "last update Ns ago" copy renders
deterministically without ticking.

`Templates/TimelineRange` previews the shipped audition range, selected
comment span and point pin, and playhead needle in a 360px timeline well.
The range overlays already take props alone. `PlayheadNeedle` is the
prop-only paint used by the live `Playhead`, which retains its direct DAW
store subscription and transform updates without React rerenders. The story
uses fictional comments and a fixed zoom; it does not mount the live timeline
or subscribe to the DAW store.
`System/Ruler` is the timeline's ruler: a props-only window (`start`,
`pxPerSecond`, `width`) with stories at 360px and 320px, at a deep zoom (millisecond
labels) and with a host-drawn needle (`hidePlayhead`). The live
`timeline/TimelineRuler` host reads the playhead and scroll from DAW
state (zoom arrives as a prop) and passes the window the marker lane will
share. It keeps the store-driven `Playhead` as the needle, which moves by transform, so a playing
playhead re-renders no ruler; the phone's fixed line is the needle there.
`Templates/AppliedEditOverlay` renders the shipped applied-edit ticks in a
production timeline lane. Fictional prop records cover visible and selected
edits, densely spaced short cuts, and filtered and empty 360px lanes. The
ticks remain decorative and non-interactive; the Applied edits list that selected them
was removed with the former Impact panel (#2293). The story does not mount the DAW store or alter edit behavior.
Both overlay stories share the production lane shell through
`timelineLaneStoryDecorator` so desktop and phone widths stay aligned while
retaining each surface's accessible landmark name.
`Templates/PendingEditOverlay` renders the production `PendingEditOverlayView`
in the shared lane shell: remove, mute and split suggestions, a selected
edit, an end-handle drag, a filtered lane and a 360px lane. The live
`PendingEditOverlay` adapter supplies the `UpdatePendingEdit` commit (snap
on); the story passes `fn()` callbacks and never mounts the DAW store.
`Templates/MarkerLaneHost` renders the production `MarkerLaneHost` (over
`System/MarkerLane`, design-system element 18a, for chapters, social clips and
comments, plus the clipping row) with fictional chapters, a social clip, pin
and span comments, and a clipping flag, plus selected, read-only, empty and
360px variants. The live `LiveMarkerLane` adapter decides whether markers
drag (host projects only) and commits `UpdateChapter` / `UpdateSocialClip`;
story callbacks are `fn()` and `timelineMarkerStoryDecorator` (beside
`timelineLaneStoryDecorator`) sets the rem-scaled marker-row CSS vars that
`TimelineView` sets live. `System/MarkerLane` (element 18a) uses the
`.sys-markers-rem` root-font probe so its layout footprint (including a minimum
`1.25rem` drawn `[ ]` clip width), bracket start/end slider grips, stack-chip
placement (after a narrow clip's end bracket rather than overlapping it), and
`1.5rem` row height follow the root font size. Resolved comments no longer carry
dimmed styling or a separate tooltip `detail` line (tips show `{ title, time }`
with the author/title and formatted time; accessible names follow
`Chapter <title>, <time>`, `Comment by <author>, <time>`,
`Clip idea <title>, <proposed|approved>, <time>`, and `<count> more marker(s)`).
Selection highlights apply uniformly to chapters, comments, and social clips;
social clips distinguish `proposed` (hatched) from `approved` (solid); a touch
grab starts only on an already-selected movable marker (otherwise touch pans
the lane); and `+N` stack chips omit `data-hit-*` and `data-space-plays` so
taps open their overflow menu natively.
`Templates/ClipBlock` renders the production `ClipBlockView` in the shared
lane shell: an editable clip with SVG fade ramps and top-corner fade
handles, mute and clipping regions, a
selected crossfade join, a trim-out preview with its ghost and snap tick,
a fade readout, a read-only clip and a 360px clip with its track name. The
live `ClipBlock` (memo over `ClipBlockLive`) owns the drag gestures, snap
ticks (drawn only while trimming or in blade
mode), metric hold and commits, and passes `clipBlockGeometry` plus
post-fader `WaveformLayer` slots; the catalog omits the store-bound waveform
and passes fixed geometry.

`Templates/CommentPlaybackBubble` (#615) renders the shipped live-timeline
overlay as a props-only view. Its adapter (`CommentPlaybackBubble.tsx`) keeps
every store, API and context read while the view takes plain props (`comment`,
geometry, callbacks). Remote presence is no longer a template:
`timeline/TimelinePresence.tsx` reads the session roster and the module-level
server clock (`presence/clock.ts`), owns the
motion of a playing remote playhead, and feeds the `System/Presence` leaf
(#2294 S7b W2). The volume envelope is no longer a template either: the lane
mounts `timeline/LaneEnvelope.tsx` over the `System/Envelope` leaf (#2294 S7b
W3), which owns the line, points, drag, nudge and Delete, and the story lives
with the leaf. The host (`useEnvelopeEdits`) keeps the store reads, the
`setEnvelope` saves, the lane-geometry hold and the drag preview until the
save settles; `ClipGainDips` draws the read-only clip fade and mute dips. The
comment bubble ships a 360px story alongside its desktop ones and shares
`timelineLaneStoryDecorator`. A guard test
(`timeline/liveOverlayViews.test.ts`) parses each view's import specifiers
(`importSpecifiers` from `test/storyGovernance.ts`, so a `../state` barrel is
caught and comments are ignored) and checks they never reach the store, the
API layer, or `timelineMetrics` directly — `followSync` still reaches the
store transitively through `clock.ts`, which the guard does not follow.

The comment card and composer are the system components
(`System/CommentCard`, `System/Composer`); the old `Templates/CommentCompose`
story was removed with `src/comments/CommentCompose`. The live comment panel
remains outside this catalog slice. A card given `pictureUrl` shows a small picture of the show at its time (`panels/useCommentPicture.ts`), and nothing when there is none to load. The removed `Templates/GhostWordChips` previewed the restored-word chips that the Seam's pill and the Inspector now replace.

`System/ScriptPane` is the pure Script pane; `stage/edit/script/ScriptHost`
reads the store, builds its turns with `scriptModel`, and owns seeking,
selection, Fix text, Find, the speaker popover and the word window.
Each word the host gives an `anchor` carries it as `data-presence-anchor`, so
another person's cursor and selection land on it.
`Stages/Edit/ScriptHost` stories run the host over fictional store data.
`System/Seam` renders a clip join inline in a transcript row: its pill rolls the
join (80 px/s, Shift ×12.5, with an `ms` readout chip) and Esc cancels the
roll before release. The Script host commits `RollClipJoin` through
`stage/edit/script/useScriptSeamRoll`; story callbacks are `fn()`.

The Seam pill's readout chip shows the roll delta in milliseconds and clamps at the
restorable limits; `System/Seam` stories and `e2e/edit-boundary-archive.spec.ts`
cover the roll.

`Templates/InspectorSeekFooter` renders the production `InspectorSeekFooterView`
that every modifier inspector's footer uses. Fixed props cover the quiet-link
and full-button actions, seek-only footers, the Current/Suggested/A/B preview
modes, the blocked-Suggested reason, and a 360px phone footer. The live
`InspectorSeekFooter` adapter plays the timeline range on Play; the pending
pending section's `PendingPreview` plays the server-rendered Current, Suggested
or A/B instead. The story's callbacks only update local preview-mode state.
The view derives the blocked-Suggested reason id
with `useId()`, so several footers on one autodocs page never share an
`aria-describedby` target.

`Stages/Frame/Presence` and `Stages/Edit/Corner` (the eye popover) follow the same
adapter/view split as
`ScriptPane`: each live component is a thin adapter that reads the DAW
store and renders a props-only `XView`. `AvatarStackView` and
`ViewPopoverView` take the roster/layers and callbacks as props; their adapters
keep the store selectors, the presence-follow command dispatch, and the
chapter-add side effect (its store-backed `chapterAddPending` flag reaches the
view as `addChapterBusy`). The stage frame mounts `AvatarStack` in the header's
people slot and `ViewPopover` in the Edit corner's eye popover. Stories cover desktop,
phone, menu-hosted, guest-share, chapter-adding, and loading/overflow/following
states. `Stages/Frame/Presence` holds the people stories: `Solo`, `Avatars`, `Overflow`,
`Popover`, `GuestPopover`, `Following`, `FollowingPhone` and `PeopleMenu`. A followed person's face gets a 3 px ring and
the header shows one "Following Rosa" pill with a stop button; there is no
frame round the stage (design-system element 32 and L36 win over the 2 px frame
in the Review and Deliver spec, logged in the spec deviations audit).

`Templates/HostMcpDialog` previews the shipped agent-connection dialog. Its story supplies
a fixed loopback URL so its fields and client snippet do not depend on the
Storybook server port; the live dialog still derives its URL from the host.
Standalone Canvas stories open their dialogs for visual review. Autodocs
renders these examples in isolated frames, where Canvas play functions also
open them. Each dialog remains independently inspectable and closable.
Their `play` functions open the dialog with
`openDialogViaLauncher` (`src/storybook/openDialog.ts`), which clicks the
launcher only when the named dialog is not already open. They cover an
open episode, the no-episode warning, the Gestures rows in Commands and shortcuts (`GesturesHome`), and a 360px phone viewport without app or network
context.

`Stages/Frame/InviteSheet` renders the Invite sheet: Link rows grouped Review
links, Record links and Listen link, opened by `share.manage` from the header
Invite on every stage. Deliver carries the Listen link row today (the spec makes it its own output, NEW: SCR-DELIVER);
`ShareFlowProvider` owns listing, making, copying and stopping, and
`deliverShare.ts` maps it to both.

`Edit/ExportRangeOptions` is the Export options popover (Full mix, Selected
tracks, Soloed; Also MP3). `BounceRunnerProvider` keeps the bounce start, the job
follow, project-switch abort and the status announcement. A start made before
the export formats have loaded waits for them behind a "Loading export formats…"
toast instead of refusing; if they fail to load, it says so with a Retry that
reloads them and starts the export (announcing any refusal from the restarted
export), and `ExportRangeOptions` shows the same failure note with an inline
Retry button to reload the formats, while switching or reopening the project
mid-wait drops the pending export silently without starting or announcing an
error. Stories cover the default, a track selection, a soloed track, loading and
format-failure Retry states, and the saved-source fallback.

`Stages/Deliver/Podcast listing` renders the props-only `FeedSection` from a
typed `FeedView` (`feedView.ts`): facts that say where each value came from,
findings tagged by platform, and the state of the feed file. Fictional show and
episode fixtures (`feedFixture.ts`) cover preview, in-place editing, a drifted
pin with Undo, missing values, first-run show setup and show picking, checks,
stale, writing and failed feed files, the XML view, an agent pin and 360px. Deliver mounts it on the host page and the Editor's Deliver (the spec makes it the Show notes and feed bench).
Its in-place edit is `System/InlineEdit`, shared with the chapter, clip and session
names. A draft stays when the saved text changes elsewhere: the field says so, Enter saves
the draft and **Use saved text** drops it. Deliver mounts its chapter and clip lists again
to show an edit from elsewhere, so it waits until the field in use is left.

### Shell chrome

The frame (#2292) replaced the Studio and Mobile shells. `Stages/Edit/Frame`
renders the production `StageFrameView` from grouped presentation props: the
app header, the Stage bar (a bottom tab bar on a phone), stage content, the
Player bar and banners. `Stages/Edit/Workspace`,
`Stages/Edit/Corner`, `Stages/Edit/PlusMenu` and `Stages/Edit/Divider` cover the
Edit stage, and `Stages/Record`, `Prepare`, `Review` and `Deliver` each have a
host story with empty, loading, error, phone and guest states. The system
parts live in `System/` (`AppHeader`, `StageBar`, `Player`, `Sheet`, `Menu`,
`Toast`, `StatusRow`, `SaveIndicator`). The views own navigation,
pressed states, guest visibility and layout classes; the adapters keep DAW
selectors, command dispatch, presence and focus bindings, gestures and sheet
eligibility. Hydrated stories share one store, so the Frame story never takes
the `autodocs` tag.

Stories compose fictional factory data with `ScriptPane`. Callbacks forward to `fn()` spies
and update local state. The fullscreen fixture frame has a definite block size
and sets document shell metadata for portaled sheets; cleanup restores the
previous document metadata. Phone stories use a 360 CSS-pixel frame.
`src/storybook/storySweep.sweep.browser.test.tsx` (`SHELL_TITLES`) and `shellFit.ts` verify usable
body height and horizontal fit in both themes. `src/stage/` holds the app-wired
adapter and View pairs; `src/system/` stays presentational.



A store-bound component gets a story that hydrates the DAW store with the shared
fictional episode (`src/test/episodeFixture.ts`) through the `withEpisode`
decorator and the `episodeBeforeEach` hook (`src/test/withEpisode.tsx`), which
a story file sets together on its meta, the way `stage/edit/ClipInspector.stories.tsx`
does. From `parameters.episode` they take the role (the host opens the project
by path, a guest opens `share:episode` with that role's capabilities), the
feature ids the server offers (the role's defaults, so the Role chip and the
Share item render), the selection, extra store fields and canned JSON for
requests, matched by exact path or `METHOD /path`. `beforeEach` registers the
app commands and replaces `fetch` and `WebSocket` with offline stubs before the
story renders. Storybook runs its cleanup after the story unmounts: it restores
the store, the stubs and `localStorage`, drops any open ask question and clears
the registered commands. Storybook may start the next story's `beforeEach` before the previous cleanup
finishes, so a hydration first resets what an earlier episode left and an older cleanup that
finds a newer episode in place only aborts its own hanging requests. Titles keep
the screen as a name prefix, for example `Templates/Editor · Inspector ·
Pending edit`, because the title rule allows one segment after the level.

A component splits into a props-only `XView` rendered by its live adapter only
where its render path crosses an I/O seam that store state cannot fake: `api.ts`
calls, a provider such as `useModels`, timers or media. The shell chrome catalog
from [#616](https://github.com/calebn/sharecut-studio/issues/616) uses the
production props-only `StageFrameView` rendered by its live adapter. Hydrated stories share one store, so a hydrated story
file never takes the `autodocs` tag: autodocs renders every story of a file on
one page and the stories would overwrite each other's hydration.

`CommandButton` and `CommandMenuItem` are command-bus adapters over `Button`
and `MenuItem`, which already have stories and need none of their own. Views
extracted at an I/O seam follow the props-only view pattern. Existing
examples are `ScriptPane`,
`EditCornerView`, `CommandPaletteView`,
`ClipBlockView`, `MarkerLaneHost`, `PendingEditOverlayView`,
and `InspectorSeekFooterView`.

`Atoms/SurfaceLadder` renders the five ladder rungs, fields, the selected chip,
stage, transport, accent, and danger from the live tokens — iterate on the
palette there and flip the theme toolbar before touching components.

## Theme toolbar

The toolbar's paintbrush toggle switches `light` / `dark` / `system` by
setting `data-theme` on `<html>` through the app's `applyTheme`
(`hooks/useTheme.ts`) — the same contract the app uses. **System** removes
the attribute, so tokens follow `prefers-color-scheme` with a dark baseline.

Docs (autodocs and standalone MDX) pages render inside `StudioDocsContainer`
(`src/storybook/StudioDocsContainer.tsx`). The preview applies Storybook's
globals update before the docs page mounts, so the toolbar choice reaches
the document even when no story decorator runs. The container resolves the effective
theme (`resolvedDocumentTheme`) and builds the Storybook docs theme from the
live `--color-bg-canvas`, `--color-text-primary` and `--color-border`
tokens, so docs pages and story mode match. Those three tokens must stay
valid hex in `brand-tokens.css` (Storybook's theme helpers need real
colours); `tests/test_brand_color_roles.py` checks all three theme selectors.
Review every new component in
both themes, in story mode and on its docs page, before merging.

`Templates/TrackMix` renders the props-only ordered `TrackMixView` with controlled
six-track, long-name, similar-long-name, many-track, saved/implied mute, read-only,
loading, and empty fixtures at 360px, plus a 320px stacked-name fixture and a
wide single-row fixture. Its live `TrackMix` adapter selects non-hot track/listen/access
fields and dispatches explicit row IDs through existing commands. Detailed M/S
controls take shortcut labels from their live adapter; Mix rows omit target-based
shortcut hints. Pure views never read the keymap registry.
The phone shell's `MoreMix` story opens and closes the production Mix sheet.

`Templates/TrackFader` renders the props-only `TrackFaderView` used by the
compact Mix rows. Its controlled fixtures cover the compact row, read-only
volume, and a 360px frame. The view renders a `ScrubField` level fader and owns the draft dB
output. The track Inspector's Level is a Scrub field and writes
through `track.setVolume`.

`System/TrackHeader` is the track header (element 16). The Edit stage mounts it
through the host `stage/edit/TrackColumn.tsx`, which reads the DAW store and
dispatches the track commands; `Stages/Edit/TrackColumn` shows that host from the
episode fixture in the desktop, tablet and 360px phone shells, with selected,
saved/listen/implied mute, solo, stem out of date, playing, clipped, loading and
Shift-arrow reorder states. `TrackMuteSoloButtonsView` remains in the track
inspector and the Mix sheet; catalog stories
do not mount that store or simulate command execution.

`Stages/Edit/Corner` and `Templates/CommandPalette` follow the same split.
`EditCornerView` renders from fixed props (the touch range toggle is its
`range` prop) so a story's clicks feel live without touching the DAW store.
(The Select/Blade tool strip and toggle were removed in #2294.)
`CommandPaletteView` takes its rows (`PaletteCommand[]`) as a prop that the
live adapter builds with `stage/dialogs/commandPaletteRows.ts`, a `.ts` helper that
reads the command catalog, the keymap registry (and its remap overrides) and
the `when` gates at runtime. The view searches and groups those rows with the
store-free `stage/dialogs/paletteSearch.ts`, so `CommandPaletteView.tsx` imports
nothing store-bound. Its `entries` prop (`PaletteEntry[]`: Projects, People and
Chapters rows, each naming a registry command and its args, built by
`paletteEntries` in the same helper) and `recent` prop (ids from
`paletteRecent.ts`) arrive the same way. `paletteCommands` also tags the five
`stage.*` commands `group: "stages"` and `help.*` commands `group: "help"`
(the view lists them as the Stages and Help groups when Search is empty, after
the category sections, and flat with the group name when searching) and gives a
row its verb icon (`icon`, from `system/verbs.ts`; the stage icons for Go to
<stage>) drawn as a decorative `SystemIcon`. The Gestures group (a `gestures` prop, set only on a touch-capable device and filtered by who can use each gesture) is one view row per
gesture; Tab on a keyed row opens its key field in place.
The live `EditCorner` and `CommandPalette` adapters read
DAW state and dispatch through `execute`.

## Adding a story

### Preview space and isolation

Give anchored menus room to open inside their story. Use
`menuStoryDecorator` from `src/storybook/storyLayout.tsx` for end-aligned
menu triggers. The decorator reserves vertical space and keeps wide panels
inside the preview. Host decorators for other anchored popups must also
reserve space below their triggers, as in `Stages/Frame/Presence`.

Use `isolatedStoryParameters` from the same module for fixed overlays,
body portals, document-level state, or viewport-sized shells. Spread the
preset into the component metadata's `parameters`. It selects fullscreen
Canvas layout and a separate Docs iframe with a height of `40rem`.
The frame gives `100dvh` and fixed positioning a story-local viewport.
It also keeps portals and shell attributes out of neighboring examples.
Override the height for a story if its content needs a different viewport.
Docs previews keep a minimum inline size of `22.5rem`; the Docs canvas
provides horizontal scrolling when the page is narrower. Use
`desktopStoryParameters` for desktop chrome with a `70rem` minimum.
`viewportStoryParameters` supplies the minimum size without iframe isolation
for inline hosts such as the avatar transport. Keep intentional component
scrolling and timeline clipping intact.

Ordinary components remain inline. Storybook Controls update inline Docs
examples; isolated examples use the standalone Canvas Controls instead.
This is a [Storybook iframe limitation](https://storybook.js.org/docs/api/doc-blocks/doc-block-story).
Iframe examples run as Canvas stories, including their play functions.
When combining a preset with a local `docs` object, preserve the preset's
`docs.story` and `docs.canvas` configuration alongside descriptions.
`StudioStoryTheme` follows the parent Docs theme inside isolated frames,
including live toolbar changes and the System preference.

Add browser checks under `e2e-storybook/` for floating content and viewport
geometry. Assert opened panels fit their preview, rather than relying on
jsdom visibility checks.

### Story conventions

1. Colocate: `<Name>.stories.tsx` next to `<Name>.tsx` (`src/ui/` for the
   library, the feature folder for domain surfaces).
2. Title every story by Atomic Design level:
   `Atoms|Molecules|Organisms|Templates/<Name>`, or, for the stage redesign,
   `System/<Element>` or `Stages/<Stage>/<Surface>`. Standalone orientation docs
   live under `Style guide/` as MDX pages, before the component catalog.
   Library components use the
   first three; **Organisms** are generic and reusable anywhere (Dialog,
   BottomSheet) and carry no domain-specific fixtures or copy. State-local
   domain screens use `Templates/<Name>`. No per-feature top-level categories
   (not `Record/…`); `storySorts` in `.storybook/main.ts` orders Atoms →
   Molecules → Organisms → Templates (with System and Stages first after
   Style guide) — don't add new top-level groups without
   updating it and this doc.
3. Library stories import from `./index` (the public API), not deep paths.
   Feature folders without a barrel (for example `src/record/`) import the
   component module directly (`./UploadStatus`, `./StorageHeadroomWarning`).
4. Keep stories state-local (`useState` in the story) — no app providers, no
   network. Components that need DAW context don't get stories until they can
   render standalone. For interactive stories, a small story-local controlled
   wrapper mirrors the callback into `useState` and still forwards it to the
   `fn()` spy (`ToastPreview`, `PreviewModesPreview`).
   Keep these wrappers inside the story file while their state shapes differ;
   if a fourth story needs the same "local state + forward to spy" wiring,
   extract a helper and register it in `STORY_SUPPORT_MODULES`.
5. Render in production context: if the app mounts the component inside a
   shell class (e.g. `review-shell`), use a decorator with those
   classes so shell-scoped type and heading styles apply. For Templates, follow
   the shell, stylesheet, layout and fixture rules under
   [Domain surfaces (Templates)](#domain-surfaces-templates).
6. Reuse locked copy constants (e.g. `record/types.ts`) for fixture text next
   to the component; never invent UI copy the app doesn't show.
7. Callback args use `fn()` from `storybook/test` so clicks appear in the
   Actions panel.
8. Give fixture element ids a story-unique value — autodocs renders every
   story on one page.
9. Give stories that claim behavior a `play` function. The generic
   `src/test/allStories.test.tsx` suite discovers every colocated `.stories.ts`
   and `.stories.tsx` module, runs
   its `play` function, and checks the rendered DOM with axe in CI. Keep
   colocated component tests for behavior that needs specific assertions.
   That suite runs under jsdom, which has no layout, so layout asserts in a
   `play` function (sizes, overflow, `getBoundingClientRect`) only run in a
   real Storybook browser; give any layout rule that must not regress a
   Playwright check in `e2e/` as well (for example the 360px follow-pill
   fit in `e2e/presence-follow.spec.ts`).
10. Run `npm run build-storybook` before pushing; the Pages workflow rebuilds
    from `main` anyway.

## Governance

- Every `src/**/*.stories.ts(x)` file must default-export a local `const`
  metadata object with a literal `title` of the form
  `Atoms|Molecules|Organisms|Templates/<Name>`, `System/<Element>` or
  `Stages/<Stage>/<Surface>` with Stage one of Home, Record, Prepare, Edit,
  Review, Deliver or Guest (one nonempty name segment each; a Stage typo
  fails). `gui/web/src/test/storyGovernance.test.ts` parses the metadata and checks
  every story in the Vitest suite; computed, missing, blank, and later
  overridden titles fail. Keep the exported metadata object local and do not
  mutate or alias it after declaration. Local bindings named `meta` inside
  functions, catch clauses, and `for…in`/`for…of` loops are separate values;
  writes to the exported object before or after those scopes still fail.
  Computed object-method keys run before method parameters are bound, so
  direct metadata writes in those keys also fail.
- Fixtures are static placeholders. The built Storybook is published, so never
  copy real project, share, or guest data (tokens, names) into a story.
- App code never imports `*.stories.tsx` or globs them (`import.meta.glob`),
  never imports Storybook packages, never imports a story-support module
  (e.g. `record/recordStoryDecorator.tsx`, `storybook/docsTheme.ts`,
  `storybook/StudioDocsContainer.tsx`, `storybook/openDialog.ts`), and never
  imports a test-only
  module (anything under `src/test/` or a `*.test.*` file); stories must stay
  out of the production bundle. `gui/web/src/test/storyGovernance.test.ts`
  enforces all of this for `src/` and for the root build configs
  (`gui/web/*.config.*`); only `.storybook/` may glob stories. New
  story-support modules must be added to `STORY_SUPPORT_MODULES` in
  `gui/web/src/test/storyGovernance.ts`. Catalog-only components without
  Storybook imports (such as `storybook/StyleGuide.tsx`) belong in
  `CATALOG_ONLY_MODULES`; both registries are rejected by the production build.
  The check parses TypeScript and JSX
  syntax for literal `import`, `export … from`, `import()`, and `require()`
  specifiers and real `import.meta.glob` calls, so comments and ordinary
  strings cannot look like imports or glob calls. Literal glob arguments may
  be one quoted string, a static backtick string, or an array of those;
  existing story-negation rules apply to each call. For both checks,
  non-literal specifiers (variables, template or concatenated strings) and
  path aliases are not detected, so keep story-adjacent imports literal and
  relative.
- `npm run build` inspects Vite's resolved module IDs as it builds the app
  and rejects stories, Storybook packages, and story-support modules. This
  checks the shipped build graph even when minification removes import text;
  ordinary Storybook-related app copy is unaffected. Storybook's own build
  does not use the production-app guard. The app build also rejects JavaScript
  under `gui/web/public/`, which Vite would copy without module inspection;
  add scripts to `src/` so the build can inspect them. Symlinks in `public/`
  are rejected because Vite follows their targets when copying assets.
- Stories render production code — never a copy. If a story needs a tweak to
  the component, the component changes, with its Vitest/axe tests.
- a11y addon runs wcag2a/wcag2aa checks per story; the repo's axe posture
  (shared `ui/` changes need axe checks) applies to Storybook-visible changes
  too.
- Token naming system: [design-tokens.md](design-tokens.md) defines the naming
  tiers and usage rules. The primitive palette
  (`primitives.css`) is the raw-value tier stories ultimately resolve to.

## Changelog

- 2026-11-26 — #4660: the phone Record room's Comments sheet rests on the Room
  dock instead of covering it (`system/useRoomSheetFloor.ts`, two layout
  tokens scoped to the open sheet; no colour or spacing tokens), and the host's
  feedback toast rests above that dock.

- 2026-10-31 — #2294 S7b W2: the legacy `PresenceOverlay` and
  `PresenceOverlayView` (and `Templates/PresenceOverlay`) are replaced by the
  store-bound `timeline/TimelinePresence.tsx` host over `System/Presence`.

- 2026-10-28 — The post-take clipping summary returns on the Takes tray
  (#2554): a take row names who clipped and how many times, the expanded line
  lists the times and says when later clipping went unrecorded, and a guest's
  room shows its own clipped takes in a Takes tab. Stories:
  `Stages/Record/TakesTray` `WithClipping`, `ClippingTruncated`,
  `GuestOwnClipping`.

- 2026-10-28 — The old guest room surface is deleted (#2297): `RecordApp`,
  `Lobby`, `ConsentGate`, `DeviceCheck`, `Room`, `Declined`, `FullRoom`,
  `AccessEndedView`, `RecordAlert`, the mic notices, `Roster`, `LiveComments`,
  `TakeClippingReport`, `RecIndicator`, `MicMeter` and `RoomToneCapture` with
  their stories, plus `record.css` and `record-entry.css`. Guests now see the
  shared room (`Stages/Record/Room`) with the Join sheet
  (`Stages/Record/JoinSheet`) and `System/Cover`; `recordStoryDecorator`
  keeps only `recordMobileViewport`. Entries below that name the deleted
  stories are history.

- 2026-10-28 — The guest seat's system pieces (#2297): the Join sheet gained an
  input picker, a storage blocker, a rejoin start and mic notes; the room view
  gained a notes-disabled reason, an opt-in Everyone toggle, `RoomPerson.id`
  keys, a saving percent and a full-height page mode; `RoomAlert` may offer a
  second action, `Cover` a busy primary and an `InviteClosed` story;
  `useRecordMonitor` returns per-peer `levels`.

- 2026-10-27 — The stage frame replaced the Studio and Mobile shells (#2292).
  `Templates/MobileShell`, `StudioShell`, `Transport`, `TransportPlayControls`,
  `StatusBar`, `PipelineStatusChip`, `EditingToolRail` and `BottomTabsSplitter`
  were deleted with their components; `Stages/Edit/Frame` and the `System/` and
  `Stages/<Stage>/` stories cover the same ground. `dawShellStoryDecorator`
  became `frameStoryDecorator`. Older entries below name the deleted parts.

- 2026-10-26 — Story titles may also be `System/<Element>` and
  `Stages/<Stage>/<Surface>` (#2291); `storySort` lists System and Stages after
  Style guide. The stage redesign specs live in `docs/design/stages/`.

- 2026-10-26 — Every screen, dialog, panel and inspector variant in the UI
  inventory now has a story or a recorded reason it has none (#2279). The
  coverage manifest has no pending state, and `e2e-storybook/coverage.spec.ts`
  checks every story, Atoms to Templates, in both themes at 360 and 1280 px for
  console errors, horizontal overflow and axe violations including
  color-contrast, on one page per Playwright worker that moves between stories.
  A story that cannot render at 360 px carries the `wide-only` tag and must set
  `parameters.wideOnlyReason`; the sweep fails without it. Live-shell stories
  keep the toolbar theme because the Storybook preview now stores it.

- 2026-10-25 — Catalog boundary now allows store-hydrated stories through
  `withEpisode` (#2279); a view split is required only at an I/O seam.

- 2026-09-27 — Closed #614: added `Templates/ClipBlock`,
  `Templates/MarkerLaneHost`, `Templates/PendingEditOverlay` and
  `Templates/EditBoundaryMark` (later replaced by `System/Seam`) over props-only production views rendered by
  their live adapters; removed follow-up F from the Catalog boundary list.

- 2026-09-27 — Closed #615 (the envelope template was later replaced by the
  `System/Envelope` leaf, #2294 S7b W3): extracted `EnvelopeOverlayView`,
  `PresenceOverlayView` and `CommentPlaybackBubbleView` as props-only
  production views, catalogued as `Templates/EnvelopeOverlay`,
  `Templates/PresenceOverlay` and `Templates/CommentPlaybackBubble`, and
  added `timeline/useVisibleChunks.ts` shared by the then ruler and
  `EnvelopeOverlay`.
- 2026-09-27 — Closed #611: added props-only `ToolModeToggleView`,
  `EditingToolRailView` and `CommandPaletteView`, extracted from
  `ToolModeToggle`, `EditingToolRail` and `CommandPalette` following the
  props-only view pattern, with `Templates/ToolModeToggle`,
  `Templates/EditingToolRail` and `Templates/CommandPalette` stories; removed
  follow-up D from the Catalog boundary list; added the shared
  `openDialogViaLauncher` story play helper.
- 2026-09-27 — Closed #610: extracted props-only `StatusBarView`,
  `AvatarStackView`, `OverlayLegendView` and `PresenceStatusView` from their
  live adapters and added `Templates/StatusBar`, `Templates/AvatarStack` and
  `Templates/OverlayLegend`, following the C bullet's follow-up refactor.
- 2026-09-27 — Added `Templates/InspectorSeekFooter` over the extracted
  props-only `InspectorSeekFooterView`, and `Templates/BottomTabsSplitter`
  over `BottomTabsSplitterView`; the blocked-skip reason uses a `useId()` id;
  follow-up E leaves the catalog boundary list (#612).

- 2026-09-27 — Closed #609: extracted props-only `FollowBannerView` and
  `GuestAttentionBannerView` from `FollowBanner` and `GuestAttentionBanner`,
  added `Templates/FollowBanner` and `Templates/GuestAttentionBanner` (the
  latter deleted in #2298 when the Review queue took its rows) with
  the shared `dawShellStoryDecorator`, and removed cluster **B** from the
  Catalog boundary follow-up list; the conflict list now ends with a "+N
  more" item when more than 5 conflicts are queued.

- 2026-09-27 — Added `Templates/ShareDialog` (replaced by `Stages/Deliver/Share` in #2450) and `Templates/BounceDialog`
  with the props-only `ShareDialogView` and `BounceDialogView` rendered by
  their live adapters, closing #608. (`Templates/BounceDialog` was replaced by
  `Stages/Deliver/Bounce` in #2449.) Dialog stories (including
  `Organisms/Dialog` and `Organisms/BottomSheet`) now share `DialogLauncher`,
  and their play functions open the dialog through `openDialogByLauncher`
  outside autodocs.

- 2026-09-27 — Closed #172: added the fixed-`nowSec` pipeline stall preview,
  the `LoadingScreen` / `ErrorScreen` / `CloseButton` cover-screen stories,
  the `UndoToast` and `FocusPull` stories, and the Catalog boundary section
  above tracking follow-up refactor issues A–H for the remaining store-bound
  surfaces.

- 2026-09-27 — Added a prop-driven production ruler view with desktop and
  360px fixtures and comment-anchor mode. #2294 replaced it with
  `System/Ruler` mounted by `timeline/TimelineRuler`.

- 2026-09-27 — Added `Templates/TimelineRange` with production audition,
  comment selection, and prop-only playhead paint at a 360px viewport.

- 2026-09-21 — Scaffolded Storybook 10 (react-vite) with theme toolbar, 11
  story files across Atoms/Molecules/Organisms, and GitHub Pages deploy
  workflow.
- 2026-09-23 — Added a fourth Atomic Design level, **Templates**, for
  state-local domain screens with a pure prop contract and colocated stories
  (first: `Templates/Declined`); added import, stylesheet, layout and fixture
  rules for them. Domain components that need live app state remain excluded.
- 2026-09-23 — Added `Templates/ConsentGate` (`record/ConsentGate`): documented
  shell decorators, locked-copy fixtures, `fn()` callbacks, and running `play`
  functions through `composeStories` in Vitest.
- 2026-09-23 — Added `Templates/LiveComments`, the `recordStoryDecorator`
  record-shell decorator with a 360px viewport, and shared record fixture
  factories.
- 2026-09-23 — Enforced the "stories stay out of the production bundle" rule
  with gui/web/src/test/storyGovernance.test.ts (#206).
- 2026-09-23 — Added `Atoms/LevelMeter` and the `Molecules/ParticipantMeter`
  layout sketch (story-only). Both drive the meter through `audio/usePeakMeter`,
  the same loop `record/useInputPeakDb` uses, so they preview production code.
- 2026-09-23 — Added `Templates/HostUploadRoster` (`record/HostUploadRoster`):
  post-Stop upload states per participant, with a 360px long-name stress
  fixture.
- 2026-09-23 — Added `Molecules/SegmentedControl`, `Atoms/Pill`,
  `Atoms/Timecode`, `Atoms/EmptyState`, the `Atoms/SurfaceLadder` token
  reference, `Templates/Transport` (presentational `TransportFrame`) and
  `Templates/ListenHero` (the phone Listen card); `Molecules/Menu` gained
  section labels and shortcut rows (#20).
- 2026-09-24 — Transport and Listen templates render the shipped
  `TransportPlayControls` and pill markup instead of re-authored copies; the
  `Menu` WithShortcuts story opens in `play`; `CloseButton` is the shared
  Dialog / BottomSheet close (#20 review).
- 2026-09-23 — Docs pages follow the theme toolbar (System on a dark OS no
  longer renders a white docs canvas): StudioDocsContainer builds the docs
  theme from Studio tokens; the toolbar decorator reuses useTheme's
  applyTheme (#209).
- 2026-09-25 — Added `Atoms/ClipLed`, the clip LED shared by `LevelMeter`
  and the REC indicator (#174). Clipping is sample peak only.
- 2026-09-26 — Added standalone transport Play/Stop and pipeline status chip
  stories with production chrome, fixture-only state, and interaction checks.
- 2026-11-06 — Replaced the Edit eye's View sheet with the eye popover
  (`ViewPopoverView`, stories `Stages/Edit/Corner` EyePopoverOpen and Phone)
  and removed `Templates/OverlayLegend` with the Pending edits, Markers,
  Comments and Snap points layer flags (#2294).
