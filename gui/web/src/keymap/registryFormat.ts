import {
  KEYMAP_CATEGORY_ORDER,
  type KeymapCategory,
  type KeymapCommand,
} from "./registryTypes";
import { getKeymapOverride } from "./remaps";
import {
  formatAriaShortcutParts,
  formatDisplayShortcutParts,
} from "./shortcutDisplay";

/** The user's keys for a row; a laptop alias keeps its own chord. */
export function rowOverride(cmd: KeymapCommand): string[] | undefined {
  return cmd.laptopAlias ? undefined : getKeymapOverride(cmd.id);
}

export function shiftRequired(cmd: KeymapCommand): boolean | undefined {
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
  commands: readonly KeymapCommand[],
  commandId: string,
  apple: boolean,
): KeymapCommand | undefined {
  const alias =
    apple && !getKeymapOverride(commandId)
      ? commands.find((c) => c.id === commandId && c.laptopAlias)
      : undefined;
  return alias ?? keymapCommandByIdIn(commands, commandId);
}

export function keymapCommandByIdIn(
  commands: readonly KeymapCommand[],
  id: string,
): KeymapCommand | undefined {
  return commands.find((c) => c.id === id);
}

export function displayShortcutForIn(
  commands: readonly KeymapCommand[],
  commandId: string,
  apple: boolean,
): string | undefined {
  const cmd = shownRow(commands, commandId, apple);
  return cmd ? displayShortcutKeys(cmd, apple) || undefined : undefined;
}

export function shortcutChoicesForIn(
  commands: readonly KeymapCommand[],
  commandId: string,
  apple: boolean,
): string[] {
  const cmd = keymapCommandByIdIn(commands, commandId);
  const keys = getKeymapOverride(commandId);
  if (cmd && keys && keys.length > 1) {
    return keys.map((key) =>
      formatDisplayShortcutParts(shortcutParts(cmd, key), apple),
    );
  }
  const shown = displayShortcutForIn(commands, commandId, apple);
  return shown ? [shown] : [];
}

export function titleWithShortcutIn(
  commands: readonly KeymapCommand[],
  label: string,
  commandId: string,
  apple: boolean,
): string {
  const shortcut = displayShortcutForIn(commands, commandId, apple);
  return shortcut ? `${label} (${shortcut})` : label;
}

export function ariaKeyShortcutsForIn(
  commands: readonly KeymapCommand[],
  commandId: string,
  apple: boolean,
): string | undefined {
  const cmd = shownRow(commands, commandId, apple);
  return cmd ? formatAriaShortcutParts(shortcutParts(cmd), apple) : undefined;
}

export function keymapByCategoryIn(
  commands: readonly KeymapCommand[],
): Record<KeymapCategory, KeymapCommand[]> {
  const out = Object.fromEntries(
    KEYMAP_CATEGORY_ORDER.map((category) => [category, []]),
  ) as unknown as Record<KeymapCategory, KeymapCommand[]>;
  for (const cmd of commands) {
    out[cmd.category].push(cmd);
  }
  return out;
}
