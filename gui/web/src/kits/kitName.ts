import type { KitListRow } from "../api";
import { isDamagedKit } from "../api";

/** The server's cap on a kit name (`MAX_NAME_CHARS`). */
export const KIT_NAME_MAX = 200;

export const KIT_NAME_REQUIRED = "Enter a name for the kit.";
export const KIT_NAME_TOO_LONG = `Use ${KIT_NAME_MAX} characters or fewer.`;
export const KIT_NAME_NO_LETTER = "Use at least one letter, digit or symbol.";

const PY_EDGE_SPACE =
  /^[\t-\r\x1c-\x1f \x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+|[\t-\r\x1c-\x1f \x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+$/gu;

/** Python's `str.strip()`: it drops U+001C-001F and U+0085 and keeps U+FEFF, the reverse of `trim`. */
export function pyStrip(text: string): string {
  return text.replace(PY_EDGE_SPACE, "");
}

/**
 * The text the studio hashes into a kit's id (`slug_id_for`): the exact stripped text when
 * the name has an ASCII letter or digit once folded (NFKD), the NFKC form, stripped again,
 * when it has none. Two names are one kit exactly when their keys are equal.
 */
export function kitNameKey(name: string): string {
  const stripped = pyStrip(name);
  return /[A-Za-z0-9]/.test(stripped.normalize("NFKD"))
    ? stripped
    : pyStrip(stripped.normalize("NFKC"));
}

/**
 * Why the studio would refuse `name`, or null. Mirrors `kit_id_for`: the name is stripped,
 * composed (NFKC) and needs one letter, digit or symbol in any script left. The studio
 * stays the authority on exotic text; this only saves a round trip.
 */
export function kitNameProblem(name: string): string | null {
  const trimmed = pyStrip(name);
  if (trimmed === "") return KIT_NAME_REQUIRED;
  if ([...trimmed].length > KIT_NAME_MAX) return KIT_NAME_TOO_LONG;
  return /[\p{L}\p{N}\p{S}]/u.test(trimmed.normalize("NFKC"))
    ? null
    : KIT_NAME_NO_LETTER;
}

export type NameMatch =
  | { kind: "new" }
  | { kind: "version"; name: string }
  | { kind: "lookalike"; name: string };

/**
 * What saving under `name` does to the library: a name with the same id (`kitNameKey`) is the next
 * version of that kit, unless nothing differs from its newest version (the studio says so); a name
 * that differs only in case is a second kit, which is usually a slip.
 */
export function matchKitName(
  name: string,
  rows: readonly KitListRow[] | null,
): NameMatch {
  const trimmed = pyStrip(name);
  const key = kitNameKey(trimmed);
  let lookalike: string | null = null;
  for (const row of rows ?? []) {
    if (isDamagedKit(row)) continue;
    if (kitNameKey(row.name) === key) {
      return { kind: "version", name: row.name };
    }
    if (row.name.toLowerCase() === trimmed.toLowerCase()) lookalike = row.name;
  }
  return lookalike === null
    ? { kind: "new" }
    : { kind: "lookalike", name: lookalike };
}

export function nameHint(match: NameMatch): string {
  if (match.kind === "version") {
    return `Saves to the existing kit ${match.name} if anything changed. The earlier version is kept.`;
  }
  if (match.kind === "lookalike") {
    return `A kit called ${match.name} exists. This saves a separate kit.`;
  }
  return "Saves a new kit.";
}
