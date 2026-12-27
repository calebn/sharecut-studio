import type { CombinedUtterance } from "../types/project";
import { sameItems } from "./reuseUnchanged";

export function transcriptRowHeader({
  words: _words,
  ...header
}: CombinedUtterance) {
  return header;
}

function sameHeaderValue(left: unknown, right: unknown): boolean {
  if (left === right) return true;
  if (
    left === null ||
    right === null ||
    typeof left !== "object" ||
    typeof right !== "object"
  )
    return false;
  if (Array.isArray(left) || Array.isArray(right)) {
    return (
      Array.isArray(left) &&
      Array.isArray(right) &&
      sameItems(left, right, sameHeaderValue)
    );
  }
  const leftFields = left as Record<string, unknown>;
  const rightFields = right as Record<string, unknown>;
  const keys = Object.keys(leftFields);
  return (
    keys.length === Object.keys(rightFields).length &&
    keys.every(
      (key) =>
        Object.hasOwn(rightFields, key) &&
        sameHeaderValue(leftFields[key], rightFields[key]),
    )
  );
}

/** Same row, words included. */
export function sameRow(a: CombinedUtterance, b: CombinedUtterance): boolean {
  return sameHeaderValue(a, b);
}

export function sameRowHeader(
  a: CombinedUtterance,
  b: CombinedUtterance,
): boolean {
  return sameHeaderValue(transcriptRowHeader(a), transcriptRowHeader(b));
}

export function sameIgnoredWords(
  a: CombinedUtterance,
  b: CombinedUtterance,
): boolean {
  return sameItems(a.ignored_word_indices ?? [], b.ignored_word_indices ?? []);
}

export function sameEdgeSuppressedWords(
  a: CombinedUtterance,
  b: CombinedUtterance,
): boolean {
  return sameItems(
    a.edge_suppressed_word_indices ?? [],
    b.edge_suppressed_word_indices ?? [],
  );
}

export function sameSuppressedOnly(
  a: CombinedUtterance,
  b: CombinedUtterance,
): boolean {
  return Boolean(a.suppressed_only) === Boolean(b.suppressed_only);
}

export function sameLockedWords(
  a: CombinedUtterance,
  b: CombinedUtterance,
): boolean {
  return sameItems(a.locked_word_indices ?? [], b.locked_word_indices ?? []);
}
