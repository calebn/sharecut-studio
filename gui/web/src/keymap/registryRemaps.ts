import {
  keymapCommandByIdIn,
  rowOverride,
  shiftRequired,
} from "./registryFormat";
import type { KeymapCommand } from "./registryTypes";
import { getKeymapOverride, normalizeRemapKey } from "./remaps";

export function effectiveKeys(cmd: KeymapCommand): string[] {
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

export function remapMayNotFireIn(
  commands: readonly KeymapCommand[],
  commandId: string,
  typed: string,
): boolean {
  const target = keymapCommandByIdIn(commands, commandId);
  const key = normalizeRemapKey(typed);
  if (!target) {
    return false;
  }
  const shift = remapShift(target, key);
  return shift === true
    ? LOST_UNDER_SHIFT.test(key)
    : shift === false && key === "?";
}

export function keysWithDoubtfulRemapIn(
  commands: readonly KeymapCommand[],
  commandId: string,
  typed: string,
): string[] {
  const target = keymapCommandByIdIn(commands, commandId);
  const key = normalizeRemapKey(typed);
  if (!target) {
    return [key];
  }
  const working = (keys: string[]) =>
    keys
      .map(normalizeRemapKey)
      .filter(
        (k) => k && k !== key && !remapMayNotFireIn(commands, commandId, k),
      );
  const current = working(effectiveKeys(target));
  return [
    ...(current.length
      ? current
      : working(target.keys).filter(
          (k) => !defaultKeyHolderIn(commands, commandId, k),
        )),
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

export function defaultKeyHolderIn(
  commands: readonly KeymapCommand[],
  commandId: string,
  key: string,
): KeymapCommand | undefined {
  const target = keymapCommandByIdIn(commands, commandId);
  if (!target) {
    return undefined;
  }
  const shift = target.shiftKeys?.includes(key) ? true : target.requireShift;
  return commands.find(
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

export function restoreConflictIn(
  commands: readonly KeymapCommand[],
  commandId: string,
): { key: string; holder: KeymapCommand } | undefined {
  const target = keymapCommandByIdIn(commands, commandId);
  if (!target || !getKeymapOverride(commandId)) {
    return undefined;
  }
  for (const key of [...target.keys, target.shiftedGlyph]) {
    const holder = key
      ? defaultKeyHolderIn(commands, commandId, key)
      : undefined;
    if (key && holder) {
      return { key, holder };
    }
  }
  return undefined;
}

export function remapConflictIn(
  commands: readonly KeymapCommand[],
  commandId: string,
  typed: string,
): KeymapCommand | undefined {
  const target = keymapCommandByIdIn(commands, commandId);
  const key = normalizeRemapKey(typed);
  if (!target || !key) {
    return undefined;
  }
  const shift = remapShift(target, key);
  return commands.find(
    (cmd) =>
      cmd.id !== commandId &&
      modifierOf(cmd) === modifierOf(target) &&
      holdsChord(cmd, key, shift),
  );
}
