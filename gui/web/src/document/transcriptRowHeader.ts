import type { CombinedUtterance } from "../types/project";
import { sameItems } from "./reuseUnchanged";

export function transcriptRowHeader({
  words: _words,
  ...header
}: CombinedUtterance) {
  return header;
}

function sameObjectFields(
  leftFields: Record<string, unknown>,
  rightFields: Record<string, unknown>,
  skipWords: boolean,
): boolean {
  let leftCount = 0;
  for (const key in leftFields) {
    if ((skipWords && key === "words") || !Object.hasOwn(leftFields, key)) {
      continue;
    }
    leftCount += 1;
    const leftVal = leftFields[key];
    const rightVal = rightFields[key];
    if (leftVal === rightVal) {
      if (leftVal === undefined && !Object.hasOwn(rightFields, key)) {
        return false;
      }
      continue;
    }
    if (
      !Object.hasOwn(rightFields, key) ||
      !sameHeaderValue(leftVal, rightVal)
    ) {
      return false;
    }
  }
  const rightOwnCount =
    Object.keys(rightFields).length -
    (skipWords &&
    Object.prototype.propertyIsEnumerable.call(rightFields, "words")
      ? 1
      : 0);
  return leftCount === rightOwnCount;
}

function sameHeaderValue(left: unknown, right: unknown): boolean {
  if (left === right) return true;
  if (
    left === null ||
    right === null ||
    typeof left !== "object" ||
    typeof right !== "object"
  ) {
    return false;
  }
  if (Array.isArray(left) || Array.isArray(right)) {
    return (
      Array.isArray(left) &&
      Array.isArray(right) &&
      sameItems(left, right, sameHeaderValue)
    );
  }
  return sameObjectFields(
    left as Record<string, unknown>,
    right as Record<string, unknown>,
    false,
  );
}

/** Same row, words included. */
export function sameRow(a: CombinedUtterance, b: CombinedUtterance): boolean {
  return sameHeaderValue(a, b);
}

function sameNumberList(
  a: readonly number[] | undefined,
  b: readonly number[] | undefined,
): boolean {
  if (a === b) return true;
  if (!a?.length && !b?.length) return true;
  if (!a || !b) return false;
  return sameItems(a, b);
}

export function sameRowHeader(
  a: CombinedUtterance,
  b: CombinedUtterance,
): boolean {
  if (a === b) return true;
  return sameObjectFields(
    a as unknown as Record<string, unknown>,
    b as unknown as Record<string, unknown>,
    true,
  );
}

export function sameIgnoredWords(
  a: CombinedUtterance,
  b: CombinedUtterance,
): boolean {
  return sameNumberList(a.ignored_word_indices, b.ignored_word_indices);
}

export function sameEdgeSuppressedWords(
  a: CombinedUtterance,
  b: CombinedUtterance,
): boolean {
  return sameNumberList(
    a.edge_suppressed_word_indices,
    b.edge_suppressed_word_indices,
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
  return sameNumberList(a.locked_word_indices, b.locked_word_indices);
}
