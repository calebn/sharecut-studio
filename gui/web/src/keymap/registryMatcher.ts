import {
  keyFromCode,
  latinKeyOf,
  PRINTABLE_ASCII_KEY,
  physicalDigitFor,
} from "./physicalKeys";
import { shiftRequired } from "./registryFormat";
import { effectiveKeys } from "./registryRemaps";
import type { KeymapCommand } from "./registryTypes";
import { getKeymapOverride } from "./remaps";
import { SHARED_KEY_ORDER } from "./sharedKeyOrder";
import { hasCommandModifier } from "./typing";

const SHARED_KEY_RANK: ReadonlyMap<string, number> = new Map(
  SHARED_KEY_ORDER.flatMap(({ order }) => order.map((id, i) => [id, i])),
);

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

export type MatchableKeyEvent = Pick<
  KeyboardEvent,
  "key" | "code" | "metaKey" | "ctrlKey" | "altKey" | "shiftKey"
> &
  Partial<Pick<KeyboardEvent, "getModifierState">>;

const ASCII_SIGN = /^[!-/:-@[-`{-~]$/;

/**
 * The press as its bare sign, when the layout needs AltGr or Option to type it ("]" on German).
 * Null for a chord: off Apple platforms only AltGraph types, and Alt or Ctrl+Alt does not.
 */
function signTypedWithAlt(
  e: MatchableKeyEvent,
  apple: boolean,
): MatchableKeyEvent | null {
  if (!e.altKey || e.metaKey || !ASCII_SIGN.test(e.key)) return null;
  const typed = apple ? !e.ctrlKey : e.getModifierState?.("AltGraph") === true;
  if (!typed) return null;
  // Without the code, only the sign itself can match.
  return {
    key: e.key,
    code: "",
    metaKey: false,
    ctrlKey: false,
    altKey: false,
    shiftKey: e.shiftKey,
  };
}

export function matchKeymapCommandsIn(
  commands: readonly KeymapCommand[],
  e: MatchableKeyEvent,
  apple: boolean,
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

  for (const cmd of commands) {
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
    } else if (cmd.requireMod) {
      physicalRows.push(cmd);
    }
  }
  const digit = physicalDigitFor(e, out.length > 0);
  if (out.length === 0) {
    const sign = signTypedWithAlt(e, apple);
    if (sign) out.push(...matchKeymapCommandsIn(commands, sign, apple));
  }
  if (digit) {
    out.push(
      ...physicalRows.filter((cmd) => effectiveKeys(cmd).includes(digit)),
    );
  }
  if (out.length === 0) {
    out.push(...shiftedGlyphFallbackIn(commands, e));
  }
  if (out.length === 0 && !e.altKey) {
    const key = latinKeyOf(e);
    // With Shift the key's sign isn't what a US layout types there.
    if (key && (!e.shiftKey || /^[a-z]$/.test(key))) {
      const { code, metaKey, ctrlKey, altKey, shiftKey } = e;
      return matchKeymapCommandsIn(
        commands,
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
function shiftedGlyphFallbackIn(
  commands: readonly KeymapCommand[],
  e: MatchableKeyEvent,
): KeymapCommand[] {
  if (!e.shiftKey || e.metaKey || e.ctrlKey || e.altKey) return [];
  // A letter or digit means another layout's own key (Dvorak's Shift+E on the physical Period key).
  if (/^[\p{L}\p{N}]$/u.test(e.key)) return [];
  return commands.filter(
    (cmd) =>
      cmd.shiftedGlyph &&
      !getKeymapOverride(cmd.id) &&
      cmd.keys.some((k) => keyFromCode(e.code) === k),
  );
}

export function ignoresKeyRepeat(
  e: Pick<KeyboardEvent, "repeat">,
  cmd: Pick<KeymapCommand, "noRepeat">,
): boolean {
  return e.repeat && cmd.noRepeat === true;
}
