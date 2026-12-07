/**
 * ShareCut Studio keybinding catalog (keys → command ids).
 *
 * Character-key shortcuts (letters, digits, Space) are WCAG 2.1.4 sensitive:
 * handlers must scope them via command when-clauses, or later offer disable/remap.
 * Arrow keys are not character keys under that criterion.
 *
 * Mod+chords (e.g. history undo) are an OS-aware exception to bare-key tool keys.
 *
 * Cheatsheet UI can render {@link keymapByCategory}. Dispatch goes through
 * commands/execute: never scatter key strings in handlers.
 */

import type { ContextPredicateId } from "../commands/types";
import { isApplePlatform } from "../utils/platform";
import { getKeymapOverride } from "./remaps";
import { hasCommandModifier } from "./typing";

/** Keymap categories in display order (in-app palette tabs and generated cheatsheets); `KeymapCategory` and `keymapByCategory()` derive from it. */
export const KEYMAP_CATEGORY_ORDER = [
  "transport",
  "navigation",
  "history",
  "edit",
  "view",
  "ui",
  "presence",
] as const;

export type KeymapCategory = (typeof KEYMAP_CATEGORY_ORDER)[number];

export type KeymapCommand = {
  id: string;
  category: KeymapCategory;
  label: string;
  /** Display / match keys (e.g. "V", "ArrowLeft", " "). */
  keys: string[];
  /** When true (default), ignore if meta/ctrl/alt held. */
  bareKey?: boolean;
  /** When true, require meta or ctrl (Mod+key chords). */
  requireMod?: boolean;
  /**
   * When true, require Alt/Option without Mod (Alt+key chords). On Apple
   * platforms, when `e.key` is not a printable ASCII character, also matches
   * the key derived from the physical `e.code` (letters, digits, punctuation),
   * since macOS Option rewrites `e.key` (Option+= types "≠").
   */
  requireAlt?: boolean;
  /** true = Shift required; false = Shift excluded; omit = Shift optional. */
  requireShift?: boolean;
  /**
   * With requireShift: Shift is part of the default key only (it frees the bare
   * key for another verb). A remap replaces the whole chord, so a key the user
   * chose keeps working without Shift.
   */
  shiftOnDefaultKey?: boolean;
  /**
   * The character the default key types with Shift held on a US layout (">" for
   * Shift+.). The default chord matches that glyph, not the bare key's character,
   * so a layout that types "." with Shift (AZERTY) keeps "." for the bare-key row.
   * A layout whose Shift+key types some other symbol matches by the physical
   * `e.code` only when no other row claims the event (see `shiftedGlyphFallback`).
   */
  shiftedGlyph?: string;
  /** Keys in `keys` that need Shift held (Shift+F10); the others match with or without. */
  shiftKeys?: string[];
  /** A toggle a held key must not flip back and forth (M saves the mix mute). */
  noRepeat?: boolean;
  /** The command runs after the key is held this long; a shorter press does nothing. */
  holdMs?: number;
  /**
   * The command runs with `{ on: true }` as the key goes down and `{ on: false }`
   * when it comes up, the window blurs, the tab hides or an overlay opens.
   */
  release?: boolean;
  /** Keyboard when-clause: must match command catalog when for that id. */
  when: ContextPredicateId;
  notes?: string;
  /**
   * Documents a shared key with another command's shortcut (different
   * modifier or when-clause keeps them from firing together). Surfaced as a
   * per-row note in the command palette and appended to the cheatsheet's
   * Notes column — the keys are not re-bound.
   */
  collision?: string;
};

/** Browsers may keep Mod+1–9 for tab switching before the page sees it. */
const BROWSER_TAB_CHORD_NOTE =
  "a browser tab may keep Mod+1–5 for tab switching";

