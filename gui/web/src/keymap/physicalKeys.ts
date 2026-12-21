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
export const PRINTABLE_ASCII_KEY = /^[\x21-\x7e]$/;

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
export function keyFromCode(code: string | undefined): string | null {
  if (!code) return null;
  const letter = /^Key([A-Z])$/.exec(code);
  if (letter) return letter[1] ?? null;
  const digit = /^(?:Digit|Numpad)([0-9])$/.exec(code);
  if (digit) return digit[1] ?? null;
  return PUNCTUATION_CODE_KEYS[code] ?? null;
}

export function physicalKey(e: {
  readonly key: string;
  readonly code?: string;
}): string | null {
  const digit = /^Digit([0-9])$/.exec(e.code ?? "");
  if (digit) return digit[1] ?? null;
  const pad = /^Numpad([0-9])$/.exec(e.code ?? "");
  if (pad && e.key === pad[1]) return pad[1] ?? null;
  return null;
}
