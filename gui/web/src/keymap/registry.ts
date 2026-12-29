/**
 * ShareCut Studio keybinding catalog (keys → command ids).
 *
 * Character-key shortcuts (letters, digits, Space) are WCAG 2.1.4 sensitive:
 * handlers must scope them via command when-clauses, or later offer disable/remap.
 * Arrow keys are not character keys under that criterion.
 *
 * A row here declares binding data only. Each command's label, category and
 * when-clause live in commands/catalog.ts and are joined by id.
 *
 * Mod+chords (e.g. history undo) are an OS-aware exception to bare-key tool keys.
 *
 * Cheatsheet UI can render {@link keymapByCategory}. Dispatch goes through
 * commands/execute: never scatter key strings in handlers.
 */

import { COMMANDS } from "../commands/catalog";
import type { CommandCategory, ContextPredicateId } from "../commands/types";
import { isApplePlatform } from "../utils/platform";
import {
  keyFromCode,
  latinKeyOf,
  PRINTABLE_ASCII_KEY,
  physicalDigitFor,
  physicalKey,
} from "./physicalKeys";
import { HISTORY_KEY_BINDINGS } from "./registryHistory";
import { VIDEO_KEY_BINDINGS } from "./registryVideo";
import { getKeymapOverride, normalizeRemapKey } from "./remaps";
import { SHARED_KEY_ORDER } from "./sharedKeyOrder";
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
  "video",
] as const;

import {
  formatAriaShortcutParts,
  formatDisplayShortcutParts,
} from "./shortcutDisplay";

export type KeymapCategory = (typeof KEYMAP_CATEGORY_ORDER)[number];

export type KeyBinding = {
  id: string;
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
  physical?: true;
  /**
   * A second chord for the command, for keyboards without the main row's key. A
   * remap changes the main row only. Apple platforms show this chord while the
   * main key is the default, since a MacBook has no Home or End key.
   */
  laptopAlias?: true;
  displayKeys?: string;
  remappable?: false;
  notes?: string;
  /**
   * Documents a shared key with another command's shortcut (different
   * modifier or when-clause keeps them from firing together). Surfaced as a
   * per-row note in the command palette and appended to the cheatsheet's
   * Notes column — the keys are not re-bound.
   */
  collision?: string;
};

export type KeymapCommand = KeyBinding & {
  category: KeymapCategory;
  label: string;
  when: ContextPredicateId;
};

/** Browsers may keep Mod+1–9 for tab switching before the page sees it. */
const BROWSER_TAB_CHORD_NOTE =
  "a browser tab may keep Mod+1–5 for tab switching";

