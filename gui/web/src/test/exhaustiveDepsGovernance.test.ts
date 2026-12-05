import { describe, expect, it } from "vitest";
import { sourceFiles } from "./sourceFiles";

const SELF = "test/exhaustiveDepsGovernance.test.ts";

const SUPPRESSION_PATTERN = /useExhaustiveDependencies|exhaustive-deps/g;

function findSuppressions(
  files: Iterable<{ rel: string; text: string }>,
): string[] {
  const hits: string[] = [];
  for (const { rel, text } of files) {
    if (rel === SELF) continue;
    const lines = text.split("\n");
    for (let i = 0; i < lines.length; i += 1) {
      if (SUPPRESSION_PATTERN.test(lines[i])) {
        hits.push(`${rel}:${i + 1}`);
      }
      SUPPRESSION_PATTERN.lastIndex = 0;
    }
  }
  return hits;
}

describe("exhaustive-deps suppression governance", () => {
  it("has zero exhaustive-deps suppressions anywhere under gui/web/src", () => {
    const hits = findSuppressions(sourceFiles());
    expect(
      hits,
      `Found forbidden exhaustive-deps suppression(s). Use useTriggerEffect / useTriggerLayoutEffect or fix dependencies:\n${hits.join("\n")}`,
    ).toEqual([]);
  });

  it("detects biome-ignore, oxlint-disable, and eslint-disable suppressions", () => {
    const samples = [
      {
        rel: "a.ts",
        text: "// biome-ignore lint/correctness/useExhaustiveDependencies: reason\nuseEffect(() => {}, []);",
      },
      {
        rel: "b.tsx",
        text: "// oxlint-disable-next-line react-hooks/exhaustive-deps -- reason\nuseEffect(() => {}, []);",
      },
      {
        rel: "c.ts",
        text: "// oxlint-disable-next-line react/exhaustive-deps\nuseEffect(() => {}, []);",
      },
      {
        rel: "d.ts",
        text: "// eslint-disable-next-line react-hooks/exhaustive-deps\nuseEffect(() => {}, []);",
      },
      {
        rel: "clean.ts",
        text: "useTriggerEffect(() => {}, [x]);",
      },
    ];
    expect(findSuppressions(samples)).toEqual([
      "a.ts:1",
      "b.tsx:1",
      "c.ts:1",
      "d.ts:1",
    ]);
  });
});