export const KEYMAP_COMMANDS: readonly KeymapCommand[] = [
  {
    id: "transcript.editWordInline",
    category: "edit",
    label: "Edit focused transcript word",
    keys: ["F2"],
    bareKey: true,
    noRepeat: true,
    when: "canFixText",
    notes: "F2: Fix text on the selected word",
  },
  {
    id: "transcript.findReplace",
    category: "edit",
    label: "Find and replace transcript",
    keys: ["F"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    noRepeat: true,
    when: "canFixText",
    notes:
      "Mod+F: opens Script Find outside a focused text field. Finds phrases across speaker turns. Replace changes the current match and Replace all changes every match, each as one undo step",
  },
  {
    id: "transport.togglePlay",
    category: "transport",
    label: "Play / pause",
    keys: [" ", "Space"],
    bareKey: true,
    requireShift: false,
    noRepeat: true,
    when: "editorFocused",
    notes:
      "When timeline or transcript is focused, including on a focused word, suggestion, seam, margin time or speaker, clip, pending edit, marker, region or volume point, where Enter does what a click does; Shift+Space is Hear",
  },
  {
    id: "transport.stop",
    category: "transport",
    label: "Pause and return",
    keys: ["K"],
    bareKey: true,
    when: "always",
    collision: "K alone pauses and returns; Mod+K splits at the playhead",
  },
  {
    id: "transport.shuttleBack",
    category: "transport",
    label: "Jump back",
    keys: ["J"],
    bareKey: true,
    requireShift: false,
    noRepeat: true,
    when: "always",
    notes: "Jumps back 3, 6, 12 s on quick repeats; no reverse audio",
  },
  {
    id: "transport.shuttleForward",
    category: "transport",
    label: "Speed up (your speed, 2×, 4×)",
    keys: ["L"],
    bareKey: true,
    requireShift: false,
    noRepeat: true,
    when: "always",
    notes:
      "Plays at your playback speed, then 2× and 4× on repeats; J, K or Space returns to it",
  },
  {
    id: "transport.cyclePlaybackSpeed",
    category: "transport",
    label: "Playback speed",
    keys: ["."],
    bareKey: true,
    requireShift: true,
    shiftOnDefaultKey: true,
    shiftedGlyph: ">",
    noRepeat: true,
    when: "playbackSpeedAvailable",
    notes: "Shift+.: cycles 1×, 1.25×, 1.5×, 2×",
    collision: "Bare . opens the Action bar's More menu on the Edit stage",
  },
  {
    id: "edit.clearSelection",
    category: "edit",
    label: "Clear selection",
    keys: ["Escape"],
    bareKey: true,
    when: "hasInspectorSelection",
    notes:
      "Drops an armed range draft first, then closes the Inspector, then clears the selection and track targeting",
  },
  {
    id: "edit.nextOccurrence",
    category: "edit",
    label: "Next occurrence",
    keys: ["Tab"],
    bareKey: true,
    when: "afterCutActive",
    notes:
      "After a words cut, selects the next place the same words were said; Shift+Tab the previous",
  },
  {
    id: "presence.unfollow",
    category: "presence",
    label: "Stop following",
    keys: ["Escape"],
    bareKey: true,
    when: "following",
    notes:
      "After the selection: Esc clears what is selected, then stops following",
  },
  {
    id: "feedback.dismiss",
    category: "ui",
    label: "Dismiss message",
    keys: ["Escape"],
    bareKey: true,
    when: "toastShown",
    notes:
      "After the selection and Follow: Esc dismisses the newest message when focus is not in a field",
  },
  {
    id: "stage.record",
    category: "navigation",
    label: "Go to Record",
    keys: ["1"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    when: "stageAllowed:record",
    notes: `Mod+1; ${BROWSER_TAB_CHORD_NOTE}, so use the Stage bar there (desktop app unaffected)`,
  },
  {
    id: "stage.prepare",
    category: "navigation",
    label: "Go to Prepare",
    keys: ["2"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    when: "stageAllowed:prepare",
    notes: `Mod+2; ${BROWSER_TAB_CHORD_NOTE}, so use the Stage bar there (desktop app unaffected)`,
  },
  {
    id: "stage.edit",
    category: "navigation",
    label: "Go to Edit",
    keys: ["3"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    when: "stageAllowed:edit",
    notes: `Mod+3; ${BROWSER_TAB_CHORD_NOTE}, so use the Stage bar there (desktop app unaffected)`,
  },
  {
    id: "stage.review",
    category: "navigation",
    label: "Go to Review",
    keys: ["4"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    when: "stageAllowed:review",
    notes: `Mod+4; ${BROWSER_TAB_CHORD_NOTE}, so use the Stage bar there (desktop app unaffected)`,
  },
  {
    id: "stage.deliver",
    category: "navigation",
    label: "Go to Deliver",
    keys: ["5"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    when: "stageAllowed:deliver",
    notes: `Mod+5; ${BROWSER_TAB_CHORD_NOTE}, so use the Stage bar there (desktop app unaffected)`,
  },
  {
    id: "stage.handoff",
    category: "navigation",
    label: "Take the hand-off",
    keys: ["Enter"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    when: "hasProject",
    notes: "Mod+Enter: the open stage's hand-off button, Prepare today",
  },
  {
    id: "edit.setClipFade",
    category: "edit",
    label: "Set clip fade",
    keys: ["ArrowLeft", "ArrowRight"],
    bareKey: true,
    when: "focusedFadeHandle",
    notes: "Left/Right 1 ms; Shift 10 ms. Release to save; Escape cancels.",
  },
  {
    id: "edit.trimClipEdge",
    category: "edit",
    label: "Trim clip edge",
    keys: ["ArrowLeft", "ArrowRight"],
    bareKey: true,
    when: "focusedTrimHandle",
    notes: "Left/Right 10 ms; Shift 100 ms. Release to save; Escape cancels.",
  },
  {
    id: "navigation.nudgePlayheadBack",
    category: "navigation",
    label: "Nudge playhead back",
    keys: ["ArrowLeft"],
    bareKey: true,
    when: "always",
    notes: "Shift for 5 seconds",
  },
  {
    id: "navigation.nudgePlayheadForward",
    category: "navigation",
    label: "Nudge playhead forward",
    keys: ["ArrowRight"],
    bareKey: true,
    when: "always",
    notes: "Shift for 5 seconds",
  },
  {
    id: "navigation.goToStart",
    category: "navigation",
    label: "Go to start",
    keys: ["ArrowLeft"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    when: "always",
    notes: "Mod+ArrowLeft: Home alias for laptops",
  },
  {
    id: "navigation.goToStart",
    category: "navigation",
    label: "Go to start",
    keys: ["Home"],
    bareKey: true,
    when: "always",
    notes: "Also Mod+ArrowLeft (laptops without Home)",
  },
  {
    id: "navigation.goToEnd",
    category: "navigation",
    label: "Go to end",
    keys: ["ArrowRight"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    when: "always",
    notes: "Mod+ArrowRight: End alias for laptops",
  },
  {
    id: "navigation.goToEnd",
    category: "navigation",
    label: "Go to end",
    keys: ["End"],
    bareKey: true,
    when: "always",
    notes: "Also Mod+ArrowRight (laptops without End)",
  },
  {
    id: "history.undo",
    category: "history",
    label: "Undo",
    keys: ["Z"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    when: "canUndo",
    notes: "Mod+Z",
  },
  {
    id: "history.redo",
    category: "history",
    label: "Redo",
    keys: ["Z"],
    bareKey: false,
    requireMod: true,
    requireShift: true,
    when: "canRedo",
    notes: "Mod+Shift+Z",
  },
  {
    id: "edit.copy",
    category: "edit",
    label: "Copy",
    keys: ["C"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    when: "editStage",
    notes: "Mod+C",
  },
  {
    id: "edit.cut",
    category: "edit",
    label: "Cut",
    keys: ["X"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    when: "editStagePass12",
    notes: "Mod+X",
  },
  {
    id: "edit.paste",
    category: "edit",
    label: "Paste",
    keys: ["V"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    when: "editStagePass12",
    notes: "Mod+V: same-track at playhead",
  },
  {
    id: "track.remove",
    category: "edit",
    label: "Remove track",
    keys: ["Backspace", "Delete"],
    bareKey: true,
    when: "editStageTrackInspector",
    notes: "Before edit.delete: inspector track selection only",
  },
  {
    id: "track.moveUp",
    category: "edit",
    label: "Move track up",
    keys: ["ArrowUp"],
    bareKey: true,
    requireShift: false,
    when: "editStageMoveSelectedTrackUp",
    notes: "Inspector track selected",
  },
  {
    id: "track.moveDown",
    category: "edit",
    label: "Move track down",
    keys: ["ArrowDown"],
    bareKey: true,
    requireShift: false,
    when: "editStageMoveSelectedTrackDown",
    notes: "Inspector track selected",
  },
  {
    id: "create.menu",
    category: "edit",
    label: "Create here",
    keys: ["F10", "ContextMenu"],
    bareKey: true,
    shiftKeys: ["F10"],
    noRepeat: true,
    when: "timelineFocused",
    notes:
      "Shift+F10: create menu at the focused target or the playhead; the Menu key too",
  },
  {
    id: "edit.delete",
    category: "edit",
    label: "Cut selection",
    keys: ["Backspace", "Delete"],
    bareKey: true,
    noRepeat: true,
    when: "editStageStructural",
    notes:
      "Backspace or Delete: on a cut, shorten, lower or leave suggestion this applies its own action (a leave keeps the audio); on a split, an exact range or a suggestion with no accept action it approves, and there is no separate bare accept key; X keeps or rejects",
  },
  {
    id: "edit.rippleDelete",
    category: "edit",
    label: "Ripple delete clip",
    keys: ["Backspace"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    when: "editStageStructural",
    notes: "Mod+Backspace",
  },
  {
    id: "edit.bladeCut",
    category: "edit",
    label: "Split at playhead",
    keys: ["K"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    when: "editStageStructural",
    notes: "Mod+K: split at the playhead",
    collision: "Mod+K splits; K alone pauses and returns",
  },
  {
    id: "track.selectAll",
    category: "edit",
    label: "Select all tracks",
    keys: ["A"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    when: "timelineFocused",
    notes: "Mod+A: Logic-style track targeting",
  },
  {
    id: "track.deselectAll",
    category: "edit",
    label: "Deselect all tracks",
    keys: ["A"],
    bareKey: false,
    requireMod: true,
    requireShift: true,
    when: "timelineFocused",
    notes: "Mod+Shift+A: Logic-style; empty targeting",
  },
  {
    id: "edit.mute",
    category: "edit",
    label: "Mute",
    keys: ["M"],
    bareKey: true,
    noRepeat: true,
    when: "timelineSurface",
    collision:
      "M mutes what is selected (words, a range, a clip), else the targeted track; with a room open, M mutes your mic instead",
  },
  {
    id: "record.marker",
    category: "ui",
    label: "Record marker",
    keys: ["C"],
    bareKey: true,
    requireShift: false,
    noRepeat: true,
    when: "recordStageActive",
    notes: "C on the Record stage: live marker; elsewhere C comments",
    collision:
      "C drops a marker only on the Record stage; otherwise C comments",
  },
  {
    id: "room.mute",
    category: "ui",
    label: "Mute your mic in the room",
    keys: ["M"],
    bareKey: true,
    noRepeat: true,
    when: "roomKeysActive",
    collision: "M mutes your mic while a room is open; otherwise M mutes",
  },
  {
    id: "room.take",
    category: "ui",
    label: "Record",
    keys: ["R"],
    bareKey: true,
    requireShift: false,
    noRepeat: true,
    when: "roomTakeIdle",
    notes: "R starts a take; hold R to stop it",
  },
  {
    id: "room.stop",
    category: "ui",
    label: "Stop take",
    keys: ["R"],
    bareKey: true,
    requireShift: false,
    holdMs: 600,
    when: "roomTakeLive",
    notes: "Hold R for 600 ms to stop the take",
  },
  {
    id: "room.pause",
    category: "ui",
    label: "Pause or resume take",
    keys: ["P"],
    bareKey: true,
    requireShift: false,
    noRepeat: true,
    when: "roomTakeLive",
  },
  {
    id: "track.soloToggle",
    category: "edit",
    label: "Toggle track solo",
    keys: ["S"],
    bareKey: true,
    requireShift: true,
    shiftOnDefaultKey: true,
    noRepeat: true,
    when: "timelineSurface",
    notes: "Shift+S: S is Split",
  },
  {
    id: "edit.split",
    category: "edit",
    label: "Split",
    keys: ["S"],
    bareKey: true,
    requireShift: false,
    noRepeat: true,
    when: "editStageStructural",
    notes:
      "S: split at the playhead, or at both edges of the selected words or range, as one undo step",
    collision:
      "S splits; Shift+S solos the targeted track; Mod+K splits at the playhead",
  },
  {
    id: "edit.hear",
    category: "edit",
    label: "Hear",
    keys: ["Space", " "],
    bareKey: true,
    requireShift: true,
    noRepeat: true,
    when: "editStage",
    notes: "Shift+Space: hear the selection",
  },
  {
    id: "edit.hearBefore",
    category: "edit",
    label: "Hear before",
    keys: ["A"],
    bareKey: true,
    requireShift: false,
    noRepeat: true,
    when: "suggestionSelected",
    notes: "A: the suggestion as it is now",
  },
  {
    id: "transport.hearOriginal",
    category: "transport",
    label: "Hear the original while held",
    keys: ["A"],
    bareKey: true,
    requireShift: false,
    noRepeat: true,
    release: true,
    when: "editStage",
    notes: "A with no suggestion selected: hold to hear the original",
  },
  {
    id: "edit.hearAfter",
    category: "edit",
    label: "Hear after",
    keys: ["B"],
    bareKey: true,
    requireShift: false,
    noRepeat: true,
    when: "editStage",
    notes: "B: hear the suggestion applied",
  },
  {
    id: "edit.keep",
    category: "edit",
    label: "Keep",
    keys: ["X"],
    bareKey: true,
    requireShift: false,
    noRepeat: true,
    when: "editStage",
    notes:
      "X: keep what is cut or reject the selected suggestion; Mod+X is Cut to the clipboard",
  },
  {
    id: "edit.inspect",
    category: "edit",
    label: "Inspect",
    keys: ["I"],
    bareKey: true,
    requireShift: false,
    noRepeat: true,
    when: "editStage",
    notes: "I: open or close the Inspector for the selection; Mod+I is Import",
  },
  {
    id: "edit.more",
    category: "edit",
    label: "More",
    keys: ["."],
    bareKey: true,
    noRepeat: true,
    when: "editStage",
    notes: ".: open the Action bar's More menu; Shift+. is Playback speed",
  },
  {
    id: "comment.draftAt",
    category: "edit",
    label: "Add comment",
    keys: ["C"],
    bareKey: true,
    requireShift: false,
    noRepeat: true,
    when: "canComment",
    notes: "C: comment on the selection, else at the playhead; Mod+C is Copy",
  },
  {
    id: "edit.addChapter",
    category: "edit",
    label: "Add chapter at playhead",
    keys: ["C"],
    bareKey: true,
    requireShift: true,
    noRepeat: true,
    when: "hostProjectLoaded",
    notes: "Shift+C: add a chapter at the playhead",
  },
  {
    id: "view.zoomIn",
    category: "view",
    label: "Zoom in",
    keys: ["=", "+"],
    bareKey: true,
    when: "timelineFocused",
    notes: "Timeline focused; also numpad +",
  },
  {
    id: "view.zoomOut",
    category: "view",
    label: "Zoom out",
    keys: ["-"],
    bareKey: true,
    when: "timelineFocused",
    notes: "Timeline focused; also numpad -",
  },
  {
    id: "view.zoomToSelection",
    category: "view",
    label: "Zoom to selection",
    keys: ["Z"],
    bareKey: true,
    requireMod: false,
    requireShift: false,
    when: "editStage",
    notes: "Edit stage; Mod+Z is Undo",
  },
  {
    id: "view.fit",
    category: "view",
    label: "Fit session width",
    keys: ["\\"],
    bareKey: true,
    when: "timelineFocused",
    notes: "Timeline focused",
  },
  {
    id: "view.toggleScript",
    category: "view",
    label: "Show or hide Script",
    keys: ["T"],
    bareKey: true,
    requireShift: false,
    when: "timelineSurface",
    notes: "Edit stage",
  },
  {
    id: "view.scriptFocus",
    category: "view",
    label: "Script focus",
    keys: ["T"],
    bareKey: true,
    requireShift: true,
    when: "timelineSurface",
    notes: "Shift+T: Edit stage",
  },
  {
    id: "view.waveformZoomIn",
    category: "view",
    label: "Waveform amplitude zoom in",
    keys: ["ArrowUp"],
    bareKey: true,
    requireShift: true,
    when: "timelineFocused",
    notes: "Shift+ArrowUp: timeline focused",
  },
  {
    id: "view.waveformZoomOut",
    category: "view",
    label: "Waveform amplitude zoom out",
    keys: ["ArrowDown"],
    bareKey: true,
    requireShift: true,
    when: "timelineFocused",
    notes: "Shift+ArrowDown: timeline focused",
  },
  {
    id: "view.trackHeightIncrease",
    category: "view",
    label: "Increase track height",
    keys: ["=", "+"],
    bareKey: false,
    requireAlt: true,
    when: "timelineFocused",
    notes: "Alt+=: timeline focused; 72 / 104 / 144 / 192 / 240 px",
  },
  {
    id: "view.trackHeightDecrease",
    category: "view",
    label: "Decrease track height",
    keys: ["-"],
    bareKey: false,
    requireAlt: true,
    when: "timelineFocused",
    notes: "Alt+-: timeline focused",
  },
  {
    id: "ui.toggleCommandPalette",
    category: "ui",
    label: "Commands and shortcuts",
    keys: ["/", "?"],
    bareKey: true,
    when: "always",
    notes: "Also Shift+/",
  },
  {
    id: "render.refreshMix",
    category: "transport",
    label: "Refresh mix",
    keys: [],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    when: "canRefreshMix",
    notes: "Palette only: rebuild stems/premix when host or Docs Editor",
  },
  {
    id: "export.bounce",
    category: "ui",
    label: "Export full mix",
    keys: [],
    bareKey: false,
    requireMod: true,
    requireShift: true,
    when: "hostProjectLoaded",
    notes:
      "Palette only: exports the whole episode's audible tracks in place (export/bounces/)",
  },
  {
    id: "export.deliverables",
    category: "ui",
    label: "Export deliverables…",
    keys: ["E"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    when: "hostProjectLoaded",
    noRepeat: true,
    notes:
      "Mod+E: with one range or words selected, exports that range unmastered in place (export/bounces/) and keeps the stage; otherwise opens Deliver for the mastered export/ via PipelineService. The Edit action bar Export verb also exports the tracks or the whole episode unmastered in place",
  },
  {
    id: "project.new",
    category: "ui",
    label: "New project…",
    keys: [],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    when: "canManageProjects",
    notes: "Palette only",
  },
  {
    id: "project.home",
    category: "ui",
    label: "All projects",
    keys: ["O"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    when: "canManageProjects",
    notes: "Mod+O: Home. Open project… is in the palette and on Home",
  },
  {
    id: "track.add",
    category: "edit",
    label: "New track",
    keys: [],
    bareKey: false,
    requireMod: true,
    requireShift: true,
    when: "editStageIngest",
    notes: "Palette only",
  },
  {
    id: "media.import",
    category: "edit",
    label: "Import audio…",
    keys: ["I"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    when: "canIngestMedia",
    notes: "Mod+I: Menu or drop on arrange",
  },
] as const;

/**
 * A key more than one row binds with compatible modifiers. The listener runs
 * the matches in `order` and stops at the first whose when-clause passes, so
 * the order is the rule, declared here and locked by `sharedKeys.test.ts`: a
 * new row on one of these keys, or a new shared key, fails that test until it
 * is placed.
 */
export type SharedKeyOrder = {
  /** The key as the rows write it, with `Mod+` or `Alt+` when they need one. */
  key: string;
  /** Command ids, first to try first. */
  order: readonly string[];
  /** Why this order, in one sentence. */
  why: string;
};

export const SHARED_KEY_ORDER: readonly SharedKeyOrder[] = [
  {
    key: "Escape",
    order: ["edit.clearSelection", "presence.unfollow", "feedback.dismiss"],
    why: "the innermost thing ends first (design-system element 14): the Inspector, then the selection, then Follow, then the newest message; with nothing selected the first row's when-clause fails and Esc stops following, and with nothing followed it dismisses the message",
  },
  {
    key: "ArrowLeft",
    order: [
      "edit.setClipFade",
      "edit.trimClipEdge",
      "navigation.nudgePlayheadBack",
    ],
    why: "a focused clip handle takes the arrow before the playhead nudge does",
  },
  {
    key: "ArrowRight",
    order: [
      "edit.setClipFade",
      "edit.trimClipEdge",
      "navigation.nudgePlayheadForward",
    ],
    why: "a focused clip handle takes the arrow before the playhead nudge does",
  },
  {
    key: "Backspace",
    order: ["track.remove", "edit.delete"],
    why: "the inspector track is removed before a clip is deleted",
  },
  {
    key: "Delete",
    order: ["track.remove", "edit.delete"],
    why: "the inspector track is removed before a clip is deleted",
  },
  {
    key: "M",
    order: ["room.mute", "edit.mute"],
    why: "while a room is open M mutes your mic; its when-clause fails otherwise and M mutes on the timeline",
  },
  {
    key: "R",
    order: ["room.take", "room.stop"],
    why: "with no take open R starts one; with a take open the first row's when-clause fails and holding R stops it",
  },
  {
    key: "A",
    order: ["edit.hearBefore", "transport.hearOriginal"],
    why: "with a suggestion selected A hears it as it is now; with none the first row's when-clause fails and holding A plays the original",
  },
  {
    key: "C",
    order: ["record.marker", "comment.draftAt"],
    why: "while the Record stage is active C drops a marker; its when-clause fails otherwise and C comments",
  },
];

const SHARED_KEY_RANK: ReadonlyMap<string, number> = new Map(
  SHARED_KEY_ORDER.flatMap(({ order }) => order.map((id, i) => [id, i])),
);

function shiftRequired(cmd: KeymapCommand): boolean | undefined {
  return cmd.shiftOnDefaultKey && getKeymapOverride(cmd.id)
    ? undefined
    : cmd.requireShift;
}

function shortcutParts(cmd: KeymapCommand): string[] {
  // A remap replaces the key only; Mod/Shift still apply (see effectiveKeys).
  if (cmd.keys.length === 0) {
    return [];
  }
  const primary = getKeymapOverride(cmd.id)?.[0] ?? cmd.keys[0];
  if (!primary) {
    return [];
  }
  if (primary === " " || primary === "Space") {
    return shiftRequired(cmd) ? ["Shift", "Space"] : ["Space"];
  }
  const parts: string[] = [];
  if (cmd.requireMod) {
    parts.push("Mod");
  }
  if (cmd.requireAlt) {
    parts.push("Alt");
  }
  if (shiftRequired(cmd) || cmd.shiftKeys?.includes(primary)) {
    parts.push("Shift");
  }
  parts.push(primary);
  return parts;
}

/** Catalog form (`Mod+E`) — docs, cheatsheet, tooltips. */
export function formatShortcutKeys(cmd: KeymapCommand): string {
  return shortcutParts(cmd).join("+");
}

const APPLE_MODIFIERS: Record<string, string> = {
  Mod: "⌘",
  Shift: "⇧",
  Alt: "⌥",
  Ctrl: "⌃",
};
const OTHER_MODIFIERS: Record<string, string> = { Mod: "Ctrl" };
const KEY_GLYPHS: Record<string, string> = {
  ArrowLeft: "←",
  ArrowRight: "→",
  ArrowUp: "↑",
  ArrowDown: "↓",
  Escape: "Esc",
};

/**
 * Menu form: platform modifiers instead of `Mod` (⌘⇧B on Apple platforms,
 * Ctrl+Shift+B elsewhere).
 */
export function displayShortcutKeys(
  cmd: KeymapCommand,
  apple: boolean,
): string {
  const parts = shortcutParts(cmd).map((part) => {
    const modifier = apple ? APPLE_MODIFIERS[part] : OTHER_MODIFIERS[part];
    const key =
      KEY_GLYPHS[part] ?? (part.length === 1 ? part.toUpperCase() : part);
    return modifier ?? key;
  });
  return apple ? parts.join("") : parts.join("+");
}

/** Menu-form shortcut for a command id, or undefined when it has no binding. */
export function displayShortcutFor(
  commandId: string,
  apple: boolean = isApplePlatform(),
): string | undefined {
  const cmd = keymapCommandById(commandId);
  return cmd ? displayShortcutKeys(cmd, apple) || undefined : undefined;
}

/** `Label (⌘1)` tooltip; the bare label when the command has no shortcut. */
export function titleWithShortcut(
  label: string,
  commandId: string,
  apple: boolean = isApplePlatform(),
): string {
  const shortcut = displayShortcutFor(commandId, apple);
  return shortcut ? `${label} (${shortcut})` : label;
}

const ARIA_MODIFIERS_APPLE: Record<string, string> = { Mod: "Meta" };
const ARIA_MODIFIERS_OTHER: Record<string, string> = { Mod: "Control" };

/** `aria-keyshortcuts` value (e.g. `Meta+Shift+B`) for a command id. */
export function ariaKeyShortcutsFor(
  commandId: string,
  apple: boolean = isApplePlatform(),
): string | undefined {
  const cmd = keymapCommandById(commandId);
  if (!cmd) {
    return undefined;
  }
  const modifiers = apple ? ARIA_MODIFIERS_APPLE : ARIA_MODIFIERS_OTHER;
  const parts = shortcutParts(cmd);
  if (!parts.length) {
    return undefined;
  }
  return parts
    .map(
      (part) =>
        modifiers[part] ?? (part.length === 1 ? part.toUpperCase() : part),
    )
    .join("+");
}

export function keymapCommandById(id: string): KeymapCommand | undefined {
  return KEYMAP_COMMANDS.find((c) => c.id === id);
}

export function keymapByCategory(): Record<KeymapCategory, KeymapCommand[]> {
  const out = Object.fromEntries(
    KEYMAP_CATEGORY_ORDER.map((category) => [category, []]),
  ) as unknown as Record<KeymapCategory, KeymapCommand[]>;
  for (const cmd of KEYMAP_COMMANDS) {
    out[cmd.category].push(cmd);
  }
  return out;
}

/** Punctuation `e.code` → the key it types unmodified (US layout). */
const PUNCTUATION_CODE_KEYS: Record<string, string> = {
  Equal: "=",
  Minus: "-",
  NumpadAdd: "+",
  NumpadSubtract: "-",
  BracketLeft: "[",
  BracketRight: "]",
  Semicolon: ";",
  Quote: "'",
  Comma: ",",
  Period: ".",
  Slash: "/",
  Backslash: "\\",
  Backquote: "`",
};

/** A single printable ASCII character: the layout already named the key. */
const PRINTABLE_ASCII_KEY = /^[\x21-\x7e]$/;

/**
 * The unmodified key for a physical `e.code` (US positions). macOS Option
 * rewrites `e.key` for almost every key (Option+= → "≠", Option+] → "'",
 * Option+E → "Dead"), so on Apple platforms Alt rows — including a remapped
 * one — also match by code, but only when `e.key` is not already a printable
 * ASCII character (AZERTY Alt+Q has `code: "KeyA"`; Dvorak's physical `Equal`
 * key types "]"). Other platforms never fall back: their Alt keeps the
 * layout's `e.key`, so a US-position match would fire a row from the wrong
 * key (German Alt+ß has `code: "Minus"`; Cyrillic Alt+ф has `code: "KeyA"`).
 * On a non-US macOS layout, a non-ASCII or dead Option key still matches by
 * its US position.
 */
function keyFromCode(code: string | undefined): string | null {
  if (!code) return null;
  const letter = /^Key([A-Z])$/.exec(code);
  if (letter) return letter[1] ?? null;
  const digit = /^(?:Digit|Numpad)([0-9])$/.exec(code);
  if (digit) return digit[1] ?? null;
  return PUNCTUATION_CODE_KEYS[code] ?? null;
}

function eventKeyCandidates(
  e: Pick<KeyboardEvent, "key" | "code" | "shiftKey">,
): string[] {
  const keys = [e.key];
  if (e.code === "Space" || e.key === " ") {
    keys.push(" ", "Space");
  }
  if (e.key === "?" || (e.key === "/" && e.shiftKey)) {
    keys.push("?");
  }
  if (e.key.length === 1) {
    keys.push(e.key.toUpperCase(), e.key.toLowerCase());
  }
  return keys;
}

function effectiveKeys(cmd: KeymapCommand): string[] {
  if (cmd.keys.length === 0) return [];
  const override = getKeymapOverride(cmd.id);
  return override?.length ? override : [...cmd.keys];
}

/** Another bare-key command that already uses `key`, or undefined. */
export function bareKeyConflict(
  commandId: string,
  key: string,
): KeymapCommand | undefined {
  const wanted = key.toUpperCase();
  return KEYMAP_COMMANDS.find(
    (cmd) =>
      cmd.id !== commandId &&
      cmd.bareKey !== false &&
      !cmd.requireMod &&
      !cmd.requireAlt &&
      effectiveKeys(cmd).some((k) => k.toUpperCase() === wanted),
  );
}

export function matchKeymapCommands(
  e: Pick<
    KeyboardEvent,
    "key" | "code" | "metaKey" | "ctrlKey" | "altKey" | "shiftKey"
  >,
  apple: boolean = isApplePlatform(),
): KeymapCommand[] {
  const candidates = eventKeyCandidates(e);
  const physical =
    apple && e.altKey && !PRINTABLE_ASCII_KEY.test(e.key)
      ? keyFromCode(e.code)
      : null;
  const altCandidates = physical ? [...candidates, physical] : candidates;
  const mod = e.metaKey || e.ctrlKey;
  const out: KeymapCommand[] = [];

  for (const cmd of KEYMAP_COMMANDS) {
    const shift = shiftRequired(cmd);
    if (cmd.requireAlt) {
      if (!e.altKey || mod) {
        continue;
      }
      if (shift === true && !e.shiftKey) {
        continue;
      }
      if (shift === false && e.shiftKey) {
        continue;
      }
    } else if (cmd.requireMod) {
      if (!mod || e.altKey) {
        continue;
      }
      if (shift === true && !e.shiftKey) {
        continue;
      }
      if (shift === false && e.shiftKey) {
        continue;
      }
    } else {
      const bare = cmd.bareKey !== false;
      if (bare && hasCommandModifier(e)) {
        continue;
      }
      if (shift === true && !e.shiftKey) {
        continue;
      }
      if (shift === false && e.shiftKey) {
        continue;
      }
    }

    const keys = effectiveKeys(cmd);
    const pool = cmd.requireAlt ? altCandidates : candidates;
    if (cmd.shiftedGlyph && !getKeymapOverride(cmd.id)) {
      // An ISO "<>" key (IntlBackslash) also types ">" on Shift; that key is not the speed key. Any other key that types ">" is (Dvorak, German, US).
      if (e.key === cmd.shiftedGlyph && e.code !== "IntlBackslash") {
        out.push(cmd);
      }
      continue;
    }
    const matched = keys.some(
      (k) =>
        (e.shiftKey || !cmd.shiftKeys?.includes(k)) &&
        pool.some((c) => c === k || c.toUpperCase() === k.toUpperCase()),
    );
    if (matched) {
      out.push(cmd);
    }
  }
  if (out.length === 0) {
    out.push(...shiftedGlyphFallback(e));
  }
  return out.sort(
    (a, b) =>
      (SHARED_KEY_RANK.get(a.id) ?? 0) - (SHARED_KEY_RANK.get(b.id) ?? 0),
  );
}

/**
 * Shift+physical key on a layout whose Shift symbol is not the US glyph (":" on
 * German). Only when no row matched the event's character, so AZERTY Shift+Period
 * ("/" → "?" help) and Dvorak's Shift+E never reach it.
 */
function shiftedGlyphFallback(
  e: Pick<
    KeyboardEvent,
    "key" | "code" | "metaKey" | "ctrlKey" | "altKey" | "shiftKey"
  >,
): KeymapCommand[] {
  if (!e.shiftKey || e.metaKey || e.ctrlKey || e.altKey) return [];
  // A letter or digit means another layout's own key (Dvorak's Shift+E on the physical Period key).
  if (/^[\p{L}\p{N}]$/u.test(e.key)) return [];
  return KEYMAP_COMMANDS.filter(
    (cmd) =>
      cmd.shiftedGlyph &&
      !getKeymapOverride(cmd.id) &&
      cmd.keys.some((k) => keyFromCode(e.code) === k),
  );
}

/** First keymap row that matches the event (ignores when-clauses). */
export function matchKeymapCommand(
  e: Pick<
    KeyboardEvent,
    "key" | "code" | "metaKey" | "ctrlKey" | "altKey" | "shiftKey"
  >,
  apple: boolean = isApplePlatform(),
): KeymapCommand | null {
  return matchKeymapCommands(e, apple)[0] ?? null;
}

export function ignoresKeyRepeat(
  e: Pick<KeyboardEvent, "repeat">,
  cmd: Pick<KeymapCommand, "noRepeat">,
): boolean {
  return e.repeat && cmd.noRepeat === true;
}

export function argsFromKeyEvent(
  e: Pick<KeyboardEvent, "shiftKey" | "key" | "repeat">,
  commandId: string,
): Record<string, unknown> {
  if (commandId === "edit.setClipFade" || commandId === "edit.trimClipEdge") {
    return {
      phase: "nudge",
      direction: e.key === "ArrowLeft" ? -1 : 1,
      shift: e.shiftKey,
      held: e.repeat,
    };
  }
  if (
    commandId === "navigation.nudgePlayheadBack" ||
    commandId === "navigation.nudgePlayheadForward" ||
    commandId === "edit.nextOccurrence"
  ) {
    return { shift: e.shiftKey };
  }
  return {};
}