const KEY_BINDINGS: readonly KeyBinding[] = [
  {
    id: "transcript.editWordInline",
    keys: ["F2"],
    bareKey: true,
    noRepeat: true,
    notes: "F2: Fix text on the selected word",
  },
  {
    id: "transcript.findReplace",
    keys: ["F"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    noRepeat: true,
    notes:
      "Mod+F: opens Script Find outside a focused text field. Finds phrases across speaker turns. Replace changes the current match and Replace all changes every match, each as one undo step",
  },
  {
    id: "transport.togglePlay",
    keys: [" ", "Space"],
    bareKey: true,
    requireShift: false,
    noRepeat: true,
    notes: "Plays from any focused item (Enter selects); Shift+Space is Hear",
  },
  {
    id: "transport.stop",
    keys: ["K"],
    bareKey: true,
    collision: "K alone pauses and returns; Mod+K splits at the playhead",
  },
  {
    id: "transport.shuttleBack",
    keys: ["J"],
    bareKey: true,
    requireShift: false,
    noRepeat: true,
    notes:
      "Plays in reverse at -1×, then -2× and -4× on repeats; L, K or Space returns to your speed",
  },
  {
    id: "transport.shuttleForward",
    keys: ["L"],
    bareKey: true,
    requireShift: false,
    noRepeat: true,
    notes:
      "Plays at your playback speed, then 2× and 4× on repeats; K or Space stops at it and J plays in reverse",
  },
  {
    id: "transport.cyclePlaybackSpeed",
    keys: ["."],
    bareKey: true,
    requireShift: true,
    shiftOnDefaultKey: true,
    shiftedGlyph: ">",
    noRepeat: true,
    notes: "Shift+.: cycles 1×, 1.25×, 1.5×, 2×",
    collision: "Bare . opens the Action bar's More menu on the Edit stage",
  },
  {
    id: "edit.clearSelection",
    keys: ["Escape"],
    bareKey: true,
    notes:
      "Drops an armed range draft first, then closes the Inspector, then clears the selection and track targeting",
  },
  {
    id: "edit.nextOccurrence",
    keys: ["Tab"],
    bareKey: true,
    notes:
      "After a words cut, selects the next place the same words were said; Shift+Tab the previous",
  },
  {
    id: "presence.unfollow",
    keys: ["Escape"],
    bareKey: true,
    notes:
      "After the selection: Esc clears what is selected, then stops following",
  },
  {
    id: "feedback.dismiss",
    keys: ["Escape"],
    bareKey: true,
    notes:
      "After the selection and Follow: Esc dismisses the newest message when focus is not in a field",
  },
  {
    id: "feedback.focusToast",
    keys: ["F8"],
    bareKey: true,
    notes: "F8: moves keyboard focus to the newest message",
  },
  {
    id: "stage.record",
    keys: ["1"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    notes: `Mod+1; ${BROWSER_TAB_CHORD_NOTE}, so use the Stage bar there (desktop app unaffected)`,
  },
  {
    id: "stage.prepare",
    keys: ["2"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    notes: `Mod+2; ${BROWSER_TAB_CHORD_NOTE}, so use the Stage bar there (desktop app unaffected)`,
  },
  {
    id: "stage.edit",
    keys: ["3"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    notes: `Mod+3; ${BROWSER_TAB_CHORD_NOTE}, so use the Stage bar there (desktop app unaffected)`,
  },
  {
    id: "stage.review",
    keys: ["4"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    notes: `Mod+4; ${BROWSER_TAB_CHORD_NOTE}, so use the Stage bar there (desktop app unaffected)`,
  },
  {
    id: "stage.deliver",
    keys: ["5"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    notes: `Mod+5; ${BROWSER_TAB_CHORD_NOTE}, so use the Stage bar there (desktop app unaffected)`,
  },
  {
    id: "stage.handoff",
    keys: ["Enter"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    notes: "Mod+Enter: the open stage's hand-off button, Prepare today",
  },
  {
    id: "edit.setClipFade",
    keys: ["ArrowLeft", "ArrowRight"],
    bareKey: true,
    notes: "Left/Right 1 ms; Shift 10 ms. Release to save; Escape cancels.",
  },
  {
    id: "edit.trimClipEdge",
    keys: ["ArrowLeft", "ArrowRight"],
    bareKey: true,
    notes: "Left/Right 10 ms; Shift 100 ms. Release to save; Escape cancels.",
  },
  {
    id: "timeline.focusNextHandle",
    keys: ["]"],
    bareKey: true,
    notes:
      "On a focused clip or suggestion: its first handle, then each next one; Escape returns to the clip",
  },
  {
    id: "timeline.focusPreviousHandle",
    keys: ["["],
    bareKey: true,
    notes:
      "On a focused clip or suggestion: its last handle, then each earlier one; Escape returns to the clip",
  },
  {
    id: "timeline.focusLaneBelow",
    keys: ["ArrowDown"],
    bareKey: true,
    requireShift: false,
    notes:
      "On a focused clip or suggestion: the item that covers its start, else the nearest, in the lane below",
  },
  {
    id: "timeline.focusLaneAbove",
    keys: ["ArrowUp"],
    bareKey: true,
    requireShift: false,
    notes:
      "On a focused clip or suggestion: the item that covers its start, else the nearest, in the lane above; after Next lane it returns to where you left",
  },
  {
    id: "timeline.focusLaterItem",
    keys: ["PageDown"],
    bareKey: true,
    notes:
      "On a focused clip or suggestion: ten items later in its lane, stopping at the last",
  },
  {
    id: "timeline.focusEarlierItem",
    keys: ["PageUp"],
    bareKey: true,
    notes:
      "On a focused clip or suggestion: ten items earlier in its lane, stopping at the first",
  },
  {
    id: "navigation.nudgePlayheadBack",
    keys: ["ArrowLeft"],
    bareKey: true,
    notes: "Shift for 5 seconds",
  },
  {
    id: "navigation.nudgePlayheadForward",
    keys: ["ArrowRight"],
    bareKey: true,
    notes: "Shift for 5 seconds",
  },
  {
    id: "navigation.goToStart",
    keys: ["Home"],
    bareKey: true,
    notes: "Also Mod+ArrowLeft (laptops without Home)",
  },
  {
    id: "navigation.goToStart",
    keys: ["ArrowLeft"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    laptopAlias: true,
    notes: "Mod+ArrowLeft: Home alias for laptops",
  },
  {
    id: "navigation.goToEnd",
    keys: ["End"],
    bareKey: true,
    notes: "Also Mod+ArrowRight (laptops without End)",
  },
  {
    id: "navigation.goToEnd",
    keys: ["ArrowRight"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    laptopAlias: true,
    notes: "Mod+ArrowRight: End alias for laptops",
  },
  ...HISTORY_KEY_BINDINGS,
  ...VIDEO_KEY_BINDINGS,
  {
    id: "edit.copy",
    keys: ["C"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    notes: "Mod+C",
  },
  {
    id: "edit.cut",
    keys: ["X"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    notes: "Mod+X",
  },
  {
    id: "edit.paste",
    keys: ["V"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    notes: "Mod+V: same-track at playhead",
  },
  {
    id: "track.remove",
    keys: ["Backspace", "Delete"],
    bareKey: true,
    notes: "Before edit.delete: inspector track selection only",
  },
  {
    id: "track.moveUp",
    keys: ["ArrowUp"],
    bareKey: true,
    requireShift: false,
    notes: "Inspector track selected",
  },
  {
    id: "track.moveDown",
    keys: ["ArrowDown"],
    bareKey: true,
    requireShift: false,
    notes: "Inspector track selected",
  },
  {
    id: "create.menu",
    keys: ["F10", "ContextMenu"],
    bareKey: true,
    shiftKeys: ["F10"],
    noRepeat: true,
    notes:
      "Shift+F10: create menu at the focused target or the playhead; the Menu key too",
  },
  {
    id: "edit.delete",
    keys: ["Backspace", "Delete"],
    bareKey: true,
    noRepeat: true,
    notes:
      "Backspace or Delete: with only a caret in the Script, Backspace cuts the word before it; on a cut, shorten, lower or leave suggestion this applies its own action (a leave keeps the audio); on a split, an exact range or a suggestion with no accept action it approves, and there is no separate bare accept key; X keeps or rejects",
  },
  {
    id: "edit.rippleDelete",
    keys: ["Backspace"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    notes: "Mod+Backspace",
  },
  {
    id: "edit.bladeCut",
    keys: ["K"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    notes: "Mod+K: split at the playhead",
    collision: "Mod+K splits; K alone pauses and returns",
  },
  {
    id: "track.selectAll",
    keys: ["A"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    notes: "Mod+A: Logic-style track targeting",
  },
  {
    id: "track.deselectAll",
    keys: ["A"],
    bareKey: false,
    requireMod: true,
    requireShift: true,
    notes: "Mod+Shift+A: Logic-style; empty targeting",
  },
  {
    id: "edit.mute",
    keys: ["M"],
    bareKey: true,
    noRepeat: true,
    collision:
      "M mutes what is selected (words, a range, a clip), else the targeted track; with a room open, M mutes your mic instead",
  },
  {
    id: "record.marker",
    keys: ["C"],
    bareKey: true,
    requireShift: false,
    noRepeat: true,
    notes: "C on the Record stage: live marker; elsewhere C comments",
    collision:
      "C drops a marker only on the Record stage; otherwise C comments",
  },
  {
    id: "room.mute",
    keys: ["M"],
    bareKey: true,
    noRepeat: true,
    collision: "M mutes your mic while a room is open; otherwise M mutes",
  },
  {
    id: "room.take",
    keys: ["R"],
    bareKey: true,
    requireShift: false,
    noRepeat: true,
    notes: "R starts a take; hold R to stop it",
  },
  {
    id: "room.stop",
    keys: ["R"],
    bareKey: true,
    requireShift: false,
    holdMs: 600,
    notes: "Hold R for 600 ms to stop the take",
  },
  {
    id: "room.pause",
    keys: ["P"],
    bareKey: true,
    requireShift: false,
    noRepeat: true,
  },
  {
    id: "track.soloToggle",
    keys: ["S"],
    bareKey: true,
    requireShift: true,
    shiftOnDefaultKey: true,
    noRepeat: true,
    notes: "Shift+S: S is Split",
  },
  {
    id: "edit.split",
    keys: ["S"],
    bareKey: true,
    requireShift: false,
    noRepeat: true,
    notes:
      "S: split at the playhead, or at both edges of the selected words or range, as one undo step",
    collision:
      "S splits; Shift+S solos the targeted track; Mod+K splits at the playhead",
  },
  {
    id: "edit.hear",
    keys: ["Space", " "],
    bareKey: true,
    requireShift: true,
    noRepeat: true,
    notes: "Shift+Space: hear the selection",
  },
  {
    id: "edit.hearBefore",
    keys: ["A"],
    bareKey: true,
    requireShift: false,
    noRepeat: true,
    notes: "A: the suggestion as it is now",
  },
  {
    id: "transport.hearOriginal",
    keys: ["A"],
    bareKey: true,
    requireShift: false,
    noRepeat: true,
    release: true,
    notes:
      "A with no suggestion selected: hold to hear the original (the Player's Original button)",
  },
  {
    id: "edit.hearAfter",
    keys: ["B"],
    bareKey: true,
    requireShift: false,
    noRepeat: true,
    notes: "B: hear the suggestion applied",
  },
  {
    id: "edit.keep",
    keys: ["X"],
    bareKey: true,
    requireShift: false,
    noRepeat: true,
    notes:
      "X: keep what is cut or reject the selected suggestion; Mod+X is Cut to the clipboard",
  },
  {
    id: "edit.inspect",
    keys: ["I"],
    bareKey: true,
    requireShift: false,
    noRepeat: true,
    notes: "I: open or close the Inspector for the selection; Mod+I is Import",
  },
  {
    id: "edit.more",
    keys: ["."],
    bareKey: true,
    noRepeat: true,
    notes: ".: open the Action bar's More menu; Shift+. is Playback speed",
  },
  {
    id: "comment.draftAt",
    keys: ["C"],
    bareKey: true,
    requireShift: false,
    noRepeat: true,
    notes: "C: comment on the selection, else at the playhead; Mod+C is Copy",
  },
  {
    id: "edit.addChapter",
    keys: ["C"],
    bareKey: true,
    requireShift: true,
    noRepeat: true,
    notes: "Shift+C: add a chapter at the playhead",
  },
  {
    id: "view.zoomIn",
    keys: ["=", "+"],
    bareKey: true,
    notes: "Timeline focused; also numpad +",
  },
  {
    id: "view.zoomOut",
    keys: ["-"],
    bareKey: true,
    notes: "Timeline focused; also numpad -",
  },
  {
    id: "view.zoomToSelection",
    keys: ["Z"],
    bareKey: true,
    requireMod: false,
    requireShift: false,
    notes: "Edit stage; Mod+Z is Undo",
  },
  {
    id: "view.fit",
    keys: ["\\"],
    bareKey: true,
    notes: "Timeline focused",
  },
  {
    id: "view.toggleScript",
    keys: ["T"],
    bareKey: true,
    requireShift: false,
    notes: "Edit stage",
  },
  {
    id: "view.scriptFocus",
    keys: ["T"],
    bareKey: true,
    requireShift: true,
    notes: "Shift+T: Edit stage",
  },
  {
    id: "view.waveformZoomIn",
    keys: ["ArrowUp"],
    bareKey: true,
    requireShift: true,
    notes: "Shift+ArrowUp: timeline focused",
  },
  {
    id: "view.waveformZoomOut",
    keys: ["ArrowDown"],
    bareKey: true,
    requireShift: true,
    notes: "Shift+ArrowDown: timeline focused",
  },
  {
    id: "view.trackHeightIncrease",
    keys: ["=", "+"],
    bareKey: false,
    requireAlt: true,
    notes: "Alt+=: timeline focused; 72 / 104 / 144 / 192 / 240 px",
  },
  {
    id: "view.trackHeightDecrease",
    keys: ["-"],
    bareKey: false,
    requireAlt: true,
    notes: "Alt+-: timeline focused",
  },
  {
    id: "ui.toggleCommandPalette",
    keys: ["/", "?"],
    bareKey: true,
    notes: "Also Shift+/",
  },
  {
    id: "render.refreshMix",
    keys: [],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    notes: "Commands and shortcuts only: rebuild stems/premix",
  },
  {
    id: "export.bounce",
    keys: [],
    bareKey: false,
    requireMod: true,
    requireShift: true,
    notes:
      "Commands and shortcuts only: exports the whole episode's audible tracks in place (export/bounces/)",
  },
  {
    id: "export.deliverables",
    keys: ["E"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    noRepeat: true,
    notes:
      "Mod+E: with one range or words selected, exports that range unmastered in place (export/bounces/) and keeps the stage; otherwise opens Deliver for the mastered export/ via PipelineService (or starts Editor export when offered). The Edit action bar Export verb also exports the tracks or the whole episode unmastered in place",
  },
  {
    id: "project.new",
    keys: [],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    notes: "Commands and shortcuts only",
  },
  {
    id: "project.home",
    keys: ["O"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    notes: "Mod+O: Home. Open project… is in Commands and shortcuts",
  },
  {
    id: "track.add",
    keys: [],
    bareKey: false,
    requireMod: true,
    requireShift: true,
    notes: "Commands and shortcuts only",
  },
  {
    id: "media.import",
    keys: ["I"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    notes: "Mod+I: Menu or drop on arrange",
  },
] as const;

function isKeymapCategory(
  category: CommandCategory,
): category is KeymapCategory {
  return (KEYMAP_CATEGORY_ORDER as readonly string[]).includes(category);
}

function joinCatalog(binding: KeyBinding): KeymapCommand {
  const def = COMMANDS[binding.id];
  if (!def || !isKeymapCategory(def.category)) {
    throw new Error(
      `keymap: ${binding.id} needs a catalog command in a keymap category`,
    );
  }
  const { category, label, when } = def;
  return { ...binding, category, label, when };
}

export const KEYMAP_COMMANDS: readonly KeymapCommand[] =
  KEY_BINDINGS.map(joinCatalog);

export { SHARED_KEY_ORDER, type SharedKeyOrder } from "./sharedKeyOrder";

const SHARED_KEY_RANK: ReadonlyMap<string, number> = new Map(
  SHARED_KEY_ORDER.flatMap(({ order }) => order.map((id, i) => [id, i])),
);

/** The user's keys for a row; a laptop alias keeps its own chord. */
function rowOverride(cmd: KeymapCommand): string[] | undefined {
  return cmd.laptopAlias ? undefined : getKeymapOverride(cmd.id);
}

function shiftRequired(cmd: KeymapCommand): boolean | undefined {
  return cmd.shiftOnDefaultKey && getKeymapOverride(cmd.id)
    ? undefined
    : cmd.requireShift;
}

function shortcutParts(
  cmd: KeymapCommand,
  primary = rowOverride(cmd)?.[0] ?? cmd.keys[0],
): string[] {
  // A remap replaces the key only; Mod/Shift still apply (see effectiveKeys).
  if (cmd.keys.length === 0 || !primary) {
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
  parts.push(cmd.displayKeys ?? primary);
  return parts;
}

/** Catalog form (`Mod+E`) — docs, cheatsheet, tooltips. */
export function formatShortcutKeys(cmd: KeymapCommand): string {
  return shortcutParts(cmd).join("+");
}

/**
 * Menu form: platform modifiers instead of `Mod` (⌘⇧B on Apple platforms,
 * Ctrl+Shift+B elsewhere).
 */
export function displayShortcutKeys(
  cmd: KeymapCommand,
  apple: boolean,
): string {
  return formatDisplayShortcutParts(shortcutParts(cmd), apple);
}

/** The row whose chord labels show for a command (see {@link KeyBinding.laptopAlias}). */
function shownRow(
  commandId: string,
  apple: boolean,
): KeymapCommand | undefined {
  const alias =
    apple && !getKeymapOverride(commandId)
      ? KEYMAP_COMMANDS.find((c) => c.id === commandId && c.laptopAlias)
      : undefined;
  return alias ?? keymapCommandById(commandId);
}

/** Menu-form shortcut for a command id, or undefined when it has no binding. */
export function displayShortcutFor(
  commandId: string,
  apple: boolean = isApplePlatform(),
): string | undefined {
  const cmd = shownRow(commandId, apple);
  return cmd ? displayShortcutKeys(cmd, apple) || undefined : undefined;
}

/** Every chord a remap holds, else the one shown chord. */
export function shortcutChoicesFor(
  commandId: string,
  apple: boolean = isApplePlatform(),
): string[] {
  const cmd = keymapCommandById(commandId);
  const keys = getKeymapOverride(commandId);
  if (cmd && keys && keys.length > 1) {
    return keys.map((key) =>
      formatDisplayShortcutParts(shortcutParts(cmd, key), apple),
    );
  }
  const shown = displayShortcutFor(commandId, apple);
  return shown ? [shown] : [];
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

/** `aria-keyshortcuts` value (e.g. `Meta+Shift+B`) for a command id. */
export function ariaKeyShortcutsFor(
  commandId: string,
  apple: boolean = isApplePlatform(),
): string | undefined {
  const cmd = shownRow(commandId, apple);
  return cmd ? formatAriaShortcutParts(shortcutParts(cmd), apple) : undefined;
}

/** A command's main row: the one a remap changes. */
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
  return rowOverride(cmd) ?? [...cmd.keys];
}

function modifierOf(cmd: KeymapCommand): "alt" | "mod" | "bare" {
  return cmd.requireAlt ? "alt" : cmd.requireMod ? "mod" : "bare";
}

/** The Shift rule a remap to `key` would run under. */
function remapShift(cmd: KeymapCommand, key: string): boolean | undefined {
  if (cmd.shiftKeys?.includes(key)) return true;
  return cmd.shiftOnDefaultKey ? undefined : cmd.requireShift;
}

/**
 * US keys that type another character with Shift held. "-" and "/" are left
 * out because the numpad types them with Shift too.
 */
const LOST_UNDER_SHIFT = /^[`0-9=[\]\\;',.]$/;

/**
 * True when the command's Shift rule may keep the typed key from matching:
 * Redo (Mod+Shift) on "1", or "?" on a row that excludes Shift. Other layouts
 * and the Mac numpad can still type some of these, so callers warn, not refuse.
 */
export function remapMayNotFire(commandId: string, typed: string): boolean {
  const target = keymapCommandById(commandId);
  const key = normalizeRemapKey(typed);
  if (!target) {
    return false;
  }
  const shift = remapShift(target, key);
  return shift === true
    ? LOST_UNDER_SHIFT.test(key)
    : shift === false && key === "?";
}

/**
 * The keys to store for a remap that may not fire: the ones that work now (the
 * defaults if none does), then the typed one.
 */
export function keysWithDoubtfulRemap(
  commandId: string,
  typed: string,
): string[] {
  const target = keymapCommandById(commandId);
  const key = normalizeRemapKey(typed);
  if (!target) {
    return [key];
  }
  const working = (keys: string[]) =>
    keys
      .map(normalizeRemapKey)
      .filter((k) => k && k !== key && !remapMayNotFire(commandId, k));
  const current = working(effectiveKeys(target));
  return [
    ...(current.length
      ? current
      : working(target.keys).filter((k) => !defaultKeyHolder(commandId, k))),
    key,
  ];
}

function holdsChord(
  cmd: KeymapCommand,
  key: string,
  shift: boolean | undefined,
): boolean {
  const wanted = key.toUpperCase();
  const keys = effectiveKeys(cmd);
  if (cmd.shiftedGlyph && !getKeymapOverride(cmd.id)) {
    keys.push(cmd.shiftedGlyph);
  }
  return keys.some(
    (k) =>
      k.toUpperCase() === wanted &&
      shiftCompatible(
        shift,
        cmd.shiftKeys?.includes(k) ? true : shiftRequired(cmd),
      ),
  );
}

function shiftCompatible(
  a: boolean | undefined,
  b: boolean | undefined,
): boolean {
  return a === undefined || b === undefined || a === b;
}

/**
 * A remapped command that holds one of this command's default chords, so that
 * going back to `key` would put both on it. Chords the two already share by
 * default (C, M, Escape) do not count while the holder keeps its default Shift rule.
 */
export function defaultKeyHolder(
  commandId: string,
  key: string,
): KeymapCommand | undefined {
  const target = keymapCommandById(commandId);
  if (!target) {
    return undefined;
  }
  const shift = target.shiftKeys?.includes(key) ? true : target.requireShift;
  return KEYMAP_COMMANDS.find(
    (cmd) =>
      cmd.id !== commandId &&
      modifierOf(cmd) === modifierOf(target) &&
      getKeymapOverride(cmd.id) !== undefined &&
      !(
        shiftRequired(cmd) === cmd.requireShift &&
        cmd.keys.some((k) => k.toUpperCase() === key.toUpperCase()) &&
        shiftCompatible(shift, cmd.requireShift)
      ) &&
      holdsChord(cmd, key, shift),
  );
}

/** The first default key of a remapped command that another command holds now. */
export function restoreConflict(
  commandId: string,
): { key: string; holder: KeymapCommand } | undefined {
  const target = keymapCommandById(commandId);
  if (!target || !getKeymapOverride(commandId)) {
    return undefined;
  }
  for (const key of [...target.keys, target.shiftedGlyph]) {
    const holder = key ? defaultKeyHolder(commandId, key) : undefined;
    if (key && holder) {
      return { key, holder };
    }
  }
  return undefined;
}

/**
 * Another command whose chord the remap would take, or undefined. A remap keeps
 * the command's own Mod, Alt and Shift rules, so the typed text is reduced to
 * the key that gets stored and compared under those rules.
 */
export function remapConflict(
  commandId: string,
  typed: string,
): KeymapCommand | undefined {
  const target = keymapCommandById(commandId);
  const key = normalizeRemapKey(typed);
  if (!target || !key) {
    return undefined;
  }
  const shift = remapShift(target, key);
  return KEYMAP_COMMANDS.find(
    (cmd) =>
      cmd.id !== commandId &&
      modifierOf(cmd) === modifierOf(target) &&
      holdsChord(cmd, key, shift),
  );
}

type MatchableKeyEvent = Pick<
  KeyboardEvent,
  "key" | "code" | "metaKey" | "ctrlKey" | "altKey" | "shiftKey"
>;

export function matchKeymapCommands(
  e: MatchableKeyEvent,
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
  const physicalRows: KeymapCommand[] = [];

  for (const cmd of KEYMAP_COMMANDS) {
    const shift = shiftRequired(cmd);
    if (cmd.requireAlt) {
      if (!e.altKey || mod) {
        continue;
      }
    } else if (cmd.requireMod) {
      if (!mod || e.altKey) {
        continue;
      }
    } else if (cmd.bareKey !== false && hasCommandModifier(e)) {
      continue;
    }
    if (shift === true && !e.shiftKey) {
      continue;
    }
    if (shift === false && e.shiftKey) {
      continue;
    }
    if (cmd.physical) {
      physicalRows.push(cmd);
      continue;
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
  const digit = physicalDigitFor(e, out.length > 0);
  if (digit) {
    out.push(
      ...physicalRows.filter((cmd) => effectiveKeys(cmd).includes(digit)),
    );
  }
  if (out.length === 0) {
    out.push(...shiftedGlyphFallback(e));
  }
  if (out.length === 0 && !e.altKey) {
    const key = latinKeyOf(e);
    // With Shift the key's sign isn't what a US layout types there.
    if (key && (!e.shiftKey || /^[a-z]$/.test(key))) {
      const { code, metaKey, ctrlKey, altKey, shiftKey } = e;
      return matchKeymapCommands(
        { key, code, metaKey, ctrlKey, altKey, shiftKey },
        apple,
      );
    }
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
function shiftedGlyphFallback(e: MatchableKeyEvent): KeymapCommand[] {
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
  e: MatchableKeyEvent,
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
  e: Pick<KeyboardEvent, "shiftKey" | "key"> & {
    readonly code?: string;
    readonly repeat?: boolean;
  },
  commandId: string,
): Record<string, unknown> {
  if (commandId === "video.switchAngle" || commandId === "video.previewAngle") {
    return { index: Number(physicalKey(e)) - 1 };
  }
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
