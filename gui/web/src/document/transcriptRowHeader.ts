import type { CombinedUtterance } from "../types/project";
import { sameItems } from "./reuseUnchanged";

export function transcriptRowHeader({
  words: _words,
  ...header
}: CombinedUtterance) {
  return header;
}

function countKeys(obj: Record<string, unknown>, skipWords: boolean): number {
  let count = 0;
  for (const key in obj) {
    if (skipWords && key === "words") continue;
    if (Object.hasOwn(obj, key)) count += 1;
  }
  return count;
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
  let leftCount = 0;
  for (const key in leftFields) {
    if (!Object.hasOwn(leftFields, key)) continue;
    leftCount += 1;
    if (
      !Object.hasOwn(rightFields, key) ||
      !sameHeaderValue(leftFields[key], rightFields[key])
    ) {
      return false;
    }
  }
  return leftCount === countKeys(rightFields, false);
}

/** Same row, words included. */
export function sameRow(a: CombinedUtterance, b: CombinedUtterance): boolean {
  return sameHeaderValue(a, b);
}

export function sameRowHeader(
  a: CombinedUtterance,
  b: CombinedUtterance,
): boolean {
  if (a === b) return true;
  const leftFields = a as unknown as Record<string, unknown>;
  const rightFields = b as unknown as Record<string, unknown>;
  let leftCount = 0;
  for (const key in leftFields) {
    if (key === "words" || !Object.hasOwn(leftFields, key)) continue;
    leftCount += 1;
    if (
      !Object.hasOwn(rightFields, key) ||
      !sameHeaderValue(leftFields[key], rightFields[key])
    ) {
      return false;
    }
  }
  return leftCount === countKeys(rightFields, true);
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
