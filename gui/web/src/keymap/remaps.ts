/**
 * Optional user key remaps (localStorage). Default bindings stay in registry.ts.
 * Empty / missing override → use catalog keys.
 */

import { readLocal, removeLocal, writeLocal } from "../utils/storage";

const STORAGE_KEY = "sharecut.keymap.overrides";

export type KeymapOverrides = Record<string, string[]>;

let memory: KeymapOverrides | null = null;
/** The browser refused the last save (full or blocked), so only `memory` has it. */
let unsaved = false;

/** Remaps saved under command ids that were renamed or removed; null = removed. */
const RENAMED_COMMANDS: Readonly<Record<string, string | null>> = {
  "focus.default": null,
  "focus.timeline": null,
  "focus.text": null,
  "focus.review": null,
  "focus.cycle": null,
  "layout.default": null,
  "layout.timeline": null,
  "layout.text": null,
  "layout.review": null,
  // The Select and Blade tools and Comment mode are gone (Alt-click splits).
  "tool.select": null,
  "tool.blade": null,
  "review.toggleCommentMode": null,
  "review.exitCommentMode": null,
  // Mute is one verb on what is selected; the track mute is its fallback.
  "track.muteToggle": "edit.mute",
};

/** Move renamed ids to their new id (an existing remap there wins); drop removed ones. */
function migrateRenamed(saved: KeymapOverrides): KeymapOverrides | null {
  let next: KeymapOverrides | null = null;
  for (const [oldId, newId] of Object.entries(RENAMED_COMMANDS)) {
    const keys = saved[oldId];
    if (keys === undefined) {
      continue;
    }
    next ??= { ...saved };
    delete next[oldId];
    if (newId && next[newId] === undefined) {
      next[newId] = keys;
    }
  }
  return next;
}

/** Parse stored overrides; anything but a plain JSON object (null, array, scalar, bad JSON) is no remaps. */
function parseOverrides(raw: string | null): KeymapOverrides {
  if (!raw) {
    return {};
  }
  try {
    const parsed: unknown = JSON.parse(raw);
    return typeof parsed === "object" &&
      parsed !== null &&
      !Array.isArray(parsed)
      ? (parsed as KeymapOverrides)
      : {};
  } catch {
    return {};
  }
}

function readStorage(): KeymapOverrides {
  if (memory) {
    return memory;
  }
  const saved = parseOverrides(readLocal(STORAGE_KEY));
  const migrated = migrateRenamed(saved);
  if (migrated) {
    writeStorage(migrated);
    return migrated;
  }
  memory = saved;
  return saved;
}

function writeStorage(next: KeymapOverrides): void {
  memory = next;
  unsaved = !writeLocal(STORAGE_KEY, JSON.stringify(next));
}

/**
 * A remap replaces the command's key only; its Mod/Shift requirements stay
 * (the matcher applies them). Typed combos like "Mod+Shift+X" keep their last
 * segment ("Mod++" names the plus key), so display and matching agree.
 */
export function normalizeRemapKey(value: string): string {
  const parts = value.split("+").map((part) => part.trim());
  return parts.at(-1) || (parts.at(-2) === "" ? "+" : "");
}

export function getKeymapOverride(commandId: string): string[] | undefined {
  const keys = (readStorage()[commandId] ?? [])
    .map(normalizeRemapKey)
    .filter(Boolean);
  return keys.length ? keys : undefined;
}

/** The remaps to change: another window may have saved some since this one read them. */
function latest(): KeymapOverrides {
  forget();
  return readStorage();
}

function forget(): void {
  if (!unsaved) memory = null;
}

if (typeof window !== "undefined") {
  window.addEventListener("storage", (event) => {
    if (event.key === STORAGE_KEY || event.key === null) forget();
  });
}

export function setKeymapOverride(commandId: string, keys: string[]): void {
  const normalized = keys.map(normalizeRemapKey).filter(Boolean);
  const next = { ...latest(), [commandId]: normalized };
  writeStorage(next);
}

export function clearKeymapOverride(commandId: string): void {
  const next = { ...latest() };
  delete next[commandId];
  writeStorage(next);
}

export function clearAllKeymapOverrides(): void {
  writeStorage({});
}

/** Test helper — reset in-memory + storage. */
export function _resetKeymapOverridesForTests(): void {
  memory = null;
  unsaved = false;
  removeLocal(STORAGE_KEY);
}
