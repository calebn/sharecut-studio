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
import type { CommandCategory } from "../commands/types";
import { isApplePlatform } from "../utils/platform";
import { physicalKey } from "./physicalKeys";
import {
  ariaKeyShortcutsForIn,
  displayShortcutForIn,
  displayShortcutKeys,
  formatShortcutKeys,
  keymapByCategoryIn,
  keymapCommandByIdIn,
  shortcutChoicesForIn,
  titleWithShortcutIn,
} from "./registryFormat";
import { HISTORY_KEY_BINDINGS } from "./registryHistory";
import {
  ignoresKeyRepeat,
  type MatchableKeyEvent,
  matchKeymapCommandsIn,
} from "./registryMatcher";
import {
  defaultKeyHolderIn,
  keysWithDoubtfulRemapIn,
  remapConflictIn,
  remapMayNotFireIn,
  restoreConflictIn,
} from "./registryRemaps";
import {
  KEYMAP_CATEGORY_ORDER,
  type KeyBinding,
  type KeymapCategory,
  type KeymapCommand,
} from "./registryTypes";
import { VIDEO_KEY_BINDINGS } from "./registryVideo";
import { VIEW_KEY_BINDINGS } from "./registryView";

export {
  KEYMAP_CATEGORY_ORDER,
  type KeyBinding,
  type KeymapCategory,
  type KeymapCommand,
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
    noRepeat: true,
    notes: "Mod+X",
  },
  {
    id: "edit.paste",
    keys: ["V"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    noRepeat: true,
    notes: "Mod+V: same-track at playhead",
  },
  {
    id: "track.remove",
    keys: ["Backspace", "Delete"],
    bareKey: true,
    noRepeat: true,
    notes: "Before edit.delete: inspector track selection only",
  },
  {
    id: "track.moveUp",
    keys: ["ArrowUp"],
    bareKey: true,
    requireShift: false,
    noRepeat: true,
    notes: "Inspector track selected",
  },
  {
    id: "track.moveDown",
    keys: ["ArrowDown"],
    bareKey: true,
    requireShift: false,
    noRepeat: true,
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
    noRepeat: true,
    notes: "Mod+Backspace",
  },
  {
    id: "edit.bladeCut",
    keys: ["K"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    noRepeat: true,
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
  ...VIEW_KEY_BINDINGS,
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
export { displayShortcutKeys, formatShortcutKeys, ignoresKeyRepeat };

/** Menu-form shortcut for a command id, or undefined when it has no binding. */
export function displayShortcutFor(
  commandId: string,
  apple: boolean = isApplePlatform(),
): string | undefined {
  return displayShortcutForIn(KEYMAP_COMMANDS, commandId, apple);
}

/** Every chord a remap holds, else the one shown chord. */
export function shortcutChoicesFor(
  commandId: string,
  apple: boolean = isApplePlatform(),
): string[] {
  return shortcutChoicesForIn(KEYMAP_COMMANDS, commandId, apple);
}

/** `Label (⌘1)` tooltip; the bare label when the command has no shortcut. */
export function titleWithShortcut(
  label: string,
  commandId: string,
  apple: boolean = isApplePlatform(),
): string {
  return titleWithShortcutIn(KEYMAP_COMMANDS, label, commandId, apple);
}

/** `aria-keyshortcuts` value (e.g. `Meta+Shift+B`) for a command id. */
export function ariaKeyShortcutsFor(
  commandId: string,
  apple: boolean = isApplePlatform(),
): string | undefined {
  return ariaKeyShortcutsForIn(KEYMAP_COMMANDS, commandId, apple);
}

/** A command's main row: the one a remap changes. */
export function keymapCommandById(id: string): KeymapCommand | undefined {
  return keymapCommandByIdIn(KEYMAP_COMMANDS, id);
}

export function keymapByCategory(): Record<KeymapCategory, KeymapCommand[]> {
  return keymapByCategoryIn(KEYMAP_COMMANDS);
}

/**
 * True when the command's Shift rule may keep the typed key from matching:
 * Redo (Mod+Shift) on "1", or "?" on a row that excludes Shift. Other layouts
 * and the Mac numpad can still type some of these, so callers warn, not refuse.
 */
export function remapMayNotFire(commandId: string, typed: string): boolean {
  return remapMayNotFireIn(KEYMAP_COMMANDS, commandId, typed);
}

/**
 * The keys to store for a remap that may not fire: the ones that work now (the
 * defaults if none does), then the typed one.
 */
export function keysWithDoubtfulRemap(
  commandId: string,
  typed: string,
): string[] {
  return keysWithDoubtfulRemapIn(KEYMAP_COMMANDS, commandId, typed);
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
  return defaultKeyHolderIn(KEYMAP_COMMANDS, commandId, key);
}

/** The first default key of a remapped command that another command holds now. */
export function restoreConflict(
  commandId: string,
): { key: string; holder: KeymapCommand } | undefined {
  return restoreConflictIn(KEYMAP_COMMANDS, commandId);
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
  return remapConflictIn(KEYMAP_COMMANDS, commandId, typed);
}

export function matchKeymapCommands(
  e: MatchableKeyEvent,
  apple: boolean = isApplePlatform(),
): KeymapCommand[] {
  return matchKeymapCommandsIn(KEYMAP_COMMANDS, e, apple);
}

/** First keymap row that matches the event (ignores when-clauses). */
export function matchKeymapCommand(
  e: MatchableKeyEvent,
  apple: boolean = isApplePlatform(),
): KeymapCommand | null {
  return matchKeymapCommands(e, apple)[0] ?? null;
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
