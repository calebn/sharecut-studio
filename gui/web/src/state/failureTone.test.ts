import { readFileSync } from "node:fs";
import { relative } from "node:path";
import { describe, expect, it } from "vitest";
import { SRC_ROOT, walkTsFiles } from "../test/sourceFiles";
import { TOAST_COPY } from "../utils/toastCatalog";

const FAILURE_WORDING =
  /errorMessage|\b(?:reason|error|fail\w*|could not|couldn't|can't|cannot|unable|refus\w*|STALE\w*)\b/i;

/** Disabled-by-policy reasons ("Select a range"); a handler's own failure sets `announced`. */
const POLICY_REASONS = ["stage/dialogs/CommandPalette.tsx"];

/** Resolve static strings or function sources for any `TOAST_COPY` key literal inside a `toastCopy(...)` call. */
export function resolvedCatalogText(callText: string): string {
  if (!/\btoastCopy\b/.test(callText)) return "";
  const resolved: string[] = [];
  for (const match of callText.matchAll(/(["'])([^"'\\]+)\1/g)) {
    const key = match[2];
    if (key && Object.hasOwn(TOAST_COPY, key)) {
      const entry = TOAST_COPY[key as keyof typeof TOAST_COPY];
      resolved.push(typeof entry === "string" ? entry : entry.toString());
    }
  }
  return resolved.join("\n");
}

/** True when an `announceStatus(...)` call carries failure wording in call text or catalog copy without `tone:`. */
export function isUntonedFailureCall(callText: string): boolean {
  if (/tone:/.test(callText)) return false;
  const resolved = resolvedCatalogText(callText);
  return FAILURE_WORDING.test(callText) || FAILURE_WORDING.test(resolved);
}

/** Every `announceStatus(...)` call in production source, with its text. */
function calls(): { where: string; text: string }[] {
  const found: { where: string; text: string }[] = [];
  for (const file of walkTsFiles(SRC_ROOT)) {
    if (/\.(test|stories)\.tsx?$/.test(file)) continue;
    const src = readFileSync(file, "utf-8");
    for (const m of src.matchAll(/announceStatus\(/g)) {
      let depth = 1;
      let i = m.index + m[0].length;
      while (depth > 0 && i < src.length) {
        if (src[i] === "(") depth += 1;
        else if (src[i] === ")") depth -= 1;
        i += 1;
      }
      const line = src.slice(0, m.index).split("\n").length;
      found.push({
        where: `${relative(SRC_ROOT, file)}:${line}`,
        text: src.slice(m.index, i),
      });
    }
  }
  return found;
}

describe("failure feedback", () => {
  it("announces every failure in the error tone, so plainError filters it", () => {
    const untoned = calls()
      .filter(
        (c) =>
          isUntonedFailureCall(c.text) &&
          !POLICY_REASONS.some((p) => c.where.startsWith(p)),
      )
      .map((c) => c.where);
    expect(untoned).toEqual([]);
  });

  it("catches omitted error tone on static string catalog entries with failure wording", () => {
    expect(
      isUntonedFailureCall(
        'announceStatus(toastCopy("prepare.cancelSplitFailed"))',
      ),
    ).toBe(true);
    expect(
      isUntonedFailureCall(
        'announceStatus(toastCopy("prepare.cancelSplitFailed"), { tone: "error" })',
      ),
    ).toBe(false);
    expect(
      isUntonedFailureCall(
        'announceStatus(toastCopy(ok ? "feedback.undoExpired" : "feedback.undoStale"))',
      ),
    ).toBe(true);
  });

  it("catches omitted error tone on formatter function catalog entries with failure wording", () => {
    expect(
      isUntonedFailureCall(
        'announceStatus(toastCopy("prepare.saveSettingsFailed", detail))',
      ),
    ).toBe(true);
    expect(
      isUntonedFailureCall(
        'announceStatus(toastCopy("prepare.saveSettingsFailed", detail), { tone: "error" })',
      ),
    ).toBe(false);
  });
});
