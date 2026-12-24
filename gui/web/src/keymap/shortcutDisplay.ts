import { isApplePlatform } from "../utils/platform";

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

/** Catalog chords written in prose (`Mod+K`) in the platform's form (⌘K, Ctrl+K). */
export function formatChordsInText(text: string, apple: boolean): string {
  return text.replace(/\b(?:(?:Mod|Shift|Alt)\+)+(?=\S)/g, (chord) => {
    const modifiers = formatDisplayShortcutParts(
      chord.split("+").filter(Boolean),
      apple,
    );
    return apple ? modifiers : `${modifiers}+`;
  });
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

/**
 * The display form of an `aria-keyshortcuts` chord (`Control+Shift+A` or
 * `Meta+A`), so a tooltip shows `⌘⇧A` or `Ctrl+Shift+A` and never the aria
 * spelling (#6510 ONB-06). A space-separated list shows its first chord.
 */
export function formatDisplayFromAria(aria: string, apple: boolean): string {
  const first = aria.trim().split(/\s+/)[0] ?? "";
  const parts = first
    .split(/\+(?=.)/)
    .map((part) =>
      part === "Meta" || (part === "Control" && !apple)
        ? "Mod"
        : part === "Control"
          ? "Ctrl"
          : part,
    );
  return formatDisplayShortcutParts(parts, apple);
}

/** `Title (⌘⇧A)` from an `aria-keyshortcuts` chord; the bare title without one. */
export function titleWithAriaKey(
  title: string,
  aria?: string,
  apple: boolean = isApplePlatform(),
): string {
  return aria ? `${title} (${formatDisplayFromAria(aria, apple)})` : title;
}
