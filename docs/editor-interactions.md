# Editor interaction inventory

The Clip inspector's Start Scrub field and Move to track toggles share the move
geometry and command with dragging. A drag or a field edit previews on the
timeline without changing the project; committing checks the captured project,
epoch, selection, permission and edit basis inside the mutation queue. Escape
and a no-op leave History unchanged. The server concurrency policy is unchanged.

`non-drag-placement.spec.ts` is the focused browser proof for the Start Scrub
field: Escape saves nothing and a typed time saves one placement. Panel tests
cover the measured ceiling, oversized preferences, and passive banner and
root-font changes without a window resize. The paired shell, role, theme,
motion, short height and large-text cells are specified tests, not claimed
acceptance results.
Arbitrary exact timestamp seek remains a separate precision gap.

This inventory separates navigation, local drafts and browser preferences from
saved episode edits. A selected range, ruler seek, zoom or panel resize does not
create document History. A changed episode gesture saves through the existing
document command and workspace mutation; one Undo restores that logical change.
History snapshot counts are not logical action counts. On a review link an
Editor's Undo and Redo move only the Editor's own step; the controls and keys
read one answer ([history.md](history.md#whose-step-a-guest-can-move)).

The checks below name executable coverage. A test file is not a claim that every
input, interruption or device combination passed. The interaction campaign uses
literal intermediate geometry, reversal and bounds, unchanged saved state during
preview, changed release, no-op, cancellation and a subsequent gesture. Runtime
reports must distinguish the measured cells from unsupported or unrun cells.

## Fourteen interaction families

All browser paths in this table are under `gui/web/e2e`. Touch payloads dispatched
by a test are synthetic, even when the browser viewport resembles a phone.

| Family | Pointer behavior and alternative | State and executable checks |
| --- | --- | --- |
| Clip body move | Drag an off-center grab; click selects and modifier click extends selection. Shift drag selects a range instead. The Clip inspector offers a Start Scrub field and a Track row of toggles: a drag on Start previews the move on the timeline and a release or Enter saves it, and a track toggle moves the clip there at the same time. There is no Apply or Cancel. | Local in-place preview or destination-lane ghost before `MoveClips`; Escape cancels from the existing focus without changing selection timing. Owner cancellation/capture loss, focused-owner blur and unmount discard the preview; later held input is inert. One changed release and Undo. `ClipBlock.test.tsx` and `edit/clipMove.test.ts` cover the owner and geometry. `inventory-audit.spec.ts` uses a separated-clip fixture for native first-drag, reversal, cancellation, saved geometry and Undo. |
| Roll seam | Drag the seam between adjacent clips. Click selects it. | Preview moves the paired boundary within legal source limits. `transitions-acceptance.spec.ts` checks saved paired bounds and Undo. |
| Ruler position | Click or tap seeks; double-click fits. Focused Left/Right steps major ticks; Home/End reaches session endpoints. Ordinary desktop ruler dragging is not continuous scrubbing. Phone scroll moves the time by what it moves the content: the playhead keeps its place in the view (time 0 beside the headers on load, the center once playback passes it). A scroll seeks like any seek: it ends a comment clip's stop bound, and playback keeps running from the new time. | Navigation only. `arrange-chrome.spec.ts`, `pinned-ruler.spec.ts` and `sharecut.mobile.spec.ts` check endpoints, fit, pinning and phone position. An atomic seek has no pointer-preview cancellation transaction. Handled ruler arrows and Home/End stay local rather than also invoking global navigation; global Escape remains available. `ruler-recovery.spec.ts` checks the current endpoint and fit paths. `useFixedPlayheadScroll.test.tsx` checks that a scroll clears the bound. |
| Alt-click Split | Alt held over the timeline lanes shows a 2 px guide (1 px ring) on the lanes the split will cut (the targeted tracks, else the dialogue tracks, the same set Mod+K cuts); Alt-click runs `edit.bladeCut` at that time. A plain click never splits, a click on a control inside a lane is left alone, an Alt press dragged past the 5 px move threshold is a drag and never a split, and the ruler stays a seek (#2294). | Mouse only. Releasing Alt, a window blur or a hidden tab clears the guide; a viewer who cannot suggest edits gets neither guide nor crosshair; a refused or failed split (including a gap with no clip) is announced as an error. Under forced colors the guide paints as a 2 px border. The Alt key is Option on macOS. Some Linux window managers, Windows and ChromeOS shells can take Alt-click before the page sees it, and on Windows an AltGr click reports Alt as well, so it can also split. The permission gate is that of `edit.bladeCut`, which splits at once on every shell (Undo is on the toast). `TimelineView.test.tsx` (Alt-click Split) and `stage-shell.spec.ts` cover it. The ruler comment anchor (comment mode) was removed in #2294. The two new edges get only the linear micro fade; the clip's own fades stay on its outer edges (#3699). |
| Timeline range | Empty-lane mouse drag, Shift clip drag or the phone/tablet Select range rail. The Range inspector's In, Out and Length Scrub fields and Scope track toggles are the alternative. | Local exact occurrence target until Cut/Mute/Comment/Export. `contextual-range.spec.ts` checks repeated occurrences, one Undo and guest proposal policy. A draft in progress is discarded, restoring the previous selection, on window blur, a hidden document, pagehide or lost pointer capture (`useRangeGesture.test.tsx`). Its dispatched phone range events are synthetic. An applied Cut puts the range on the session clipboard with the server's range-edge rule: a range end inside a clip is a new edge and gets only the linear split micro fade (`SPLIT_MICRO_FADE_MS`, clamped to the piece) and a fade join, never the clip's far-edge fade; Copy keeps each clip's own fades (`selectionClipboard.ts` `extractClipsInRange`, `clipboard.test.ts`, `rangeActions.test.ts`). |
| Transcript passage | A pointer sweep or a Shift-click extension selects a passage in the Script. Selection maps surviving words and pauses through clip placements. | Local range until an explicit action. Repeated placements require choosing the intended occurrence. `contextual-range.spec.ts` checks resulting range operations; `inventory-audit.spec.ts` checks native passage sweep and Shift-click endpoints without writes; `ScriptHost.test.tsx` checks passage selection. |
| Clip trim | Drag the thin edge strip with existing waveform magnets and source/neighbor limits. Focused arrows move 10 ms, Shift 100 ms; exact timing controls remain available. | Draft then one saved boundary. `fade-curves.spec.ts` and `ClipBlock.test.tsx` check pointer/keyboard geometry, cancellation, no-op and durable values. Window blur, a hidden document or pagehide mid-pointer-drag discards the draft; a held arrow preview is unaffected (`useClipEdgeHandles.interrupt.test.tsx`). Hidden snap ticks do not disable the existing magnet. |
| Fade and coupled crossfade | Drag the corner or coupled endpoint. Focused fade arrows move 1 ms, Shift 10 ms; numeric inspector controls supply precise values. | Preview respects the clip length and the opposite edge; no join fade limit applies to a fade set by hand. `fade-curves.spec.ts`, `crossfade-length.spec.ts` and `transitions-acceptance.spec.ts` check persistence, Undo and competing gesture blocking during acknowledgement. |
| Existing volume envelope | Drag an existing point. Enter selects an idle point (Space plays); the Inspector's Time and Level fields are the exact alternative. Arrow keys do not provide point editing and may retain global playhead navigation. | Owned preview, for the host and Editor links (other links view envelopes only); Escape, blur and owner interruption cancel, foreign pointer events are ignored. `envelope-recovery.spec.ts` uses native mouse owners and explicitly synthetic foreign events. Points are created from the create menu's **Add volume point** (long press, right click or Shift+F10 on the lane) while the volume envelope is shown. |
| Pending region and chapter/social marker | Pending bodies select; only eligible outer start/end handles drag. There is no whole pending-span drag transaction. Drag a chapter, or a social clip by its brackets (a bracket edge moves one bound); a selected marker nudges 0.1 s (Shift 1 s) with the arrows. Existing inspector numeric bounds supply exact edits; dense touch pending regions use Inspect, then the timing fields. | Pending drafts save through `UpdatePendingEdit`; review/apply remains separate. Chapter/social changes use their existing commands. Their owning marker restores its preview on Escape, cancellation/capture loss, blur or unmount; project switches end the old marker lifetime even when values match. Other pointer events are ignored. `transitions-acceptance.spec.ts`, `pending-edge-controls.spec.ts` and `MarkerLane.test.tsx` cover distinct paths; `inventory-audit.spec.ts` checks native chapter/social body preview, Escape, release, exact saved values and Undo in the representative fixture. |
| Script cut pill | Drag either edge of a cut's pill in the Script to roll the seam when its clips abut (80 px a second, Alt for 1 ms a pixel); a readout chip shows the roll in ms. Alt with Left or Right rolls 1 ms. A press that never moves selects the seam. | The pill holds one drag, so a second finger is ignored; Escape or a lost pointer drops it. One saved `RollClipJoin` on release, within the room the clips leave. `Seam.test.tsx` covers the drag and `edit-boundary-archive.spec.ts` the saved roll, restored words and Undo. There is no precision dialog; the Seam inspector's Offset field is the exact alternative. The pill refuses a drag while another seam save is in flight, and a roll saved from either surface replays Hear across when that seam's sheet is open. |
| Script pane width | The Script divider (`role="separator"`, "Resize Script"): drag; arrows (1 rem), Shift arrows (4 rem), Home/End (smallest, largest), Enter or double-click resets. **T** hides or shows Script. Phone inspectors use Expand/Collapse. | Browser preference only. Keyboard, drag clamps and accessible values use `SCRIPT_WIDTH_MIN_REM` and `SCRIPT_WIDTH_MAX_REM`. The Shorter/Taller/Reset buttons, the bottom splitter and its rail collapse were removed in #2292, with `splitter-recovery.spec.ts`; `ScriptDivider.test.tsx` covers the keyboard and pointer paths. |
| Zoom, pinch and scroll | Persistent zoom controls and Fit; Ctrl/Meta wheel and two-touch pinch at their anchor. Ordinary wheel scrolls. Safari gesture routing is a separate path. Pinch and pointer zoom move the playhead to the time under the line and keep an audition's stop bound. | Navigation only. `waveform.spec.ts`, `timelineZoomGestures.test.ts` and `applyAnchoredZoom.test.ts` check deep geometry and anchoring. `useFixedPlayheadScroll.test.tsx` checks that a zoom keeps the bound. Synthetic contact tests do not establish physical trackpad or touch delivery. |
| Word timing resize | The word Inspector's waveform start and end handles and its Start and End Scrub fields, with Hear. Escape during a drag cancels. | Owned local draft that saves one `SetTranscriptWordTiming` on release or when a field commits; there is no Apply or Cancel. `transcript-wordbar.spec.ts` checks real source timing, reload and Undo. |

Build the frontend, then run the focused browser files through the existing
wrapper with zero retries. The wrapper owns a disposable project, port and server.
Use separate output directories when retaining baseline failures and corrected
runs. Do not run concurrent browsers against one mutable fixture.

```bash
npm --prefix gui/web run build
npm --prefix gui/web run test:e2e -- envelope-recovery.spec.ts arrange-chrome.spec.ts pinned-ruler.spec.ts \
  fade-curves.spec.ts crossfade-length.spec.ts transitions-acceptance.spec.ts \
  contextual-range.spec.ts edit-boundary-archive.spec.ts \
  transcript-wordbar.spec.ts transcript-wordbar-interrupt.spec.ts \
  pending-edge-controls.spec.ts --retries=0
VITE_SHARECUT_E2E=1 npm --prefix gui/web run build
npm --prefix gui/web run test:e2e -- waveform.spec.ts \
  --grep 'host zooms to near-sample detail' --retries=0
```

The waveform diagnostic spec requires the explicit E2E build above; production
builds remove its tile-mode counter. Keep its instrumented result separate from
the production-built interaction checks.

`inventory-audit.spec.ts` supplies the native clip-body, passage and marker
fixture, including a separate fractional-scale marker rollback. Start with `--grep desktop-light` to verify preparation, then expand
the responsive profiles serially. Retain its real
input/hit-test preparation and observations with the campaign results. Unrun
interruption cells remain gaps; aggregate success does not invent those cells.

`navigation-policy.spec.ts` checks trusted ruler and fixed-anchor wheel input,
focused Find-input refusal, and host/view-only existing-point inspection. The
minimum-scale observation is the rendered clip floor; it does not measure the
underlying zoom minimum. In the representative tablet fixture, the Inspector
covered the selected pending edge; its inventory row checks Source end
with Alt held (snap to silence off) and exact Undo. That
row does not claim native edge preview on tablet.
`clip-marker-lifecycle.spec.ts`,
`range-passage-lifecycle.spec.ts`, `edge-envelope-lifecycle.spec.ts` and
`wordbar-delivery-lifecycle.spec.ts` retain per-family interruption and delivery
evidence. Capture release is scripted and pointercancel is explicitly synthetic.
Public layer hiding uses a normal focus departure before the menu, so its result
checks a composite blur/unmount route rather than isolated unmount. Chapter click
selection and its seek remain available after a canceled drag; preview restoration
is measured before release and durable state remains unchanged afterward.
The previous-range replacement check starts in exposed clip body: an offset
inside the existing painted range hit its overlay in the browser audit and did
not admit the replacement drag. Escape (which first drops an armed range draft, then closes an open Inspector, then clears the selection) and numeric range controls remain
available; the test does not change that overlay hit policy.

Opening the Inspector (Inspect, not a selection alone) can change fitted timeline geometry.
The native recovery check starts without preselection or forced clip focus, records
that settled layout before moving, and compares cancellation to that origin.

## Recovery and permission evidence

A mutation check records the outgoing command, response, saved project and history
before preview, during preview, after changed release and after Undo. Cancellation
and no-op must send no mutation. A delayed response, refusal and queued transport
failure are different outcomes. A queue entry is not a server acknowledgement;
replay must retain command identity and avoid a second history action.

Use the existing crossfade acknowledgement case in
`transitions-acceptance.spec.ts` and queued host comment in
`sharecut.smoke.spec.ts` for their actual policies. Their evidence does not prove
every other gesture's rejection path. The host, an Editor, a Commenter and a
Viewer have different action permissions. `contextual-range.spec.ts`
checks proposed ranges and forbidden host approval. An Editor edits envelopes
(`SetEnvelope`); the Wordbar opens only on a hydrated host project, and guest
navigation does not grant it.

The representative cloud matrix uses desktop 1440×900, tablet 820×1024 and
phone 390×844 in light/dark, with sampled reduced motion and fit/deep zoom.
The Script divider is absent on phone; test the shipped sheet grip.
A mouse at phone width is a mouse test. Record trusted contacts separately from
synthetic foreign-pointer rejection and DOM-dispatched touch.

## Precision, audition and limits

The current proximity magnet is 8 px and is independent of snap-tick visibility.
Keyboard trim/fade steps and exact numeric fields remain the fine-adjustment
alternatives. Do not infer a new snap engine or modifier from this audit.

The Clip inspector exposes Seek join / Play across join as a row under More.
Retained join-audition evidence checks Listen current → Listen proposed →
Listen current through the existing audio routes and playing state without saving
that proposal. The join footer is source-verified here; this checkpoint does not
claim a new native Play across join run. Cloud route and playing-state checks do
not establish splice audio quality or physical hearing. No new A/B player is
introduced.

The currently measured separator pointer strip is 10 px high. Keyboard resizing
is available, but physical touch comfort remains unverified; this change does
not enlarge or redesign that target.

Physical iOS/Android, stylus, actual Mac trackpad, native Safari gestures,
VoiceOver/TalkBack and OS interception remain manual validation. The protected Mac
work and #775/#945 audition work are outside this change. Envelope creation #950
is a separate task. Touch-gesture and sheet-drag research is tracked separately
in #951; this inventory does not add those gestures. No telemetry or user study
is added.

## Bounded interaction acceptance checkpoint (2026-10-04)

The original acceptance uses representative behavior and an explicit unverified
inventory, not every controller × input × profile × interruption combination.
Retained evidence contains 108 distinct production-built browser cases; the
instrumented waveform diagnostic remains separate. Stronger assertion reruns do
not add unique cases. The continuation first run passed 12 cases and retained two
range failures. Its corrected two-case range follow-up passed live-target
multilane reversal and exact numeric Mute/accepted Undo. The initial failures
remain evidence: Range actions reflow required fresh lane coordinates, and the
committed full clip rows were compared by stable ID without weakening field
equality or treating changed array order as an edit defect.

The selected-pair diagnostic retained its initial preview precision failure.
With a CSS-pixel preview check, both clips previewed and reversed, then one
accepted `MoveClips` saved both requested full rows with their 20-second spacing
and one history operation. The exact 7/27-second persistence assertion remained
failed: the outgoing command contained tiny fractional offsets from those
times, whose source was not established. Group-specific Undo was not reached. This disproves selection collapse
on the observed path without certifying that whole test. The changed ruler
comment controller's allowed/refused guest pair passed actual bootstrap
capabilities, native submission/full saved row, host Undo, and viewer refusal. `ruler-recovery.spec.ts` and
`edge-keyboard-recovery.spec.ts` retain the current changed-controller behavior
checks; a prepared test is not a runtime PASS.

Actual inventory runs covered desktop 1440×900, tablet 820×1024 and phone 390×844
in both themes: light with normal motion and dark with reduced motion. The
splitter desktop run (before the splitter was removed in #2292) used 1440×1024. Some phone clip preparation used public zoom
controls for a legal body target; those cases are not fit-zoom claims. The tablet
pending case used Source end/Apply timing/Undo because the Inspector covered its
edge. A mouse at phone width remains a mouse result.

Native mouse ownership is distinct from scripted capture release followed by
trusted native loss delivery, explicitly synthetic `pointercancel` or foreign
pointer events, and public layer/page departure combining blur and unmount. None
is an OS-interception or isolated-unmount certification. Trusted CDP two-contact
boundary input is cloud touch evidence, not a physical-device result.

Extra unique bounds, scrolling, touch, interruption and permission combinations
remain explicitly unverified where no actual test asserted them. Shared source
and controller units explain applicability, not a runtime PASS for every row.
Physical devices, assistive technology and heard splice quality remain manual
gaps. #950 envelope creation/discovery and #951 touch-first work are separately
sequenced follow-ups.

## #1034 automated reconciliation

This follow-up preserves the earlier #878 failure and the representative
matrix. New checks are scoped to the combinations in each row.

| Earlier gap | Automated evidence and limits |
| --- | --- |
| Selected pair exact saved placement and Undo | The desktop light `inventory-audit.spec.ts` case uses real Chromium mouse input. Both selected clips preview forward and reverse together, without a write. Stopping short of the snap target saves the complete clip list with only the selected starts changed from 3/23 s to exactly 7/27 s, in one `MoveClips`. One keyboard Undo restores the original list. Exact group placement here uses snapping. A free drag preserves the pointer-derived offset at the current zoom and can land between whole seconds. For an exact single-clip start without a snap target, type the time in the Clip inspector's Start field. The earlier unsnapped fractional result remains in the record. This does not verify exact touch placement. |
| Extra pointers and gesture intersections | `touch-chooser.spec.ts` checks that a second CDP contact before the hold threshold does not open a chooser. `ClipBlock.test.tsx`, `useRangeGesture.test.tsx`, and `ScrubField.test.tsx` cover specific second-pointer ownership or late-release cases for clip move, trim, fade, range and Mix. These unit checks are not additional browser input sessions. |
| Mix cancel and rejected delivery | `phone-mix.spec.ts` covers guest permission differences, Escape before release, and rejected host saves across the light and dark phone viewports. Both interruption and rejection restore visible and accessible fader values and retain persisted Mix and History before a fresh save and Undo. `ScrubField.test.tsx` covers Escape followed by a fresh drag and the additional synthetic page lifecycle cases. |
| Rotation, backgrounding and release | `touch-rotation-drags.spec.ts` covers both shell layouts for rotation, and the retained shell for synthetic blur, page hide and tab hide during fade, direct trim, jog trim and envelope drags. `touch-chooser.spec.ts` covers page and tab hide before and after latching, including the late release and fresh-gesture control. `touch-move-rotation.spec.ts` covers moving a clip during rotation. |
| Other owners and responsive or permission profiles | The interaction-family table retains the original role, input and profile samples for range, markers, ruler, envelope, Script, timeline and word timing. The [touch decision record](touch-editor-decisions.md#automated-interruption-and-placement-follow-up-1034) distinguishes each browser or unit follow-up. No exhaustive controller-by-profile matrix is claimed. |

Physical device and operating-system interruptions, assistive technology,
comparative task efficiency, and heard splice quality are outside this
automated evidence. Their tracking stays with the existing device, comparison,
and audition records.

## Bounded #951 sheet decision

The #951 touch-editor decision record is [touch-editor-decisions.md](touch-editor-decisions.md).
This follow-up removes the inert BottomSheet grip while keeping its existing
Expand/Collapse and Close controls. It does not add sheet drag handling or change
the bounded #878 counts, cases, or claims above. Physical device checks remain
pending #301, and named-device profiling remains with #879.

## Automatic reduction inspection

The Clip inspector's **Auto reduction** row offers a per-clip **Auto reduction** switch (for the host and editor share links; "On"/"Off" text on a view-only link) and **Show regions** (on the host), which keeps the Clip inspector open while revealing or hiding that clip's timeline reduction bands; clicking one of those bands opens **Automatic reduction** for the current occurrence, and leaving the clip or closing the Inspector hides those bands.
A selected region uses the same inspector body on desktop and the phone sheet.
The timeline band uses a compact selector in the lane’s lower gutter. Its visual
wash lets pointer input through to the clip. The full-size inspector list and
keyboard button remain available for narrow regions. The selector is an
activation target registered in the central input contract. It does not start a clip drag or a second touch recognizer. Nearby clip
handles retain the existing touch selection grammar and cancellation behavior.

While a band is being inspected the clip is not selected, so its trim handles
are click-through. A held touch at the selector's edge beside a trim handle
therefore selects that band and opens no chooser. A held press at the
selector where a band starts at a join lists the Roll and the band. In that
fixture the selector and the comment pin are farther apart than
`TOUCH_HIT_RADIUS_PX`, so a held press on the pin lists the Join and the comment, not the band.

Selecting a reduction cancels a local clip placement preview first.
Reduction selection and its inspection target stay local to this tab. Canceling
a touch selection restores the prior selection. A stale inspection or a clip
placement preview does not display actionable bands at obsolete geometry.
Refresh clears the selected region and requires an explicit selection again.
