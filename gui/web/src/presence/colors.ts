export function presenceColorVar(index: number | undefined): string {
  const n = (((index ?? 0) % 8) + 8) % 8;
  return `var(--color-presence-${n})`;
}

export function initials(name: string): string {
  // A duplicate-name suffix such as "·2" is not a word: skip tokens that do not start with a
  // letter or digit so the chip text stays inside the accessible name ("Follow Host ·2").
  const parts = name
    .trim()
    .split(/\s+/)
    .filter((p) => /^[\p{L}\p{N}]/u.test(p));
  if (parts.length === 0) {
    return "?";
  }
  const letters = parts
    .slice(0, 2)
    .map((p) => Array.from(p)[0]?.toUpperCase() ?? "");
  return letters.join("") || "?";
}
