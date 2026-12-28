# ShareCut Studio: UI surface inventory (code-derived)

Derived from `gui/web/src` on 2026-10-25, cross-checked against `ux/pages/screen-inventory.md`, `ux/pages/mobile.md`, `docs/design-system.md`, `docs/editor-interactions.md` and the Playwright specs in `gui/web/e2e`. Where the prose docs disagree with code, code won (see "Doc drift" at the end).

All paths are relative to `gui/web/src/` unless they start with `/` or a repo folder. `S:` means a story. Story files are `*.stories.tsx` next to the component.

**Legend**
- **Story column.** The story file plus its exported story names, or NONE.
- **View split.** `View` = a props-only `FooView.tsx` already exists (easy story). `Props` = the component takes props only, no store. `Store` = reads the Zustand store (`useDaw`/`useDawStore`), so a story must hydrate the store (the pattern in `inspector/views/ClipInspector.stories.tsx`: `useDawStore.getState().hydrate(...)` with `test/fixtures.ts` `minimalProject`/`sampleTrack`). `Hook` = reads another context (for example `useModels`, `ModelsProvider`) or calls `api.ts` directly.
- **Coverage.** yes = a story renders the production surface in its main states. partial = only a piece, a fixture stand-in, or some states. no = nothing.

**Shells and breakpoints.** Phone < 768 px, tablet 768 to 1194 px, desktop > 1194 px (`hooks/useViewportClass.ts`; 1194 keeps iPad Pro 11″ landscape on the tablet shell). One frame serves all three: the root is `.stage-frame` plus `.stage-frame--phone`, `.stage-frame--tablet` (the inspector is a card, as on desktop) or `.stage-frame--desktop`, and a guest link adds `.stage-frame--guest` (`stage/frame/StageFrameView.tsx`).

**Routing (`App.tsx`, `shareRoute.ts`).** `/` with no `?project=` is Home. `/?project=<abs path to episode.sharecut>` is the host editor (`dawApp.tsx` mounts `stage/frame/StageFrame.tsx` around `stage/hosts/StageHost.tsx`, which renders the open stage; the same frame serves phone, tablet and desktop). `/r/<token>` (or `?review=<token>`) is guest review. `/rec/<token>` is the record room (guest or producer). `/?home=1` forces Home when a project is pinned.

---

## Counts

| Kind | Count |
|---|---|
| Screens (SCR-) | 38 |
| Dialogs, sheets and popovers (DLG- 15, SHEET- 3, POP- 4) | 22 |
| Panels and inspector variants (PNL- 6, INS- 14) | 20 |
| Menus (MENU-) | 4 |
| Components, overlays, banners, toasts, status items, empty states (CMP- 48, OVL- 11, BAN- 6, TOAST/STAT/EMPTY/CHIP 4) | 69 |
| Interactions (INT-) | 47 |
| Total catalogued items | 200 |
| Story files / exported stories | 89 files / 447 stories |

Of the 153 non-interaction items: 74 have a story (yes), 29 partial, 50 none (counted from the Story column of the tables). Of the 47 interactions: 18 have a frozen-state story, 16 partial, 13 none. The per-surface table is section 14.

---

## 1. Home and onboarding

