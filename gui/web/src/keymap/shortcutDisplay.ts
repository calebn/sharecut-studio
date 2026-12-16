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
const ARIA_MODIFIERS_APPLE: Record<string, string> = { Mod: "Meta" };
const ARIA_MODIFIERS_OTHER: Record<string, string> = { Mod: "Control" };

export function formatDisplayShortcutParts(
  parts: readonly string[],
  apple: boolean,
): string {
  const mapped = parts.map((part) => {
    const modifier = apple ? APPLE_MODIFIERS[part] : OTHER_MODIFIERS[part];
    const key =
      KEY_GLYPHS[part] ?? (part.length === 1 ? part.toUpperCase() : part);
    return modifier ?? key;
  });
  return apple ? mapped.join("") : mapped.join("+");
}

export function formatAriaShortcutParts(
  parts: readonly string[],
  apple: boolean,
): string | undefined {
  if (!parts.length) return undefined;
  const modifiers = apple ? ARIA_MODIFIERS_APPLE : ARIA_MODIFIERS_OTHER;
  return parts
    .map(
      (part) =>
        modifiers[part] ?? (part.length === 1 ? part.toUpperCase() : part),
    )
    .join("+");
}
