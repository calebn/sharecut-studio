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

export const PRINTABLE_ASCII_KEY = /^[\x21-\x7e]$/;

export function keyFromCode(code: string | undefined): string | null {
  if (!code) return null;
  const letter = /^Key([A-Z])$/.exec(code);
  if (letter) return letter[1] ?? null;
  const digit = /^(?:Digit|Numpad)([0-9])$/.exec(code);
  if (digit) return digit[1] ?? null;
  return PUNCTUATION_CODE_KEYS[code] ?? null;
}

// "µ" is of no script, and typed on Latin layouts.
const OWN_SCRIPT = /[\p{Script=Latin}\p{Script=Common}]/u;

/**
 * The Latin letter or sign on this key when the layout types a letter of another script
 * there (Cyrillic, Greek, Hebrew), which no shortcut names; null for any other press.
 */
export function latinKeyOf(e: {
  readonly key: string;
  readonly code?: string;
}): string | null {
  if (!/^\p{L}$/u.test(e.key) || OWN_SCRIPT.test(e.key)) return null;
  return keyFromCode(e.code)?.toLowerCase() ?? null;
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

export function physicalDigitFor(
  e: {
    readonly key: string;
    readonly code?: string;
    readonly shiftKey: boolean;
  },
  characterClaimed: boolean,
): string | null {
  const digit = physicalKey(e);
  if (digit === null || characterClaimed) return null;
  if (e.shiftKey && e.key !== digit) return null;
  return digit;
}