| ID | Surface | Reach | Files | Story | View split | Purpose |
|---|---|---|---|---|---|---|
| SCR-HOME | Host home, idle: the ShareCut wordmark as the app menu (Settings, Connect agent, Help), the Import audio and Record tiles, Recent with Open other…, and the Setup card while models are incomplete | Open `/` with no project, or `/?home=1`, or Project menu > All projects (Mod+O) in the editor | `stages/home/HomeScreen.tsx`, `stages/home/HomeView.tsx`, `system/StartTile.tsx`, `system/AppMenuItems.tsx`, `ui/BrandMark.tsx`, `ui/CoverScreen.tsx` | `Stages/Home/Home` (Empty, WithRecents, CardMenu, AppMenu, FolderMoved, DropHover, Loading, Phone, PhoneEmpty and more) | View + hook (`HomeView` takes props; `HomeScreen` reads useModels and the api) | Entry point for choosing or creating an episode |
| SCR-HOME-NEW | Removed. Home has no New project form: Import audio or Record creates the episode, Project menu > Rename project renames it and Settings > Saved in shows where it is saved | none | `stages/home/HomeScreen.tsx` (Import and Record paths) | `Stages/Home/Home` | View + hook | Records that the form no longer exists |
| SCR-HOME-OPEN | Open other…: the OS folder picker, or in a plain browser a popover with one path field (placeholder "Folder of the episode") and Open | Home > Open other… (Mod+O) | `stages/home/OpenOther.tsx` | `Stages/Home/OpenOther` (Picker, PathFallback, PathError) | Props | Open an existing episode by folder |
| SCR-HOME-ERROR | Inline error under the Open other… path field (no episode in that folder, old episode file name, didn't open) | Submit a bad path in the Open other… popover | `stages/home/OpenOther.tsx` | `Stages/Home/OpenOther` PathError | Props | Explain why open failed, next to the field |
| SCR-SETUP | Setup card on Home while models are incomplete: "Get ready" (one bundle download) and "Choose…" (opens the Models sheet). It replaced the first-run wizard. "Not now" in the card's "More about setup" menu hides it for the tab (sessionStorage `sharecut.setup.notNow`). Card title: "Get ShareCut ready" | Open `/` with models missing and no Not now for this tab | `stages/home/SetupCard.tsx`, `models/ModelsSheet.tsx`, `models/ModelNeedRow.tsx` | `Stages/Home/SetupCard` (Needed, Downloading, Failed, Phone) | View + hook (useModels) | Download the models the product needs |
| SCR-SETUP-CHECKING | Setup card checking (blank for 300 ms, then grey blocks with the sr-only status "Reading the setup status") and the check error "Couldn't check what's installed." with Try again | Same, while `/api/bootstrap/status` is pending or fails | `stages/home/SetupCard.tsx` | `Stages/Home/SetupCard` (Checking, CheckError) | View + hook | Loading and error state of the card |
| SCR-SETUP-DOWNLOAD | Setup card, downloading (one bundle progress bar, time left, cancel). The tools-missing note is its own card state (see SCR-SETUP) | Click Get ready on the card | `stages/home/SetupCard.tsx`, `models/ModelsSheet.tsx` | `Stages/Home/SetupCard` (Downloading, ToolsMissing) | View + hook | Progress while models download |
| SCR-LOADING | Loading cover ("Loading project…", "Loading studio…", "Loading episode…") | Any route while features or the project bootstrap | `ui/LoadingScreen.tsx` | `ui/LoadingScreen.stories.tsx` (Default, ProjectLabel) | Props | Wait state before a route resolves |
| SCR-ERROR | Error cover (share routes unavailable; "This link does not open the project."; invalid or ended recording link; bootstrap error) | `/r/<bad>`; `/rec/<bad>`; online extension not loaded | `ui/ErrorScreen.tsx`, `App.tsx` | `ui/ErrorScreen.stories.tsx` (Default, WithNextStep) | Props | Dead-end with a next step |
| SCR-COVER | Generic cover shell (used by Declined, FullRoom, access ended) | via the screens that use it | `ui/CoverScreen.tsx` | `ui/CoverScreen.stories.tsx` (WithHeading, StatusOnly) | Props | Shared centered card layout |
| SCR-RECOVERY | "This project isn't served by this server" page (Open X, Choose a different project…) | Server-rendered when a stale project URL is opened with Accept: text/html | `/src/podcast_mcp/gui/server.py` (HTML), `/recovery.css` | NONE (outside the React app) | n/a | Recover from a stale link; Choose a different project goes to `/?home=1` |

Dialogs launched from Home are listed in section 7: DLG-MCP, DLG-MODELS, DLG-HELP.

---

## 2. Editor shell and transport

| ID | Surface | Reach | Files | Story | View split | Purpose |
|---|---|---|---|---|---|---|
| SCR-SHELL-DESKTOP | Stage frame on the desktop, top to bottom: App header (for a host: Project menu with the title, Save indicator, Undo and Redo on the left; the Stage bar in the centre; people, Invite and the search button that opens DLG-PALETTE on the right; a guest link shows the title and version instead of the Project menu and has no Invite), banners, the open stage in `main` (named for the stage, for example "Edit"), the Player bar (region "Playback controls"; none on Record, nor on Edit, Prepare or Deliver while there is no audio) and one polite live region (STAT-LIVE). Edit's body is the timeline beside the Script pane | `/?project=…` at width > 1194 | `stage/frame/StageFrame.tsx`, `stage/frame/StageFrameView.tsx`, `stage/frame/useShellAttributes.ts`, `stage/frame/useShortFrame.ts`, `system/AppHeader.tsx`, `stage/frame/useHeaderProps.ts`, `system/HistoryButtons.tsx`, `system/StageBar.tsx`, `system/useStageLabelFit.ts`, `stage/frame/useStageBarProps.ts`, `stage/frame/PlayerBar.tsx`, `stage/hosts/StageHost.tsx` | `stage/frame/StageFrame.stories.tsx` (Desktop, SwitchStage, Loading, Empty, RecordNoPlayer, GuestEditor, GuestViewer) renders the real frame around a placeholder stage body; `system/AppHeader.stories.tsx` (Host, UndoHistory, Guest, Offline, Failed, Loading and more); `system/StageBar.stories.tsx` (Desktop, Narrow, AllBadges, RecordLive, GuestEditor and more); `stage/edit/EditWorkspace.stories.tsx` (Desktop) mounts the real frame around the Edit body | View | The frame around every stage: which episode, is it saved, which job, and playback |
| SCR-SHELL-TABLET | The same Stage frame at tablet width: the Stage bar keeps its labels while they fit (`useStageLabelFit`), Edit stacks the Script pane under the timeline below 1000 px (62.5rem) and puts it beside the timeline from there, and the Inspector is a card beside the selection, or its takeover form when the card does not fit | same, width 768 to 1194 | `stage/frame/StageFrameView.tsx`, `system/useStageLabelFit.ts`, `stage/edit/EditWorkspace.tsx` (arrangement `stacked` or `side`), `stage/edit/InspectorHost.tsx` | `stage/frame/StageFrame.stories.tsx` Tablet; `system/AppHeader.stories.tsx` (TabletLabels, TabletSaveFailed); `stage/edit/EditWorkspace.stories.tsx` (TabletStacked, TabletRangeHint) | View | Editing on tablets |
| SCR-SHELL-LOADING | Loading cover for a host project: blank for 300 ms, then the project name, the real Stage bar (the bottom tab bar on a phone) and static grey placeholders in the layout of the stage that will open (the stage Home named when it opened the project, else Prepare); after 4 s one line "Still loading…" with Retry. No spinner; a hidden status reads "Loading the project" | Open the project URL, throttle `/api/project` | `stage/frame/StageLoading.tsx`, `stage/frame/loadingClock.ts`, `App.tsx` (`projectLoading`) | `stage/frame/StageLoading.stories.tsx` (Blank, Prepare, Review, Edit, EditTablet, EditPhone, EditDark, Deliver, Slow, Phone); `stage/frame/StageFrame.stories.tsx` Loading | Props | Loading skeleton |
| SCR-SHELL-INGEST | Edit with no tracks: one centred drop target with a waveform glyph, the Import audio and Record tiles (group "Start") and the line "One file per person works best."; the Player is hidden. An empty project opens on Prepare, whose empty Sources column holds the same two tiles | Open a project with zero tracks (it lands on Prepare), then switch to Edit | `stage/edit/EmptySession.tsx`, `stage/edit/EmptySessionView.tsx`, `stage/edit/useAudioDrop.ts`, `system/StartTile.tsx`, `ingest/ingestFiles.ts`, `stages/prepare/PrepareView.tsx` | `stage/edit/EmptySessionView.stories.tsx` (Desktop, Phone, DragOver); `stage/frame/StageFrame.stories.tsx` Empty; `stages/prepare/Prepare.stories.tsx` (Empty, DropHover) | View | First-run empty state, import by drop or click |
| SCR-LAYOUT-TIMELINE | Retired in #2292 (the stage shell replaced it): Layout "Maximize timeline" (drawer collapsed, handle to reopen) | View menu > Layout > Timeline, or ⌘⇧2 | `layout/layoutModes.ts`, `layout/CollapsedDrawerHandle.tsx`, `state/layoutPresentation.ts` | NONE (`layout/BottomTabsSplitterView.stories.tsx` covers the splitter) | Store | Give the timeline all vertical space |
| SCR-LAYOUT-TEXT | Retired in #2292 (the stage shell replaced it): Layout "Maximize transcript" | View menu > Layout > Text, or ⌘⇧3 | same | NONE | Store | Give the transcript all space |
| SCR-LAYOUT-REVIEW | Retired in #2292 (the stage shell replaced it): Layout "Review" | View menu > Layout > Review, or ⌘⇧4 | same | NONE | Store | Review-focused arrangement |
| CMP-TRANSPORT | Retired in #2292 (the stage shell replaced it): Transport bar: project title h1, play controls, timecode, audition modes (Full mix / Edited stems / Original), mix pill, layout chip, History, Zoom, Blade cut, Fit, Fit height, People, View, Menu. Its successor is the Player: a 56 px bar at the bottom of the frame (none on Record, nor on Edit, Prepare or Deliver while there is no audio) with time and cuts delta, back 15 s, Play, forward 15 s, speed (not on the phone bar), A/B (host only) and Comment; an expanded form with the chapters; and on Review a dock for a Viewer or Commenter on a phone (including a phone in landscape), or a card at the top of the centre column for a guest on a tablet or desktop, unless the window is too short for that card | Bottom of the frame; on guest Review a dock (phone) or a card at the top of the centre column (tablet, desktop) | `system/Player.tsx`, `stage/frame/PlayerBar.tsx`, `stage/frame/usePlayerProps.ts`, `stage/frame/playerModel.ts`, `stage/frame/playerPlacement.ts` | `system/Player.stories.tsx` (Ready, Playing, WithCuts, HearOriginalHeld, HearMenu, Loading, Soloed, Following, Phone, Expanded, TimeInputOpen, BarSpeed, Dock and more) | View (`Player` takes props; `PlayerBar` reads the store) | Play, hear the original, and see where you are |
| CMP-TRANSPORT-PILLS | Player status pills: "Following <name>" with Stop following, "Solo <track>" with Clear solo, "Updating mix", and "Audio error" with Retry; the status line beside them names the mix state ("No mix yet", "Mix out of date") or why Play cannot start | In the Player when they apply | `system/PlayerStatePills.tsx`, `system/Player.tsx`, `ui/Pill.tsx` | `system/Player.stories.tsx` (MixUpdating, NoMix, PlayUnavailable, AudioError, Soloed, Following); `ui/Pill.stories.tsx` (Ok, Warning, AllTones) | Props | Status at a glance |
| MENU-MAIN | Retired in #2292 (the stage shell replaced it): Menu (hamburger): Timeline tools, Project, Media, Markers, Selection, Audition and Mix status (collapsed), Session, View sections (collapsed), Help | Click "Menu" in transport | `layout/TransportBar.tsx`, `ui/Menu.tsx`, `ui/CommandMenuItem.tsx` | Atom only: `ui/Menu.stories.tsx` (Default, Open, WithShortcuts) | Store | Project and media commands that do not earn a toolbar button |
| MENU-VIEW | View menu: Layers (overlay legend), Waveform scale and amplitude, Zoom +/-, track height +/-, Fit tracks, Fit, Layout radios, Theme radios | Click "View" in transport (wide bar only) | `layout/TransportBar.tsx`, `layout/OverlayLegend.tsx`, `layout/WaveformViewSections.tsx` | Part: `layout/OverlayLegendView.stories.tsx` (Desktop, ViewMenu, PhoneWidth) | Partial View | View preferences |
| MENU-PEOPLE | People menu and avatar stack (follow someone, overflow "More people", followers badge) | Click an avatar or "People" | `layout/AvatarStack.tsx`, `layout/AvatarStackView.tsx` | `layout/AvatarStackView.stories.tsx` (Inline, Following, Overflow, PeopleMenu, PhoneWidth) | View | Presence and Follow |
| CMP-LAYOUT-CHIP | Retired in #2292 (the stage shell replaced it): "Maximized · Restore" chip and layout toggle | Appears when layout is not default | `layout/LayoutControls.tsx` | NONE | Store | Escape hatch from a maximized layout |
| CMP-TOOLRAIL | Editing tool rail: Select, Blade, Comment mode, Range select, Undo, Redo, Zoom, Add empty track, Import audio, Cut at playhead | Left of the timeline on desktop and tablet; below the timeline on phone | `layout/EditingToolRail.tsx`, `layout/EditingToolRailView.tsx`, `layout/ToolModeToggle.tsx`, `layout/ToolModeToggleView.tsx`, `layout/HistoryControls.tsx`, `layout/ZoomControls.tsx` | `layout/EditingToolRailView.stories.tsx` (SelectTool, UndoAndRedo, NothingToUndo, BladeTool, CommentModeHidesCut, IngestOnly, Tablet, PhoneWidth); `layout/ToolModeToggleView.stories.tsx` (Select, Blade, CommentMode, CommentOnlyGuest, CompactPhone) | View | Mode switching and undo |
| CMP-SPLITTER | Retired in #2292 (the stage shell replaced it): Bottom-panel splitter with Shorter/Taller/Reset buttons, keyboard resize | Between timeline and bottom tabs | `layout/BottomTabsSplitter.tsx`, `layout/BottomTabsSplitterView.tsx` | `layout/BottomTabsSplitterView.stories.tsx` (Default, CustomHeight, KeyboardResize, KeyboardResizeCustomMax, PhoneWidth, PointerButtons, OversizedPreference) | View | Resize the bottom panel |
| CMP-DRAWER-HANDLE | Retired in #2292 (the stage shell replaced it): "Show editor panels" handle (tap or swipe up) | Timeline layout, drawer collapsed | `layout/CollapsedDrawerHandle.tsx` | NONE | Store | Reopen the drawer |
| CMP-TABS | Removed. The shell has no bottom tab list "Editor panels": Transcript is Edit's Script pane, Comments and Find more suggestions (which replaced the Tighten tab) are in Review, History opens from Undo (long-press or right-click) and Pipeline is in Prepare; the Stage bar in the App header (a bottom tab bar on a phone) switches between stages | none | `stage/edit/EditWorkspace.tsx` (Script pane), `stage/hosts/useFindMore.ts` (Find more), `system/HistoryButtons.tsx`, `system/StageBar.tsx`, `stage/frame/StageFrameView.tsx` (phone tab bar) | `stage/frame/StageFrame.stories.tsx` (SwitchStage, PhoneTabs); `stage/edit/EditWorkspace.stories.tsx` Desktop | View | Records that the bottom panel tabs no longer exist |
| CMP-STATUSBAR | Retired in #2292 (the stage shell replaced it): Status bar: presence, save dot, pending-edits chip, unmapped chip, "Cut X of Y", social clips, Transcript needs sync, pipeline chip, Open comments. Its items moved: presence to the App header, the save dot to the Save indicator (CMP-SAVEDOT), "Cut X of Y" to the Player's cuts delta, jobs and waiting decisions to Stage bar badges, announcements to the frame's live region (STAT-LIVE) | none | `system/AppHeader.tsx`, `system/Player.tsx`, `stage/frame/useStageBadges.ts`, `stage/frame/StatusLive.tsx` | `system/StageBar.stories.tsx` AllBadges; `system/Player.stories.tsx` WithCuts | n/a | Ambient project state with shortcuts to panels |
| CMP-SAVEDOT | Save indicator after the title in the App header: nothing once saved (a check for 2 s after a save), a ring while saving, `cloud-off` with a count while edits wait to send (offline, away, unreachable, with a saved copy), and "Save failed" with Retry and Download a copy | App header on every stage; glyph and count only when the header is narrow | `system/SaveIndicator.tsx`, `stage/frame/useSaveIndicator.ts`, `stage/frame/useSaveState.ts`, `stage/frame/saveState.ts` | `system/SaveIndicator.stories.tsx` (Saved, JustSaved, Saving, Offline, UnkeptBlocked, UnkeptFull, AwayHost, AwayDevice, AwayWithEditsWaiting, AwayCompact, Unreachable, UnreachableNothingWaiting, UnreachableCompact, Failed, FailedKept, FailedCompact) | Props | Reassure edits are saved |
| CMP-PIPELINE-CHIP | Retired in #2292 (the stage shell replaced it): Pipeline/job status chip (Running, Multiple, Stalled, Completed, Failed). Its successor is the Prepare tab's badge in the Stage bar while a job runs or after one failed | Stage bar, Prepare tab | `stage/frame/useStageBadges.ts`, `system/stageBadge.tsx`, `system/StageBadgeViews.tsx` | `system/StageBar.stories.tsx` (AllBadges, DoneBadge) | Store (`useStageBadges`); badge views take props | Background job visibility |

---

## 3. Timeline and tracks

| ID | Surface | Reach | Files | Story | View split | Purpose |
|---|---|---|---|---|---|---|
| CMP-TIMELINE | Timeline canvas: lanes, ruler, marker lane, playhead, scrollers, fixed-playhead variant on phone | Center of the shell | `timeline/TimelineView.tsx`, `timeline/TrackLane.tsx`, `timeline/WaveformLayer.tsx`, `timeline/Playhead.tsx`, `timeline/PlayheadNeedle.tsx`, `timeline/FixedPlayheadNeedle.tsx` | NONE for the whole canvas. Pieces: `timeline/TimelineRange.stories.tsx`; `timeline/timelineLaneStoryDecorator.tsx` gives pieces a real lane shell | Store (needle is prop-only) | The editing surface |
| CMP-RULER | Time ruler with comment anchors, click-to-seek, ticks | Top of timeline | `timeline/TimeRuler.tsx`, `timeline/TimeRulerView.tsx` | `timeline/TimeRuler.stories.tsx` (Desktop, PhoneWidth, CommentAnchor) | View | Seek, zoom reference |
| CMP-MARKERS | Marker lane: chapters, social clips, comment pins, pending/applied rows | Under the ruler | `timeline/MarkerLane.tsx`, `timeline/MarkerLaneView.tsx` | `timeline/MarkerLane.stories.tsx` (AllRows, SelectedComment, ReadOnly, Empty, PhoneWidth) | View | Navigate to markers |
| CMP-CLIP | Clip block: waveform, trim handles, fade corners, join markers, selection state | In each lane | `timeline/ClipBlock.tsx`, `timeline/ClipBlockView.tsx`, `timeline/FadeCurves.tsx`, `timeline/DetentMark.tsx` | `timeline/ClipBlock.stories.tsx` (Editable, SelectedCrossfadeJoin, TrimPreview, FadeReadout, ReadOnly, PhoneWidth) | View | Direct manipulation of clips |
| POP-JOIN | Join popover (Cut / Fade / Crossfade, length, blocked reason) | Click a join marker | `timeline/JoinPopover.tsx`, `timeline/JoinPopoverView.tsx`, `timeline/JoinEditor.tsx`, `timeline/JoinBlend.tsx`, `timeline/useJoinEdit.ts` | `timeline/JoinPopoverView.stories.tsx` (Fade, Crossfade, Cut, BlockedCrossfade, ReadOnly, BusyWithError). JoinEditor (crossfade endpoint drag) NONE | View | Edit a join in place |
| OVL-PENDING | Pending-edit regions with label, edge handles, Cut/Keep, Leave/Reject or Approve/Reject card (by the suggested action), pinned Action bar with Show edit when scrolled away, refine recovery | Lane overlay when edits are pending | `timeline/PendingEditOverlay.tsx`, `timeline/PendingEditOverlayView.tsx`, `timeline/RippleArrow.tsx`, `timeline/pendingEdgeDrag.ts` | `timeline/PendingEditOverlay.stories.tsx` (Kinds, Selected, DragEndHandle, PhoneWidth, FilteredTrack) | View | Review agent or guest proposals |
| OVL-APPLIED | Applied-edit ticks | Lane overlay (Layers > Pending edits) | `timeline/AppliedEditOverlay.tsx` | `timeline/AppliedEditOverlay.stories.tsx` (Visible, Selected, DenseSeams, PhoneFiltered, PhoneEmpty, Unmapped) | Props | Show where cuts landed |
| OVL-EDITMARKERS | Edit marker layer (cut, ripple, blade glyphs, label, chip) | Lane overlay | `timeline/editMarkers/EditMarkerLayer.tsx` | `timeline/editMarkers/EditMarkerLayer.stories.tsx` (AllTypes, NarrowOverlap, MiddleOverlap, WideOverlap, LabelRoom, Chip, PhoneChip) | Props | Mark every edit kind consistently |
| OVL-PRESENCE | Remote playheads, cursors, selections | Lane overlay with collaborators | `timeline/PresenceOverlay.tsx`, `timeline/PresenceOverlayView.tsx`, `presence/PresenceGhostLayer.tsx` | `timeline/PresenceOverlayView.stories.tsx` (PlayheadAndCursor, RemoteSelections, FollowedPlayheadHidden, PhoneWidth, PhoneStaleClient); ghost layer NONE | View | Co-presence |
| OVL-ENVELOPE | Volume envelope line and points | Track inspector > Show/Edit volume envelope | `timeline/EnvelopeOverlay.tsx`, `timeline/EnvelopeOverlayView.tsx` | `timeline/EnvelopeOverlayView.stories.tsx` (Editable, Selected, ReadOnly, PhoneWidth, PhoneEmpty) | View | Gain automation on the lane |
| OVL-BLEED | Automatic-reduction (bleed) regions | Layers; Clip inspector | `timeline/BleedAttenuationOverlay.tsx` | `timeline/BleedAttenuationOverlay.stories.tsx` (SelectableRegions, BriefRegion, Empty, PhoneWidth) | Props | Inspect auto-ducked regions |
| OVL-PROSODY | Prosody overlay (host-only layer) | Layers > Prosody | `timeline/ProsodyOverlay.tsx`, `timeline/ProsodyOverlayView.tsx` | NONE | View | Pitch and pace hints |
| OVL-RECORDING | Provisional take band and needle | While a take records | `timeline/RecordingOverlay.tsx` | NONE | Props | Show live take span |
| OVL-RANGE | Audition range and comment span/pin overlays | Select a range; select a comment | `timeline/AuditionOverlay.tsx`, `timeline/CommentSelectionOverlay.tsx`, `timeline/TimelineRange.tsx` | `timeline/TimelineRange.stories.tsx` (AuditionRange, SelectedCommentSpan, SelectedCommentPin) | Props | Show the selected time range |
| OVL-COMMENT-BUBBLE | Comment bubble that follows playback | Playing past a comment | `timeline/CommentPlaybackBubble.tsx`, `timeline/CommentPlaybackBubbleView.tsx` | `timeline/CommentPlaybackBubbleView.stories.tsx` (Playing, LongBody, PhoneWidth, NoActiveComment) | View | Surface comments in context |
| CMP-RANGE-ACTIONS | Range actions bar: Play range, Cut, Mute, Fill with room tone, Move to speaker, Comment, Bounce, numeric In/Out, lane checkboxes, word controls | Select a range (drag empty lane, Shift-drag clip, Select range tool, or transcript Select) | `timeline/RangeActions.tsx`, `timeline/SpeakerLaneMoveActions.tsx`, `transcript/WordRangeControls.tsx`, `commands/rangeActions.ts` | NONE | Store | Act on a time selection |
| MENU-CREATE | "Create here" menu (Add envelope point, Blade cut, Add chapter, Add comment) | Right-click, Shift+F10 / F10 / ContextMenu key on the timeline, long-press | `timeline/CreateMenu.tsx`, `commands/createMenuHost.ts` | NONE | Store | Context actions at a time/lane point |
| POP-CHOOSER | Touch target chooser: fan of 44 px chips when a finger covers several targets | Press and hold over overlapping targets on touch | `timeline/TargetChooser.tsx`, `timeline/hitRouting.ts`, `timeline/chooserLayout.ts` | NONE | Store | Disambiguate overlapping targets |
| CMP-TRACK-HEADERS | Track header column: initials/open-details, reorder handle, mute, solo, fader, playback meter, stem-stale chip, fx badge, speaker label | Left of lanes | `tracks/TrackHeadersColumn.tsx`, `tracks/TrackHeader.tsx`, `tracks/TrackHeaderView.tsx`, `tracks/TrackMuteSoloButtons*.tsx`, `tracks/TrackPlaybackMeter.tsx` | `tracks/TrackHeaderView.stories.tsx` (Default, Selected, SavedMute, ListenMuteAndSolo, Soloed, ImpliedMute, StaleStem, EmptyTrack, ReorderTarget, SpeakerMatchesName, PhoneWidth); TrackPlaybackMeter, TrackHeadersColumn NONE | View | Per-track controls |
| CMP-TRACK-FADER | Track volume fader with reset | Track header or Mix | `tracks/TrackFader.tsx`, `tracks/TrackFaderView.tsx` | `tracks/TrackFaderView.stories.tsx` (Detailed, ReadOnly, StaleBalance, NonDialogue, PhoneWidth) | View | Set track level |
| CMP-SOLO-CHIP | Solo chip (clear solo) | Phone header when something is soloed | `tracks/SoloChip.tsx` | NONE | Store | Escape from solo |
| CMP-LEGEND | Layers legend (checkboxes for Pending edits, Volume envelope, Markers, Comments, Silence, Snap points, Prosody) | View menu; phone More | `layout/OverlayLegend.tsx`, `layout/OverlayLegendView.tsx` | `layout/OverlayLegendView.stories.tsx` (Desktop, ViewMenu, PhoneWidth) | View | Toggle overlay layers |
| CMP-TRACK-MIX | Phone Mix sheet: all tracks with faders, mute, solo | Phone More > Mix | `tracks/TrackMix.tsx`, `tracks/TrackMixView.tsx` | `tracks/TrackMixView.stories.tsx` (Phone360, ReadOnly, SavedAndImplied, LongNames, ManyTracks, Empty, Loading) | View | Mixing on a phone |

---

## 4. Transcript

| ID | Surface | Reach | Files | Story | View split | Purpose |
|---|---|---|---|---|---|---|
| PNL-TRANSCRIPT | Transcript panel: toolbar (Show cut text toggle, which the command palette runs as Show cut away, `view.showCutAway`, low-confidence prev/next with count, Ignore/Restore, Find and replace, Follow playhead), turns, speaker headers, ignored-word restore, vocabulary and aligner status | Bottom tab "Transcript" (default); phone Text tab | `system/ScriptPane.tsx`, `stage/edit/script/ScriptHost.tsx`, `panels/WordAlignerStatus.tsx`, `inspector/TranscriptRefineRecovery.tsx` | Turn only: `transcript/TranscriptTurnView.stories.tsx` (Mapped, ActiveSelected, SuppressedLowConfidence, UnmappedCutAway, MobileLongTurn) | Store for the panel (1752 lines, 15 store reads); View for the turn | Read, navigate, correct and select speech |
| CMP-TURN | One speaker turn with word spans, cut-away rendering, low-confidence styling | inside PNL-TRANSCRIPT | `system/ScriptPane.tsx` | `transcript/TranscriptTurnView.stories.tsx` | View | The transcript's core row |
| CMP-GHOST | Restored ("ghost") word chips | Inside a turn after a cut | `transcript/GhostWordChips.tsx` | `transcript/GhostWordChips.stories.tsx` (RestoredWords, NoRestoredWords, MobileRestoredWords) | Props | Restore cut words |
| CMP-EDITBOUNDARY | Edit boundary mark (roll join, trim edge, host-only precision edit) with drag preview | Between turns at a cut | `system/Seam.tsx`, `edit/seam.ts` | `transcript/EditBoundaryMark.stories.tsx` (RollJoin, RollDragPreview, TrimEdge, HostOnlyPrecisionEdit, PhoneWidth, LongFailure). The Precision dialog is not opened in any story | View | Adjust a cut from the text |
| POP-WORD-EDIT | Inline word correction field ("Fix text") | Enter or F2 on a selected word, or double-tap on touch (Fix text) | `stages/edit/FixTextField.tsx`, `stage/edit/script/useScriptFixText.tsx` | NONE | Props | Fix a word in place |
| POP-SPEAKER | Speaker change popover ("Change speaker for X", Speaker name field) | Click the speaker header button in a turn | `stages/edit/SpeakerPopover.tsx`, `stage/edit/script/useScriptSpeaker.ts`, `system/ScriptPane.tsx` | `stages/edit/SpeakerPopover.stories.tsx` | Props | Rename or reassign a speaker for the track |
| CMP-FINDREPLACE | Find and replace region (Find, Replace with, counts, preview list, Replace all) | Transcript toolbar "Find and replace transcript" | `stage/edit/script/useScriptFind.ts`, `stages/edit/FindBar.tsx` | NONE | Store | Bulk text fixes |
| CMP-WORDBAR | Word timing bar: draggable start/end handles, neighbor words, numeric seconds, Apply timing, Cancel draft, Preview, Reload timing | Transcript word selected > inspector (Adjust word timing) | `transcript/TranscriptWordbar.tsx` | NONE | Store | Fine-tune word boundaries |
| CMP-WORDRANGE | Words-in-range controls (add or drop a word at either end) | Range actions with a word range | `transcript/WordRangeControls.tsx` | NONE | Store | Adjust a text selection |
| CMP-REFINE | Transcript refine recovery notice and action | Shown in Impact, Pending inspector, pending overlay, guest attention banner | `inspector/TranscriptRefineRecovery.tsx` | partial via `layout/GuestAttentionBannerView.stories.tsx` | Props | Unblock edits needing word-level timing |
| CMP-VOCAB | Transcript vocabulary editor | Pipeline panel, transcribe step | `panels/TranscriptVocabularyEditor.tsx` | NONE | Props | Hint words for the transcriber |

---

## 5. Review, comments, history and pipeline panels

| ID | Surface | Reach | Files | Story | View split | Purpose |
|---|---|---|---|---|---|---|
| PNL-COMMENTS | Retired in #2293: comments are Review queue items for every role (see PNL-REVIEW-QUEUE); the pieces below remain | Review queue, comment rows; C opens the comment field | `system/CommentCard.tsx`, `system/Composer.tsx`, `stage/hosts/useReviewComments.tsx` | Parts: `system/CommentCard.stories.tsx`. Guest states: `Stages/Review/Host` GuestCommenter, GuestCommenterPhone, GuestCommenterPhone390, GuestCommenterEmpty, GuestViewer, GuestViewerPhone | Props for the pieces; Store for the host | Discuss and resolve feedback |
| CMP-GUEST-NAME | "Your name" step before a guest's first comment | Guest posts a comment with no stored name | `comments/GuestNameStep.tsx`, `comments/useGuestName.ts` | NONE | Props | Identify the guest |
| PNL-HISTORY | History panel: Undo, Redo, grouped steps, diff view with raw toggle, Loading history… | Tab "History" (host); phone More > History | `panels/HistoryPanel.tsx`, `layout/useHistoryControls.ts` | NONE | Store | Browse and restore past states |
| PNL-REVIEW-QUEUE | Removed in #2293: the Impact tab is now the Review Queue (`stage/hosts/ReviewHost.tsx`, `review/ReviewStage.tsx`). Totals, per-track seconds, the Applied edits list and all-kinds Approve all / Reject all are gone; unplaced edits are the last row of their group | Review > Queue (host); status bar pending chip | `stage/hosts/useReviewQueue.ts`, `utils/pendingReviewPass.ts` | NONE | Store | Decide pending suggestions one at a time or by group |
| PNL-TIGHTEN | Retired in #2293: the Tighten tab is gone; Find more, group Cut all and the Review Queue replace it. Search, Track, Harsh only, per-hit Preview and Go to, and the Just applied list are dropped | Review > Queue (host) | `stage/hosts/useFindMore.ts`, `stage/hosts/useReviewQueue.ts` | NONE | Store | Find and remove fillers, silences and breaths |
| PNL-PIPELINE | Pipeline panel: analyze/run controls, step list grouped by stage with enable toggles and gate/deps badges, step parameters pane, Per-track measurements, From/Only shortcuts, Whisper picker, activity | Tab "Pipeline" (host); phone More > Pipeline; chip click | `panels/PipelinePanel.tsx` (1435 lines), `panels/pipelineAnalyzeFormat.ts`, `panels/WhisperModelPicker.tsx` | NONE | Store + Hook | Run the editing pipeline and tune its steps |
| DLG-STEP-PARAMS | "Step parameters" dialog (phone only; desktop shows an inline pane) | Phone: tap a pipeline step | `panels/PipelinePanel.tsx` | NONE | Store | Edit step parameters on a phone |

---

## 6. Inspector (per selection type)

`Selection` (`types/project.ts`) kinds map through `inspector/selectionSurface.tsx` to bodies. `stage/edit/InspectorHost.tsx` shows the Inspector as a card beside the selection on desktop and tablet, and on a phone as the Inspector sheet (`system/InspectorSheet.tsx`: dock, half and full detents; the dock is the phone Action dock); where neither fits, or where the card on desktop and tablet would cover the picks of a selected bleed band, it is a full-screen takeover. The footer is `ui/InspectorSeekFooter*.tsx`.

| ID | Surface | Reach | Files | Story | View split | Purpose |
|---|---|---|---|---|---|---|
| INS-CLIP | Clip: timeline start/end, Source in/out with nudges, Fade in/out ms with nudges, Incoming transition + length, Automatic audio reduction, Mute regions, placement controls (Move clip: track + start), Delete clip | Click a clip | `inspector/views/ClipInspector.tsx`, `inspector/views/ClipPlacementControls.tsx`, `inspector/views/ClipBleedHost.tsx` | `inspector/views/ClipInspector.stories.tsx` (EnlargedTextShortLandscape, PointerPlacement, PlacementInputError, PlacementViewer) | Store (story hydrates) | Precise clip editing |
| INS-CLIP-MULTI | Multi-clip selection | Modifier-click clips | `inspector/views/ClipInspector.tsx` (`ids`) | NONE | Store | Edit several clips |
| INS-PENDING | Pending edit/split/exact range: compact Decision card (kind, time, speaker, Why, confidence dots), timeline islands, cut time, source start/end with nudges (snap by default, Alt skips), preview footer (Current/Suggested/A/B), Ask thread, refine recovery | Click a pending region; Impact list; Listen status chip | `inspector/views/PendingEditInspector.tsx`, `inspector/PendingPreviewFooter.tsx`, `inspector/useQueuedReviewNotice.tsx` | NONE (`ui/InspectorSeekFooterView.stories.tsx` covers the footer) | Store | Decide on a proposed edit |
| INS-APPLIED | Applied edit record: operation, reason, time, source, timeline, restore, boundary, params | Click an applied tick or Impact applied row | `inspector/views/AppliedEditInspector.tsx` | NONE | Store | Inspect and restore an applied edit |
| INS-TRACK | Track: label, speaker, role, stem status, media, effects with Bypass, Show/Edit/Add volume envelope, Track actions menu (Smooth all joins), Split speakers…, Import/Replace audio, Remove track, Clear clip light, multi-track | Click a track header | `inspector/views/TrackInspector.tsx` | NONE | Store | Track-level properties and actions |
| INS-CHAPTER | Chapter: Title, Time, Delete | Click a chapter marker | `inspector/views/ChapterInspector.tsx` | NONE | Store | Edit a chapter |
| INS-SOCIAL | Social clip: title, track, start/end, score, approved, review | Click a social clip marker | `inspector/views/SocialClipInspector.tsx` | NONE | Store | Edit a suggested clip |
| INS-COMMENT | Comment: time (seek), author, status, tracks, action items, replies, Reply field, linked pending edit | Click a comment pin or card | `inspector/views/CommentInspector.tsx` | NONE | Store | Read and reply |
| INS-WORD | Transcript range / word: text and correction (Corrected text, End word index), confidence, suppressed, ignored, Return to automatic, word timing bar | Click or select words | `inspector/views/TranscriptWordInspector.tsx`, `inspector/OneWordEditor.tsx` | NONE | Store | Correct and retime words |
| INS-RANGE | Exact range selection: Range actions in the sheet | Make a timeline or text range | `timeline/RangeActions.tsx` via `inspector/selectionSurface.tsx` | NONE | Store | See CMP-RANGE-ACTIONS |
| INS-ENVELOPE | Volume envelope workspace (track) and point editor (Time, Value, Apply, conflicts, saving) | Track inspector > Edit volume envelope; click a point | `inspector/views/EnvelopeWorkspace.tsx`, `inspector/views/EnvelopeWorkspaceView.tsx` | `inspector/views/EnvelopeWorkspaceView.stories.tsx` (Empty, FirstPoint, Phone, CoincidentPoints, Conflict, Saving, ReadOnly, EnlargedTextShortLandscape) | View | Gain automation with exact values |
| INS-BLEED | Automatic reduction (bleed attenuation) inspector | Click a bleed region | `inspector/views/BleedAttenuationInspector.tsx` | `inspector/views/BleedAttenuationInspector.stories.tsx` (PartialSavedChoice, StaleTarget, SavedWithUndo, DisabledLatePlan, UnavailableEvidence, ChangedRecording, Loading, Empty, FailedLoad, Saving, Guest, Permission) | Props | Inspect and override auto-ducking |
| INS-PEEK | Phone Action dock, the Inspector sheet's dock detent: the selection's name first (a word or range shows it only when all its verbs leave room; a suggestion, like a clip or track, keeps it ahead of the third and later verbs), then its verbs and More, with the primary and Clear at the end (Close in place of Clear while the sheet is open at the dock; on the Script surface the dock leaves Clear out when the Script header already has one), and Show selection (Show edit for a pending edit) beside it when the selection can be shown (it rides in the slot of Clear or Close, so it needs an end defined and is not drawn on the Script dock); with nothing selected, the playhead verbs. It replaces the retired peek strip | Edit stage on a phone when the frame is not short (on a short frame the same verbs are in the Tools sheet) | `stage/edit/EditActionBar.tsx` (dock form), `system/ActionBar.tsx`, `system/dockLayout.ts`, `system/InspectorSheet.tsx` | `system/ActionBar.stories.tsx` (PhoneDock, PhoneDock390, PhoneDockClip, PhoneDockWords, PhoneDockSuggestion, PhoneDockPlayhead, PhoneDockPlayhead390, PhoneDockEnvelopePoint, PhoneDockChapter, PhoneDockSocial); `system/InspectorSheet.stories.tsx` PhoneDock | Props | Quick actions without opening the full sheet |
| SHEET-INSPECTOR | Inspector: a card beside the selection on desktop and tablet; on a phone, a sheet with dock, half and full detents (SHEET-PHONE-INSPECTOR); a full-screen takeover with Done on a frame too short for either, when a bleed selection's picks are covered by the card, or when the full phone sheet leaves a field too little room | Inspect in the Action bar, the I key, or a double-click on a clip (selecting alone never opens it) | `system/InspectorSheet.tsx`, `system/inspectorSheetMath.ts`, `stage/edit/InspectorHost.tsx`, `inspector/SelectionSheetBody.tsx` | `system/InspectorSheet.stories.tsx` (DesktopCard, TabletCard, LongContent, PhoneDock, PhoneHalf, PhoneFull); `stage/edit/EditWorkspace.stories.tsx` (InspectorOnClip, InspectorPhone) | Props | Selection details in a sheet |
| CMP-SEEK-FOOTER | Inspector footer: Seek, Play, Join A/B, Current/Suggested/A-B preview, Skip | Bottom of modifier inspectors | `ui/InspectorSeekFooter.tsx`, `ui/InspectorSeekFooterView.tsx` | `ui/InspectorSeekFooterView.stories.tsx` (Default, JoinButtons, SeekOnly, PreviewModes, SkipUnavailable, PhoneWidth) | View | Audition before committing |

---

## 7. Dialogs, sheets and popovers

All use `ui/Dialog.tsx` (phone renders as a bottom sheet) unless noted. Stories for dialogs open the dialog by launcher (`test/storyDialog.ts`).

| ID | Surface | Reach | Files | Story | View split | Purpose |
|---|---|---|---|---|---|---|
| DLG-MCP | "Connect agent": MCP address and a collapsed config file format, copy buttons, the when-last-used line, the no-episode warning, an unavailable state, and a setup guide link | Home > ShareCut app menu > Connect agent; Menu > Project > Connect agent… | `stage/dialogs/HostMcpDialog.tsx`, `stage/dialogs/hostMcp.ts`, `stage/dialogs/useHostMcpActivity.ts`, `api/hostMcp.ts` | `stage/dialogs/HostMcpDialog.stories.tsx` (Ready, Copied, CopyFailed, NoEpisode, Phone, NeverUsed, UsedJustNow, UsedMinutesAgo, LastUsedHoursAgo, Unavailable, ConfigOpen, PhoneConfigOpen); Home and episode openers are covered by `stages/home/HomeScreen.test.tsx` (Home) and `system/AppHeader.test.tsx` (the app menu row and its command) | Props | Wire an AI agent to the project |
| DLG-HELP | "Help": Report a problem step with Export (diagnostics bundle), description, consent checkbox, Submit report, publication status, Open support | Home > ShareCut app menu > Help; Menu > Help > Export diagnostics… | `home/HelpDialog.tsx` | NONE | Hook (api) | Report a problem with a sanitized bundle |
| DLG-MODELS | "Models": every model with Download, Update, Retry, Cancel; tool status | Home > ShareCut app menu > Settings > Models; Home Setup card > Choose…; command palette "Manage models…" | `models/ModelsSheet.tsx`, `models/ModelNeedRow.tsx` | `Stages/Settings/ModelsSheet` (FreshInstall, Mixed, Downloading, Failed, Phone) and `System/ModelNeedRow` | Hook (useModels) | Manage local models |
| DLG-MODEL-GATE | "Download model?" prompt shown before a feature that needs a model (Primary: Download / Downloading… / Retry / Continue; Cancel download) | Run Export, Bounce, Split, Tighten, Pipeline, or a stale job's model chip without the model | `models/gate/ModelGate.tsx`, `models/gate/useModelGate.ts`, `models/gate/JobModelDownload.tsx` | partial: `layout/ExportDialogView.stories.tsx` NeedsModel (gate embedded); `layout/SplitSpeakersDialogView.stories.tsx` NeedsModel | Props (`ModelGate` object) | Just-in-time model download |
| DLG-WHISPER | "Download Whisper model?" | Pipeline panel: pick a Whisper model not yet installed | `panels/WhisperModelPicker.tsx` | NONE | Hook | Confirm a large download |
| DLG-SPLIT | "Split speakers": speaker model, Number of speakers, progress, per-speaker review, result, Cancel split | Track inspector > Split speakers…; command `track.splitSpeakers` | `layout/SplitSpeakersDialog.tsx`, `layout/SplitSpeakersDialogView.tsx`, `utils/speakerSplit.ts` | `layout/SplitSpeakersDialogView.stories.tsx` (Settings, CountOutOfRange, Splitting, Split, SplitNoLongerLatest, NeedsModel, Failed, Cancelled, Phone) | View | Turn one recording into per-speaker tracks |
| DLG-PALETTE | "Commands and shortcuts": search field "Search commands", Recent when the search is empty, category groups with key caps, remaps, a Gestures group on touch, and Help rows on Home | `/` or `?` (not while typing; on Home only `?`); the App header's search button; the search row in the Project menu, or in the Stage menu when the header's right side gives way; the shortcuts row in Help and in Settings | `stage/dialogs/CommandPalette.tsx`, `stage/dialogs/CommandPaletteView.tsx`, `stage/dialogs/commandPaletteRows.ts`, `stage/dialogs/hostPaletteRows.json`, `stage/dialogs/paletteSearch.ts`, `stage/dialogs/paletteRecent.ts` | `stage/dialogs/CommandPaletteView.stories.tsx` (Empty, Groups, HomeHelp, Recent, Search, NoMatch, Remap, Phone, PhoneLargeText, GesturesHome) | View | Discover and run commands |
| DLG-PRECISION | "Precision boundary": exact offset, fine adjustment, Listen current/proposed, Apply, Cancel; queued-for-sync state | Edit boundary mark > precision edit (host only) | `transcript/PrecisionBoundaryDialog.tsx` (768 lines) | NONE (`transcript/EditBoundaryMark.stories.tsx` shows the mark only) | Store | Exact boundary edits with audition |
| DLG-RECORD | "Record room" (host): create room, Start/Pause/Resume/Stop, Land on timeline, mute, markers, roster, upload status, live comments, room tone, mic notices | Menu > Project > Record room…; record chip | `record/RecordPanel.tsx`, `record/StopTakeControl.tsx`, `record/RecordTransportChip.tsx` | Parts only (see section 10). Panel itself NONE | Store + Hook | Host recording control |
| DLG-ASK-CONFIRM | Confirm dialogs via `askConfirm`: "Remove the X track?" (Keep track / Remove track), "Cut at 0:12?" (phone and tablet blade; Don't cut / Cut), "Replace audio on X?", hand-edited transcript replace (Keep my edits / Replace transcript), bulk Approve/Reject all, Apply suggested tighten | Remove track; blade on touch; import onto a track with audio; pipeline steps that replace transcripts; Impact bulk buttons; Tighten apply suggested | `feedback/AskDialog.tsx`, `feedback/AskDialogView.tsx`, `feedback/ask.ts`, `panels/confirmReplaceEdited.ts`, `utils/pendingReviewPass.ts` | `feedback/AskDialogView.stories.tsx` (Confirm, TextPrompt) | View | Safety check before a risky action |
| DLG-ASK-TEXT | "Open project": Path to episode.sharecut (when there is no OS file picker) | Menu > Project > Open project… | `feedback/AskDialogView.tsx`, `commands/projectMedia.ts` | `feedback/AskDialogView.stories.tsx` TextPrompt | View | Text answer prompt |
| CMP-INLINE-CONFIRM | Inline confirm (Keep first and focused, then action) inside Share and Record stop | Stop sharing; Stop take | `ui/InlineConfirm.tsx` | `ui/InlineConfirm.stories.tsx` (Default, Busy) | Props | Cheap confirm inside a dialog |

DLG-GESTURES retired as a dialog (see [spec-edit](spec-edit.md#dlg-gestures--gestures-cheatsheet)). First-use coach tips and the touch-only Gestures group at the bottom of DLG-PALETTE replace it. See `system/CoachTip.stories.tsx`, `commands/gestures.ts` and `stage/dialogs/CommandPaletteView.tsx`.

Modal primitives: `ui/Dialog.tsx` (`ui/Dialog.stories.tsx` Default, Danger), `ui/BottomSheet.tsx`, `ui/Field.tsx`, `ui/Menu.tsx`.

---

## 8. Phone shell (`stage/frame/StageFrameView.tsx`, `stage/edit/PhoneEditSurfaceView.tsx`)

The phone is the stage frame: app header, stage body, Player and the bottom tab bar (`navigation "Stages"`: Record, Prepare, Edit, Review, Deliver; the header's Stage menu replaces it on a short frame). The Listen / Timeline / Text / More nav is gone (#2292). Timeline and Text are the Edit stage's two surfaces, picked by the Edit surface switch (`group "Edit surface"`: Timeline, Script; `editSurface` in the store). On a short frame the tab bar is the header's Stage menu and the Edit sub-bar and the action dock fold into the Tools sheet (spec-edit.md, SCR-PHONE-TIMELINE).

| ID | Surface | Reach | Files | Story | View split | Purpose |
|---|---|---|---|---|---|---|
| SCR-PHONE-LISTEN | Retired in #2292 (the stage shell replaced it): Listen: ListenHero (menu, transport, large play/skip ±, timecode, scrubber), status chips (pending edits, stale mix, pipeline, model download), comment list ("Open all"), comment dock | Phone nav > Listen (default) | `layout/MobileShell.tsx` (ListenMode), `layout/ListenHero.tsx`, `layout/ListenPlayhead.tsx`, `layout/listenSeek.ts`, `layout/ListenCommentComposer.tsx` | `layout/ListenHero.stories.tsx` (Default, Playing); `layout/MobileShellView.stories.tsx` Phone360 | Partial View (hero yes; body is Store) | Passive review: listen and comment |
| SCR-PHONE-TIMELINE | Edit stage, Timeline surface on a phone: the Edit bar (Timeline and Script switch, overview strip, Mix), lanes with the 56 px avatar column and a fixed playhead, the view controls floating over the lanes, the Action dock below (on a short frame the dock is in the Tools sheet) | Stage tab Edit, then Timeline in the Edit surface switch | `stage/edit/PhoneEditSurfaceView.tsx`, `stage/edit/EditWorkspace.tsx`, `stage/edit/EditCornerView.tsx`, `stage/edit/TrackColumn.tsx`, `timeline/TimelineView.tsx` (`fixedPlayhead`), `timeline/useFixedPlayheadScroll.ts` | `stage/edit/EditWorkspace.stories.tsx` (PhoneTimeline, PhoneMix, PhoneUndoHint, PhoneRangeHint); `stage/frame/StageFrame.stories.tsx` PhoneTabs | Store (story hydrates) | Direct editing on phone |
| SCR-PHONE-TEXT | Edit stage, Script surface on a phone: the Script pane full width under the Edit bar, with Find in transcript, Show cut text and Follow the playhead above the text, and the Action dock below | Stage tab Edit, then Script in the Edit surface switch | `stage/edit/PhoneEditSurfaceView.tsx`, `stage/edit/EditWorkspace.tsx`, `stage/edit/script/ScriptHost.tsx`, `system/ScriptPane.tsx` | `stage/edit/EditWorkspace.stories.tsx` PhoneScript; `stage/edit/script/ScriptHost.stories.tsx` (Phone, FixTextPhone); `system/ScriptPane.stories.tsx` (Phone, PhoneGestures) | Store (story hydrates) | Edit by text on phone |
| SCR-PHONE-MORE | Retired in #2292 (the stage shell replaced it): More hub: command search row, Mix, Comments, History, Pipeline (● when running), Import audio / New track + empty-session hint, Layers legend, Add chapter, Gestures, home-screen hint, People | Phone nav > More | `layout/MobileShell.tsx` (MoreHub), `layout/HomeScreenHint.tsx` | `layout/MobileShellView.stories.tsx` MoreComments, MoreMix; MoreHub itself not extracted | Partial | Everything not in the three main modes |
| SCR-PHONE-MORE-PANEL | Retired in #2292 (the stage shell replaced it): A More destination (Comments, History, Pipeline) with "← More" back | More > item | `layout/MobileShell.tsx`, panels in section 5 | `layout/MobileShellView.stories.tsx` MoreComments only | Partial | Panel on phone |
| SHEET-PHONE-MIX | Mix sheet (title "Mix") | Edit stage on a phone: Mix in the Edit bar; on a short frame, Tools > Mix | `tracks/TrackMix.tsx`, `tracks/TrackMixView.tsx`, `stage/edit/editSheets.tsx`, `stage/frame/SheetHost.tsx` | `tracks/TrackMixView.stories.tsx` (Phone360, NameAboveControlsAt320, ReadOnly, ManyTracks); `stage/edit/EditWorkspace.stories.tsx` PhoneMix | View | See CMP-TRACK-MIX |
| SHEET-PHONE-INSPECTOR | Inspector sheet over the Timeline or Script: the Action dock as its first detent, then half and full, moved by a working grip (a "Sheet height" slider: a tap toggles dock and half, and at full steps down to half; a drag settles on a detent, and a release more than 24 px below the dock dismisses); on a frame too short for it, a full-screen takeover with Done | Inspect (the grip above the dock), or a second tap on the selected track's avatar | `system/InspectorSheet.tsx` (phone and takeover forms), `system/inspectorSheetMath.ts`, `stage/edit/InspectorHost.tsx` | `system/InspectorSheet.stories.tsx` (PhoneDock, PhoneHalf, PhoneFull, RangeDraftPhone); `stage/edit/EditWorkspace.stories.tsx` InspectorPhone | Props | See SHEET-INSPECTOR |
| BAN-HOME-SCREEN-HINT | Add to Home Screen card on Home ("For full screen, tap Share, then Add to Home Screen.") with a close X named "Dismiss: Add to Home Screen hint" | Home, in a touch Safari tab not opened from the Home Screen, from the second Home visit until dismissed on that device; never inside a project | `stages/home/HomeView.tsx`, `stages/home/HomeScreen.tsx`, `utils/homeScreenHint.ts` | `stages/home/HomeView.stories.tsx` PhoneInstallHint | Props | Nudge to install as a web app |

---

## 9. Guest review (`/r/<token>`)

Guest mode comes from `guest_mode` in the review bootstrap: Viewer `view`, Commenter `comment`, Editor `edit` (`shareMode.ts`). Same shell as the host with fewer controls: no History/Impact/Tighten/Pipeline tabs, no Project menu, no Share, banners for role and version.

| ID | Surface | Reach | Files | Story | View split | Purpose |
|---|---|---|---|---|---|---|
| SCR-GUEST-VIEWER | Guest shell, Viewer: banner "Shared view…", listen/mix only, no comment tool | `/r/<viewer token>` | `layout/StudioShell.tsx` (`guestShare`), `shareMode.ts` | `layout/StudioShellView.stories.tsx` GuestFollowing (chrome); `layout/ToolModeToggleView.stories.tsx` CommentOnlyGuest | View | Read-only review |
| SCR-GUEST-COMMENTER | Guest shell, Commenter: "You can comment and suggest edits", comment mode, Blade as suggestion, pending suggestions | `/r/<commenter token>` | same | partial (same stories) | View | Review with comments and suggestions |
| SCR-GUEST-EDITOR | Guest shell, Editor: "You can add tracks and audio", Import, approve/reject range proposals | `/r/<editor token>` | same | partial | View | Delegated editing |
| SCR-GUEST-MOBILE | Guest on phone: Listen with comment composer, More without host-only tabs | `/r/<token>` at 390 px | `layout/MobileShell.tsx`, `layout/ListenCommentComposer.tsx` | `layout/MobileShellView.stories.tsx` GuestFollowing | Partial | Mobile reviewer |
| SCR-GUEST-LINK-INVALID | "This link does not open the project." | `/r/<token without view>` | `App.tsx` + `ui/ErrorScreen.tsx` | `ui/ErrorScreen.stories.tsx` WithNextStep | Props | Dead link |
| SCR-GUEST-OFFLINE | Cached snapshot when the host is unreachable | `/r/<token>` with bootstrap failing and a stored offline snapshot | `App.tsx`, `services/offlineQueue/offlineStore.ts`, `layout/GuestAttentionBannerView.tsx` | `layout/GuestAttentionBannerView.stories.tsx` (PendingHostEdits, Conflicts, PendingAndConflict, PhoneManyConflicts) | View | Keep working offline, show conflicts |
| CMP-GUEST-CONFLICT | Offline edits that did not apply or have not been sent, as Check rows at the top of the Review queue under "Needs attention": one row per conflict (guest wording for a share guest, host wording otherwise), Dismiss all (held while the edits are read), and an unreadable or failed-dismissal row with Retry. Host only: an "N edits waiting to send" row with Send now, Inspect History on an outcome that may have applied, and the transcript-refine waiver form (then its "Waiver recorded" status) on a refine-gate refusal. The Save dot's "See why" on a host project opens Review and focuses the group (on a phone the queue button reads "N of M · Needs attention" and "See why" opens the queue sheet). | Review > Queue, under All and Checks | `review/ReviewQueue.tsx`, `review/reviewQueueModel.ts`, `review/RefineGateWaiver.tsx`, `stage/hosts/useReviewAttention.ts`, `stage/hosts/useReviewQueue.ts`, `stage/frame/attentionLabel.ts` | `review/ReviewQueue.stories.tsx` (GuestConflicts, GuestSavedEditsUnreadable, HostWaitingEdits, HostRefineWaiver) | Props | Notice an edit that did not apply, send waiting edits, waive the refine gate |
| CMP-GUEST-COMMENT | Guest comment compose and name step | Comments tab or Listen composer | `system/Composer.tsx`, `comments/GuestNameStep.tsx`, `layout/ListenCommentComposer.tsx` | Composer yes; name step and Listen composer NONE | Props | Leave feedback |

Guest-specific interactions: INT-COMMENT-MODE, INT-COMMENT-RESOLVE (host only), INT-FOLLOW, INT-PENDING-SUGGEST (Commenter blade or select-range proposes edits for host review).

---

## 10. Record room (`/rec/<token>`; host panel is DLG-RECORD)

`record/RecordApp.tsx` picks the view: `full` (room_full), `declined`, `lobby`, `room`. A producer joins listen-only.

| ID | Surface | Reach | Files | Story | View split | Purpose |
|---|---|---|---|---|---|---|
| SCR-REC-LOADING | "Loading studio…" | `/rec/<token>` before bootstrap | `ui/LoadingScreen.tsx` | `ui/LoadingScreen.stories.tsx` | Props | Wait |
| SCR-REC-INVALID | "This recording link is invalid or has ended." | `/rec/<bad token>` | `ui/ErrorScreen.tsx` | `ui/ErrorScreen.stories.tsx` | Props | Dead link |
| SCR-REC-ACCESS-ENDED | "Recording access ended" / "Invite link closed", Recover or Download full-quality recording | Host closes invite or ends access | `record/RecordApp.tsx`, `ui/CoverScreen.tsx` | NONE | Props (inline in RecordApp) | Rescue a local recording |
| SCR-REC-FULL | "Room full" | Join a full room | `record/FullRoom.tsx` | `record/FullRoom.stories.tsx` (Default) | Props | Dead end |
| SCR-REC-DECLINED | "You declined" | Decline consent after the room started | `record/Declined.tsx` | `record/Declined.stories.tsx` (Default) | Props | Dead end |
| SCR-REC-LOBBY-GUEST | "Join the recording" lobby: name, headphones checkbox, microphone check, room-tone capture, consent, storage warnings | `/rec/<guest token>` | `record/Lobby.tsx`, `record/DeviceCheck.tsx`, `record/ConsentGate.tsx`, `record/RoomToneCapture.tsx`, `record/StorageHeadroomWarning.tsx` | `record/Lobby.stories.tsx` (GuestNeedsSetup, GuestReady, RoomToneBlocked, LocalBackupPending, Producer, Connecting, GuestMobile) | Props | Prepare to be recorded |
| SCR-REC-LOBBY-PRODUCER | "Producer (not recorded)" lobby with Join | `/rec/<producer token>` | `record/Lobby.tsx` | `record/Lobby.stories.tsx` Producer | Props | Listen-only entry |
| CMP-REC-DEVICE | Microphone section: Allow microphone, input picker, level meter, denied/lost/missing/error states | inside lobby | `record/DeviceCheck.tsx`, `record/MicMeter.tsx` | `record/DeviceCheck.stories.tsx` (AwaitingPermission, Prompting, GrantedNoStream, Denied, MissingSavedInput, InputLost, NoInputAvailable, InputError) | Props | Mic setup |
| CMP-REC-CONSENT | "Recording consent" with Accept / Decline and blockers | inside lobby | `record/ConsentGate.tsx` | `record/ConsentGate.stories.tsx` (Default, CannotAccept, MultipleBlockers) | Props | Informed consent |
| SCR-REC-ROOM-GUEST | Room, recording guest: REC indicator, mic notices, Mute, Leave, marker, note, mic meter, roster, live comments, upload status, clipping report | Consent accepted | `record/Room.tsx` | `record/Room.stories.tsx` (RecordingGuest, HostDisconnected, MicrophoneLost, MicrophonePending, NoAudioCheckFailed, KeeperFailed, PausedKeeperFailed, MonitorFailed, StoppedUploadPending, StoppedLanded, GuestPhone) | Props | In-session experience |
| SCR-REC-ROOM-PRODUCER | Room, producer: listening only | Producer joined | `record/Room.tsx` | `record/Room.stories.tsx` ListeningProducer | Props | Monitor the session |
| CMP-REC-INDICATOR | REC indicator (waiting, recording, clipped, capture failed, no audio, waiting for mic, paused offline, stopped) | Room and host panel | `record/RecIndicator.tsx` | `record/RecIndicator.stories.tsx` (WaitingForHost, Recording, Clipped, CaptureFailed, NoAudio, WaitingForMicrophone, PausedOffline, Stopped) | Props | Capture state |
| CMP-REC-ROSTER | Participant roster | Room and host panel | `record/Roster.tsx`, `ui/ParticipantMeter.tsx` | `record/Roster.stories.tsx` (MixedRoles, Empty, DisconnectedAndRemoved, ConsentPendingAndDeclined, LongNamesPhone); `ui/ParticipantMeter.stories.tsx` | Props | Who is here |
| CMP-REC-LIVECOMMENTS | Live comments (marker, note draft, paused, take closed) | Room and host panel | `record/LiveComments.tsx` | `record/LiveComments.stories.tsx` (Empty, WithComments, NoteDraft, Paused, TakeClosed, Lobby, MobileLongThread) | Props | Mark moments live |
| CMP-REC-UPLOAD | Upload status and recovery | Room, lobby recovery, host panel | `record/UploadStatus.tsx` | `record/UploadStatus.stories.tsx` (Uploading, WaitingToLand, Landed, LandFailed, UploadFailed, PartialKeeper, RecoveryBusy, RecoveryFailed, ReclaimFailed, FingerprintMismatch) | Props | Show local-to-host upload |
| CMP-REC-CLIPPING | Take clipping report | Room and host panel | `record/TakeClippingReport.tsx` | `record/TakeClippingReport.stories.tsx` (LiveClipping, PausedClipping, GuestReport, KnownClean, Truncated, WaitingForTimeline, LandedOnTimeline) | Props | Warn about clipped audio |
| CMP-REC-NOTICES | Mic-loss notice, no-audio notice, storage headroom warning, record alert (Dismiss), save announcer | Room, lobby | `record/MicLossNotice.tsx`, `record/NoAudioNotice.tsx`, `record/StorageHeadroomWarning.tsx`, `record/RecordAlert.tsx`, `record/SaveAnnouncer.tsx` | Rendered inside Room stories MicrophoneLost, NoAudioCheckFailed; others NONE | Props | Fail loudly and recoverably |
| CMP-REC-HOSTROSTER | Retired: the host upload roster is no longer a component; per-person saving state shows on the Record stage room | none | none | none | n/a | Host sees every upload |
| CMP-REC-STOP | Retired: the Stop take inline confirm is no longer a component; Stop is the dock Record button, labelled "Stop take" while a take runs (hold it), under which a "Hold to stop" caption shows whenever the take is live and the button is not busy; a confirm prompt; a paused take shows a "Stop take" button beside Resume (tap, same confirm); the More sheet has no Stop | none | none | none | n/a | Prevent accidental stop |
| CHIP-REC-TRANSPORT | Retired: the recording chip in the transport (the Record stage status replaces it) | none | none | none | n/a | Persistent recording status |

---

## 11. Feedback and system surfaces

| ID | Surface | Reach | Files | Story | View split | Purpose |
|---|---|---|---|---|---|---|
| TOAST-MAIN | Feedback toast: success/error/info, Undo, Dismiss, gesture toasts, docks above sheets and tool rail | After edits, failures, copy actions | `feedback/FeedbackToast.tsx`, `feedback/toastDock.ts`, `ui/Toast.tsx`, `state/uiSlice.ts` (`announceStatus`) | `ui/Toast.stories.tsx` (Shown, UndoAndDismiss, UndoUnavailable, UndoReadyAfterSave, Phone, WithoutUndo); the dock is not storied | Props for Toast; Store for the host | Confirm and undo |
| STAT-LIVE | Screen-reader status live region: the frame's one polite region, speaking `announceStatus` messages (stage switches, job phases, mix updates, late word failures); Home mounts its own | Silent | `ui/StatusLiveRegion.tsx`, `stage/frame/StatusLive.tsx`, `stage/frame/useAnnounceStageSwitch.ts`, `hooks/useJobStatusAnnouncement.ts`, `hooks/useMixUpdateAnnouncement.ts`, `stage/frame/useLateWordFailure.ts`, `state/uiSlice.ts` | NONE | Props | Accessibility |
| BAN-LOADFAIL | "Could not load transcript and history. Retry" / "Still loading…" banner | Bootstrap failure | `layout/LoadFailureBanner.tsx` | NONE | Props | Recoverable load error |
| EMPTY-STATES | Empty states: comments none, tighten no hits, pipeline "Analyze to load the pipeline steps", history loading, empty session drop, inspector empty, mix empty | various | `ui/EmptyState.tsx` | `ui/EmptyState.stories.tsx` (Default, BesideAField, WithAction) | Props | Teach the next action |
| CMP-INLINE-ERROR | Inline error | many | `ui/InlineError.tsx` | `ui/InlineError.stories.tsx` (Default, Empty, Inline) | Props | Show errors in place |
| CMP-TUNNEL | Online sharing / tunnel status line | Share dialog | `layout/TunnelStatusLine.tsx`, `layout/tunnelStatusCopy.ts`, `layout/useTunnelStatus.ts` | `layout/ShareDialogView.stories.tsx` OnlineSharing* | Props | Is the host reachable |
| CMP-PRESENCE-STATUS | Retired in #2292 (the stage shell replaced it): Presence summary in status bar | Status bar | `layout/PresenceStatus.tsx`, `layout/PresenceStatusView.tsx` | `layout/StatusBarView.stories.tsx` GuestActivity | View | Who is here |
| CMP-RAIL-PEEK | Retired in #2292 (the stage shell replaced it): Rail label peek tooltip on first use | Tool rail hover/focus | `layout/RailLabelPeek.tsx` | NONE | Props | Name a tool |
| CMP-DESKTOP-GUARD | Desktop wrapper close guard (not a React surface) | Closing the Electron window during recording | `desktop/useDesktopCloseGuard.ts` | NONE | n/a | Prevent data loss |

Design primitives with stories: Avatar, BrandMark, Button, ClipLed, CloseButton, DefinitionList, Dialog, EmptyState, Field, FieldRow, FocusPull, Icon, InlineConfirm, InlineError, LevelMeter, Menu, ParticipantMeter, Pill, SegmentedControl, SurfaceLadder, Timecode, ToggleButton. Without stories: `ui/Tabs.tsx`, `ui/CommandButton.tsx`, `ui/CommandMenuItem.tsx` (adapters; docs say they need none), `ui/GapMark.tsx`, `ui/RippleMark.tsx`, `ui/StatusLiveRegion.tsx`, `ui/sheetHost.tsx`.

---

## 12. Interactions

Shortcuts are from `keymap/registry.ts` (Mod = ⌘ on macOS, Ctrl elsewhere), dispatched by `keymap/listener.ts`; the verb table `system/verbs.ts` gives each header, Player and Action bar control its label, icon and key caps; touch gestures from `commands/gestures.ts`. Full table: `ux/pages/shortcuts.md`. "Static states" means a story can show the before/during/after as frozen states; the live gesture needs Playwright.

| ID | Interaction | Trigger | Surfaces involved | Shortcut / gesture | Story coverage |
|---|---|---|---|---|---|
| INT-PLAY | Play, pause, stop, seek, nudge, go to start/end | Space; K; arrows; Home/End; click ruler; Listen scrubber | CMP-TRANSPORT, CMP-RULER, SCR-PHONE-LISTEN | Space, K, ←/→ (Shift = 5 s), Home/End (or Mod+←/→) | partial (play controls, ruler) |
| INT-AUDITION | Audition mode (Full mix / Edited stems / Original) | Segmented control or Menu > Audition | CMP-TRANSPORT, MENU-MAIN | none | partial |
| INT-SCRUB | Scrub / seek by ruler tap or phone scrubber | Click or tap ruler; drag Listen scrubber | CMP-RULER, SCR-PHONE-LISTEN | none (double-click ruler fits) | partial |
| INT-SELECT | Select clip, extend with modifier, select track, select all tracks | Click clip or header; modifier-click; Mod+A | CMP-CLIP, CMP-TRACK-HEADERS, INS-CLIP, INS-TRACK | V (Select tool), Mod+A / Mod+Shift+A | partial |
| INT-MOVE | Move clips between times and tracks (drag, or Move clip form) | Drag clip body; Clip inspector Move clip | CMP-CLIP, INS-CLIP | none | partial (inspector placement yes) |
| INT-TRIM | Trim clip edge (drag, arrows, exact fields) | Drag thin edge strip; focus handle then ←/→ (10 ms, Shift 100 ms) | CMP-CLIP, INS-CLIP | arrows | yes static (TrimPreview) |
| INT-FADE | Set fade in/out; coupled crossfade | Drag corner; focus fade handle and ←/→ (1 ms, Shift 10 ms) | CMP-CLIP, POP-JOIN, INS-CLIP | arrows | yes static (FadeReadout) |
| INT-JOIN | Choose Cut / Fade / Crossfade and length at a join | Click join marker; tap join count to zoom | POP-JOIN, CMP-CLIP | none | yes |
| INT-ROLL | Roll a seam (move boundary between clips); transcript boundary roll | Drag seam or edit-boundary mark | CMP-EDITBOUNDARY, DLG-PRECISION | none | yes static (RollDragPreview) |
| INT-SPLIT | Blade: split at playhead or click | Blade tool then click lane; Blade cut button | CMP-TOOLRAIL, CMP-TRANSPORT, DLG-ASK-CONFIRM (touch) | C (tool), Mod+K (Blade cut) | yes (rail), confirm yes |
| INT-DELETE | Delete clip, ripple delete | Delete key; Clip inspector Delete clip | INS-CLIP | Backspace/Delete; Mod+Backspace (ripple) | partial |
| INT-RIPPLE | Ripple on cut or delete (RippleArrow) | Cut or delete with ripple | OVL-PENDING, CMP-CLIP | Mod+Backspace | partial |
| INT-RANGE | Select a time range; act on it (Play, Cut, Mute, Room tone, Move to speaker, Comment, Bounce) | Drag empty lane; Shift-drag clip; Select range tool; phone Select range | CMP-RANGE-ACTIONS, OVL-RANGE | none | NONE for actions |
| INT-COMMENT-MODE | Comment mode: click ruler or lane to anchor, drag for a span, compose | Comment tool; Mod+Shift+C | CMP-TOOLRAIL, CMP-RULER, PNL-COMMENTS | Mod+Shift+C; Esc exits | yes static (anchor, compose) |
| INT-COMMENT-RESOLVE | Resolve/reopen, reply, edit a comment | Comment card actions; swipe left on touch | PNL-COMMENTS (the CommentCard), INS-COMMENT | swipe left | yes |
| INT-WORD-SELECT | Select words by click, Shift-click, drag, hold-then-drag on touch | Pointer or touch selection in the Script pane (`system/ScriptPane.tsx`, `stage/edit/script/useScriptSelection.ts`), when onSelect is passed | PNL-TRANSCRIPT, CMP-RANGE-ACTIONS | long-press then drag | partial (Active/Selected turn) |
| INT-WORD-CUT | Cut or mute selected words/range | Range actions on a text selection | CMP-RANGE-ACTIONS, CMP-WORDRANGE | none (Mod+X is Cut when `canApplyPass12`) | NONE |
| INT-WORD-CORRECT | Correct a word | F2, Enter or double-tap | POP-WORD-EDIT, INS-WORD | F2 | NONE |
| INT-WORD-TIMING | Adjust word timing | Wordbar handles or numeric fields | CMP-WORDBAR | none | NONE |
| INT-WORD-IGNORE | Ignore or restore words | Transcript toolbar | PNL-TRANSCRIPT | none | NONE |
| INT-LOWCONF | Step through low-confidence words | Prev/Next in toolbar | PNL-TRANSCRIPT | none | partial |
| INT-FINDREPLACE | Find and replace in transcript | Toolbar button | CMP-FINDREPLACE | none | NONE |
| INT-SPEAKER | Change speaker for a track | Speaker header button | POP-SPEAKER | none | NONE |
| INT-SPLIT-SPEAKERS | Split one recording into speakers | Track inspector | DLG-SPLIT | none | yes |
| INT-APPROVE | Approve or reject a pending edit; bulk approve/reject | Inspector buttons; Impact; overlay card | INS-PENDING, PNL-IMPACT, OVL-PENDING, DLG-ASK-CONFIRM | none | partial |
| INT-PENDING-EDGE | Drag a pending edit's start/end handle; nudge source | Pending overlay handle; inspector nudges | OVL-PENDING, INS-PENDING | arrows | yes static (DragEndHandle) |
| INT-TIGHTEN | Apply, skip, preview, go to a tighten hit; apply suggested | Tighten panel | PNL-TIGHTEN | Enter, Backspace, P, Mod+Enter | NONE |
| INT-ENVELOPE | Add, drag, set exact envelope points | Create here > Add envelope point; drag point; Apply | OVL-ENVELOPE, INS-ENVELOPE | Enter/Space on point | yes |
| INT-MUTE-SOLO | Mute and solo tracks, clear solo | Header buttons; M / S | CMP-TRACK-HEADERS, CMP-SOLO-CHIP, CMP-TRACK-MIX | M, S | yes (header) |
| INT-FADER | Set track volume; reset to 0 dB | Fader; double-click reset | CMP-TRACK-FADER | none | yes |
| INT-REORDER | Reorder tracks by drag or menu | Drag the reorder handle; Menu > Media Move up/down | CMP-TRACK-HEADERS | Shift+↑/↓ | yes static (ReorderTarget) |
| INT-ZOOM | Zoom in/out, fit session, fit track height, track height, waveform amplitude | Zoom buttons; View menu; Ctrl/Meta wheel; pinch | CMP-TOOLRAIL, MENU-VIEW | =, -, \\, Alt+=, Alt+-, Shift+↑/↓ | partial |
| INT-PINCH | Pinch to zoom keeps time under fingers | Two-touch pinch on timeline | CMP-TIMELINE | pinch | NONE |
| INT-PAN | Pan timeline | Wheel, drag scrollbar; phone: swipe | CMP-TIMELINE | none | NONE |
| INT-REVEAL-SELECTION | Bring a scrolled-away selection back (the Action bar stays pinned at the edge with Show edit for a pending edit, Show selection for other kinds) | Action bar button (floating: only while pinned; phone dock: when its anchor is drawn and Clear or Close holds the slot); palette | CMP-TIMELINE, Action bar | none (no key) | partial |
| INT-LAYERS | Toggle overlay layers | View > Layers; phone More > Layers | CMP-LEGEND | none | yes |
| INT-LAYOUT | Switch layout; resize bottom panel | View > Layout; splitter drag/keys; Restore chip | MENU-VIEW, CMP-SPLITTER, CMP-LAYOUT-CHIP | Mod+Shift+1..4 | partial (splitter yes) |
| INT-FOLLOW | Follow another person; Esc stops | Avatar > Follow | MENU-PEOPLE, BAN-FOLLOW | Esc | yes |
| INT-UNDO | Undo and redo | Rail buttons; Mod+Z; two-finger tap; toast Undo | CMP-TOOLRAIL, TOAST-MAIN | Mod+Z, Mod+Shift+Z, two-finger tap | yes |
| INT-CLIPBOARD | Copy, cut, paste | Edit shortcuts | CMP-TIMELINE | Mod+C / X / V | NONE |
| INT-IMPORT | Import audio by dialog, drop onto empty session or lane, or Replace audio | Menu > Media > Import audio…; drop files | SCR-SHELL-INGEST, MENU-MAIN, DLG-ASK-CONFIRM | Mod+I | partial |
| INT-CREATE | Create-here context menu | Right-click, F10, long-press | MENU-CREATE | F10 / ContextMenu | NONE |
| INT-TOUCH-CHOOSE | Resolve overlapping touch targets | Hold finger over several targets | POP-CHOOSER | long-press | NONE |
| INT-INSPECT-LONGPRESS | Open inspector by long-press; compact inspector detents | Long-press on touch | SHEET-INSPECTOR | long-press | partial |
| INT-PALETTE | Open command palette, search, run, remap | `/` or `?` | DLG-PALETTE | /, ? | yes |
| INT-RECORD | Create room, start, pause, resume, stop, land; marker | Record room panel | DLG-RECORD, CMP-REC-* | M (marker while panel open) | partial |
| INT-SHARE | Create and copy review or record links; stop sharing | Share dialog | DLG-SHARE | none | yes |

---

## 13. Playwright reach recipes

Run the app: `uv run --extra gui podcast gui --host 127.0.0.1 --port <p> --no-open` (see `gui/web/e2e/guiCommand.ts`), then `npm --prefix gui/web run build` once. Tests start it through `npm --prefix gui/web run test:e2e -- <spec>`. Storybook: `npm --prefix gui/web run storybook` (6006). Story ids come from the title, for example `Templates/ExportDialog` + story `Settings` = `templates-exportdialog--settings`; use `e2e-storybook/storyUrl.ts`.

**Common setup**
- **R-HOST.** `page.goto('/?project=' + encodeURIComponent('<abs>/tests/fixtures/sharecut_ux_demo/episode.sharecut'))`. The title h1 reads "<Stage> - ShareCut Studio UX demo" (for example "Edit - ShareCut Studio UX demo"), the total timecode reads `01:00.000`, tracks `reference` and `guest` appear as `.lane-row[data-track-id="reference"]`. Wait for `getByRole('button', {name:'Play', exact:true})` enabled. Fixture `tests/fixtures/aligned_dialogue/episode.sharecut` is the e2e default and has words for the transcript.
- **Viewports.** Desktop 1440x900 (`.stage-frame--desktop`), tablet 820x1024 (`.stage-frame--tablet`), phone 360x800 or 390x844 (`.stage-frame--phone`).
- **Fresh state.** Storage keys that matter: sessionStorage `sharecut.setup.notNow`, localStorage `sharecut.compactInspector` (peek, half, full), the auto-mix pref (`hooks/autoMixPref.ts`; the config sets it to off so no history entry is written).
- **Host panel tabs.** Desktop/tablet: `page.getByLabel('Editor panels').getByRole('tab', {name:'Comments'|'History'|'Impact'|'Tighten'|'Pipeline'|'Transcript', exact:true})`. Phone: `getByRole('navigation',{name:'Primary'}).getByRole('button',{name:'More',exact:true})`, press "← More" if shown, then `.mobile-more-list` button by name.
- **R-GUEST (token).** From the host page: `POST /api/shares` with `{path, role:'viewer'|'commenter'|'editor'}` returns `share.token`. Open `/r/<token>` in a new context and wait for `.daw-shell-guest` and `.guest-banner` (`e2e/shareNavigation.ts`, `e2e/ux-demo-screenshots.spec.ts`).
- **R-REC.** From the host page: `POST /api/shares/record` with `{path}` returns `room.guest.token` and `room.producer.token`. Guest/producer: `/rec/<token>?e2e=1` with an init script setting `window.__SHARECUT_E2E = true`, Chromium launch args `--use-fake-device-for-media-stream --use-fake-ui-for-media-stream` (`e2e/launchOptions.ts`, `e2e/recordRoom.ts`). Host opens the panel (see DLG-RECORD) and its dialog button names are `Create record room`, `Copy guest link`, `Start`/`Pause`/`Resume`/`Stop`, `Land`.
- **R-MENU.** `getByRole('button',{name:'Menu'})` (aria-label "Menu") opens the overflow menu; `getByRole('button',{name:'View'})` opens View (wide bar only). Menu items are `menuitem` roles with the command label (for example `Share…`).

**Per surface**

| IDs | Steps |
|---|---|
| SCR-HOME, SCR-HOME-OPEN, SCR-HOME-ERROR | Use `openHome(page)` from `e2e/home.ts`, which sets sessionStorage `sharecut.setup.notNow` (dismissSetupCard) and goes to `/?home=1`. Buttons: `Import audio`, `Record`, `Open other…`; the `ShareCut app menu` button opens the menu items `Settings`, `Connect agent`, `Help`. Open other…: in a plain browser a popover with the field `Folder of the episode`; submit a bad folder and read the inline error under the field. SCR-HOME-NEW is removed. |
| SCR-SETUP, SCR-SETUP-CHECKING, SCR-SETUP-DOWNLOAD | Mock `**/api/bootstrap/status` (rows from `e2e/modelsMock.ts`), `/api/bootstrap/run`, `/events`, `/cancel`. Use `openHome(page, { dismissSetup: false })`; the card titled `Get ShareCut ready` shows `Get ready` and `Choose…`, and More about setup > Not now hides it. Checking: hold the status route. Check error: fulfil with 500. |
| SCR-LOADING | Delay `/api/project*` or `/api/review/<t>/bootstrap`; text "Loading project…" / "Loading studio…". |
| SCR-ERROR, SCR-GUEST-LINK-INVALID, SCR-REC-INVALID | `goto('/r/not-a-token')`, `goto('/rec/not-a-token')`. |
| SCR-RECOVERY | Request a project URL not served with `Accept: text/html`; page has links "Open …" and "Choose a different project…". |
| SCR-SHELL-DESKTOP, SCR-SHELL-TABLET, SCR-SHELL-LOADING | R-HOST at the three viewports. Loading: delay the project request. |
| SCR-SHELL-INGEST | R-HOST with a project that has zero tracks (create via Home > Record, or `createEpisodeFromHome` in e2e/home.ts); it opens on Prepare. Pick Edit in the `tablist "Stages"`, then find `group "Start"` with the `Import audio` and `Record` tiles. |
| SCR-LAYOUT-* | R-HOST desktop; `View` > Layout radios (`menuitemradio` Default/Timeline/Text/Review) or ⌘/Ctrl+Shift+1..4; Restore chip `Restore`. |
| CMP-TRANSPORT, MENU-MAIN, MENU-VIEW, MENU-PEOPLE | R-HOST; `Menu`, `View`, `People in session` group; collapsed bar at tablet and phone widths. |
| CMP-TOOLRAIL | `getByLabel('Editing tools')`. |
| CMP-SAVEDOT | `.sys-save` after the title in the `banner`; saved and saving are `role=status` ("Saved", "Saving"), a failed save is `group "Save status"` with `Retry saving` and `Download a copy`. CMP-STATUSBAR is retired. |
| CMP-TIMELINE, CMP-RULER, CMP-MARKERS, CMP-CLIP | R-HOST; `.lane-row[data-track-id]`, `.clip-block`. |
| POP-JOIN | Select two adjoining clips with a join marker; click the marker (see `e2e/join-popover.spec.ts`). |
| OVL-PENDING | Project with pending edits (post `/api/document/command`, see `e2e/pendingEdit.ts`, `e2e/documentCommand.ts`). |
| MENU-CREATE | Right-click an empty lane spot or focus the timeline and press `Shift+F10`; `role=menu` named "Create at …". |
| CMP-RANGE-ACTIONS | Drag across an empty lane, or Shift-drag a clip; `region "Range actions"`. |
| CMP-TRACK-HEADERS | `getByRole('group',{name:'Tracks'})`; buttons `Open track details, <label>`, `Reorder track <label>`, mute and solo by `aria-label`. |
| CMP-TRACK-MIX, SHEET-PHONE-MIX | Phone: Edit stage, button `Mix`, dialog "Mix" (`phone.openMix` in `e2e/stageNav.ts`); on a short frame, Tools > Mix. |
| PNL-TRANSCRIPT, CMP-TURN, POP-SPEAKER, POP-WORD-EDIT, CMP-FINDREPLACE | R-HOST (aligned_dialogue for words). Wait for `[data-transcript-word]`. Speaker: button "Change speaker <name>". Fix text: click a word and press F2 or Enter, field "Fix text". Find: command `Find and replace transcript` (region "Find and replace transcript"). Phone: nav > Text. |
| CMP-WORDBAR | Select one word, region "Word timing" in the inspector (see `e2e/wordbarFlow.ts`). |
| CMP-EDITBOUNDARY, DLG-PRECISION | After a cut, boundary mark in the transcript; precision button opens dialog "Precision boundary" (see `e2e/edit-boundary-precision.spec.ts`, `e2e/boundaryFixture.ts`). |
| PNL-COMMENTS, CMP-GUEST-NAME | Tab Comments; field label per Composer; for the name step use a guest context with no stored name. |
| PNL-HISTORY, PNL-IMPACT, PNL-TIGHTEN, PNL-PIPELINE | Tab by name. Pipeline needs `/api/pipeline/config`; Tighten needs hits (see `e2e/gui-surfaces.spec.ts`, `e2e/pipeline-*.spec.ts`). |
| DLG-STEP-PARAMS | Phone: More > Pipeline > tap a step. |
| INS-* | Click the object: clip (`.clip-block`), pending region, track header, chapter marker, comment pin, word, envelope point. Tablet: `.bottom-sheet[role=dialog]`; phone: compact inspector at the remembered detent. |
| DLG-EXPORT | Menu > `Export deliverables…`; dialog name "Export deliverables". |
| DLG-BOUNCE | Menu > `Bounce…`; dialog "Bounce…". Needs a selected range for the Ready state. |
| DLG-SHARE | Menu > `Share…`; dialog name "Share" (exact). Button `Create review link`, copy buttons, `Stop sharing` (`e2e/share-dialog.spec.ts`). The Record header's End room button (INT-REC-END) ends the current room with an Undo toast. Invite's Create record links also replaces the current room, but only once it is idle, empty and saved, and with no Undo. Invite shows an End room only for an earlier room that is neither the Record stage's current room nor the newest listed, once the Record state is known. |
| DLG-MCP | Home > `ShareCut app menu` > `Connect agent`, or Menu > `Connect agent…`; dialog "Connect agent". |
| DLG-HELP | Home > `ShareCut app menu` > `Help`, or Menu > Help > `Export diagnostics…`; dialog "Help"; `Report a problem`, then button `Export`. |
| DLG-MODELS | Home > `ShareCut app menu` > `Settings`, or the Setup card `Choose…`, or command palette "Manage models…"; dialog "Models" (mock `/api/bootstrap/*`). |
| DLG-MODEL-GATE | Mock a job start that returns model_needed (`mockModelFailingJob` in `e2e/modelsMock.ts`) then start Export. |
| DLG-WHISPER | Pipeline panel > pick an uninstalled Whisper model; dialog "Download Whisper model?". |
| DLG-SPLIT | Select a single long track, Track inspector > `Split speakers…`; dialog "Split speakers". |
| DLG-PALETTE | Press `/` or `?` with focus on the page (not in a text field), or click the App header's search button (verb `palette` in `system/verbs.ts`); dialog "Commands and shortcuts", search field "Search commands". |
| DLG-ASK-CONFIRM | Remove track: select a track, press Delete, or Track inspector > Remove; dialog title "Remove the <label> track?". Touch blade: phone, Blade tool, tap lane. Bulk review: Impact > `Approve all (n)`. |
| DLG-ASK-TEXT | Menu > `Open project…` when the OS file picker is unavailable (mock `pickEpisodeProject` to `{unavailable:true}`). |
| DLG-RECORD | R-HOST; Menu > `Record room…`; dialog "Record room". |
| SCR-PHONE-TIMELINE, SCR-PHONE-TEXT | R-HOST at 390x844 with touch; stage tab Edit, then `group "Edit surface"` button `Timeline` or `Script` (`phone.showTimeline` and `phone.showText` in `e2e/stageNav.ts`; `openPhoneTimeline` in `e2e/phoneTimeline.ts` also waits for `.timeline-scroll .track-headers:not([aria-busy=true])`). On a short frame the switch is in the Tools sheet (`openToolsIfFolded` in `e2e/stageNav.ts`). SCR-PHONE-LISTEN and SCR-PHONE-MORE are retired: `phone.showListen` goes to Review and `phone.openMore` opens the Project menu. |
| SCR-GUEST-* | R-GUEST for each role at 1440x900 and 390x844. Offline: block `**/api/review/**` after a first load so the cached snapshot path runs (`e2e/offlineQueue.ts`, `e2e/networkOutage.ts`). Version notice: bump the project from the host while the guest is open. |
| BAN-FOLLOW | Two pages (host + guest); click the other person's avatar in `group "People in session"`; see `e2e/presence-follow.spec.ts`. |
| SCR-REC-* | R-REC. Guest: heading "Join the recording"; buttons `Allow microphone`, checkbox "I am wearing headphones", `Accept`, `Decline`. Producer: heading "Producer (not recorded)". Declined: click `Decline` after the host starts. Full: open more guests than the room cap. Access ended: host ends access or closes invite. In-room: host clicks `Start`. |
| TOAST-MAIN | Do any edit (for example nudge a fade) and read the toast; Undo button inside. |
| BAN-LOADFAIL | Fail `/api/transcript` or `/api/history` once. |
| BAN-HOME-SCREEN-HINT | Home with a touch context whose init script sets `navigator.standalone` to false and `sharecut.homeVisits` to 1 in localStorage (see `e2e/home-loading-shape.spec.ts`); card text "then Add to Home Screen.", button "Dismiss: Add to Home Screen hint". |

---

## 14. Coverage table

| Surface | Story | Notes |
|---|---|---|
| SCR-HOME, SCR-HOME-NEW, SCR-HOME-OPEN, SCR-HOME-ERROR | yes | `Stages/Home/Home` and `Stages/Home/OpenOther`; SCR-HOME-NEW is removed |
| SCR-SETUP, -CHECKING, -DOWNLOAD | yes | `Stages/Home/SetupCard` |
| SCR-LOADING, SCR-ERROR, SCR-COVER | yes | |
| SCR-RECOVERY | no | Server HTML |
| SCR-SHELL-DESKTOP, -TABLET, -LOADING, -INGEST | partial | `Stages/Edit/Frame` mounts the real header, Stage bar and Player around a placeholder stage body; `Stages/Edit/Workspace` (`stage/edit/EditWorkspace.stories.tsx`) mounts the real frame around the Edit body (Desktop, TabletStacked, PhoneTimeline, PhoneScript and more); `Stages/Frame/Loading` and `Stages/Edit/EmptyProject` cover the loading and empty bodies |
| SCR-LAYOUT-TIMELINE/TEXT/REVIEW | no | Splitter story only |
| CMP-TRANSPORT | partial | CMP-TRANSPORT is retired; its successor is storied in `System/Player` |
| MENU-MAIN | partial | Menu atom only |
| MENU-VIEW | partial | Legend only |
| MENU-PEOPLE | yes | |
| CMP-LAYOUT-CHIP, CMP-DRAWER-HANDLE, CMP-TABS | no | CMP-TABS is removed |
| CMP-TOOLRAIL, CMP-SPLITTER, CMP-STATUSBAR, CMP-SAVEDOT, CMP-PIPELINE-CHIP | yes | |
| CMP-TIMELINE | partial | Only parts; no full canvas |
| CMP-RULER, CMP-MARKERS, CMP-CLIP, POP-JOIN, OVL-PENDING, -APPLIED, -EDITMARKERS, -STALE, -PRESENCE, -ENVELOPE, -BLEED, -RANGE, -COMMENT-BUBBLE | yes | |
| OVL-PROSODY, OVL-RECORDING | no | |
| CMP-RANGE-ACTIONS, MENU-CREATE, POP-CHOOSER, CMP-SOLO-CHIP | no | |
| CMP-TRACK-HEADERS (header, fader, mix) | yes | Meter and column wrapper no |
| PNL-TRANSCRIPT | partial | Turn, ghost chips, boundary mark only |
| POP-WORD-EDIT, POP-SPEAKER, CMP-FINDREPLACE, CMP-WORDBAR, CMP-WORDRANGE, CMP-VOCAB | no | |
| DLG-PRECISION | no | |
| PNL-COMMENTS | partial | Card and compose; panel and name step no |
| PNL-HISTORY, PNL-IMPACT, PNL-TIGHTEN, PNL-PIPELINE, DLG-STEP-PARAMS | no | All store-bound; no View split |
| INS-CLIP | yes | Multi-select no |
| INS-ENVELOPE, INS-BLEED | yes | |
| INS-EMPTY, INS-PENDING, INS-APPLIED, INS-TRACK, INS-CHAPTER, INS-SOCIAL, INS-COMMENT, INS-WORD, INS-RANGE | no | |
| SHEET-INSPECTOR, CMP-SEEK-FOOTER | yes | |
| INS-PEEK | yes | Phone Action dock: `System/ActionBar` PhoneDock, PhoneDockClip, PhoneDockWords, PhoneDockSuggestion and PhoneDockPlayhead |
| DLG-EXPORT, DLG-BOUNCE, DLG-SHARE, DLG-MCP, DLG-SPLIT, DLG-PALETTE, DLG-ASK-CONFIRM, DLG-ASK-TEXT | yes | |
| DLG-HELP, DLG-WHISPER, DLG-RECORD | no | |
| DLG-MODELS | yes | `Stages/Settings/ModelsSheet` |
| DLG-MODEL-GATE | partial | Embedded in Export/Split stories only |
| SCR-PHONE-LISTEN, SCR-PHONE-MORE, SCR-PHONE-MORE-PANEL | n/a | Retired in #2292 |
| SCR-PHONE-TIMELINE, SCR-PHONE-TEXT | yes | `Stages/Edit/Workspace` PhoneTimeline and PhoneScript; `Stages/Edit/Frame` PhoneTabs |
| SHEET-PHONE-MIX | yes | |
| BAN-HOME-SCREEN-HINT | yes | `Stages/Home/Home` PhoneInstallHint |
| SCR-GUEST-VIEWER/COMMENTER/EDITOR/MOBILE | partial | Shell chrome and role toggles only; no role banner story |
| SCR-GUEST-LINK-INVALID | yes | ErrorScreen |
| SCR-GUEST-OFFLINE, BAN-GUEST-ATTENTION, BAN-FOLLOW | yes | |
| BAN-GUEST-ROLE, BAN-GUEST-VERSION, CMP-GUEST-NAME, CMP-GUEST-COMMENT | partial | Compose yes; others no |
| SCR-REC-LOADING, -INVALID, -FULL, -DECLINED, -LOBBY-*, -ROOM-*, CMP-REC-DEVICE/CONSENT/ROOMTONE/INDICATOR/ROSTER/LIVECOMMENTS/UPLOAD/CLIPPING/HOSTROSTER | yes | |
| SCR-REC-ACCESS-ENDED, CMP-REC-STOP, CHIP-REC-TRANSPORT | no | |
| CMP-REC-NOTICES | partial | |
| TOAST-MAIN | partial | Toast yes, dock no |
| EMPTY-STATES, CMP-INLINE-ERROR, CMP-INLINE-CONFIRM | yes | |
| BAN-LOADFAIL, STAT-LIVE, CMP-RAIL-PEEK | no | |
| CMP-TUNNEL, CMP-PRESENCE-STATUS | yes | |

Tally of the 154 non-interaction items, the 2026-10-25 counts adjusted for the section 14 rows #5205 changed: 79 yes, 24 partial, 48 none/no, 3 n/a (retired in #2292). Interactions: 18 yes (frozen states), 15 partial, 13 none.

---

## 15. Prioritized gaps (screens and modals first)

1. **SCR-HOME and SCR-HOME-OPEN**: done. `HomeView` takes props; stories are `Stages/Home/Home` and `Stages/Home/OpenOther`.
2. **SCR-SETUP**: done. The wizard became the Setup card; stories are `Stages/Home/SetupCard`.
3. **DLG-MODELS** and **DLG-MODEL-GATE** (own stories for Ask, Downloading, Failed, Ready). Both already use props-driven `ModelNeedRow`; split the `useModels` read from the render.
4. **DLG-HELP**. Stories: Empty, BundleCreated, Consent, Submitting, Queued, Published, Failed, NoRelay. Move the api calls into an adapter.
5. **DLG-RECORD (host Record room panel)**. Largest host-side surface with no story; compose the existing record parts (RecIndicator, Roster, HostUploadRoster, LiveComments, UploadStatus, RoomToneCapture) into a `RecordPanelView`: NoRoom, Checking, Lobby, Recording, Paused, Stopped, Landing.
6. **SCR-SHELL-DESKTOP, -TABLET with the Edit body.** Done: `Stages/Edit/Workspace` mounts the real frame around the Edit body against a hydrated episode (Desktop, TabletStacked, PhoneTimeline, PhoneScript and more).
7. **PNL-TRANSCRIPT** (the main host surface). Hydrate store with `aligned_dialogue`-like fixture. Stories: Navigate, Fix text, Select with range (drag, Shift-click or long-press), Ignored restore chip, Find and replace open, Low confidence stepping, Empty or loading, Phone.
8. **DLG-PRECISION**. Stories: Loading, Editing, Saving, Queued, Error, Guest-hidden.
9. **INS-PENDING** (core review action) and **INS-TRACK**, **INS-WORD**, **INS-COMMENT**, **INS-APPLIED**, **INS-CHAPTER**, **INS-SOCIAL**, **INS-EMPTY**. All need store hydration only.
10. **PNL-IMPACT, PNL-TIGHTEN, PNL-HISTORY, PNL-COMMENTS** as full panels (each has empty, populated, busy, error, guest variants; Comments has the guest name step).
11. **PNL-PIPELINE and DLG-STEP-PARAMS, DLG-WHISPER**. Largest panel (1435 lines); needs a pipeline-config fixture and a split.
12. **SCR-PHONE-MORE and SCR-PHONE-LISTEN bodies**: retired in #2292 (the stage shell has no More hub or Listen mode); nothing to story.
13. **MENU-MAIN and MENU-VIEW as real menus.** Story with Menu open for host, guest, collapsed (tablet/phone) and menu-only (Listen).
14. **MENU-CREATE, POP-CHOOSER, CMP-RANGE-ACTIONS** (touch-first, core editing) with phone frames.
15. **SCR-GUEST role banners and GuestVersionNotice, LoadFailureBanner, BAN-GUEST-ROLE**: one story file `Templates/GuestBanners` covering Viewer, Commenter, Editor, version notice, load failure.
16. **POP-WORD-EDIT, POP-SPEAKER, CMP-FINDREPLACE, CMP-WORDBAR**: prop-only components; quick wins.
17. **SCR-REC-ACCESS-ENDED, CMP-REC-STOP, CHIP-REC-TRANSPORT, CMP-REC-NOTICES** (small).
18. **SCR-LAYOUT-* modes and CMP-DRAWER-HANDLE, CMP-LAYOUT-CHIP**: add three StudioShellView stories for Timeline/Text/Review layouts.
19. **TOAST dock** over a sheet and over the tool rail (phone and tablet).
20. **Interactions with no frozen-state story**: INT-RANGE, INT-WORD-*, INT-TIGHTEN, INT-CREATE, INT-TOUCH-CHOOSE, INT-PINCH, INT-CLIPBOARD. Prefer Playwright captures for these.

---

## Doc drift (prose vs code)

- `ux/pages/screen-inventory.md` lists Share, Connect agent and Help as the host dialogs; code also has Models, Model gate, Whisper picker, Split speakers, Export, Bounce, Precision boundary, Record room, Gestures, Commands and shortcuts, Step parameters, and Ask (confirm and text).
- `docs/design-system.md` says the live `TransportBar`, full Listen and More bodies, connected panels and full DAW page remain outside Storybook. This inventory confirms it: every full panel (Transcript, Comments, History, Impact, Tighten, Pipeline) has no story, and 11 of the 14 inspector rows have none.
- "Manage models…" has no menu item; it exists as a command (palette) and, on Home, through the ShareCut app menu > Settings.
