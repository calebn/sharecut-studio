import type { ContextPredicateId } from "../commands/types";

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

export type KeymapCategory = (typeof KEYMAP_CATEGORY_ORDER)[number];

export type KeyBinding = {
  id: string;
  /** Display / match keys (e.g. V, ArrowLeft, Space). */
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
  /** A held key runs it once: a toggle must not flip back and forth, nor an edit be saved again. */
  noRepeat?: boolean;
  /** The command runs after the key is held this long; a shorter press does nothing. */
  holdMs?: number;
  /**
   * The command runs with `{ on: true }` as the key goes down and `{ on: false }`
   * when it comes up, the window blurs, the tab hides or an overlay opens.
   */
  release?: boolean;
  /** Its digits match by key position. A Mod row's digits do too, when no row names the character typed. */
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
